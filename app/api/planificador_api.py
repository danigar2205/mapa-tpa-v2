"""POST /api/v2/rutas/planificar (DESIGN.md §2.5 y §3.4).

Validacion de la entrada + llamada al dominio (RAPTOR puro). El tiempo
real se aplica a tramos de cualquier concesión que el feed
publique y solo para hoy: si el feed falla, la
ruta queda programada (nunca se inventa un retraso). Los trenes de
Los trenes en Aragon nunca van al feed GMV de autobuses: su retraso,
cancelaciones y alertas vienen del GTFS-RT de Renfe
(app.cercanias), con su atribucion CC BY 4.0 si hay tren.
"""
from __future__ import annotations

import copy
import json
import math
import threading
import time
from datetime import datetime, timedelta

from flask import Blueprint, jsonify, request

from .. import cercanias as cercanias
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
    # RENFE fuera: el feed GMV es de autobuses; el tren va por
    # el GTFS-RT de Renfe (ver _tiempo_real_renfe_si_hoy).
    concesiones = sorted({
        tramo.get("concesion")
        for opcion in opciones
        for tramo in opcion.get("tramos", [])
        if tramo.get("tipo") == "bus" and tramo.get("concesion")
        and tramo.get("concesion") != cercanias.CONCESION
        and tramo.get("modo") != "tren"})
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
                    # Clave por concesion: no mezcla autobus y tren.
                    retrasos[(codigo, str(trip_id))] = int(retraso)
                except (TypeError, ValueError):
                    continue
    return retrasos or None


def _hay_tren_en_resultado(resultado):
    if (resultado.get("origen") or {}).get("modo") == "tren":
        return True
    if (resultado.get("destino") or {}).get("modo") == "tren":
        return True
    return any(opcion.get("hay_tren")
               or any(tramo.get("modo") == "tren"
                      for tramo in opcion.get("tramos", []))
               for opcion in resultado.get("opciones") or [])


def _tiempo_real_renfe_si_hoy(fecha, resultado):
    """Retrasos/cancelados/alertas Renfe de hoy si hay tren.

    Best-effort con presupuesto de 2 s (los feeds de Renfe
    cachean ~30 s): si no responde a tiempo, la ruta queda
    programada y se declara, sin inventar retraso.
    """
    hoy = datetime.now(config.ZONA_HORARIA).date()
    if fecha != hoy or not _hay_tren_en_resultado(resultado):
        return None
    try:
        from concurrent.futures import ThreadPoolExecutor
        executor = ThreadPoolExecutor(max_workers=1)
        futuro = executor.submit(cercanias.tiempo_real_planificador)
        try:
            return futuro.result(timeout=2.0)
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
    except Exception:
        return {
            "retrasos": {}, "cancelados": [], "alertas": [],
            "estado": {
                "disponible": False, "actualizado": None,
                "entidades_c1": 0, "error": "timeout",
                "mensaje": ("No se pudo consultar el tiempo real de "
                            "Renfe; se muestra el horario programado "
                            "del tren."),
            },
            "atribucion": cercanias.ATRIBUCION,
        }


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


def _distancia_m(lat1, lon1, lat2, lon2):
    radio = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = (math.sin(dp / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2)
    return 2 * radio * math.asin(math.sqrt(a))


def _en_zaragoza(lat, lon):
    return 41.58 <= lat <= 41.72 and -0.98 <= lon <= -0.78


def _alternativas_viaje(resultado, fecha, ahora):
    """Alternativas honestas además de TPA/tren.

    No se inventa un recorrido urbano completo: se enseñan a pie,
    Bizi con estaciones reales y urbano/tranvía cercanos a cada
    extremo con líneas y minutos reales cuando constan hoy.
    """
    origen = resultado.get("origen") or {}
    destino = resultado.get("destino") or {}
    try:
        lat_o, lon_o = float(origen["lat"]), float(origen["lon"])
        lat_d, lon_d = float(destino["lat"]), float(destino["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    distancia = _distancia_m(lat_o, lon_o, lat_d, lon_d)
    if distancia > 20000 and not (_en_zaragoza(lat_o, lon_o)
                                  or _en_zaragoza(lat_d, lon_d)):
        return None
    from .. import buscador_lugar
    from concurrent.futures import ThreadPoolExecutor
    # Capturar app para los hilos (la fuente TPA usa contexto Flask
    # dentro de candidatos_todos_modos si lo hay en su hilo; aquí se
    # empuja explícitamente en cada extremo).
    try:
        from flask import current_app
        app_flask = current_app._get_current_object()
    except Exception:
        app_flask = None
    def accesos(lat, lon):
        if app_flask is None:
            return buscador_lugar.candidatos_todos_modos(lat, lon, 1500)
        with app_flask.app_context():
            return buscador_lugar.candidatos_todos_modos(lat, lon, 1500)
    ejecutor = ThreadPoolExecutor(max_workers=2)
    futuro_o = ejecutor.submit(accesos, lat_o, lon_o)
    futuro_d = ejecutor.submit(accesos, lat_d, lon_d)
    ejecutor.shutdown(wait=False)
    try:
        accesos_o, sin_o = futuro_o.result(timeout=9)
    except Exception:
        accesos_o, sin_o = [], ["tpa", "tren", "urbano", "tranvia", "bizi"]
    try:
        accesos_d, sin_d = futuro_d.result(timeout=9)
    except Exception:
        accesos_d, sin_d = [], ["tpa", "tren", "urbano", "tranvia", "bizi"]
    es_hoy = fecha == ahora.date()
    def limpios(lista):
        salida = []
        for c in lista[:24]:
            item = {k: c.get(k) for k in (
                "modo", "nombre", "distancia_m", "lat", "lon",
                "lineas", "detalle", "id", "localidad", "concesion",
                "bicis", "anclajes_libres", "operativa", "numero")
                if c.get(k) is not None}
            if not es_hoy and item.get("modo") in ("urbano", "tranvia"):
                item["detalle"] = "Minutos solo el día del viaje"
            if not es_hoy and item.get("modo") == "bizi":
                item.pop("bicis", None)
                item.pop("anclajes_libres", None)
                item["detalle"] = "Disponibilidad el día del viaje"
            salida.append(item)
        return salida
    accesos_o, accesos_d = limpios(accesos_o), limpios(accesos_d)
    alternativas = {
        "es_hoy": es_hoy,
        "distancia_directa_m": round(distancia),
        "accesos": {"origen": accesos_o, "destino": accesos_d},
        "fuentes_sin_dato": list(dict.fromkeys(sin_o + sin_d)),
        "nota": ("Distancias y tiempos a pie/Bizi estimados en "
                 "línea recta; urbano y tranvía enseñan paradas "
                 "cercanas a cada extremo, no un recorrido urbano "
                 "inventado."),
    }
    if distancia <= 5000:
        alternativas["a_pie"] = {
            "distancia_m": round(distancia),
            "duracion_min": max(1, math.ceil(distancia / 83.33)),
            "nota": "Estimación en línea recta a 5 km/h.",
        }
    def estacion_bizi(lista, campo):
        candidatas = [c for c in lista if c.get("modo") == "bizi"
                      and c.get("distancia_m", 99999) <= 1200
                      and c.get("operativa") is not False]
        if es_hoy:
            con = [c for c in candidatas if (c.get(campo) or 0) > 0]
            return con[0] if con else None
        return candidatas[0] if candidatas else None
    recoger = estacion_bizi(accesos_o, "bicis")
    dejar = estacion_bizi(accesos_d, "anclajes_libres")
    if recoger and dejar:
        dist_bici = _distancia_m(recoger["lat"], recoger["lon"],
                                 dejar["lat"], dejar["lon"])
        caminar = recoger["distancia_m"] + dejar["distancia_m"]
        alternativas["bizi"] = {
            "recoger": recoger, "dejar": dejar,
            "distancia_bici_m": round(dist_bici),
            "duracion_min": max(1, math.ceil(
                caminar / 83.33 + dist_bici / 250.0)),
            "nota": ("Bicis y anclajes de ahora." if es_hoy else
                     "Comprueba bicis y anclajes ese día."),
        }
    urbano_o = [c for c in accesos_o
                if c.get("modo") in ("urbano", "tranvia")][:4]
    urbano_d = [c for c in accesos_d
                if c.get("modo") in ("urbano", "tranvia")][:4]
    if urbano_o or urbano_d:
        alternativas["urbano_tranvia"] = {
            "origen": urbano_o, "destino": urbano_d,
            "nota": ("Paradas cercanas a cada extremo con sus "
                     "líneas" + (" y minutos reales de ahora."
                                  if es_hoy else ".")),
        }
    return alternativas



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
    estimaciones = _estimaciones_rt_si_hoy(fecha, resultado["opciones"]) or {}
    renfe_rt = _tiempo_real_renfe_si_hoy(fecha, resultado)
    if renfe_rt is not None:
        for trip_id, retraso in (renfe_rt.get("retrasos") or {}).items():
            estimaciones[(cercanias.CONCESION, str(trip_id))] = retraso
        cancelados = set(renfe_rt.get("cancelados") or [])
        if cancelados and resultado["opciones"]:
            # Tren cancelado segun Renfe: esa opcion no se ofrece.
            resultado = {**resultado, "opciones": [
                opcion for opcion in resultado["opciones"]
                if not any(tramo.get("modo") == "tren"
                           and tramo.get("trip_id") in cancelados
                           for tramo in opcion.get("tramos", []))]}
            if not resultado["opciones"]:
                resultado = {
                    **resultado, "mejor_opcion_indice": None,
                    "motivo": ("El tren de esa opción "
                               "está cancelado según Renfe y no hay "
                               "otra conexión ese día."),
                    "sugerencia": "Prueba con otra fecha."}
        resultado = {
            **resultado,
            "atribucion": cercanias.ATRIBUCION,
            "atribucion_renfe": cercanias.ATRIBUCION,
            "alertas_cercanias": renfe_rt.get("alertas") or [],
            "alertas_renfe": renfe_rt.get("alertas") or [],
            "tiempo_real_cercanias": renfe_rt.get("estado"),
            "tiempo_real_renfe": renfe_rt.get("estado"),
            "mensaje_tiempo_real_cercanias": (
                (renfe_rt.get("estado") or {}).get("mensaje")),
        }
    elif _hay_tren_en_resultado(resultado):
        # Fecha futura con tren: atribucion si, alertas de ahora no.
        resultado = {
            **resultado,
            "atribucion": cercanias.ATRIBUCION,
            "atribucion_renfe": cercanias.ATRIBUCION,
            "alertas_cercanias": resultado.get(
                "alertas_cercanias") or [],
            "alertas_renfe": resultado.get(
                "alertas_renfe") or [],
        }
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
    try:
        alternativas = _alternativas_viaje(resultado, fecha, ahora)
    except Exception:
        alternativas = None
    if alternativas:
        resultado = {**resultado, "alternativas": alternativas}
    respuesta = jsonify(resultado)
    respuesta.headers["Cache-Control"] = "no-store"
    return respuesta
