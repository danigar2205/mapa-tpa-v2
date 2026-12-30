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
from .. import desvios_oficiales
from .. import rutas_urbanas as rutas_urbanas_mod
from .. import state as state
from ..data import datasets as datasets
from ..dominio import horarios as horarios
from ..dominio import planificador as planificador
from ..gtfsrt import llegadas as llegadas
from .v2 import _error

bp_planificador = Blueprint("api_v2_rutas", __name__, url_prefix="/api/v2")

_CACHE_PLAN = {}
_CACHE_ACCESOS = {}
_CACHE_RESPUESTA = {}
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
    limite = time.monotonic() + 1.0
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


def _minutos_en_detalle(detalle, linea):
    """Minutos reales de una línea en el detalle de un acceso.

    El detalle ya viene de la fuente municipal («21 en 4 min»):
    se lee, no se inventa. None si no consta esa línea.
    """
    import re
    m = re.search(r"(?:^|·\s*)" + re.escape(str(linea))
                  + r"\s+en\s+(\d+)\s+min", str(detalle or ""))
    return int(m.group(1)) if m else None


def _completar_minutos_subida(rutas, es_hoy):
    """Completa minutos reales y sentido de hasta 3 subidas.

    Los accesos solo traen minutos en los postes más cercanos y
    su detalle recorta a 3 líneas: la línea directa puede no
    estar. Se piden en paralelo los tiempos de las paradas de
    subida (y de bajada, para el sentido) con presupuesto
    corto; si la fuente no da la línea, queda «sin dato»,
    nunca un minuto inventado.

    Sentido: una línea común no basta, el poste de enfrente
    va al revés. Si la subida anuncia destino terminal X y en
    la bajada esa línea solo anuncia otro terminal, ese bus
    no pasa por la bajada en ese sentido y la ruta se retira.
    Sin dato de destino en algún extremo no se filtra: queda
    el aviso de comprobar el sentido en el poste.
    """
    if not es_hoy or not rutas:
        return rutas
    postes = []
    for ruta in rutas[:3]:
        if ruta.get("modo") != "urbano":
            continue
        for extremo in ("subida", "bajada"):
            if extremo == "bajada" and ruta.get("tramos"):
                poste = str((ruta["tramos"][0].get("bajada") or {})
                            .get("id") or "")
            else:
                poste = str((ruta.get(extremo) or {}).get("id") or "")
            if poste.startswith(("tuzsa-", "rural-")) and \
                    poste not in postes:
                postes.append(poste)
    if not postes:
        return rutas
    from .. import urbanos_zaragoza as urbanos
    from concurrent.futures import ThreadPoolExecutor
    ejecutor = ThreadPoolExecutor(max_workers=len(postes))
    futuros = {ejecutor.submit(urbanos.payload_tiempos, poste): poste
               for poste in postes}
    ejecutor.shutdown(wait=False)
    limite = time.monotonic() + 1.0
    tiempos_por_poste = {}
    for futuro, poste in futuros.items():
        try:
            payload = futuro.result(
                timeout=max(0.0, limite - time.monotonic()))
        except Exception:
            payload = {"disponible": False}
        if payload.get("disponible"):
            tiempos_por_poste[poste] = payload.get("destinos") or []

    def entradas(ruta, extremo):
        # En rutas con transbordo el sentido se comprueba en la
        # bajada del primer tramo, no en el destino final.
        if extremo == "bajada" and ruta.get("tramos"):
            poste = str((ruta["tramos"][0].get("bajada") or {})
                        .get("id") or "")
        else:
            poste = str((ruta.get(extremo) or {}).get("id") or "")
        return [d for d in tiempos_por_poste.get(poste, [])
                if str(d.get("linea") or "") == ruta["linea"]]

    salida = []
    for ruta in rutas:
        if ruta.get("modo") != "urbano":
            salida.append(ruta)
            continue
        de_subida = entradas(ruta, "subida")
        destinos_bajada = {
            str(d.get("destino") or "").strip().casefold()
            for d in entradas(ruta, "bajada")
            if str(d.get("destino") or "").strip()}
        elegida = None
        for destino in de_subida:
            hacia = str(destino.get("destino") or "").strip()
            if destinos_bajada and hacia and \
                    hacia.casefold() not in destinos_bajada:
                continue
            elegida = destino
            break
        if de_subida and destinos_bajada and elegida is None:
            # Sentido contrario constatado: ese bus no sirve.
            continue
        if elegida is not None:
            minutos = elegida.get("primero")
            if minutos is None:
                minutos = elegida.get("segundo")
            if minutos is not None:
                ruta["minutos"] = int(minutos)
                detalle = f"{ruta['linea']} en {int(minutos)} min"
                hacia = str(elegida.get("destino") or "").strip()
                if hacia:
                    detalle += f" hacia {hacia.title()}"
                    ruta["destino"] = hacia.title()
                if elegida.get("segundo") is not None and \
                        elegida.get("primero") is not None:
                    detalle += \
                        f" · luego {int(elegida['segundo'])} min"
                ruta["detalle"] = detalle
                ruta["subida"]["detalle"] = detalle
        salida.append(ruta)
    return salida


def _rutas_directas(accesos_o, accesos_d, es_hoy):
    """Rutas directas urbano/tranvía por línea común a ≤800 m.

    Cruce honesto: una línea que pasa por una parada cercana al
    origen y por otra cercana al destino. No se inventa el
    recorrido ni la duración en el vehículo; los minutos son
    los reales de la parada de subida cuando constan hoy, y se
    avisa de comprobar el sentido en el poste.
    """
    def cercanos(lista):
        return [c for c in lista
                if c.get("modo") in ("urbano", "tranvia")
                and (c.get("distancia_m") or 99999) <= 800
                and c.get("lineas")]
    pares = {}
    for subida in cercanos(accesos_o):
        for bajada in cercanos(accesos_d):
            if subida.get("modo") != bajada.get("modo"):
                continue
            if subida.get("id") and \
                    subida.get("id") == bajada.get("id"):
                continue
            comunes = [str(l) for l in subida.get("lineas") or []
                       if str(l) in [str(x) for x in
                                      bajada.get("lineas") or []]]
            for linea in comunes:
                sentido_validado = None
                if subida.get("modo") == "urbano":
                    sentido_validado = rutas_urbanas_mod.sentido_linea_entre_postes(
                        linea,
                        subida.get("numero") or subida.get("id"),
                        bajada.get("numero") or bajada.get("id"))
                    if sentido_validado is None:
                        # Una línea común sin secuencia subida->bajada
                        # puede ser el sentido contrario o una variante.
                        continue
                clave = (subida["modo"], linea,
                         subida.get("id") or subida.get("nombre"))
                caminar = (subida.get("distancia_m") or 0) + \
                    (bajada.get("distancia_m") or 0)
                anterior = pares.get(clave)
                if anterior and anterior[0] <= caminar:
                    continue
                pares[clave] = (
                    caminar, subida, bajada, linea, sentido_validado)
    ordenados = sorted(
        pares.values(),
        key=lambda p: (p[0], p[1].get("distancia_m") or 0,
                       p[3]))
    # Hasta 3 paradas de subida: primero una por línea/modo
    # (diversidad real) y luego se completa con las siguientes.
    elegidos, lineas_vistas, subidas_vistas = [], set(), set()
    for pasada in (0, 1):
        for caminar, subida, bajada, linea, sentido_validado in ordenados:
            if len(elegidos) >= 3:
                break
            clave_linea = (subida["modo"], linea)
            clave_subida = (subida["modo"],
                            subida.get("id") or subida.get("nombre"))
            if pasada == 0 and clave_linea in lineas_vistas:
                continue
            if clave_subida in subidas_vistas and \
                    clave_linea in lineas_vistas:
                continue
            lineas_vistas.add(clave_linea)
            subidas_vistas.add(clave_subida)
            elegidos.append((
                caminar, subida, bajada, linea, sentido_validado))
    rutas = []
    for caminar, subida, bajada, linea, sentido_validado in elegidos:
        minutos = (_minutos_en_detalle(subida.get("detalle"), linea)
                   if es_hoy else None)
        if not es_hoy:
            detalle = "Minutos solo el día del viaje"
        elif minutos is not None:
            detalle = f"{linea} en {minutos} min"
        else:
            detalle = "Sin dato de minutos ahora"
        subida_ruta = dict(subida)
        subida_ruta["detalle"] = detalle
        caminar_inicio = int(subida.get("distancia_m") or 0)
        caminar_fin = int(bajada.get("distancia_m") or 0)
        duracion_estimada = None
        if sentido_validado is not None:
            duracion_estimada = max(
                1, math.ceil(
                    caminar_inicio / 83.33
                    + sentido_validado["duracion_vehiculo_estimada_min"]
                    + caminar_fin / 83.33))
        ruta_directa = {
            "modo": subida["modo"],
            "linea": linea,
            "lineas": [linea],
            "subida": subida_ruta,
            "bajada": dict(bajada),
            "distancia_a_pie_m": int(caminar),
            "caminar_origen_m": caminar_inicio,
            "caminar_destino_m": caminar_fin,
            "minutos": minutos,
            "detalle": detalle,
            "nota": ("Línea común a ambas paradas; comprueba "
                     "el sentido en el poste."),
        }
        if sentido_validado is not None:
            ruta_directa["destino"] = sentido_validado["destino"]
            ruta_directa["paradas"] = sentido_validado["paradas"]
            ruta_directa["distancia_vehiculo_estimada_m"] = (
                sentido_validado["distancia_vehiculo_estimada_m"])
            ruta_directa["duracion_estimada_min"] = duracion_estimada
            ruta_directa["nota"] = (
                "Sentido comprobado en el patrón oficial de paradas; "
                "duración total estimada, minutos de llegada solo "
                cuando los facilite la fuente municipal."
            )
        rutas.append(ruta_directa)
    rutas = _completar_minutos_subida(rutas, es_hoy)
    # Una subida por línea/modo, la de menos caminar: repetir
    # la misma línea desde el poste de enfrente enseñaba el
    # sentido contrario como si sirviera (Pedro Porter hacia
    # Miralbueno para ir al Coso). Si la mejor se retiró por
    # sentido constatado, queda la siguiente de esa línea.
    salida, vistas = [], set()
    for ruta in rutas:
        clave = (ruta["modo"], ruta["linea"])
        if clave in vistas:
            continue
        vistas.add(clave)
        salida.append(ruta)
        if len(salida) >= 3:
            break
    return salida


def _alternativas_urbanas_base(origen, destino, fecha, ahora):
    """Calcula primero la parte urbana, sin esperar fuentes externas.

    El grafo municipal es local al servidor. Debe estar disponible aunque
    las consultas de paradas/minutos, tranvía o Bizi agoten su presupuesto.
    Así una demora de esas fuentes no puede convertir un viaje urbano en
    «no quedan salidas» ni borrar todas las rutas del resultado.
    """
    try:
        lat_o, lon_o = float(origen["lat"]), float(origen["lon"])
        lat_d, lon_d = float(destino["lat"]), float(destino["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (lat_o, lon_o, lat_d, lon_d)):
        return None
    es_urbano = _en_zaragoza(lat_o, lon_o) and _en_zaragoza(lat_d, lon_d)
    if not es_urbano:
        return None

    distancia = _distancia_m(lat_o, lon_o, lat_d, lon_d)
    rutas_urbanas = []
    try:
        rutas_urbanas = rutas_urbanas_mod.rutas_urbanas(
            lat_o, lon_o, lat_d, lon_d,
            es_noche=bool(fecha == ahora.date() and ahora.hour < 6),
            nombre_origen=str(origen.get("nombre") or ""),
            nombre_destino=str(destino.get("nombre") or ""))
    except Exception:
        # El bloque se conserva incluso si el grafo falla: el cliente
        # podrá mostrar el aviso urbano específico, no el de TPA/tren.
        rutas_urbanas = []

    alternativas = {
        "es_hoy": fecha == ahora.date(),
        "es_trayecto_urbano_zgz": True,
        "rutas_directas": [],
        "rutas_urbanas": rutas_urbanas,
        "distancia_directa_m": round(distancia),
        "accesos": {"origen": [], "destino": []},
        "fuentes_sin_dato": [],
        "alternativas_parciales": True,
        "mensaje_parcial": (
            "Se muestran los recorridos urbanos calculados. En este intento "
            "no se han podido completar todos los minutos y datos en vivo; "
            "vuelve a buscar para consultarlos de nuevo."
        ),
        "nota": (
            "La duración de las rutas urbanas es estimada. Los minutos de "
            "primera subida solo se muestran cuando los facilita la fuente "
            "municipal en vivo."
        ),
    }
    if distancia <= 5000:
        alternativas["a_pie"] = {
            "distancia_m": round(distancia),
            "duracion_min": max(1, math.ceil(distancia / 83.33)),
            "nota": "Estimación en línea recta a 5 km/h.",
        }
    return alternativas


def _alternativas_viaje(resultado, fecha, ahora, alternativas_base=None):
    """Alternativas honestas además de TPA/tren.

    A pie, Bizi con estaciones reales, rutas directas
    urbano/tranvía por línea común a ≤800 m de cada extremo
    (hasta 3 paradas de subida, minutos reales completados en
    paralelo) y accesos cercanos. No se inventa un recorrido
    urbano completo ni la duración en el vehículo.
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
        # Cache por zona (~100 m) y franja de 5 min: repetir
        # busqueda desde el mismo sitio no repite fuentes
        # externas lentas del Ayuntamiento.
        clave = (round(lat, 3), round(lon, 3),
                 int(time.time() // 300))
        with _BLOQUEO_CACHE_PLAN:
            entrada = _CACHE_ACCESOS.get(clave)
            if entrada:
                return copy.deepcopy(entrada)
        if app_flask is None:
            resultado_acc = buscador_lugar.candidatos_todos_modos(
                lat, lon, 1500, presupuesto_s=3.2)
        else:
            with app_flask.app_context():
                resultado_acc = buscador_lugar.candidatos_todos_modos(
                    lat, lon, 1500, presupuesto_s=3.2)
        with _BLOQUEO_CACHE_PLAN:
            if len(_CACHE_ACCESOS) >= 256:
                _CACHE_ACCESOS.clear()
            _CACHE_ACCESOS[clave] = copy.deepcopy(resultado_acc)
        return resultado_acc
    ejecutor = ThreadPoolExecutor(max_workers=2)
    futuro_o = ejecutor.submit(accesos, lat_o, lon_o)
    futuro_d = ejecutor.submit(accesos, lat_d, lon_d)
    ejecutor.shutdown(wait=False)
    # Deadline global para ambos extremos: antes eran 9+9 s en
    # serie tras el RAPTOR y la app cortaba a los 12 s.
    limite_alt = time.monotonic() + 3.6
    try:
        accesos_o, sin_o = futuro_o.result(
            timeout=max(0.0, limite_alt - time.monotonic()))
    except Exception:
        accesos_o, sin_o = [], ["tpa", "tren", "urbano", "tranvia", "bizi"]
    try:
        accesos_d, sin_d = futuro_d.result(
            timeout=max(0.0, limite_alt - time.monotonic()))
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
    # El bloque urbano se calcula antes de iniciar las fuentes externas.
    # Si el llamador ya calculó una base rápida, se reutiliza sin duplicar
    # el grafo. En las rutas completas se completan después los minutos
    # exclusivamente con la fuente municipal.
    base = (copy.deepcopy(alternativas_base)
            if isinstance(alternativas_base, dict)
            else _alternativas_urbanas_base(origen, destino, fecha, ahora))
    es_trayecto_urbano_zgz = bool(
        base and base.get("es_trayecto_urbano_zgz"))
    rutas_urbanas = list((base or {}).get("rutas_urbanas") or [])
    rutas_directas = _rutas_directas(accesos_o, accesos_d, es_hoy)
    if es_trayecto_urbano_zgz:
        try:
            rutas_urbanas = _completar_minutos_subida(
                rutas_urbanas, es_hoy)
        except Exception:
            # La base local sigue siendo válida aunque falle el feed
            # municipal; nunca se descarta un itinerario ya calculado.
            pass
        directas_urbanas = {r["linea"] for r in rutas_urbanas
                            if not r.get("transbordos")}
        rutas_directas = [
            r for r in rutas_directas
            if r.get("modo") != "urbano"
            or r.get("linea") not in directas_urbanas]
    alternativas = copy.deepcopy(base) if base else {}
    alternativas.update({
        "es_hoy": es_hoy,
        "es_trayecto_urbano_zgz": es_trayecto_urbano_zgz,
        "rutas_directas": rutas_directas,
        "rutas_urbanas": rutas_urbanas,
        "distancia_directa_m": round(distancia),
        "accesos": {"origen": accesos_o, "destino": accesos_d},
        "fuentes_sin_dato": list(dict.fromkeys(sin_o + sin_d)),
        "nota": ("Distancias y tiempos a pie/Bizi estimados en "
                 "línea recta; las rutas directas cruzan líneas "
                 "comunes urbano/tranvía a 800 m o menos de cada "
                 "extremo, sin inventar el recorrido."),
    })
    fuentes_incompletas = bool(sin_o or sin_d)
    alternativas["alternativas_parciales"] = fuentes_incompletas
    if fuentes_incompletas:
        alternativas["mensaje_parcial"] = (
            "Algunas fuentes de transporte no han respondido en este "
            "intento. Los recorridos calculados se conservan; vuelve a "
            "buscar para actualizar minutos y disponibilidad."
        )
    else:
        alternativas.pop("mensaje_parcial", None)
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
            "rutas_directas": rutas_directas,
            "rutas_urbanas": rutas_urbanas,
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
    def _redondear(punto):
        copia = dict(punto)
        for campo in ("lat", "lon"):
            if isinstance(copia.get(campo), (int, float)):
                # 5 decimales (~1 m): 3 decimales (~100 m) mezclaban
                # puntos exactos distintos en el planificador.
                copia[campo] = round(float(copia[campo]), 5)
        return copia
    try:
        clave_cache = json.dumps(
            [_redondear(origen), _redondear(destino),
             fecha.isoformat(),
             (hora[:3] + str(int(hora[3:5]) // 5 * 5).zfill(2)
              if todo_el_dia and hora else hora),
             criterios],
            sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        clave_cache = None
    if clave_cache:
        with _BLOQUEO_CACHE_PLAN:
            respuesta_cache = _CACHE_RESPUESTA.get(clave_cache)
            if respuesta_cache and fecha != ahora.date() and \
                    not (respuesta_cache[1].get("alternativas") or {}).get(
                        "alternativas_parciales") and \
                    time.monotonic() - respuesta_cache[0] < 300:
                respuesta = jsonify(
                    copy.deepcopy(respuesta_cache[1]))
                respuesta.headers["Cache-Control"] = "no-store"
                return respuesta
            entrada = _CACHE_PLAN.get(clave_cache)
            if entrada and time.monotonic() - entrada[0] < entrada[1]:
                resultado = copy.deepcopy(entrada[2])
                return _responder_planificacion(
                    resultado, fecha, hora, todo_el_dia, ahora,
                    alternativas_base=alternativas_base)
            _CACHE_PLAN.pop(clave_cache, None)
    if criterios is not None and not isinstance(criterios, dict):
        return _error("criterios no válidos", 400)
    futuro_alt = None
    try:
        _coords = all(isinstance(p.get(c), (int, float))
                      for p in (origen, destino)
                      for c in ("lat", "lon"))
    except Exception:
        _coords = False
    # Calcular las rutas urbanas locales antes de esperar a Ayuntamiento,
    # tranvía o Bizi. Esta base se entrega incluso si las fuentes lentas
    # agotan el plazo de la petición.
    alternativas_base = (
        _alternativas_urbanas_base(origen, destino, fecha, ahora)
        if _coords else None)
    if _coords:
        # Fuentes externas en paralelo con el dominio; la parte urbana
        # rápida ya está calculada y no depende de este futuro.
        from concurrent.futures import ThreadPoolExecutor
        from flask import current_app
        _app = current_app._get_current_object()
        def _alt_paralelo():
            with _app.app_context():
                return _alternativas_viaje(
                    {"origen": origen, "destino": destino},
                    fecha, ahora, alternativas_base)
        _ej_alt = ThreadPoolExecutor(max_workers=1)
        futuro_alt = _ej_alt.submit(_alt_paralelo)
        _ej_alt.shutdown(wait=False)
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
        resultado, fecha, hora, todo_el_dia, ahora,
        futuro_alt=futuro_alt,
        clave_cache=clave_cache,
        alternativas_base=alternativas_base)


def _responder_planificacion(resultado, fecha, hora, todo_el_dia, ahora,
                             futuro_alt=None, clave_cache=None,
                             alternativas_base=None):
    # Tiempo real (solo hoy): se re-evalua la conexion con la hora
    # ajustada; si un transbordo se pierde, se busca la siguiente opcion.
    from concurrent.futures import ThreadPoolExecutor
    _ej = ThreadPoolExecutor(max_workers=2)
    _f_est = _ej.submit(_estimaciones_rt_si_hoy, fecha,
                        resultado["opciones"])
    _f_renfe = _ej.submit(_tiempo_real_renfe_si_hoy, fecha, resultado)
    _ej.shutdown(wait=False)
    try:
        estimaciones = _f_est.result(timeout=1.2) or {}
    except Exception:
        estimaciones = {}
    try:
        renfe_rt = _f_renfe.result(timeout=1.2)
    except Exception:
        renfe_rt = None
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
        if futuro_alt is not None:
            alternativas = futuro_alt.result(
                timeout=4.0 if not resultado.get("opciones") else 1.5)
        else:
            alternativas = _alternativas_viaje(
                resultado, fecha, ahora, alternativas_base)
    except Exception:
        # Un timeout de fuentes externas no puede borrar la ruta urbana
        # que ya se calculó localmente. No se inventan minutos en vivo.
        alternativas = (copy.deepcopy(alternativas_base)
                        if alternativas_base else None)
        if alternativas is not None:
            alternativas["alternativas_parciales"] = True
            alternativas["mensaje_parcial"] = (
                "No se han podido completar los datos en vivo en este "
                "intento. Se conservan las rutas estimadas; vuelve a "
                "buscar para consultar minutos y disponibilidad."
            )
    if alternativas:
        resultado = {**resultado, "alternativas": alternativas,
                     "es_trayecto_urbano_zgz": bool(
                         alternativas.get(
                             "es_trayecto_urbano_zgz"))}
    # Desvíos oficiales que afectan a líneas de las opciones o
    # alternativas directas: el planificador no debe presentar
    # una ruta desviada como si fuera el recorrido habitual.
    lineas_usadas = set()
    for opcion in resultado.get("opciones") or []:
        for tramo in opcion.get("tramos", []):
            if tramo.get("linea"):
                lineas_usadas.add(str(tramo["linea"]))
    alt = resultado.get("alternativas") or {}
    for ruta in (alt.get("rutas_directas") or []) + \
            (alt.get("rutas_urbanas") or []):
        for linea in ruta.get("lineas") or [ruta.get("linea")]:
            if linea:
                lineas_usadas.add(str(linea))
    if alt.get("es_trayecto_urbano_zgz"):
        lineas_usadas.update({"21", "22", "28", "29", "30", "32",
                              "35", "38", "39", "40"})
    resultado = {**resultado, "avisos_desvios": [
        a for a in desvios_oficiales.avisos_desvios()
        if not a["lineas"] or lineas_usadas.intersection(a["lineas"])]}
    # La respuesta final incluye minutos en vivo: no se cachea para hoy.
    # Tampoco se cachean respuestas parciales, para que un timeout de
    # fuente no perpetúe durante 5 minutos una alternativa incompleta.
    if clave_cache and fecha != ahora.date() and not (
            (resultado.get("alternativas") or {}).get(
                "alternativas_parciales")):
        with _BLOQUEO_CACHE_PLAN:
            if len(_CACHE_RESPUESTA) >= 128:
                _CACHE_RESPUESTA.clear()
            _CACHE_RESPUESTA[clave_cache] = (
                time.monotonic(), copy.deepcopy(resultado))
    respuesta = jsonify(resultado)
    respuesta.headers["Cache-Control"] = "no-store"
    return respuesta
