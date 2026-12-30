"""Rutas urbanas de Zaragoza con transbordo (2026-12-30).

Daniel: a Santa Isabel solo salía «Sube en…» sin ruta, porque
ninguna línea común une origen y destino y hacía falta
transbordo. Grafo sobre el orden oficial por sentido
(urbanos_orden, GTFS Avanza del NAP): aristas entre paradas
consecutivas de cada patrón y transbordo a pie entre postes
cercanos (≤250 m, en línea recta, rotulado estimado).
Dijkstra por (poste, línea): caminar 5 km/h, tramo en bus
estimado por distancia entre paradas y penalización de
transbordo para no proponer cambios absurdos. La duración es
estimada y se rotula como tal; los minutos reales de la
primera subida los completa el planificador con la fuente
municipal, nunca se inventan aquí.
"""
from __future__ import annotations

import heapq
import math
import re
import unicodedata

from .urbanos_orden import ORDEN, PARADAS

_ARISTAS = None
_CERCANOS = None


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
        for patron in patrones:
            postes = patron["postes"]
            for i in range(len(postes) - 1):
                if postes[i] in PARADAS and postes[i + 1] in PARADAS:
                    aristas.setdefault(postes[i], []).append(
                        (postes[i + 1], linea, patron["destino"]))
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


def _buscar(lat_o, lon_o, lat_d, lon_d, es_noche, vetadas):
    aristas, cercanos = _grafo()
    inicios, _ = _extremos(lat_o, lon_o)
    _, fines = _extremos(lat_d, lon_d)
    if not inicios or not fines:
        return None
    cola, mejor, previo = [], {}, {}
    for caminar, poste in inicios:
        estado = (poste, None)
        mejor[estado] = caminar / 83.33
        previo[estado] = (None, ("inicio", caminar, poste))
        heapq.heappush(cola, (mejor[estado], estado))
    meta = None
    while cola:
        coste, estado = heapq.heappop(cola)
        if coste > mejor.get(estado, 1e18):
            continue
        poste, linea = estado
        if meta is not None and coste > meta[0]:
            break
        if poste in fines and linea:
            total = coste + fines[poste] / 83.33
            if meta is None or total < meta[0]:
                meta = (total, estado)
        for siguiente, linea_sig, destino in aristas.get(poste, []):
            if not es_noche and linea_sig.startswith("N"):
                continue
            if linea is None and linea_sig in vetadas:
                continue
            tramo = 0.5 + _distancia_m(
                PARADAS[poste][1], PARADAS[poste][2],
                PARADAS[siguiente][1],
                PARADAS[siguiente][2]) / 280.0
            penaliza = 6.0 if linea not in (None, linea_sig) else 0.0
            nuevo = (siguiente, linea_sig)
            coste_nuevo = coste + tramo + penaliza
            if coste_nuevo < mejor.get(nuevo, 1e18):
                mejor[nuevo] = coste_nuevo
                previo[nuevo] = (estado, ("bus", linea_sig, destino,
                                          poste, siguiente))
                heapq.heappush(cola, (coste_nuevo, nuevo))
        if linea:
            for otro, caminar in cercanos.get(poste, []):
                nuevo = (otro, linea)
                coste_nuevo = coste + caminar / 83.33 + 2.5
                if coste_nuevo < mejor.get(nuevo, 1e18):
                    mejor[nuevo] = coste_nuevo
                    previo[nuevo] = (estado, ("pie", caminar,
                                              poste, otro))
                    heapq.heappush(cola, (coste_nuevo, nuevo))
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
        if accion[0] == "pie":
            if actual:
                tramos.append(actual)
                actual = None
            caminar_antes = accion[1]
            continue
        _, linea, destino, desde, hasta = accion
        if actual and actual["linea"] == linea:
            actual["bajada_poste"] = hasta
            actual["paradas"] += 1
        else:
            if actual:
                tramos.append(actual)
            actual = {"linea": linea, "destino": destino,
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
        "nota": ("Duración estimada; comprueba el sentido en "
                 "el poste y los desvíos vigentes."),
    }


def rutas_urbanas(lat_o, lon_o, lat_d, lon_d, es_noche=False,
                  maximo=3, nombre_origen="", nombre_destino=""):
    """Hasta `maximo` rutas distintas por primera línea."""
    lat_o, lon_o = _ajustar_punto_barrio(nombre_origen, lat_o, lon_o)
    lat_d, lon_d = _ajustar_punto_barrio(nombre_destino, lat_d, lon_d)
    rutas, vetadas = [], set()
    for _ in range(maximo):
        resultado = _buscar(lat_o, lon_o, lat_d, lon_d,
                            es_noche, vetadas)
        if resultado is None:
            break
        ruta = _a_ruta(resultado)
        if ruta is None:
            break
        rutas.append(ruta)
        vetadas.add(ruta["lineas"][0])
    return rutas
