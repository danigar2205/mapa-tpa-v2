"""Identidad de las entidades del feed GTFS-RT único de GMV.

El feed es uno solo para toda la red (config.FUENTES_GTFSRT). Hoy
solo publica vehículos de la T05, pero cada entidad se identifica
contra los datasets de las 15 concesiones: si GMV añade vehículos
de otra concesión, aparecen automáticamente sin tocar código y sin
descargar nada más (es el mismo feed, una sola vez).

Cómo se identifica una entidad (vehículo o trip_update):

1. Por trip_id, si ese viaje existe en algún dataset (la T05
   conserva los trip_id originales del GTFS en los datasets
   publicados, aunque sus horas ya son las del PDF oficial).
2. Por route_id (único entre las 15 concesiones) + dirección +
   hora de salida de la expedición (TripDescriptor.start_time) +
   fecha de servicio: las demás concesiones se reconstruyeron
   desde sus PDF oficiales y sus trip_id internos son sintéticos
   («corr-…»), así que el trip_id que traiga el feed no casará;
   la expedición se casa por ruta, sentido y hora de salida entre
   los servicios activos ese día (única en los datos actuales).
3. Sin start_time, por route_id + dirección + paradas publicadas
   (stop_sequence/stop_id del feed contra el lookup de cada
   expedición activa): solo si una expedición casa claramente
   mejor que las demás.

Si solo casa la ruta, la entidad es de esa concesión/línea pero
sin expedición interna: se muestra con sus datos reales (posición,
retraso del feed) y no se le inventa viaje. Si ni la ruta casa, la
entidad no se muestra con línea inventada: se cuenta como «sin
identificar» en la presencia observable (/api/v2/estado).
"""
from __future__ import annotations

import threading
import time
from datetime import datetime

from .. import config as config
from .. import state as state
from ..dominio import horarios as horarios

_BLOQUEO_INDICE = threading.Lock()
_INDICE = None


def _indice():
    """Índices globales ruta/viaje -> concesión, construidos una vez.

    Perezoso (no en el arranque: el proceso arranca como la v1, sin
    trabajo de fondo) y cacheado; los datasets no cambian entre
    despliegues.
    """
    global _INDICE
    if _INDICE is not None:
        return _INDICE
    with _BLOQUEO_INDICE:
        if _INDICE is not None:
            return _INDICE
        ruta_por_id = {}
        viaje_por_id = {}
        expediciones = {}
        parada_por_id = {}
        for codigo, dataset in state.GTFS_DATASETS.items():
            # stop_id -> nombre y concesiones que lo usan (una
            # misma parada física puede estar en dos concesiones
            # con el mismo stop_id y nombre; se declara tal cual).
            for stop_id, nombre in dataset.get("lookup", {}).get(
                    "stops", {}).items():
                parada = parada_por_id.setdefault(str(stop_id), {
                    "stop_id": str(stop_id),
                    "nombre": nombre,
                    "concesiones": [],
                })
                if codigo not in parada["concesiones"]:
                    parada["concesiones"].append(codigo)
            for route_id, info in dataset.get("map", {}).get(
                    "routes", {}).items():
                ruta_por_id[str(route_id)] = {
                    "concesion": codigo,
                    "route_id": str(route_id),
                    "linea": info.get("short_name", codigo),
                    "long_name": info.get("long_name", ""),
                }
            primeros = {}
            for registro in dataset.get("schedule", {}).get(
                    "stop_times", []):
                trip_id = str(registro.get("trip_id") or "")
                if trip_id and trip_id not in primeros:
                    primeros[trip_id] = registro
            for trip_id, registro in primeros.items():
                route_id = str(registro.get("route_id") or "")
                try:
                    direccion = int(registro.get("direction_id"))
                except (TypeError, ValueError):
                    direccion = None
                if direccion not in (0, 1):
                    direccion = None
                salida = horarios.segundos_horario_gtfs(
                    registro.get("departure_time")
                    or registro.get("arrival_time"))
                # Destino real: localidad de la última parada de
                # la expedición (lookup en orden de recorrido).
                secuencias = dataset.get("lookup", {}).get(
                    "trips", {}).get(trip_id, {})
                destino = None
                if secuencias:
                    try:
                        ultima_seq = max(
                            secuencias, key=lambda x: int(x))
                    except (TypeError, ValueError):
                        ultima_seq = None
                    if ultima_seq is not None:
                        nombre_ultima = dataset.get("lookup", {}).get(
                            "stops", {}).get(
                                str(secuencias[ultima_seq]))
                        destino = horarios.extraer_localidad_parada_gtfs(
                            nombre_ultima)
                viaje = {
                    "concesion": codigo,
                    "route_id": route_id,
                    "trip_id": trip_id,
                    "direccion": direccion,
                    "salida_segundos": salida,
                    "service_id": str(
                        registro.get("service_id") or ""),
                    "destino": destino,
                }
                if route_id and direccion in (0, 1) and destino:
                    ruta = ruta_por_id.get(route_id)
                    if ruta is not None:
                        ruta.setdefault("destinos", {}).setdefault(
                            direccion, destino)
                viaje_por_id[trip_id] = viaje
                if route_id and salida is not None:
                    expediciones.setdefault(
                        (route_id, direccion, salida), []
                    ).append(viaje)
        _INDICE = {
            "ruta_por_id": ruta_por_id,
            "viaje_por_id": viaje_por_id,
            "expediciones": expediciones,
            "parada_por_id": parada_por_id,
        }
        return _INDICE


def info_ruta(route_id):
    """{concesion, route_id, linea, long_name} de un route_id del
    feed, o None si no casa con ninguna de las 15 concesiones."""
    ruta = _indice()["ruta_por_id"].get(str(route_id or ""))
    if ruta is None:
        return None
    return {
        "concesion": ruta["concesion"],
        "route_id": ruta["route_id"],
        "linea": ruta["linea"],
        "long_name": ruta.get("long_name", ""),
    }


def info_viaje(trip_id):
    """{concesion, route_id, linea, trip_id, direccion, destino}
    de un trip_id conocido, o None si no casa."""
    indice = _indice()
    viaje = indice["viaje_por_id"].get(str(trip_id or ""))
    if viaje is None:
        return None
    ruta = indice["ruta_por_id"].get(viaje["route_id"], {})
    return {
        "concesion": viaje["concesion"],
        "route_id": viaje["route_id"],
        "linea": ruta.get("linea", viaje["concesion"]),
        "trip_id": viaje["trip_id"],
        "direccion": viaje.get("direccion"),
        "destino": viaje.get("destino"),
    }


def info_parada(stop_id):
    """{stop_id, nombre, concesiones} de un stop_id conocido, o
    None si no casa con ninguna parada de los datasets."""
    parada = _indice()["parada_por_id"].get(str(stop_id or ""))
    if parada is None:
        return None
    return {
        "stop_id": parada["stop_id"],
        "nombre": parada["nombre"],
        "concesiones": list(parada["concesiones"]),
    }


def _direccion_valida(valor):
    try:
        direccion = int(valor)
    except (TypeError, ValueError):
        return None
    return direccion if direccion in (0, 1) else None


def _fecha_servicio(fecha):
    if fecha is not None:
        return fecha
    return datetime.now(config.ZONA_HORARIA).date()


def _expedicion_por_salida(route_id, direccion, salida_segundos,
                           fecha):
    """Expedición interna única de esa ruta/sentido/salida activa
    en la fecha, o None si no hay una sola."""
    indice = _indice()
    candidatas = []
    direcciones = (direccion,) if direccion in (0, 1) else (0, 1, None)
    for dir_candidata in direcciones:
        candidatas.extend(indice["expediciones"].get(
            (route_id, dir_candidata, salida_segundos), []))
    if not candidatas:
        return None
    activas = []
    for viaje in candidatas:
        dataset = state.obtener_dataset_gtfs(viaje["concesion"])
        if horarios.servicio_activo_gtfs(
                viaje["service_id"], fecha,
                dataset.get("schedule", {})):
            activas.append(viaje)
    # Sin servicio activo ese día no se fuerza el casado: podría
    # ser la variante de otro día (lectivo/no lectivo, verano).
    if len(activas) == 1:
        return activas[0]
    return None


def _expedicion_por_paradas(route_id, direccion, paradas_feed, fecha):
    """Expedición interna casada por las paradas que publica el
    feed [(secuencia, stop_id)], solo si una casa claramente mejor
    que las demás entre las activas de esa ruta/sentido."""
    if not paradas_feed:
        return None
    indice = _indice()
    ruta = indice["ruta_por_id"].get(route_id)
    if not ruta:
        return None
    codigo = ruta["concesion"]
    dataset = state.obtener_dataset_gtfs(codigo)
    lookup_viajes = dataset.get("lookup", {}).get("trips", {})
    mejores = []
    mejor_puntos = 0
    for viaje in indice["viaje_por_id"].values():
        if viaje["route_id"] != route_id:
            continue
        if direccion in (0, 1) and viaje["direccion"] != direccion:
            continue
        if not horarios.servicio_activo_gtfs(
                viaje["service_id"], fecha,
                dataset.get("schedule", {})):
            continue
        secuencias = lookup_viajes.get(viaje["trip_id"], {})
        stops_viaje = {str(s) for s in secuencias.values() if s}
        puntos = 0
        for secuencia, stop_id in paradas_feed:
            if secuencia is not None and str(
                    secuencias.get(str(int(secuencia)), "")) == str(
                    stop_id or "") and stop_id:
                puntos += 2
            elif stop_id and str(stop_id) in stops_viaje:
                puntos += 1
        if puntos > mejor_puntos:
            mejor_puntos = puntos
            mejores = [viaje]
        elif puntos == mejor_puntos and puntos > 0:
            mejores.append(viaje)
    if mejor_puntos >= 2 and len(mejores) == 1:
        return mejores[0]
    return None


def identificar(route_id=None, trip_id=None, direccion=None,
                start_time=None, fecha=None, paradas_feed=None):
    """Identifica una entidad del feed contra las 15 concesiones.

    Devuelve None si ni la ruta ni el viaje casan (entidad sin
    identificar: no se muestra con línea inventada). Si casa,
    devuelve {concesion, linea, route_id, trip_id_feed,
    trip_id_interno (o None si solo casó la ruta), direccion,
    identificado_por: "trip_id" | "expedicion" | "paradas" |
    "ruta"}.
    """
    indice = _indice()
    route_id = str(route_id or "")
    trip_id = str(trip_id or "")
    direccion = _direccion_valida(direccion)
    fecha = _fecha_servicio(fecha)

    viaje = indice["viaje_por_id"].get(trip_id) if trip_id else None
    if viaje is not None and route_id and route_id != viaje["route_id"]:
        # Trip y ruta contradictorios: no se fuerza ninguna
        # identidad (antes se rechazaba la ruta desconocida).
        return None
    if viaje is not None:
        ruta = indice["ruta_por_id"].get(viaje["route_id"], {})
        return {
            "concesion": viaje["concesion"],
            "linea": ruta.get("linea", viaje["concesion"]),
            "route_id": viaje["route_id"],
            "trip_id_feed": trip_id,
            "trip_id_interno": viaje["trip_id"],
            "direccion": (direccion if direccion in (0, 1)
                          else viaje["direccion"]),
            "identificado_por": "trip_id",
        }

    ruta = indice["ruta_por_id"].get(route_id) if route_id else None
    if ruta is None:
        return None

    salida = horarios.segundos_horario_gtfs(start_time) \
        if start_time else None
    viaje = None
    como = "ruta"
    if salida is not None:
        viaje = _expedicion_por_salida(
            route_id, direccion, salida, fecha)
        if viaje is not None:
            como = "expedicion"
    if viaje is None and paradas_feed:
        viaje = _expedicion_por_paradas(
            route_id, direccion, paradas_feed, fecha)
        if viaje is not None:
            como = "paradas"
    return {
        "concesion": ruta["concesion"],
        "linea": ruta["linea"],
        "route_id": route_id,
        "trip_id_feed": trip_id,
        "trip_id_interno": viaje["trip_id"] if viaje else None,
        "direccion": (direccion if direccion in (0, 1)
                      else (viaje["direccion"] if viaje else None)),
        "identificado_por": como,
    }


def paradas_feed_tripupdate(tu):
    """[(secuencia, stop_id)] que publica un trip_update."""
    paradas = []
    for stu in tu.stop_time_update:
        secuencia = (int(stu.stop_sequence)
                     if stu.HasField("stop_sequence") else None)
        stop_id = (str(stu.stop_id)
                   if stu.HasField("stop_id") and stu.stop_id else None)
        if secuencia is not None or stop_id:
            paradas.append((secuencia, stop_id))
    return paradas


def identificar_descriptor(viaje, paradas_feed=None):
    """Identifica un TripDescriptor protobuf (vehículo o
    trip_update). Nunca lanza: sin descriptor, None."""
    if viaje is None:
        return None
    try:
        route_id = str(viaje.route_id or "") \
            if viaje.HasField("route_id") else ""
    except Exception:
        route_id = str(getattr(viaje, "route_id", "") or "")
    try:
        trip_id = str(viaje.trip_id or "") \
            if viaje.HasField("trip_id") else ""
    except Exception:
        trip_id = str(getattr(viaje, "trip_id", "") or "")
    direccion = None
    try:
        if viaje.HasField("direction_id"):
            direccion = viaje.direction_id
    except Exception:
        direccion = getattr(viaje, "direction_id", None)
    start_time = None
    try:
        if viaje.HasField("start_time") and viaje.start_time:
            start_time = str(viaje.start_time)
    except Exception:
        start_time = getattr(viaje, "start_time", None) or None
    fecha = None
    try:
        if viaje.HasField("start_date") and viaje.start_date:
            fecha = datetime.strptime(
                str(viaje.start_date), "%Y%m%d").date()
    except Exception:
        fecha = None
    return identificar(route_id, trip_id, direccion, start_time,
                       fecha, paradas_feed)


def registrar_presencia(familia, identidades):
    """Deja observable qué trae el feed ahora: entidades por
    concesión y cuántas no casan con ningún viaje conocido.

    ``identidades``: iterable de resultados de identificar() (None
    = sin identificar), uno por entidad del feed completo. No
    descarga nada; solo anota la última foto parseada.
    """
    concesiones = {}
    sin_identificar = 0
    ejemplos = []
    for identidad in identidades or []:
        if identidad is None:
            sin_identificar += 1
            continue
        codigo = identidad.get("concesion")
        if codigo:
            concesiones[codigo] = concesiones.get(codigo, 0) + 1
    with state.PRESENCIA_GTFSRT_LOCK:
        state.PRESENCIA_GTFSRT[str(familia)] = {
            "epoch": time.time(),
            "concesiones": concesiones,
            "sin_identificar": sin_identificar,
            "ejemplos_sin_identificar": ejemplos,
        }


def registrar_sin_identificar(familia, ejemplos):
    """Anota ejemplos (route_id/trip_id) de entidades sin casar,
    para poder diagnosticar un feed nuevo sin ir a ciegas."""
    with state.PRESENCIA_GTFSRT_LOCK:
        entrada = state.PRESENCIA_GTFSRT.get(str(familia))
        if entrada is not None:
            entrada["ejemplos_sin_identificar"] = list(
                ejemplos or [])[:5]


def presencia():
    """Presencia observada resumida para /api/v2/estado."""
    with state.PRESENCIA_GTFSRT_LOCK:
        copia = {
            familia: {
                "epoch": datos.get("epoch"),
                "concesiones": dict(datos.get("concesiones") or {}),
                "sin_identificar": datos.get("sin_identificar", 0),
                "ejemplos_sin_identificar": list(
                    datos.get("ejemplos_sin_identificar") or []),
            }
            for familia, datos in state.PRESENCIA_GTFSRT.items()
        }
    en_feed = sorted({
        codigo
        for datos in copia.values()
        for codigo, n in datos["concesiones"].items() if n > 0
    })
    return {"por_familia": copia, "concesiones_en_feed": en_feed}


def destino_y_parada(concesion, route_id, direccion,
                     stop_sequence=None, stop_id=None,
                     trip_id_interno=None):
    """(destino, nombre_parada) con datos reales de cualquier
    concesión: destino = localidad de la última parada de la
    expedición (o de una expedición de esa ruta/sentido); sin
    sentido fiable, «En trayecto», nunca un destino inventado."""
    indice = _indice()
    codigo = str(concesion or "").upper()
    dataset = state.obtener_dataset_gtfs(codigo)
    lookup = dataset.get("lookup", {})
    destino = "En trayecto"
    viaje = indice["viaje_por_id"].get(str(trip_id_interno or ""))
    if viaje is not None and viaje.get("destino"):
        destino = viaje["destino"]
    elif route_id and _direccion_valida(direccion) in (0, 1):
        ruta = indice["ruta_por_id"].get(str(route_id), {})
        destino = (ruta.get("destinos") or {}).get(
            _direccion_valida(direccion)) or destino
    nombre_parada = None
    if stop_id:
        nombre_parada = lookup.get("stops", {}).get(str(stop_id))
    if not nombre_parada and trip_id_interno \
            and stop_sequence is not None:
        try:
            seq = str(int(stop_sequence))
        except (TypeError, ValueError):
            seq = None
        if seq is not None:
            stop_id_estatico = lookup.get("trips", {}).get(
                str(trip_id_interno), {}).get(seq)
            if stop_id_estatico:
                nombre_parada = lookup.get("stops", {}).get(
                    str(stop_id_estatico))
    if not nombre_parada:
        nombre_parada = "Parada sin identificar"
    return destino, nombre_parada
