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
_SALIDAS = None
_PATRONES = None


def _distancia_m(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2
         + math.cos(lat1 * p) * math.cos(lat2 * p)
         * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12742000 * math.asin(math.sqrt(a))


def _grafo():
    """Construye el grafo sin mezclar sentidos ni variantes de línea.

    Cada patrón ordenado es una circulación de un sentido concreto.
    El estado del viajero conserva el patrón hasta que se produce un
    transbordo explícito, incluso cuando el nuevo patrón tiene el mismo
    número público de línea.
    """
    global _ARISTAS, _CERCANOS, _SALIDAS, _PATRONES
    if _ARISTAS is not None:
        return _ARISTAS, _CERCANOS, _SALIDAS, _PATRONES

    aristas = {}
    salidas = {}
    patrones = {}
    for linea, lista_patrones in ORDEN.items():
        for indice, patron in enumerate(lista_patrones):
            pid = f"{linea}:{indice}"
            postes = list(patron.get("postes") or [])
            patrones[pid] = {
                "linea": str(linea),
                "destino": str(patron.get("destino") or ""),
                "direccion": patron.get("direccion"),
                "postes": postes,
            }
            # El último poste de un recorrido circular repite el
            # primero: no es otra posición de subida.
            for i in range(max(0, len(postes) - 1)):
                desde, hasta = postes[i], postes[i + 1]
                if desde not in PARADAS or hasta not in PARADAS:
                    continue
                aristas[(pid, i)] = hasta
                salidas.setdefault(desde, []).append((pid, i))

    # Transbordo a pie entre postes cercanos: rejilla ~300 m.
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
    _SALIDAS, _PATRONES = salidas, patrones
    return aristas, cercanos, salidas, patrones


def sentido_linea_entre_postes(linea, subida, bajada):
    """Devuelve el sentido oficial que une dos postes en orden.

    Para urbanos se exige que ambos postes aparezcan en un mismo
    patrón y que el vehículo pase de la subida a la bajada en el
    sentido publicado. Una coincidencia de número de línea por sí
    sola no es prueba de que el autobús vaya en la dirección correcta.
    """
    linea = str(linea or "").strip().casefold()
    subida = str(subida or "").strip()
    bajada = str(bajada or "").strip()
    if subida.startswith("tuzsa-"):
        subida = subida[6:]
    if bajada.startswith("tuzsa-"):
        bajada = bajada[6:]
    if not linea or not subida or not bajada or subida == bajada:
        return None

    candidatos = []
    for codigo, patrones in ORDEN.items():
        if str(codigo).casefold() != linea:
            continue
        for patron in patrones:
            postes = list(patron.get("postes") or [])
            circular = len(postes) > 1 and postes[0] == postes[-1]
            secuencia = postes[:-1] if circular else postes
            posiciones_subida = [
                i for i, poste in enumerate(secuencia)
                if str(poste) == subida]
            posiciones_bajada = [
                i for i, poste in enumerate(secuencia)
                if str(poste) == bajada]
            for i in posiciones_subida:
                for j in posiciones_bajada:
                    if circular:
                        pasos = (j - i) % len(secuencia)
                    else:
                        pasos = j - i
                    if pasos > 0:
                        # Duración de vehículo estimada con la secuencia
                        # ordenada de postes; nunca se presenta como tiempo
                        # real. Se suma el mismo modelo del grafo: 0,5 min
                        # de parada + distancia / 280 m/min por tramo.
                        indices = [
                            (i + k) % len(secuencia)
                            for k in range(pasos + 1)
                        ]
                        distancia_bus = 0.0
                        minutos_bus = 0.0
                        for ia, ib in zip(indices, indices[1:]):
                            pa = PARADAS[secuencia[ia]]
                            pb = PARADAS[secuencia[ib]]
                            d = _distancia_m(pa[1], pa[2], pb[1], pb[2])
                            distancia_bus += d
                            minutos_bus += 0.5 + d / 280.0
                        candidatos.append({
                            "destino": str(patron.get("destino") or ""),
                            "paradas": pasos,
                            "direccion": patron.get("direccion"),
                            "distancia_vehiculo_estimada_m": int(
                                round(distancia_bus)),
                            "duracion_vehiculo_estimada_min": max(
                                1, math.ceil(minutos_bus)),
                        })
    if not candidatos:
        return None
    return min(candidatos, key=lambda x: x["paradas"])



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
    aristas, cercanos, salidas, patrones = _grafo()
    inicios, _ = _extremos(lat_o, lon_o)
    _, fines = _extremos(lat_d, lon_d)
    if not inicios or not fines:
        return None

    max_transbordos = 2
    cola, mejor, previo = [], {}, {}
    for caminar, poste in inicios:
        for pid, indice in salidas.get(poste, []):
            patron = patrones[pid]
            linea = patron["linea"]
            if not es_noche and linea.startswith("N"):
                continue
            if linea in vetadas:
                continue
            estado = (pid, indice, 0)
            coste = caminar / 83.33
            if coste < mejor.get(estado, 1e18):
                mejor[estado] = coste
                previo[estado] = (
                    None, ("inicio", caminar, poste, pid, indice))
                heapq.heappush(cola, (coste, estado))

    meta = None
    while cola:
        coste, estado = heapq.heappop(cola)
        if coste > mejor.get(estado, 1e18):
            continue
        pid, indice, transbordos = estado
        patron = patrones[pid]
        poste = patron["postes"][indice]
        if meta is not None and coste > meta[0]:
            break

        if poste in fines:
            total = coste + fines[poste] / 83.33
            if meta is None or total < meta[0]:
                meta = (total, estado, fines[poste])

        # Continuar únicamente por el patrón y sentido en el que
        # el viajero ha subido. No se saltan variantes de la línea.
        siguiente = aristas.get((pid, indice))
        if siguiente is not None:
            tramo = 0.5 + _distancia_m(
                PARADAS[poste][1], PARADAS[poste][2],
                PARADAS[siguiente][1], PARADAS[siguiente][2]) / 280.0
            nuevo = (pid, indice + 1, transbordos)
            coste_nuevo = coste + tramo
            if coste_nuevo < mejor.get(nuevo, 1e18):
                mejor[nuevo] = coste_nuevo
                previo[nuevo] = (
                    estado, ("bus", pid, poste, siguiente))
                heapq.heappush(cola, (coste_nuevo, nuevo))

        if transbordos >= max_transbordos:
            continue

        # Cambio de patrón en el mismo poste. También es transbordo
        # si el número público de línea se repite con otro sentido.
        for otro_pid, otro_indice in salidas.get(poste, []):
            if otro_pid == pid:
                continue
            otro_patron = patrones[otro_pid]
            if not es_noche and otro_patron["linea"].startswith("N"):
                continue
            nuevo = (otro_pid, otro_indice, transbordos + 1)
            coste_nuevo = coste + 6.0
            if coste_nuevo < mejor.get(nuevo, 1e18):
                mejor[nuevo] = coste_nuevo
                previo[nuevo] = (
                    estado, ("cambio", 0, poste, otro_pid, otro_indice))
                heapq.heappush(cola, (coste_nuevo, nuevo))

        # Transbordo caminando a otro poste cercano y subida a un
        # patrón concreto. El paseo y el cambio quedan separados
        # en la ruta reconstruida, no se ocultan dentro de la línea.
        for otro, caminar in cercanos.get(poste, []):
            for otro_pid, otro_indice in salidas.get(otro, []):
                if otro_pid == pid:
                    continue
                otro_patron = patrones[otro_pid]
                if not es_noche and otro_patron["linea"].startswith("N"):
                    continue
                nuevo = (otro_pid, otro_indice, transbordos + 1)
                coste_nuevo = coste + caminar / 83.33 + 8.5
                if coste_nuevo < mejor.get(nuevo, 1e18):
                    mejor[nuevo] = coste_nuevo
                    previo[nuevo] = (
                        estado, ("pie", caminar, poste, otro,
                                 otro_pid, otro_indice))
                    heapq.heappush(cola, (coste_nuevo, nuevo))

    if meta is None:
        return None
    acciones, estado = [], meta[1]
    while estado is not None:
        anterior, accion = previo[estado]
        acciones.append(accion)
        estado = anterior
    acciones.reverse()
    return meta[0], acciones, meta[2]



def _a_ruta(resultado):
    duracion, acciones, caminar_fin = resultado
    if not acciones or acciones[0][0] != "inicio":
        return None
    caminar_inicio = acciones[0][1]
    tramos, actual = [], None
    caminar_antes = caminar_inicio

    def cerrar_tramo():
        nonlocal actual
        if actual:
            tramos.append(actual)
            actual = None

    for accion in acciones[1:]:
        tipo = accion[0]
        if tipo in ("pie", "cambio"):
            cerrar_tramo()
            caminar_antes = accion[1]
            continue
        if tipo != "bus":
            continue
        _, pid, desde, hasta = accion
        patron = _PATRONES[pid]
        if actual and actual["patron_id"] == pid:
            actual["bajada_poste"] = hasta
            actual["paradas"] += 1
        else:
            cerrar_tramo()
            actual = {
                "patron_id": pid,
                "linea": patron["linea"],
                "destino": patron["destino"],
                "subida_poste": desde,
                "bajada_poste": hasta,
                "paradas": 1,
                "caminar_antes_m": int(round(caminar_antes)),
            }
            caminar_antes = 0
    cerrar_tramo()
    if not tramos:
        return None

    for tramo in tramos:
        tramo.pop("patron_id", None)
        tramo["subida"] = _poste_json(
            tramo.pop("subida_poste"), tramo["caminar_antes_m"])
        tramo["bajada"] = _poste_json(tramo.pop("bajada_poste"))

    lineas = [t["linea"] for t in tramos]
    caminar_transbordos = sum(
        t.get("caminar_antes_m", 0) for t in tramos[1:])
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
            caminar_inicio + caminar_fin + caminar_transbordos)),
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
