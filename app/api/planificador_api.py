"""POST /api/v2/rutas/planificar (DESIGN.md §2.5 y §3.4).

Validacion de la entrada + llamada al dominio (RAPTOR puro). El tiempo
real se aplica a tramos de cualquier concesión que el feed
publique y solo para hoy: si el feed falla, la
ruta queda programada (nunca se inventa un retraso).
"""
from __future__ import annotations

import copy
import json
import threading
import time
from datetime import datetime, timedelta

from flask import Blueprint, jsonify, request

from .. import config as config
from .. import state as state
from ..data import datasets as datasets
from ..dominio import horarios as horarios
from ..dominio import planificador as planificador
from ..gtfsrt import llegadas as llegadas
from .v2 import _error

bp_planificador = Blueprint("api_v2_rutas", __name__, url_prefix="/api/v2")

_CACHE_PLAN = {}
_BLOQUEO_CACHE_PLAN = threading.Lock()


def _estimaciones_rt_si_hoy(fecha, opciones):
    """Retrasos TripUpdates de hoy para las concesiones usadas.

    El feed es único: una llamada por concesión distinta que usen
    las opciones (parseo cacheado por contenido), best-effort con
    presupuesto total de 1,5 s. Si el feed tarda mas, la ruta
    queda programada (nunca se inventa un retraso).
    """
    hoy = datetime.now(config.ZONA_HORARIA).date()
    if fecha != hoy:
        return None
    concesiones = sorted({
        tramo.get("concesion")
        for opcion in opciones
        for tramo in opcion.get("tramos", [])
        if tramo.get("tipo") == "bus" and tramo.get("concesion")})
    if not concesiones:
        return None
    retrasos = {}
    limite = time.monotonic() + 1.5
    for codigo in concesiones:
        restante = limite - time.monotonic()
        if restante <= 0.05:
            break
        try:
            from concurrent.futures import ThreadPoolExecutor
            executor = ThreadPoolExecutor(max_workers=1)
            futuro = executor.submit(
                llegadas.obtener_estimaciones_tripupdates, codigo)
            try:
                estimaciones = futuro.result(timeout=restante)
            finally:
                executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            continue
        for trip_id, info in (estimaciones or {}).items():
            retraso = (info or {}).get("retraso_segundos")
            if retraso is not None:
                try:
                    retrasos[str(trip_id)] = int(retraso)
                except (TypeError, ValueError):
                    continue
    return retrasos or None


_CACHE_VIGENCIA_RED = None


def _vigencia_red():
    global _CACHE_VIGENCIA_RED
    if _CACHE_VIGENCIA_RED is not None:
        return _CACHE_VIGENCIA_RED
    resultado = _vigencia_red_sin_cache()
    _CACHE_VIGENCIA_RED = resultado
    return resultado


def _vigencia_red_sin_cache():
    """(inicio, fin) de la vigencia GTFS en las concesiones revisadas.

    El inicio es la primera fecha cubierta por algún calendario o
    excepción; el fin, la última (misma regla que
    horarios.obtener_vigencia_gtfs por concesión)."""
    inicios = []
    fines = []
    for codigo in sorted(datasets.CONCESIONES_REVISADAS):
        dataset = state.obtener_dataset_gtfs(codigo)
        horario = dataset.get("schedule", {})
        for servicio in horario.get("services", {}).values():
            try:
                inicios.append(datetime.strptime(
                    str(servicio.get("start_date", "")), "%Y%m%d").date())
            except (TypeError, ValueError):
                pass
        for excepcion in horario.get("exceptions", []):
            try:
                inicios.append(datetime.strptime(
                    str(excepcion.get("date", "")), "%Y%m%d").date())
            except (TypeError, ValueError):
                pass
        vigencia = horarios.obtener_vigencia_gtfs(horario)
        if vigencia:
            fines.append(vigencia)
    return (min(inicios) if inicios else None,
            max(fines) if fines else None)


@bp_planificador.route("/rutas/planificar", methods=["POST"])
def planificar_ruta():
    """Planifica origen -> destino con RAPTOR (max. 2 transbordos).

    Entrada: {"origen": {"stop_id"|"lat","lon"|"favorito"}, "destino": {...},
    "fecha": "YYYY-MM-DD", "hora": "HH:MM" (opcional), "criterios":
    {"max_transbordos", "max_a_pie_m", "evitar_a_demanda"}}. Sin "hora":
    todas las salidas del dia: desde la hora actual si la fecha es hoy,
    desde las 00:00 si es otro dia. Sin ruta: 200 con opciones [] y
    motivo (nunca se inventan horarios).
    """
    datos = request.get_json(silent=True)
    if not isinstance(datos, dict):
        return _error("Cuerpo JSON no válido", 400)
    origen = datos.get("origen")
    destino = datos.get("destino")
    if not isinstance(origen, dict) or not isinstance(destino, dict):
        return _error("Faltan origen y destino", 400)
    fecha_texto = datos.get("fecha")
    hora_texto = datos.get("hora")
    ahora = datetime.now(config.ZONA_HORARIA)
    try:
        fecha = (
            datetime.strptime(str(fecha_texto), "%Y-%m-%d").date()
            if fecha_texto else ahora.date()
        )
    except (TypeError, ValueError):
        return _error("fecha no válida (YYYY-MM-DD)", 400)
    # M13: no se planifica en el pasado.
    if fecha < ahora.date():
        return _error(
            "La fecha no puede ser anterior a hoy: no se puede "
            "planificar un trayecto en el pasado.", 400)
    todo_el_dia = False
    if hora_texto:
        if planificador._hhmm_a_segundos(hora_texto) is None:
            return _error("hora no válida (HH:MM)", 400)
        hora = str(hora_texto)
    else:
        # Sin hora: todo el día; si es hoy, desde la hora actual para
        # no enseñar salidas que ya pasaron.
        todo_el_dia = True
        hora = ahora.strftime("%H:%M") if fecha == ahora.date() else None
    # Contrato de respuesta (auditoria 2026-12-12): sin hora, todas
    # las salidas del dia en orden cronologico por salida, sin
    # duplicados exactos (la otra linea va en lineas_alternativas),
    # con la mejor marcada (es_mejor/motivo_mejor y
    # mejor_opcion_indice), espera y aviso por transbordo
    # (transbordos_detalle) y detalle con fecha y paradas_detalle
    # con su hora de paso. Con hora se preserva lo anterior.
    criterios = datos.get("criterios")
    # Caché de la búsqueda programada (sin tiempo real, que se
    # mezcla después): planificar Zaragoza-Jaca tardaba ~1 s en
    # local en cada petición idéntica (auditoría 2026-12-13) y en
    # el servidor gratuito mucho más. La clave lleva la hora, así
    # «desde ahora» de hoy se renueva cada minuto; fechas futuras
    # se guardan 10 min. Los datos no cambian entre despliegues.
    clave_cache = None
    try:
        clave_cache = json.dumps(
            [origen, destino, fecha.isoformat(), hora, criterios],
            sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        clave_cache = None
    if clave_cache:
        with _BLOQUEO_CACHE_PLAN:
            entrada = _CACHE_PLAN.get(clave_cache)
            if entrada and time.monotonic() - entrada[0] < entrada[1]:
                resultado = copy.deepcopy(entrada[2])
                return _responder_planificacion(
                    resultado, fecha, hora, todo_el_dia, ahora)
            _CACHE_PLAN.pop(clave_cache, None)
    if criterios is not None and not isinstance(criterios, dict):
        return _error("criterios no válidos", 400)
    try:
        resultado = planificador.planificar(
            origen, destino, fecha, hora, criterios,
            todo_el_dia=todo_el_dia)
    except planificador.ParadaNoEncontrada as exc:
        return _error(str(exc), 404)
    except planificador.EntradaNoValida as exc:
        return _error(str(exc), 400)
    if clave_cache:
        ttl = 600 if fecha > ahora.date() else 120
        with _BLOQUEO_CACHE_PLAN:
            if len(_CACHE_PLAN) >= 128:
                _CACHE_PLAN.clear()
            _CACHE_PLAN[clave_cache] = (
                time.monotonic(), ttl, copy.deepcopy(resultado))
    return _responder_planificacion(
        resultado, fecha, hora, todo_el_dia, ahora)


def _responder_planificacion(resultado, fecha, hora, todo_el_dia, ahora):
    # Tiempo real (solo hoy): se re-evalua la conexion con la hora
    # ajustada; si un transbordo se pierde, se busca la siguiente opcion.
    estimaciones = _estimaciones_rt_si_hoy(fecha, resultado["opciones"])
    if estimaciones and resultado["opciones"]:
        ajustadas = []
        for opcion in resultado["opciones"]:
            ajustada = planificador.aplicar_tiempo_real_a_opcion(
                opcion, estimaciones)
            if ajustada is not None:
                ajustadas.append(ajustada)
        if ajustadas:
            # El retraso puede desordenar la lista, crear duplicados
            # o cambiar la mejor opcion y las esperas: se refinaliza.
            ajustadas = planificador.finalizar_opciones(
                ajustadas, fecha=fecha, todo_el_dia=todo_el_dia)
            resultado = {**resultado, "opciones": ajustadas,
                         "mejor_opcion_indice":
                             planificador._indice_mejor(ajustadas)}
        else:
            resultado = {**resultado, "opciones": [],
                         "mejor_opcion_indice": None,
                         "motivo": ("Con el retraso actual del tiempo real "
                                    "no se puede completar el "
                                    "trayecto "
                                    + ("ese día." if todo_el_dia
                                       else "después de esa hora.")),
                         "sugerencia": "Prueba con una hora más temprana."}
    # M13: distinguir «antes del inicio» de «después del fin» cuando
    # la fecha está fuera de la vigencia (el motivo que cita el fin
    # lo afina el dominio; aquí queda la distinción en la respuesta
    # con los límites de vigencia). Una fecha futura fuera de
    # vigencia sigue siendo 200 con opciones [] y motivo (así lo
    # espera el test de fecha sin servicio); solo el pasado es 400.
    inicio_vigencia, fin_vigencia = _vigencia_red()
    fuera = None
    if inicio_vigencia and fecha < inicio_vigencia:
        fuera = "antes_del_inicio"
    elif fin_vigencia and fecha > fin_vigencia:
        fuera = "despues_del_fin"
    if fuera:
        resultado = {
            **resultado,
            "fuera_de_vigencia": fuera,
            "vigencia_inicio": (
                inicio_vigencia.isoformat() if inicio_vigencia else None),
            "vigencia_fin": (
                fin_vigencia.isoformat() if fin_vigencia else None),
        }
    # Estado temporal de cada opción: con hora explícita ya pasada
    # hoy, la opción se marca «pasada» en vez de presentarse como
    # utilizable; el criterio de mejor ya viaja en
    # es_mejor/motivo_mejor y criterio_mejor_opcion.
    for opcion in resultado.get("opciones") or []:
        salida_txt = opcion.get("salida") or ""
        try:
            hora_salida = datetime.strptime(salida_txt, "%H:%M").time()
            instante_salida = datetime.combine(
                fecha, hora_salida, tzinfo=config.ZONA_HORARIA)
            if opcion.get("salida_dia_siguiente"):
                instante_salida += timedelta(days=1)
        except ValueError:
            instante_salida = None
        if instante_salida is None:
            opcion["estado_temporal"] = None
        elif instante_salida < ahora:
            opcion["estado_temporal"] = "pasada"
        elif instante_salida.date() == ahora.date():
            opcion["estado_temporal"] = "hoy"
        elif instante_salida.date() == ahora.date() + timedelta(days=1):
            opcion["estado_temporal"] = "manana"
        else:
            opcion["estado_temporal"] = "programada"
        opcion["fecha_salida"] = (
            instante_salida.date().isoformat()
            if instante_salida else fecha.isoformat())
    respuesta = jsonify(resultado)
    respuesta.headers["Cache-Control"] = "no-store"
    return respuesta
