"""Rutas urbanas de Zaragoza con transbordo (2026-12-30).

Daniel: a Santa Isabel solo salía «Sube en…» sin ruta, porque
ninguna línea común une origen y destino y hacía falta
transbordo. Grafo sobre el orden oficial por sentido
(urbanos_orden, GTFS Avanza del NAP): aristas entre paradas
consecutivas de cada patrón y candidatos a transbordo entre
postes cercanos (≤250 m en línea recta). La distancia del
transbordo se corrige con la red peatonal OSM si está disponible.
Dijkstra por parada y patrón de servicio: no mezcla sentidos ni
variantes como si fueran un mismo autobús. Los transbordos a pie
entre postes se contrastan con la red peatonal de OpenStreetMap
usando solo coordenadas de paradas públicas; si el servicio no
responde se conserva una estimación en línea recta claramente
identificada. Los accesos desde/hasta el punto del viajero se
estiman localmente y nunca se envían al proveedor externo.
"""
from __future__ import annotations

import heapq
import itertools
import math
import re
import threading
import time
import unicodedata

import requests

from .urbanos_orden import ORDEN, PARADAS

_ARISTAS = None
_CERCANOS = None

# FOSSGIS pide como máximo una petición por segundo. El límite se
# aplica globalmente al proceso (Render usa un worker) y se cachean
# pares de paradas públicas. No se envían al servicio coordenadas del
# origen/destino del usuario.
_OSM_URL = "https://routing.openstreetmap.de/routed-foot/table/v1/driving/"
_OSM_USER_AGENT = "araMobi-planificador/0.86 (https://mapa-tpa-v2.onrender.com)"
_OSM_LOCK = threading.Lock()
_OSM_ULTIMA_PETICION = 0.0
_OSM_CACHE = {}
_OSM_CACHE_TTL = 24 * 60 * 60
_OSM_BACKOFF_HASTA = 0.0


def _distancia_m(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2
         + math.cos(lat1 * p) * math.cos(lat2 * p)
         * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12742000 * math.asin(math.sqrt(a))


def _grafo():
    global _ARISTAS, _CERCANOS
    if _ARISTAS is not None:
        return _ARISTAS, _CERCANOS
    aristas = {}
    for linea, patrones in ORDEN.items():
        for indice_patron, patron in enumerate(patrones):
            # Una línea puede tener variantes/terminales diferentes.
            # El identificador mantiene al vehículo en el mismo patrón
            # hasta que el pasajero se baja y hace un transbordo real.
            patron_id = f"{linea}:{indice_patron}"
            postes = patron["postes"]
            for i in range(len(postes) - 1):
                if postes[i] in PARADAS and postes[i + 1] in PARADAS:
                    # Coste precalculado: en producción (CPU gratuita)
                    # recalcular haversine en cada expansión del
                    # Dijkstra hacía agotar el plazo del grafo.
                    coste = 0.5 + _distancia_m(
                        PARADAS[postes[i]][1], PARADAS[postes[i]][2],
                        PARADAS[postes[i + 1]][1],
                        PARADAS[postes[i + 1]][2]) / 280.0
                    aristas.setdefault(postes[i], []).append(
                        (postes[i + 1], linea, patron["destino"],
                         patron_id, coste))
    # Transbordo a pie entre postes cercanos: rejilla ~300 m
    # para no comparar los 934 postes entre sí en cada arranque.
    celdas = {}
    for poste, (_, lat, lon) in PARADAS.items():
        celdas.setdefault((round(lat / 0.003), round(lon / 0.004)),
                          []).append(poste)
    cercanos = {}
    for poste, (_, lat, lon) in PARADAS.items():
        cx, cy = round(lat / 0.003), round(lon / 0.004)
        lista = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for otro in celdas.get((cx + dx, cy + dy), []):
                    if otro == poste:
                        continue
                    d = _distancia_m(lat, lon, PARADAS[otro][1],
                                     PARADAS[otro][2])
                    if d <= 250:
                        lista.append((otro, round(d)))
        cercanos[poste] = lista
    _ARISTAS, _CERCANOS = aristas, cercanos
    return aristas, cercanos


def _poste_json(poste, distancia_m=None):
    nombre, lat, lon = PARADAS[poste]
    salida = {"modo": "urbano", "id": "tuzsa-" + poste,
              "numero": poste, "nombre": nombre,
              "lat": lat, "lon": lon}
    if distancia_m is not None:
        salida["distancia_m"] = int(round(distancia_m))
    return salida


def _sin_tildes(texto):
    return "".join(c for c in unicodedata.normalize(
        "NFKD", str(texto or "").casefold())
        if not unicodedata.combining(c))


def _ajustar_punto_barrio(nombre, lat, lon):
    """Centroide administrativo -> zona habitada del barrio.

    Nominatim puede dar «Santa Isabel» como boundary con el
    centroide en el campo, a >2 km de sus paradas: el grafo
    devolvía vacío y la app enseñaba «Sube en» suelto. Si el
    punto no tiene parada a 900 m y el nombre casa con paradas
    urbanas cercanas, se planifica al centro de esas paradas
    (el usuario eligió el barrio, no ese punto exacto).
    """
    palabras = [w for w in re.split(r"[^a-z0-9]+", _sin_tildes(nombre))
                if w and w not in ("de", "del", "la", "el", "los",
                                   "las", "zaragoza", "aragon")]
    if not palabras:
        return lat, lon
    distancias = sorted(_distancia_m(lat, lon, v[1], v[2])
                         for v in PARADAS.values())
    if distancias and distancias[0] <= 900:
        return lat, lon
    casan = [(v[1], v[2]) for v in PARADAS.values()
             if all(w in _sin_tildes(v[0]) for w in palabras)
             and _distancia_m(lat, lon, v[1], v[2]) <= 5000]
    if len(casan) < 2:
        return lat, lon
    return (sum(x[0] for x in casan) / len(casan),
            sum(x[1] for x in casan) / len(casan))


def _extremos(lat, lon):
    """Postes de acceso: 1 km normal, hasta 3 km si el punto
    elegido queda lejos de toda parada (centroide de barrio,
    polígono, borde de la ciudad). Sin esto el grafo devolvía
    vacío aunque hubiera bus a 1,2 km."""
    ordenados = sorted(
        (_distancia_m(lat, lon, v[1], v[2]), poste)
        for poste, v in PARADAS.items())
    cercanos = [(d, poste) for d, poste in ordenados if d <= 1000]
    if cercanos:
        return cercanos[:15], {poste: d for d, poste in cercanos}
    lejanos = [(d, poste) for d, poste in ordenados if d <= 3000][:15]
    return lejanos, {poste: d for d, poste in lejanos}


class _PlazoGrafoAgotado(Exception):
    pass


def _buscar(lat_o, lon_o, lat_d, lon_d, es_noche, vetadas,
            plazo=None):
    aristas, cercanos = _grafo()
    inicios, _ = _extremos(lat_o, lon_o)
    _, fines = _extremos(lat_d, lon_d)
    if not inicios or not fines:
        return None

    # Estado: (poste, patrón_activo, última_línea, ya_caminó_en_transfer).
    # patron_activo=None significa que el viajero está a pie y puede
    # subir a un patrón desde esta parada. La última línea evita saltar
    # de una variante a otra de la misma línea como si fuese el mismo bus.
    cola, mejor, previo = [], {}, {}
    secuencia = itertools.count()
    for caminar, poste in inicios:
        estado = (poste, None, None, False)
        coste = caminar / 83.33
        if coste < mejor.get(estado, 1e18):
            mejor[estado] = coste
            previo[estado] = (None, ("inicio", caminar, poste))
            heapq.heappush(cola, (coste, next(secuencia), estado))

    meta = None
    extracciones = 0
    while cola:
        # Plazo cooperativo: el timeout del ThreadPoolExecutor no
        # mata el hilo; sin esto un cálculo abandonado seguía
        # quemando la CPU gratuita y encolaba todo el servidor
        # (2026-12-31, buscador «nuez» sin respuesta).
        extracciones += 1
        if plazo is not None and extracciones % 256 == 0 \
                and time.monotonic() > plazo:
            raise _PlazoGrafoAgotado()
        coste, _, estado = heapq.heappop(cola)
        if coste > mejor.get(estado, 1e18):
            continue
        poste, patron_activo, ultima_linea, camino_transfer = estado
        if meta is not None and coste > meta[0]:
            break

        if poste in fines and ultima_linea:
            total = coste + fines[poste] / 83.33
            if meta is None or total < meta[0]:
                meta = (total, estado)

        if patron_activo is not None:
            # En vehículo solo se avanza por el patrón exacto que se
            # abordó. Para cambiar de patrón/línea hay que bajarse.
            nuevo = (poste, None, ultima_linea, False)
            if coste < mejor.get(nuevo, 1e18):
                mejor[nuevo] = coste
                previo[nuevo] = (estado, ("bajar", poste))
                heapq.heappush(cola, (coste, next(secuencia), nuevo))

            for siguiente, linea_sig, destino, patron_sig, tramo in aristas.get(poste, []):
                if patron_sig != patron_activo:
                    continue
                if not es_noche and linea_sig.startswith("N"):
                    continue
                nuevo = (siguiente, patron_activo, ultima_linea, False)
                coste_nuevo = coste + tramo
                if coste_nuevo < mejor.get(nuevo, 1e18):
                    mejor[nuevo] = coste_nuevo
                    previo[nuevo] = (estado, (
                        "bus", linea_sig, destino, poste, siguiente,
                        patron_sig))
                    heapq.heappush(cola, (coste_nuevo, next(secuencia), nuevo))
            continue

        # A pie se puede cambiar de parada una sola vez por transbordo;
        # el recorrido real del par se contrasta después con FOSSGIS.
        if ultima_linea and not camino_transfer:
            for otro, caminar in cercanos.get(poste, []):
                nuevo = (otro, None, ultima_linea, True)
                coste_nuevo = coste + caminar / 83.33 + 2.5
                if coste_nuevo < mejor.get(nuevo, 1e18):
                    mejor[nuevo] = coste_nuevo
                    previo[nuevo] = (estado, ("pie", caminar, poste, otro))
                    heapq.heappush(cola, (coste_nuevo, next(secuencia), nuevo))

        # Desde el estado a pie se puede abordar cualquier línea, pero
        # nunca una variante distinta de la última línea usada.
        for siguiente, linea_sig, destino, patron_sig, tramo in aristas.get(poste, []):
            if not es_noche and linea_sig.startswith("N"):
                continue
            if ultima_linea is None and linea_sig in vetadas:
                continue
            if ultima_linea is not None and linea_sig == ultima_linea:
                continue
            penaliza = 6.0 if ultima_linea is not None else 0.0
            nuevo = (siguiente, patron_sig, linea_sig, False)
            coste_nuevo = coste + tramo + penaliza
            if coste_nuevo < mejor.get(nuevo, 1e18):
                mejor[nuevo] = coste_nuevo
                previo[nuevo] = (estado, (
                    "bus", linea_sig, destino, poste, siguiente,
                    patron_sig))
                heapq.heappush(cola, (coste_nuevo, next(secuencia), nuevo))

    if meta is None:
        return None
    acciones, estado = [], meta[1]
    while estado is not None:
        anterior, accion = previo[estado]
        acciones.append(accion)
        estado = anterior
    acciones.reverse()
    return meta[0], acciones, fines[meta[1][0]]

def _a_ruta(resultado):
    duracion, acciones, caminar_fin = resultado
    caminar_inicio = acciones[0][1]
    tramos, actual = [], None
    caminar_antes = caminar_inicio
    for accion in acciones[1:]:
        if accion[0] == "bajar":
            if actual:
                tramos.append(actual)
                actual = None
            continue
        if accion[0] == "pie":
            if actual:
                tramos.append(actual)
                actual = None
            # Puede haber varios segmentos cortos a pie entre dos líneas.
            caminar_antes += accion[1]
            continue
        _, linea, destino, desde, hasta, patron_id = accion
        if actual and actual["patron_id"] == patron_id:
            actual["bajada_poste"] = hasta
            actual["paradas"] += 1
        else:
            if actual:
                tramos.append(actual)
            actual = {"linea": linea, "destino": destino,
                      "patron_id": patron_id,
                      "subida_poste": desde, "bajada_poste": hasta,
                      "paradas": 1,
                      "caminar_antes_m": int(round(caminar_antes))}
            caminar_antes = 0
    if actual:
        tramos.append(actual)
    if not tramos:
        return None
    for tramo in tramos:
        tramo["subida"] = _poste_json(
            tramo.pop("subida_poste"), tramo["caminar_antes_m"])
        tramo["bajada"] = _poste_json(tramo.pop("bajada_poste"))
        tramo.pop("patron_id", None)
    lineas = [t["linea"] for t in tramos]
    return {
        "modo": "urbano",
        "linea": lineas[0],
        "lineas": lineas,
        "tramos": tramos,
        "transbordos": len(tramos) - 1,
        "subida": tramos[0]["subida"],
        "bajada": tramos[-1]["bajada"],
        "caminar_origen_m": int(round(caminar_inicio)),
        "caminar_destino_m": int(round(caminar_fin)),
        "distancia_a_pie_m": int(round(
            caminar_inicio + caminar_fin
            + sum(t["caminar_antes_m"] for t in tramos[1:]))),
        "duracion_estimada_min": max(1, round(duracion)),
        "minutos": None,
        "detalle": "Sin dato de minutos ahora",
        "nota": ("Duración estimada; accesos desde/hasta el punto "
                 "elegido estimados en línea recta. Comprueba el "
                 "sentido en el poste y los desvíos vigentes."),
    }


def _clave_par_peatonal(par):
    origen, destino = par
    return (round(float(origen["lon"]), 5),
            round(float(origen["lat"]), 5),
            round(float(destino["lon"]), 5),
            round(float(destino["lat"]), 5))


def _consultar_pares_peatonales(pares):
    """Distancia/tiempo realista entre paradas públicas por red peatonal.

    La API recibe exclusivamente coordenadas de postes públicos de
    autobús, nunca la ubicación exacta del usuario. La tabla permite
    consultar varios transbordos en una sola petición para respetar
    el límite de FOSSGIS (1 petición/s). Si falla, devuelve {} y el
    planificador conserva el cálculo estimado en línea recta.
    """
    global _OSM_ULTIMA_PETICION, _OSM_BACKOFF_HASTA
    if not pares:
        return {}
    resultado = {}
    unicos = {}
    for par in pares:
        # Privacidad: solo se acepta una pareja de postes urbanos
        # identificados por araMobi. No se envían coordenadas sueltas
        # de origen/destino que pudieran pertenecer a un viajero.
        try:
            origen, destino = par
            ids_publicos = all(
                re.fullmatch(r"tuzsa-[A-Za-z0-9_-]{1,16}",
                             str(p.get("id") or ""))
                for p in (origen, destino))
            coords_validas = all(
                math.isfinite(float(p[k]))
                for p in (origen, destino) for k in ("lat", "lon"))
        except (TypeError, ValueError, KeyError, AttributeError):
            continue
        if not ids_publicos or not coords_validas:
            continue
        clave = _clave_par_peatonal(par)
        if clave in _OSM_CACHE:
            guardado, dato = _OSM_CACHE[clave]
            if time.time() - guardado <= _OSM_CACHE_TTL:
                resultado[clave] = dato
                continue
        unicos.setdefault(clave, par)
    if not unicos:
        return resultado
    if time.monotonic() < _OSM_BACKOFF_HASTA:
        return resultado

    claves = list(unicos)
    coordenadas = []
    fuentes, destinos = [], []
    for indice, clave in enumerate(claves):
        origen, destino = unicos[clave]
        fuentes.append(2 * indice)
        destinos.append(2 * indice + 1)
        coordenadas.extend((
            f"{float(origen['lon']):.6f},{float(origen['lat']):.6f}",
            f"{float(destino['lon']):.6f},{float(destino['lat']):.6f}",
        ))
    url = _OSM_URL + ";".join(coordenadas)
    params = {
        "sources": ";".join(map(str, fuentes)),
        "destinations": ";".join(map(str, destinos)),
        "annotations": "distance,duration",
    }
    try:
        with _OSM_LOCK:
            espera = 1.0 - (time.monotonic() - _OSM_ULTIMA_PETICION)
            # No esperamos dentro de la petición del viajero: si el
            # servidor acaba de consultar FOSSGIS, esta ruta mantiene
            # la estimación y no hace una segunda petición en <1 s.
            if espera > 0:
                return resultado
            _OSM_ULTIMA_PETICION = time.monotonic()
            respuesta = requests.get(
                url, params=params, timeout=(0.5, 0.9),
                headers={"User-Agent": _OSM_USER_AGENT})
            respuesta.raise_for_status()
            datos = respuesta.json()
        if not isinstance(datos, dict) or datos.get("code") != "Ok":
            _OSM_BACKOFF_HASTA = time.monotonic() + 30.0
            return resultado
        _OSM_BACKOFF_HASTA = 0.0
        distancias = datos.get("distances") or []
        duraciones = datos.get("durations") or []
        for i, clave in enumerate(claves):
            try:
                distancia = distancias[i][i]
                duracion = duraciones[i][i]
                if (distancia is None or duracion is None
                        or not math.isfinite(float(distancia))
                        or not math.isfinite(float(duracion))
                        or float(distancia) < 0 or float(duracion) < 0):
                    continue
                dato = (float(distancia), float(duracion))
                _OSM_CACHE[clave] = (time.time(), dato)
                resultado[clave] = dato
            except (IndexError, TypeError, ValueError):
                continue
        if len(_OSM_CACHE) > 2048:
            # La caché es volátil; eliminar las entradas más antiguas.
            for clave in list(_OSM_CACHE)[:1024]:
                _OSM_CACHE.pop(clave, None)
    except Exception:
        # El proveedor externo nunca debe impedir mostrar una ruta
        # urbana válida calculada por el grafo local.
        _OSM_BACKOFF_HASTA = time.monotonic() + 30.0
        return resultado
    return resultado


def _completar_transbordos_peatonales(rutas):
    """Sustituye distancias rectas de transbordo por red peatonal OSM."""
    pares = []
    por_ruta = []
    for ruta in rutas:
        transferencias = []
        tramos = ruta.get("tramos") or []
        for indice in range(1, len(tramos)):
            anterior = tramos[indice - 1].get("bajada") or {}
            siguiente = tramos[indice].get("subida") or {}
            if not all(k in anterior and k in siguiente
                       for k in ("lat", "lon")):
                continue
            par = (anterior, siguiente)
            transferencias.append((indice, par))
            pares.append(par)
        por_ruta.append(transferencias)

    datos = _consultar_pares_peatonales(pares)
    for ruta, transferencias in zip(rutas, por_ruta):
        cambio_distancia = 0.0
        cambio_segundos = 0.0
        completados = 0
        for indice, par in transferencias:
            dato = datos.get(_clave_par_peatonal(par))
            if dato is None:
                continue
            distancia_real, duracion_real = dato
            anterior, siguiente = par
            distancia_recta = _distancia_m(
                float(anterior["lat"]), float(anterior["lon"]),
                float(siguiente["lat"]), float(siguiente["lon"]))
            duracion_recta = distancia_recta / 83.33 * 60.0
            tramo = ruta["tramos"][indice]
            tramo["caminar_antes_m"] = int(round(distancia_real))
            tramo["caminar_antes_min"] = max(
                1, round(duracion_real / 60.0))
            tramo["subida"]["distancia_m"] = int(round(distancia_real))
            cambio_distancia += distancia_real - distancia_recta
            cambio_segundos += duracion_real - duracion_recta
            completados += 1
        if completados:
            ruta["distancia_a_pie_m"] = max(
                0, int(round(ruta["distancia_a_pie_m"] + cambio_distancia)))
            ruta["duracion_estimada_min"] = max(
                1, int(round(ruta["duracion_estimada_min"]
                             + cambio_segundos / 60.0)))
            ruta["transbordos_peatonales_osm"] = completados
            ruta["atribucion_peatonal"] = (
                "© OpenStreetMap contributors; motor de rutas FOSSGIS "
                "(routing.openstreetmap.de).")
            ruta["atribucion_peatonal_url"] = (
                "https://www.openstreetmap.org/copyright")
            ruta["corregir_mapa_url"] = (
                "https://www.openstreetmap.org/fixthemap")
            ruta["nota"] += (
                " Los transbordos a pie se calculan sobre la red "
                "peatonal de OpenStreetMap; el acceso inicial y final "
                "sigue siendo una estimación local.")
        elif transferencias:
            ruta["transbordos_peatonales_osm"] = 0
            ruta["nota"] += (
                " No se pudo consultar la red peatonal; los "
                "transbordos se muestran como estimaciones en línea recta.")
        if completados and completados < len(transferencias):
            ruta["nota"] += (
                " Algún transbordo no obtuvo recorrido peatonal y "
                "permanece estimado en línea recta.")
    return rutas



def rutas_urbanas(lat_o, lon_o, lat_d, lon_d, es_noche=False,
                  maximo=3, nombre_origen="", nombre_destino="",
                  presupuesto_s=3.5):
    """Hasta `maximo` rutas distintas por primera línea.

    Presupuesto cooperativo total: agotado, se devuelve lo ya
    encontrado (o se propaga si no hay ninguna, para que quien
    llama rotule «sin dato» y no cachee un vacío falso)."""
    plazo = time.monotonic() + presupuesto_s
    lat_o, lon_o = _ajustar_punto_barrio(nombre_origen, lat_o, lon_o)
    lat_d, lon_d = _ajustar_punto_barrio(nombre_destino, lat_d, lon_d)
    rutas, vetadas = [], set()
    for _ in range(maximo):
        try:
            resultado = _buscar(lat_o, lon_o, lat_d, lon_d,
                                es_noche, vetadas, plazo=plazo)
        except _PlazoGrafoAgotado:
            if rutas:
                break
            raise TimeoutError("grafo urbano sin tiempo")
        if resultado is None:
            break
        ruta = _a_ruta(resultado)
        if ruta is None:
            break
        rutas.append(ruta)
        vetadas.add(ruta["lineas"][0])
    return _completar_transbordos_peatonales(rutas)
