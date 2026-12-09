"""Planificador de trayectos: RAPTOR/Dijkstra sobre GTFS estatico (DESIGN.md §3.4).

Modulo puro, sin Flask: se puede probar sin servidor. Solo usa los
datasets ya cargados (GTFS + correcciones baked) y el calendario GTFS;
nunca inventa horarios.

Datos de entrada: por cada concesion revisada, un indice en memoria:
``stop_id -> [(trip_id, indice_en_viaje, hora_salida)]``,
``trip_id -> {ruta, servicio, paradas ordenadas con horas}`` y
``service_id -> dias activos`` (calendar + exceptions, via
``dominio.horarios.servicio_activo_gtfs``).

Nodos: una parada fusionada (Delicias, Huesca, Ejea) es un solo nodo;
todos sus ``stop_id`` resuelven al mismo. Los transbordos a pie son
aristas haversine entre nodos distintos a <= radio (por defecto 400 m,
max. 800 m) a 5 km/h, etiquetadas como distancia en linea recta.

Algoritmo: Dijkstra de llegada mas temprana (desempate: menos
transbordos, menos a pie) sobre el grafo tiempo-dependiente; se repite
con la salida minima desplazada para devolver hasta 3 opciones no
dominadas (distinta primera salida). Max. 2 transbordos por defecto.

Tiempo real (solo T05): ``aplicar_tiempo_real`` desplaza las horas de
los tramos T05 con el retraso de TripUpdates; si el ajuste hace perder
un transbordo, la opcion se descarta. Sin estimacion, el tramo queda
programado (nunca se inventa un retraso).
"""
from __future__ import annotations

import heapq
import math
from datetime import date as _date

from .. import state as state
from ..data import datasets as datasets
from . import horarios as horarios

VELOCIDAD_A_PIE_M_S = 5000.0 / 3600.0  # 5 km/h
RADIO_A_PIE_M_DEFECTO = 400
RADIO_A_PIE_M_MAX = 800
MAX_TRANSBORDOS_DEFECTO = 2
MAX_TRANSBORDOS_MAX = 3
MAX_OPCIONES = 3
# Sin hora (todo el día): se devuelven todas las salidas del día, con
# este tope de seguridad para no eternizar la búsqueda.
MAX_OPCIONES_DIA = 40
TIEMPO_MIN_TRANSBORDO_S = 60  # entre bajar de un bus y subir al siguiente
CONCESIONES = sorted(datasets.CONCESIONES_REVISADAS)


class EntradaNoValida(ValueError):
    """La peticion trae un campo con formato incorrecto (400)."""


class ParadaNoEncontrada(LookupError):
    """El origen o el destino no existe o no tiene parada cerca (404)."""


def _distancia_m(lat1, lon1, lat2, lon2):
    """Distancia haversine en metros (linea recta, sin calles)."""
    radio = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = (math.sin(dp / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2)
    return 2 * radio * math.asin(math.sqrt(a))


def _segundos_a_hhmm(segundos):
    segundos = int(segundos) % 86400
    return f"{segundos // 3600:02d}:{(segundos % 3600) // 60:02d}"


def _hhmm_a_segundos(texto):
    try:
        partes = str(texto or "").strip().split(":")
        if len(partes) != 2:
            return None
        horas, minutos = int(partes[0]), int(partes[1])
    except (TypeError, ValueError):
        return None
    if horas not in range(24) or minutos not in range(60):
        return None
    return horas * 3600 + minutos * 60


# ---------------------------------------------------------------------------
# Indice en memoria (nodos y viajes; los viajes dependen de la fecha)
# ---------------------------------------------------------------------------

_INDICE_NODOS = None          # {"nodos": {...}, "id_a_nodo": {...}}
_INDICE_VIAJES_POR_FECHA = {}  # fecha ISO -> indice de viajes


def _construir_nodos():
    """Nodos (paradas fusionadas) de las 5 concesiones revisadas."""
    nodos = {}
    id_a_nodo = {}
    for codigo in CONCESIONES:
        dataset = state.obtener_dataset_gtfs(codigo)
        nombres = dataset.get("lookup", {}).get("stops", {})
        for nombre_linea, paradas in dataset["map"].get("stops", {}).items():
            for parada in paradas:
                sid = str(parada.get("id") or parada.get("stop_id") or "")
                if not sid:
                    continue
                clave = "parada:" + sid
                if clave not in nodos:
                    nodos[clave] = {
                        "stop_id": sid,
                        "stop_ids": set(),
                        "name": str(parada.get("name") or ""),
                        "localidad": horarios.extraer_localidad_parada_gtfs(
                            parada.get("name")),
                        "lat": parada.get("lat"),
                        "lon": parada.get("lon"),
                        "concesion": codigo,
                        "lineas": set(),
                    }
                nodo = nodos[clave]
                nodo["lineas"].add(nombre_linea)
                ids = {sid}
                ids |= {str(v) for v in (parada.get("stop_ids") or []) if v}
                nodo["stop_ids"] |= ids
                for raw in ids:
                    id_a_nodo[raw] = clave
                # Nombre de la parada fusionada (grupo) o, si falta, del lookup.
                if not nodo["name"]:
                    nodo["name"] = str(nombres.get(sid, ""))
    for nodo in nodos.values():
        nodo["stop_ids"] = sorted(nodo["stop_ids"])
        nodo["lineas"] = sorted(nodo["lineas"])
    return {"nodos": nodos, "id_a_nodo": id_a_nodo}


def obtener_nodos():
    """Nodos (cacheados): paradas fusionadas de las concesiones revisadas."""
    global _INDICE_NODOS
    if _INDICE_NODOS is None:
        _INDICE_NODOS = _construir_nodos()
    return _INDICE_NODOS


def _construir_rejilla(nodos):
    """Rejilla espacial (~500 m por celda) para buscar vecinos a pie."""
    rejilla = {}
    for clave, nodo in nodos.items():
        if nodo["lat"] is None or nodo["lon"] is None:
            continue
        celda = (int(nodo["lat"] // 0.005), int(nodo["lon"] // 0.005))
        rejilla.setdefault(celda, []).append(clave)
    return rejilla


def _vecinos_a_pie(nodo, nodos, rejilla, radio_m):
    """Nodos distintos a <= radio_m del nodo (distancia en linea recta)."""
    lat, lon = nodo.get("lat"), nodo.get("lon")
    if lat is None or lon is None:
        return []
    # Celdas a revisar: 0.005 grados ~ 500 m; el radio maximo es 800 m.
    dlat = radio_m / 111000.0
    dlon = radio_m / (111000.0 * max(0.2, abs(math.cos(math.radians(lat)))))
    lat0, lat1 = int((lat - dlat) // 0.005), int((lat + dlat) // 0.005)
    lon0, lon1 = int((lon - dlon) // 0.005), int((lon + dlon) // 0.005)
    vecinos = []
    for cx in range(lat0, lat1 + 1):
        for cy in range(lon0, lon1 + 1):
            for clave in rejilla.get((cx, cy), []):
                otro = nodos[clave]
                if otro is nodo:
                    continue
                if otro.get("lat") is None or otro.get("lon") is None:
                    continue
                dist = _distancia_m(lat, lon, otro["lat"], otro["lon"])
                if dist <= radio_m:
                    vecinos.append((clave, round(dist)))
    return vecinos


def _construir_viajes(fecha):
    """Viajes activos en la fecha: trip_id -> viaje con paradas y horas."""
    viajes = {}
    salidas_por_nodo = {}  # node_key -> [(trip_id, idx, dep_s)]
    indice_nodos = obtener_nodos()
    id_a_nodo = indice_nodos["id_a_nodo"]
    servicios_activos_por_concesion = {}
    for codigo in CONCESIONES:
        dataset = state.obtener_dataset_gtfs(codigo)
        horario = dataset.get("schedule", {})
        activos = {
            str(sid)
            for sid in horario.get("services", {})
            if horarios.servicio_activo_gtfs(sid, fecha, horario)
        }
        servicios_activos_por_concesion[codigo] = activos
        rutas = horario.get("routes", {})
        por_viaje = {}
        for registro in horario.get("stop_times", []):
            trip_id = str(registro.get("trip_id") or "")
            if not trip_id:
                continue
            if str(registro.get("service_id") or "") not in activos:
                continue
            try:
                secuencia = int(registro.get("stop_sequence") or 0)
            except (TypeError, ValueError):
                secuencia = 0
            segundos_salida = horarios.segundos_horario_gtfs(
                registro.get("departure_time")
                or registro.get("arrival_time"))
            segundos_llegada = horarios.segundos_horario_gtfs(
                registro.get("arrival_time")
                or registro.get("departure_time"))
            if segundos_salida is None or segundos_llegada is None:
                continue
            nodo = id_a_nodo.get(str(registro.get("stop_id") or ""))
            if nodo is None:
                continue
            por_viaje.setdefault(trip_id, {
                "trip_id": trip_id,
                "concesion": codigo,
                "route_id": str(registro.get("route_id") or ""),
                "service_id": str(registro.get("service_id") or ""),
                "paradas": [],
            })["paradas"].append({
                "nodo": nodo,
                "stop_id": str(registro.get("stop_id") or ""),
                "secuencia": secuencia,
                "llegada_s": segundos_llegada,
                "salida_s": segundos_salida,
            })
        for trip_id, viaje in por_viaje.items():
            viaje["paradas"].sort(key=lambda p: p["secuencia"])
            info_ruta = rutas.get(viaje["route_id"], {})
            viaje["short_name"] = str(info_ruta.get("short_name", "") or "")
            viaje["long_name"] = str(info_ruta.get("long_name", "") or "")
            viaje["a_demanda"] = bool(info_ruta.get("a_demanda"))
            viaje["telefono_reserva"] = str(
                info_ruta.get("telefono_reserva", "") or "")
            viaje["nota_reserva"] = str(info_ruta.get("nota_reserva", "") or "")
            viaje["paradas_a_demanda"] = {
                str(v) for v in (info_ruta.get("a_demanda_paradas") or [])
                if v
            }
            viajes[trip_id] = viaje
            for idx, parada in enumerate(viaje["paradas"]):
                salidas_por_nodo.setdefault(parada["nodo"], []).append(
                    (trip_id, idx, parada["salida_s"]))
    for salidas in salidas_por_nodo.values():
        salidas.sort(key=lambda item: item[2])
    return {"viajes": viajes, "salidas_por_nodo": salidas_por_nodo}


def obtener_viajes(fecha):
    """Viajes activos en la fecha (cacheados por fecha ISO)."""
    clave = fecha.isoformat()
    if clave not in _INDICE_VIAJES_POR_FECHA:
        if len(_INDICE_VIAJES_POR_FECHA) >= 8:
            _INDICE_VIAJES_POR_FECHA.clear()
        _INDICE_VIAJES_POR_FECHA[clave] = _construir_viajes(fecha)
    return _INDICE_VIAJES_POR_FECHA[clave]


def _vigencia_maxima():
    vigencias = []
    for codigo in CONCESIONES:
        dataset = state.obtener_dataset_gtfs(codigo)
        vigencia = horarios.obtener_vigencia_gtfs(dataset.get("schedule", {}))
        if vigencia:
            vigencias.append(vigencia)
    return max(vigencias) if vigencias else None


# ---------------------------------------------------------------------------
# Resolucion de origen/destino
# ---------------------------------------------------------------------------

def resolver_punto(punto, radio_a_pie_m):
    """Resuelve un punto de entrada a un nodo (o nodo virtual geo).

    Acepta {"stop_id": ..., "concesion": ...?}, {"favorito": stop_id} o
    {"lat": ..., "lon": ...} (parada mas cercana dentro del radio).
    Devuelve (clave_nodo, nodo_dict). El nodo virtual geo tiene coords
    pero no es una parada: el primer tramo sera a pie hasta la parada.
    """
    if not isinstance(punto, dict):
        raise EntradaNoValida("El origen y el destino deben ser objetos.")
    indice_nodos = obtener_nodos()
    nodos, id_a_nodo = indice_nodos["nodos"], indice_nodos["id_a_nodo"]
    stop_id = punto.get("stop_id") or punto.get("favorito")
    if stop_id:
        clave = id_a_nodo.get(str(stop_id))
        if clave is None:
            raise ParadaNoEncontrada(
                f"Parada no encontrada: {stop_id}")
        return clave, nodos[clave]
    if punto.get("lat") is not None and punto.get("lon") is not None:
        try:
            lat, lon = float(punto["lat"]), float(punto["lon"])
        except (TypeError, ValueError):
            raise EntradaNoValida("lat/lon no válidos.")
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise EntradaNoValida("lat/lon fuera de rango.")
        mejor = None
        for clave, nodo in nodos.items():
            if nodo.get("lat") is None or nodo.get("lon") is None:
                continue
            dist = _distancia_m(lat, lon, nodo["lat"], nodo["lon"])
            if dist <= radio_a_pie_m and (mejor is None or dist < mejor[0]):
                mejor = (dist, clave)
        if mejor is None:
            raise ParadaNoEncontrada(
                "No hay ninguna parada a menos de "
                f"{int(radio_a_pie_m)} m de ese punto.")
        virtual = {"stop_id": None, "stop_ids": [], "name": "Mi ubicación",
                   "localidad": None, "lat": lat, "lon": lon,
                   "concesion": None, "lineas": []}
        return "geo:" + f"{lat:.6f},{lon:.6f}", virtual
    raise EntradaNoValida(
        "El punto debe indicar stop_id o lat/lon.")


def _punto_publico(clave, nodo):
    return {
        "stop_id": nodo.get("stop_id"),
        "name": nodo.get("name"),
        "localidad": nodo.get("localidad"),
        "lat": nodo.get("lat"),
        "lon": nodo.get("lon"),
        "concesion": nodo.get("concesion"),
        "lineas": list(nodo.get("lineas") or []),
    }


# ---------------------------------------------------------------------------
# Dijkstra de llegada mas temprana (una opcion)
# ---------------------------------------------------------------------------

def _dijkstra(origen_clave, origen_nodo, destino_clave, destino_nodo,
               fecha, salida_min_s, max_transbordos, radio_a_pie_m,
               evitar_a_demanda, modo="llegada", llegada_maxima=None):
    """Dijkstra tiempo-dependiente; devuelve la cadena de aristas o None.

    modo "llegada": etiqueta (llegada, transbordos, a_pie) — llegada mas
    temprana. modo "transbordos": etiqueta (transbordos, llegada, a_pie)
    con llegada <= llegada_maxima — menos transbordos entre las rutas
    que llegan a la hora mas temprana (criterio RAPTOR: una ruta que
    llega 2 min antes a un transbordo con un bus extra no es mejor si
    ambas cogen el mismo bus siguiente).
    """
    indice_nodos = obtener_nodos()
    nodos = dict(indice_nodos["nodos"])
    if origen_clave.startswith("geo:"):
        nodos[origen_clave] = origen_nodo
    if destino_clave.startswith("geo:"):
        nodos[destino_clave] = destino_nodo
    indice_viajes = obtener_viajes(fecha)
    viajes = indice_viajes["viajes"]
    salidas_por_nodo = indice_viajes["salidas_por_nodo"]
    # Rejilla por consulta: incluye los nodos virtuales geo (origen/destino
    # por coordenadas), que no estan en el indice cacheado.
    rejilla = _construir_rejilla(nodos)

    def clave_etiqueta(llegada, transbordos, a_pie_m):
        if modo == "transbordos":
            return (transbordos, llegada, a_pie_m)
        return (llegada, transbordos, a_pie_m)

    # Etiqueta por nodo: (llegada_s, transbordos, a_pie_m, padre).
    # padre: (nodo_anterior, arista) con arista bus/a_pie.
    mejor = {origen_clave: (salida_min_s, 0, 0, None)}
    heap = [(clave_etiqueta(salida_min_s, 0, 0), origen_clave)]
    while heap:
        clave_ord, clave = heapq.heappop(heap)
        etiqueta = mejor.get(clave)
        if etiqueta is None:
            continue
        llegada, transbordos, a_pie_m = etiqueta[:3]
        if clave_etiqueta(llegada, transbordos, a_pie_m) != clave_ord:
            continue
        if clave == destino_clave:
            break
        nodo = nodos.get(clave)
        if nodo is None:
            continue
        padre = etiqueta[3]
        min_transbordo = (TIEMPO_MIN_TRANSBORDO_S
                          if padre and padre[1]["tipo"] == "bus" else 0)
        # A pie hasta nodos cercanos (incluye el destino).
        for vecino, dist in _vecinos_a_pie(nodo, nodos, rejilla, radio_a_pie_m):
            if vecino == origen_clave:
                continue
            t2 = llegada + int(dist / VELOCIDAD_A_PIE_M_S)
            if llegada_maxima is not None and t2 > llegada_maxima:
                continue
            cand = (t2, transbordos, a_pie_m + dist,
                    (clave, {"tipo": "a_pie", "distancia_m": dist}))
            actual = mejor.get(vecino)
            if (actual is None
                    or clave_etiqueta(*cand[:3]) < clave_etiqueta(*actual[:3])):
                mejor[vecino] = cand
                heapq.heappush(heap, (clave_etiqueta(*cand[:3]), vecino))
        # Subir a un viaje que pare aqui (max. transbordos).
        for trip_id, idx, dep_s in salidas_por_nodo.get(clave, []):
            if dep_s < llegada + min_transbordo:
                continue
            viaje = viajes[trip_id]
            # El primer bus no cuenta como transbordo.
            nuevos_transbordos = 0 if padre is None else transbordos + 1
            if nuevos_transbordos > max_transbordos:
                continue
            for j in range(idx + 1, len(viaje["paradas"])):
                parada_fin = viaje["paradas"][j]
                if evitar_a_demanda and _tramo_es_a_demanda(
                        viaje, viaje["paradas"][idx:j + 1]):
                    continue
                arr = parada_fin["llegada_s"]
                # Un viaje no puede llegar antes de salir del origen.
                if arr < dep_s:
                    continue
                if llegada_maxima is not None and arr > llegada_maxima:
                    continue
                cand = (arr, nuevos_transbordos, a_pie_m,
                        (clave, {"tipo": "bus", "trip_id": trip_id,
                                 "desde_idx": idx, "hasta_idx": j}))
                actual = mejor.get(parada_fin["nodo"])
                if (actual is None
                        or clave_etiqueta(*cand[:3])
                        < clave_etiqueta(*actual[:3])):
                    mejor[parada_fin["nodo"]] = cand
                    heapq.heappush(heap, (clave_etiqueta(*cand[:3]),
                                           parada_fin["nodo"]))
    if destino_clave not in mejor:
        return None
    # Reconstruir: cadena de padres desde el destino al origen.
    aristas = []
    clave = destino_clave
    while clave != origen_clave:
        etiqueta = mejor.get(clave)
        if etiqueta is None or etiqueta[3] is None:
            return None
        anterior, arista = etiqueta[3]
        aristas.append((anterior, clave, arista))
        clave = anterior
    aristas.reverse()
    return aristas


def _buscar_una_opcion(origen_clave, origen_nodo, destino_clave,
                       destino_nodo, fecha, salida_min_s, max_transbordos,
                       radio_a_pie_m, evitar_a_demanda):
    """Una ruta: llegada mas temprana y, entre ellas, menos transbordos."""
    indice_viajes = obtener_viajes(fecha)
    viajes = indice_viajes["viajes"]
    indice_nodos = obtener_nodos()
    nodos = dict(indice_nodos["nodos"])
    if origen_clave.startswith("geo:"):
        nodos[origen_clave] = origen_nodo
    if destino_clave.startswith("geo:"):
        nodos[destino_clave] = destino_nodo
    aristas = _dijkstra(origen_clave, origen_nodo, destino_clave,
                        destino_nodo, fecha, salida_min_s, max_transbordos,
                        radio_a_pie_m, evitar_a_demanda, modo="llegada")
    if aristas is None:
        return None
    tramos = _aristas_a_tramos(aristas, nodos, viajes, salida_min_s)
    if not tramos:
        return None
    llegada_temprana = tramos[-1]["_hasta_s"]
    # Segunda fase: menos transbordos entre las que llegan a esa hora.
    aristas2 = _dijkstra(origen_clave, origen_nodo, destino_clave,
                         destino_nodo, fecha, salida_min_s, max_transbordos,
                         radio_a_pie_m, evitar_a_demanda,
                         modo="transbordos",
                         llegada_maxima=llegada_temprana)
    if aristas2 is not None:
        aristas = aristas2
    return _aristas_a_tramos(aristas, nodos, viajes, salida_min_s)


def _tramo_es_a_demanda(viaje, paradas_tramo):
    """Demanda si la linea es entera o alguna parada del tramo lo es."""
    if viaje["a_demanda"]:
        return True
    ids = {p["stop_id"] for p in paradas_tramo}
    return bool(ids & viaje["paradas_a_demanda"])


def _aristas_a_tramos(aristas, nodos, viajes, salida_min_s):
    """Convierte la cadena de aristas en tramos publicos (bus/a_pie)."""
    tramos = []
    for anterior, clave, arista in aristas:
        nodo_desde = nodos[anterior]
        nodo_hasta = nodos[clave]
        if arista["tipo"] == "a_pie":
            dist = arista["distancia_m"]
            duracion_s = int(dist / VELOCIDAD_A_PIE_M_S)
            hora_desde = tramos[-1]["_hasta_s"] if tramos else salida_min_s
            tramos.append({
                "tipo": "a_pie",
                "desde": {"stop_id": nodo_desde.get("stop_id"),
                          "name": nodo_desde.get("name"),
                          "hora": _segundos_a_hhmm(hora_desde)},
                "hasta": {"stop_id": nodo_hasta.get("stop_id"),
                          "name": nodo_hasta.get("name"),
                          "hora": _segundos_a_hhmm(hora_desde + duracion_s)},
                "duracion_min": max(0, round(duracion_s / 60)),
                "distancia_m": dist,
                "a_demanda": False,
                "telefono": "",
                "nota": "",
                "_desde_s": hora_desde,
                "_hasta_s": hora_desde + duracion_s,
            })
            continue
        viaje = viajes[arista["trip_id"]]
        paradas_tramo = viaje["paradas"][arista["desde_idx"]:arista["hasta_idx"] + 1]
        dep_s = paradas_tramo[0]["salida_s"]
        arr_s = paradas_tramo[-1]["llegada_s"]
        a_demanda = _tramo_es_a_demanda(viaje, paradas_tramo)
        tramos.append({
            "tipo": "bus",
            "linea": viaje["short_name"],
            "concesion": viaje["concesion"],
            "trip_id": viaje["trip_id"],
            "desde": {"stop_id": nodo_desde.get("stop_id"),
                      "name": nodo_desde.get("name"),
                      "hora": _segundos_a_hhmm(dep_s)},
            "hasta": {"stop_id": nodo_hasta.get("stop_id"),
                      "name": nodo_hasta.get("name"),
                      "hora": _segundos_a_hhmm(arr_s)},
            "duracion_min": max(0, round((arr_s - dep_s) / 60)),
            "paradas": [nodos[p["nodo"]].get("name") or ""
                        for p in paradas_tramo],
            "a_demanda": a_demanda,
            "telefono": viaje["telefono_reserva"] if a_demanda else "",
            "nota": viaje["nota_reserva"] if a_demanda else "",
            "tiempo_real": False,
            "retraso_segundos": None,
            "_desde_s": dep_s,
            "_hasta_s": arr_s,
        })
    return tramos


def _tramos_a_opcion(tramos):
    """Resumen publico de una lista de tramos (sin campos internos)."""
    if not tramos:
        return None
    # Un tramo a pie de 0 m (dos nodos en las mismas coordenadas, p. ej.
    # la parada T05 de Delicias y el grupo fusionado) no aporta nada:
    # se quita salvo que sea el unico tramo del viaje.
    if len(tramos) > 1:
        tramos = [t for t in tramos
                  if not (t["tipo"] == "a_pie"
                          and t.get("distancia_m", 1) == 0)]
    if not tramos:
        return None
    salida = tramos[0]["desde"]["hora"]
    llegada = tramos[-1]["hasta"]["hora"]
    duracion = max(0, round(
        (tramos[-1]["_hasta_s"] - tramos[0]["_desde_s"]) / 60))
    publicos = []
    for tramo in tramos:
        publico = {k: v for k, v in tramo.items() if not k.startswith("_")}
        publicos.append(publico)
    return {
        "salida": salida,
        "llegada": llegada,
        "duracion_min": duracion,
        "transbordos": max(0, sum(1 for t in tramos if t["tipo"] == "bus") - 1),
        "tiempo_real": any(t.get("tiempo_real") for t in tramos),
        "a_demanda": any(t.get("a_demanda") for t in tramos),
        "tramos": publicos,
    }


# ---------------------------------------------------------------------------
# Tiempo real (solo T05): ajuste puro de un tramo
# ---------------------------------------------------------------------------

def aplicar_tiempo_real_a_tramo(tramo, estimaciones):
    """Desplaza las horas de un tramo T05 con su retraso GTFS-RT.

    ``estimaciones``: {trip_id: retraso_segundos}. Sin estimacion, el
    tramo queda programado (tiempo_real False). Devuelve una copia.
    """
    copia = dict(tramo)
    retraso = None
    if tramo.get("concesion") == "T05" and tramo.get("trip_id"):
        retraso = (estimaciones or {}).get(tramo["trip_id"])
    if retraso is None:
        copia["tiempo_real"] = False
        copia["retraso_segundos"] = None
        return copia
    try:
        retraso = int(retraso)
    except (TypeError, ValueError):
        copia["tiempo_real"] = False
        copia["retraso_segundos"] = None
        return copia
    for extremo in ("desde", "hasta"):
        punto = dict(copia.get(extremo) or {})
        segundos = _hhmm_a_segundos(punto.get("hora"))
        if segundos is not None:
            punto["hora"] = _segundos_a_hhmm(segundos + retraso)
        copia[extremo] = punto
    copia["tiempo_real"] = True
    copia["retraso_segundos"] = retraso
    return copia


def aplicar_tiempo_real_a_opcion(opcion, estimaciones):
    """Ajusta una opcion con RT; None si el ajuste rompe un transbordo."""
    if not estimaciones:
        return opcion
    tramos = []
    hora_anterior_s = None
    primera_salida_s = None
    for tramo in opcion["tramos"]:
        ajustado = aplicar_tiempo_real_a_tramo(tramo, estimaciones)
        if ajustado["tipo"] == "a_pie":
            # El tramo a pie empieza cuando se baja del bus anterior:
            # un retraso lo desplaza, no lo rompe.
            desde_s = _hhmm_a_segundos(ajustado["desde"]["hora"])
            hasta_s = _hhmm_a_segundos(ajustado["hasta"]["hora"])
            if desde_s is None or hasta_s is None:
                return None
            if hora_anterior_s is not None:
                duracion = max(0, hasta_s - desde_s)
                desde_s = hora_anterior_s
                hasta_s = desde_s + duracion
                ajustado["desde"]["hora"] = _segundos_a_hhmm(desde_s)
                ajustado["hasta"]["hora"] = _segundos_a_hhmm(hasta_s)
        else:
            desde_s = _hhmm_a_segundos(ajustado["desde"]["hora"])
            hasta_s = _hhmm_a_segundos(ajustado["hasta"]["hora"])
            if desde_s is None or hasta_s is None:
                return None
            if hora_anterior_s is not None:
                # Transbordo perdido por el retraso: la opcion no vale.
                if desde_s < hora_anterior_s + TIEMPO_MIN_TRANSBORDO_S:
                    return None
        if primera_salida_s is None:
            primera_salida_s = desde_s
        tramos.append(ajustado)
        hora_anterior_s = hasta_s
    if not tramos:
        return None
    salida = tramos[0]["desde"]["hora"]
    llegada = tramos[-1]["hasta"]["hora"]
    duracion = max(0, round((hora_anterior_s - primera_salida_s) / 60))
    return {
        "salida": salida,
        "llegada": llegada,
        "duracion_min": duracion,
        "transbordos": opcion["transbordos"],
        "tiempo_real": any(t.get("tiempo_real") for t in tramos),
        "a_demanda": opcion.get("a_demanda", False),
        "tramos": tramos,
    }


# ---------------------------------------------------------------------------
# Entrada principal
# ---------------------------------------------------------------------------

def planificar(origen, destino, fecha, hora=None, criterios=None,
               estimaciones_rt=None, todo_el_dia=False):
    """Planifica origen -> destino. Devuelve el payload publico.

    ``fecha``: date; ``hora``: "HH:MM" (salida mas temprana) o None
    (desde las 00:00); ``todo_el_dia``: True devuelve todas las
    salidas del dia (desde ``hora`` si se da, si no desde las 00:00)
    en vez de solo las 3 primeras; ``criterios``: {max_transbordos
    (0-3), max_a_pie_m (0-800), evitar_a_demanda (bool)}.
    ``estimaciones_rt``: {trip_id: retraso_s} de T05 para hoy
    (None = sin tiempo real).
    """
    criterios = criterios or {}
    max_transbordos = criterios.get("max_transbordos",
                                    MAX_TRANSBORDOS_DEFECTO)
    try:
        max_transbordos = int(max_transbordos)
    except (TypeError, ValueError):
        raise EntradaNoValida("max_transbordos no válido.")
    if max_transbordos not in range(MAX_TRANSBORDOS_MAX + 1):
        raise EntradaNoValida("max_transbordos debe estar entre 0 y 3.")
    radio_a_pie_m = criterios.get("max_a_pie_m", RADIO_A_PIE_M_DEFECTO)
    try:
        radio_a_pie_m = int(radio_a_pie_m)
    except (TypeError, ValueError):
        raise EntradaNoValida("max_a_pie_m no válido.")
    if radio_a_pie_m not in range(RADIO_A_PIE_M_MAX + 1):
        raise EntradaNoValida("max_a_pie_m debe estar entre 0 y 800.")
    evitar_a_demanda = bool(criterios.get("evitar_a_demanda", False))

    if not isinstance(fecha, _date):
        raise EntradaNoValida("fecha no válida.")
    # Sin hora: desde las 00:00. Con todo_el_dia se devuelven todas
    # las salidas del día (desde `hora` si se da); si no, las 3
    # primeras desde `hora`.
    if hora is None:
        salida_min_s = 0
        hora_texto = "00:00"
    else:
        salida_min_s = _hhmm_a_segundos(hora)
        if salida_min_s is None:
            raise EntradaNoValida("hora no válida (HH:MM).")
        hora_texto = hora
    limite_opciones = MAX_OPCIONES_DIA if todo_el_dia else MAX_OPCIONES

    origen_clave, origen_nodo = resolver_punto(origen, radio_a_pie_m)
    destino_clave, destino_nodo = resolver_punto(destino, radio_a_pie_m)
    # Un punto geo es un nodo virtual: el Dijkstra parte de el y el
    # primer tramo es a pie hasta la parada (con su tiempo real).

    base = {
        "origen": _punto_publico(origen_clave, origen_nodo),
        "destino": _punto_publico(destino_clave, destino_nodo),
        "fecha": fecha.isoformat(),
        "hora": hora_texto,
        "todo_el_dia": bool(todo_el_dia),
    }

    if origen_clave == destino_clave:
        # Misma parada: a pie, sin bus.
        opcion = {
            "salida": hora_texto,
            "llegada": hora_texto,
            "duracion_min": 0,
            "transbordos": 0,
            "tiempo_real": False,
            "a_demanda": False,
            "tramos": [{
                "tipo": "a_pie",
                "desde": {"stop_id": origen_nodo.get("stop_id"),
                          "name": origen_nodo.get("name"), "hora": hora_texto},
                "hasta": {"stop_id": destino_nodo.get("stop_id"),
                          "name": destino_nodo.get("name"), "hora": hora_texto},
                "duracion_min": 0,
                "distancia_m": 0,
                "a_demanda": False,
                "telefono": "",
                "nota": "",
            }],
        }
        return {**base, "opciones": [opcion], "motivo": None,
                "sugerencia": None}

    indice_viajes = obtener_viajes(fecha)
    if not indice_viajes["viajes"]:
        vigencia = _vigencia_maxima()
        motivo = "No hay servicio en la red TPA ese día."
        if vigencia:
            motivo += (" La vigencia de los horarios oficiales termina el "
                       f"{vigencia.isoformat()}.")
        return {**base, "opciones": [], "motivo": motivo,
                "sugerencia": "Prueba con otra fecha dentro de la vigencia."}

    # Origen geo: el primer tramo a pie se reconstruye despues; el
    # Dijkstra parte del nodo mas cercano a esa hora.
    opciones = []
    vistos = set()
    salida_busqueda = salida_min_s
    for _ in range(MAX_OPCIONES_DIA if todo_el_dia else 8):
        if len(opciones) >= limite_opciones:
            break
        tramos = _buscar_una_opcion(
            origen_clave, origen_nodo, destino_clave, destino_nodo, fecha,
            salida_busqueda, max_transbordos, radio_a_pie_m,
            evitar_a_demanda)
        if tramos is None:
            break
        opcion = _tramos_a_opcion(tramos)
        if opcion is None:
            break
        clave_opcion = (opcion["salida"], opcion["llegada"],
                        tuple(t.get("trip_id") for t in opcion["tramos"]))
        if clave_opcion in vistos:
            break
        vistos.add(clave_opcion)
        if estimaciones_rt:
            opcion = aplicar_tiempo_real_a_opcion(opcion, estimaciones_rt)
            if opcion is None:
                # Transbordo perdido por el retraso: buscar la siguiente.
                primer_bus = next(
                    (t for t in tramos if t["tipo"] == "bus"), None)
                if primer_bus is None:
                    break
                salida_busqueda = primer_bus["_desde_s"] + 60
                continue
        opciones.append(opcion)
        primer_bus = next((t for t in tramos if t["tipo"] == "bus"), None)
        if primer_bus is None:
            break
        salida_busqueda = primer_bus["_desde_s"] + 60

    if not opciones:
        if evitar_a_demanda:
            motivo = ("No hay ruta sin tramos a la demanda entre esas "
                      "paradas: la única conexión exige reserva previa.")
            sugerencia = ("Quita la opción «Evitar tramos a la demanda» "
                          "para ver la ruta con su teléfono de reserva.")
        else:
            if todo_el_dia:
                motivo = (f"No hay ruta de {origen_nodo.get('name')} a "
                          f"{destino_nodo.get('name')} ese día.")
                sugerencia = ("Prueba con otra fecha o con una parada "
                              "cercana.")
            else:
                motivo = (f"No hay ruta de {origen_nodo.get('name')} a "
                          f"{destino_nodo.get('name')} después de las {hora_texto}.")
                sugerencia = ("Prueba con una hora más temprana, con otra "
                              "fecha o con una parada cercana.")
        return {**base, "opciones": [], "motivo": motivo,
                "sugerencia": sugerencia}

    # Origen geo: el primer tramo a pie ya viene del Dijkstra (el nodo
    # virtual es el origen de la busqueda); no hay que anteponer nada.
    return {**base, "opciones": opciones, "motivo": None,
            "sugerencia": None}
