"""Buscador por lugar (dirección o sitio con nombre) para araMobi.

Daniel (2026-12-29): buscar por dirección/ubicación y por lugares
con nombre (hospitales, centros comerciales, institutos, plazas),
no solo por nombre de parada. Dos piezas:

- ``sugerir_lugares(q)``: hasta 6 lugares/direcciones de Aragón
  vía Nominatim (OpenStreetMap), para el autocompletado de la app
  (el debounce lo hace la app).
- ``payload_cerca_de(...)``: qué transporte hay cerca de una
  dirección geocodificada o de un lat/lon (ubicación actual o la
  sugerencia elegida): paradas TPA, estaciones de tren, postes
  urbanos, paradas de tranvía y estaciones Bizi, ordenados por
  distancia en línea recta.

Nominatim con las normas de uso de OSM: User-Agent propio, caché
en memoria de 24 h y máximo 1 petición por segundo con candado.
Atribución: © OpenStreetMap contributors.

Fuentes de transporte: TPA+tren reutilizando la búsqueda de
paradas cercanas que ya existe (``app.api.paradas.buscar_paradas``
con ``cerca=lat,lon``, que ya fusiona la misma parada física de
varias concesiones y añade las estaciones de tren); urbano y Bizi
desde ``app.urbanos_zaragoza``; tranvía desde la API del
Ayuntamiento (``parada-tranvia``) con caché de 30 s (minutos), porque ese
módulo aún no lo trae. Tiempos de urbano solo para los 3 postes
más cercanos, para no martillear la API municipal. Si una fuente
falla se sigue con las demás y se anota en ``fuentes_sin_dato``;
nunca se inventan tiempos ni disponibilidad.
"""
from __future__ import annotations

import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests

from . import cercanias as cercanias
from . import urbanos_zaragoza as urbanos

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = ("araMobi/1.0 (Mapa TPA, proyecto independiente; "
              "https://mapa-tpa-v2.onrender.com)")
ATRIBUCION_OSM = "© OpenStreetMap contributors"
# Aragón aproximado: lon -2.2..0.9, lat 39.8..43.0.
VIEWBOX_ARAGON = "-2.2,43.0,0.9,39.8"  # izda,arriba,dcha,abajo
BBOX_ARAGON = (-2.2, 39.8, 0.9, 43.0)  # lon_min, lat_min, lon_max, lat_max
TTL_NOMINATIM = 24 * 3600
TTL_TRANVIA = 30  # lleva minutos de espera: fresco
RADIO_POR_DEFECTO = 1500
RADIO_MAX = 5000
# Si dentro del radio por defecto hay menos que esto, se amplía.
MINIMO_PARA_NO_AMPLIAR = 5
# Topes por modo para que los postes urbanos del centro no tapen
# al TPA/tren/tranvía/Bizi en la lista ordenada por distancia.
TOPES_POR_MODO = {"tpa": 15, "tren": 6, "urbano": 15,
                  "tranvia": 6, "bizi": 8}
# La API municipal a veces tarda decenas de segundos en frío
# (medido 2026-12-29: urbanos 30 s, tiempos de un poste >20 s).
# Las fuentes van en paralelo y con presupuesto de espera: la que
# no llega se anota en fuentes_sin_dato y su hilo sigue en segundo
# plano calentando la caché para la siguiente búsqueda.
ESPERA_FUENTE = {"tpa_tren": 18, "urbano": 10, "tranvia": 10,
                 "bizi": 10}
ESPERA_TIEMPOS_URBANOS = 5
# Presupuesto global: los timeouts por fuente no se suman, o la
# petición supera el límite del worker en Render y da 502.
ESPERA_GLOBAL = 20


class ErrorBuscador(Exception):
    """Error con código HTTP para la ruta (400/404/502)."""

    def __init__(self, mensaje, codigo_http=400):
        super().__init__(mensaje)
        self.mensaje = mensaje
        self.codigo_http = codigo_http


class _FuenteSinDato(Exception):
    """Una fuente de transporte no responde: se sigue sin ella."""


# ------------------------------------------------------------------
# Nominatim: caché 24 h + máximo 1 petición/segundo con candado.
# ------------------------------------------------------------------
_cache_nominatim = {}
_candado_nominatim = threading.Lock()
_ultima_peticion_nominatim = 0.0


def _monotonico():
    return time.monotonic()


def _dormir(segundos):
    time.sleep(segundos)


def _peticion_http(url, params, cabeceras):
    """GET JSON (costura para los tests, que no tocan la red)."""
    respuesta = requests.get(url, params=params, headers=cabeceras,
                             timeout=10)
    respuesta.raise_for_status()
    return respuesta.json()


def _nominatim(params):
    """Consulta a Nominatim cacheada 24 h y a 1 petición/segundo.

    El candado se mantiene durante la espera y la petición: dos
    hilos nunca preguntan a la vez ni más rápido de 1/segundo.
    """
    global _ultima_peticion_nominatim
    clave = tuple(sorted(params.items()))
    with _candado_nominatim:
        entrada = _cache_nominatim.get(clave)
        if entrada and _monotonico() - entrada[0] < TTL_NOMINATIM:
            return entrada[1]
        espera = _ultima_peticion_nominatim + 1.0 - _monotonico()
        if espera > 0:
            _dormir(espera)
        # Cuenta desde el inicio de la petición, falle o no.
        _ultima_peticion_nominatim = _monotonico()
        try:
            datos = _peticion_http(
                NOMINATIM_URL, params,
                {"User-Agent": USER_AGENT,
                 "Accept": "application/json"})
        except Exception:
            raise ErrorBuscador(
                "El buscador de lugares no responde ahora; "
                "prueba otra vez en un momento.", 502)
        if not isinstance(datos, list):
            raise ErrorBuscador(
                "El buscador de lugares no responde ahora; "
                "prueba otra vez en un momento.", 502)
        if len(_cache_nominatim) >= 512:
            _cache_nominatim.clear()
        _cache_nominatim[clave] = (_monotonico(), datos)
        return datos


def _nombre_y_detalle(item):
    """Nombre corto y detalle de un resultado de Nominatim.

    «Hospital Miguel Servet, Paseo Isabel la Católica, Zaragoza»
    -> nombre «Hospital Miguel Servet», detalle el resto.
    «Calle del Coso, 12, Zaragoza» -> nombre con el número.
    """
    display = str(item.get("display_name") or "").strip()
    nombre = str(item.get("name") or "").strip()
    partes = [p.strip() for p in display.split(",") if p.strip()]
    if nombre:
        detalle = display
        if display.startswith(nombre):
            detalle = display[len(nombre):].lstrip(", ").strip()
        if detalle == nombre:
            detalle = ""
    elif partes:
        nombre = partes[0]
        resto = partes[1:]
        if resto and re.fullmatch(r"\d+[A-Za-zºª/-]*", resto[0]):
            nombre = f"{nombre}, {resto[0]}"
            resto = resto[1:]
        detalle = ", ".join(resto)
    else:
        detalle = ""
    if detalle.endswith(", España"):
        detalle = detalle[: -len(", España")]
    elif detalle == "España":
        detalle = ""
    return nombre, detalle[:160]


def _coords(item):
    try:
        return float(item["lat"]), float(item["lon"])
    except (KeyError, TypeError, ValueError):
        return None


def geocodificar(direccion):
    """Dirección o lugar con nombre -> {nombre, detalle, lat, lon}.

    Viewbox de Aragón como preferencia (bounded=0) y solo España,
    como se pidió; un solo resultado, el mejor.
    """
    texto = str(direccion or "").strip()
    if len(texto) < 3:
        raise ErrorBuscador(
            "Escribe una dirección o un lugar (hospital, instituto, "
            "plaza…) de al menos 3 caracteres.", 400)
    datos = _nominatim({
        "q": texto,
        "format": "jsonv2",
        "limit": 1,
        "countrycodes": "es",
        "viewbox": VIEWBOX_ARAGON,
        "bounded": 0,
        "addressdetails": 1,
        "accept-language": "es",
    })
    for item in datos:
        coords = _coords(item) if isinstance(item, dict) else None
        if coords is None:
            continue
        nombre, detalle = _nombre_y_detalle(item)
        return {"nombre": nombre or texto, "detalle": detalle,
                "lat": coords[0], "lon": coords[1]}
    raise ErrorBuscador(
        f"No he encontrado ese lugar: {texto}. Prueba con la calle "
        "y el pueblo, o con el nombre del sitio.", 404)


def sugerir_lugares(q, lat=None, lon=None):
    """Hasta 6 lugares/direcciones de Aragón para autocompletar.

    Sin ubicación: bounded=1 (solo dentro del viewbox de Aragón).
    Con ``lat``/``lon`` del usuario: viewbox de preferencia
    alrededor suyo (bounded=0), para que «plaza del pilar» desde
    Zaragoza dé primero la de Zaragoza y no la de un pueblo; el
    filtro de Aragón se aplica igual. Se piden 12 para poder
    filtrar duplicados y quedarnos con 6. Con menos de 3
    caracteres no se pregunta a Nominatim.
    """
    texto = str(q or "").strip()
    if len(texto) < 3:
        return {"lugares": [], "atribuciones": [ATRIBUCION_OSM]}
    tiene_lat = lat not in (None, "")
    tiene_lon = lon not in (None, "")
    if tiene_lat != tiene_lon:
        raise ErrorBuscador("Indica lat= y lon= juntos", 400)
    punto = None
    viewbox, bounded = VIEWBOX_ARAGON, 1
    if tiene_lat:
        try:
            punto = (float(lat), float(lon))
        except (TypeError, ValueError):
            raise ErrorBuscador("lat/lon no válidos", 400)
        if not (-90 <= punto[0] <= 90 and -180 <= punto[1] <= 180):
            raise ErrorBuscador("lat/lon fuera de rango", 400)
        viewbox = (f"{punto[1] - 0.6:.2f},{punto[0] + 0.4:.2f},"
                   f"{punto[1] + 0.6:.2f},{punto[0] - 0.4:.2f}")
        bounded = 0
    datos = _nominatim({
        "q": texto,
        "format": "jsonv2",
        "limit": 12,
        "countrycodes": "es",
        "viewbox": viewbox,
        "bounded": bounded,
        "addressdetails": 1,
        "accept-language": "es",
    })
    lon_min, lat_min, lon_max, lat_max = BBOX_ARAGON
    lugares = []
    vistos = set()
    for item in datos:
        if not isinstance(item, dict):
            continue
        coords = _coords(item)
        if coords is None:
            continue
        lat_lugar, lon_lugar = coords
        if not (lat_min <= lat_lugar <= lat_max
                and lon_min <= lon_lugar <= lon_max):
            continue
        # El bbox aproximado incluye Lleida/Soria/etc.: si OSM
        # dice la comunidad y no es Aragón, fuera.
        comunidad = str((item.get("address") or {}).get("state")
                        or "").strip().casefold()
        if comunidad and comunidad not in ("aragón", "aragon"):
            continue
        nombre, detalle = _nombre_y_detalle(item)
        if not nombre:
            continue
        clave = (nombre.casefold(), round(lat_lugar, 4),
                 round(lon_lugar, 4))
        if clave in vistos:
            continue
        vistos.add(clave)
        osm_tipo = str(item.get("osm_type") or "")
        osm_id = item.get("osm_id")
        lugar = {
            "nombre": nombre,
            "detalle": detalle,
            "lat": lat_lugar,
            "lon": lon_lugar,
            "tipo": str(item.get("type") or ""),
            # jsonv2 lo llama category (antes class).
            "clase": str(item.get("category")
                         or item.get("class") or ""),
            "id": (f"{osm_tipo}/{osm_id}"
                   if osm_tipo and osm_id is not None else None),
        }
        if punto is not None:
            lugar["distancia_m"] = int(round(_distancia_m(
                punto[0], punto[1], lat_lugar, lon_lugar)))
        lugares.append(lugar)
    if punto is not None:
        # Con ubicación manda lo cercano: «hospital» desde
        # Zaragoza no debe dar primero uno a 56 km.
        lugares.sort(key=lambda l: l["distancia_m"])
    return {"lugares": lugares[:6],
            "atribuciones": [ATRIBUCION_OSM]}


# ------------------------------------------------------------------
# Candidatos por fuente (cada uno puede fallar sin tumbar el resto).
# ------------------------------------------------------------------
def _distancia_m(lat1, lon1, lat2, lon2):
    """Haversine en metros (línea recta, sin calles)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = (math.sin(dp / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2)
    return 2 * 6371000.0 * math.asin(math.sqrt(a))


def _candidato(modo, nombre, lat, lon, distancia, lineas, detalle,
               id_, **extra):
    item = {
        "modo": modo,
        "nombre": nombre,
        "distancia_m": int(round(distancia)),
        "lat": lat,
        "lon": lon,
        "lineas": list(lineas or []),
        "detalle": detalle or "",
        "id": id_,
    }
    item.update(extra)
    return item


def _dentro(lat, lon, lat_item, lon_item, radio_m):
    """Distancia si el punto cae dentro del radio; si no, None."""
    try:
        lat_item, lon_item = float(lat_item), float(lon_item)
    except (TypeError, ValueError):
        return None
    distancia = _distancia_m(lat, lon, lat_item, lon_item)
    if distancia > radio_m:
        return None
    return distancia, lat_item, lon_item


def _candidatos_tpa_tren(lat, lon, radio_m):
    """Paradas TPA y estaciones de tren reutilizando /paradas?cerca=.

    Se llama internamente a la vista existente con un contexto de
    petición: misma fusión de parada física entre concesiones y
    mismas estaciones de tren que el buscador por nombre.
    """
    from flask import current_app

    from .api.paradas import buscar_paradas

    with current_app.test_request_context(
            "/api/v2/paradas",
            query_string={"cerca": f"{lat},{lon}",
                          "radio_m": str(radio_m),
                          "limite": "50"}):
        respuesta = buscar_paradas()
    if isinstance(respuesta, tuple):
        raise _FuenteSinDato("paradas TPA/tren sin dato")
    payload = respuesta.get_json() or {}
    candidatos = []
    for parada in payload.get("paradas") or []:
        distancia = parada.get("distancia_m")
        if distancia is None:
            continue
        localidad = parada.get("localidad") or ""
        if parada.get("modo") == "tren":
            detalle = "Estación de tren"
            if localidad and localidad.casefold() not in \
                    str(parada.get("name") or "").casefold():
                detalle += f" en {localidad}"
            modo = "tren"
        else:
            modo = "tpa"
            if parada.get("a_demanda_exclusiva"):
                detalle = "A la demanda: hay que reservar"
            elif localidad and localidad.casefold() not in \
                    str(parada.get("name") or "").casefold():
                detalle = localidad
            else:
                detalle = ""
        candidatos.append(_candidato(
            modo, parada.get("name") or "", parada.get("lat"),
            parada.get("lon"), distancia, parada.get("lineas"),
            detalle, parada.get("stop_id"),
            concesion=parada.get("concesion"),
            concesiones=list(parada.get("concesiones") or []),
            localidad=localidad or None))
    return candidatos


def _candidatos_urbanos(lat, lon, radio_m):
    payload = urbanos.payload_urbanos()
    if not payload.get("disponible"):
        raise _FuenteSinDato("urbanos sin dato")
    candidatos = []
    for poste in payload.get("postes") or []:
        dentro = _dentro(lat, lon, poste.get("lat"),
                         poste.get("lon"), radio_m)
        if dentro is None:
            continue
        distancia, lat_p, lon_p = dentro
        candidatos.append(_candidato(
            "urbano", poste.get("nombre") or "", lat_p, lon_p,
            distancia, poste.get("lineas"), "", poste.get("id"),
            numero=poste.get("numero")))
    return candidatos


def _texto_tiempos(destinos):
    """«58 en 4 min · 38 en 9 min» solo con minutos que constan."""
    partes = []
    for destino in destinos or []:
        if not isinstance(destino, dict):
            continue
        linea = str(destino.get("linea") or "").strip()
        minutos = destino.get("primero")
        if minutos is None:
            minutos = destino.get("segundo")
        if linea and minutos is not None:
            partes.append(f"{linea} en {minutos} min")
        if len(partes) >= 3:
            break
    return " · ".join(partes)


def _enriquecer_tiempos_urbanos(resultados, fuentes_sin_dato):
    """Tiempos solo para los 3 postes urbanos más cercanos.

    En paralelo y con presupuesto de espera: un poste cuyo tiempo
    no llega se queda «Sin dato de tiempos ahora», sin bloquear
    la respuesta decenas de segundos.
    """
    cercanos = [r for r in resultados if r["modo"] == "urbano"
                and re.fullmatch(r"(tuzsa|rural)-[A-Za-z0-9_-]{1,12}",
                                 str(r.get("id") or ""))][:3]
    if not cercanos:
        return
    ejecutor = ThreadPoolExecutor(max_workers=len(cercanos))
    futuros = {ejecutor.submit(urbanos.payload_tiempos, poste["id"]):
               poste for poste in cercanos}
    ejecutor.shutdown(wait=False)
    limite_espera = _monotonico() + ESPERA_TIEMPOS_URBANOS
    for futuro, poste in futuros.items():
        try:
            payload = futuro.result(
                timeout=max(0.0, limite_espera - _monotonico()))
        except Exception:
            payload = {"disponible": False}
        if not payload.get("disponible"):
            if "no válido" not in str(payload.get("mensaje") or ""):
                poste["detalle"] = "Sin dato de tiempos ahora"
                if "tiempos_urbanos" not in fuentes_sin_dato:
                    fuentes_sin_dato.append("tiempos_urbanos")
            continue
        poste["detalle"] = (_texto_tiempos(payload.get("destinos"))
                            or "Sin tiempos en este momento")


def _candidatos_bizi(lat, lon, radio_m):
    payload = urbanos.payload_bizi()
    if not payload.get("disponible"):
        raise _FuenteSinDato("bizi sin dato")
    candidatos = []
    for estacion in payload.get("estaciones") or []:
        dentro = _dentro(lat, lon, estacion.get("lat"),
                         estacion.get("lon"), radio_m)
        if dentro is None:
            continue
        distancia, lat_e, lon_e = dentro
        bicis = estacion.get("bicis")
        anclajes = estacion.get("anclajes_libres")
        partes = []
        if estacion.get("operativa") is False:
            partes.append("Fuera de servicio")
        if bicis is not None:
            partes.append(f"{bicis} bicis")
        if anclajes is not None:
            partes.append(f"{anclajes} anclajes libres")
        detalle = " · ".join(partes) or "Sin dato de bicis ahora"
        candidatos.append(_candidato(
            "bizi", estacion.get("nombre") or "", lat_e, lon_e,
            distancia, [], detalle, estacion.get("id"),
            bicis=bicis, anclajes_libres=anclajes,
            operativa=estacion.get("operativa")))
    return candidatos


# Tranvía: la API del Ayuntamiento, caché 30 s (minutos)
# (urbanos_zaragoza aún no lo trae; si lo trae, se puede cambiar
# _descargar_tranvia por su payload sin tocar el resto).
_cache_tranvia = {"cuando": 0.0, "paradas": None}
_candado_tranvia = threading.Lock()


def _descargar_tranvia():
    """Paradas de tranvía del Ayuntamiento (costura de tests)."""
    return urbanos._get("/parada-tranvia.json",
                        {"rows": 500, "start": 0,
                         "srsname": "wgs84"})


def _paradas_tranvia():
    with _candado_tranvia:
        if _cache_tranvia["paradas"] is not None and \
                _monotonico() - _cache_tranvia["cuando"] < TTL_TRANVIA:
            return _cache_tranvia["paradas"]
        datos = _descargar_tranvia()
        paradas = []
        for cruda in urbanos._resultados(datos):
            if not isinstance(cruda, dict) or not cruda.get("id"):
                continue
            parada = urbanos._normalizar_poste(cruda)
            parada["lineas"] = ["L1"]  # tranvía: línea pública L1
            destinos = []
            for destino in cruda.get("destinos") or []:
                if not isinstance(destino, dict):
                    continue
                destinos.append({
                    "linea": str(destino.get("linea") or "").strip(),
                    "primero": urbanos._minutos(
                        destino.get("primero")
                        if "primero" in destino
                        else destino.get("minutos")),
                    "segundo": urbanos._minutos(
                        destino.get("segundo")),
                })
            parada["destinos"] = destinos
            paradas.append(parada)
        if not paradas:
            raise _FuenteSinDato("tranvía sin dato")
        _cache_tranvia["cuando"] = _monotonico()
        _cache_tranvia["paradas"] = paradas
        return paradas


def _candidatos_tranvia(lat, lon, radio_m):
    candidatos = []
    for parada in _paradas_tranvia():
        dentro = _dentro(lat, lon, parada.get("lat"),
                         parada.get("lon"), radio_m)
        if dentro is None:
            continue
        distancia, lat_p, lon_p = dentro
        detalle = (_texto_tiempos(parada.get("destinos"))
                   or "Parada de tranvía")
        candidatos.append(_candidato(
            "tranvia", parada.get("nombre") or "", lat_p, lon_p,
            distancia, parada.get("lineas"), detalle,
            parada.get("id"), numero=parada.get("numero")))
    return candidatos


# ------------------------------------------------------------------
# Cerca de un punto: mezcla de fuentes ordenada por distancia.
# ------------------------------------------------------------------
def buscar_cerca_de(lat, lon, nombre_lugar="Tu ubicación",
                    detalle_lugar="", radio_m=None, limite=30,
                    atribuciones_extra=()):
    """Transporte cerca de (lat, lon).

    Sin ``radio_m`` se empieza en 1500 m y se amplía a 3000/5000
    si hay menos de 5 resultados. Con ``radio_m`` se respeta.
    """
    radio_busqueda = radio_m if radio_m is not None else RADIO_MAX
    # Se resuelven aquí dentro para que los tests puedan simular
    # cada fuente con monkeypatch sobre el módulo.
    fuentes = [
        ("tpa_tren", ("tpa", "tren"), _candidatos_tpa_tren),
        ("urbano", ("urbano",), _candidatos_urbanos),
        ("tranvia", ("tranvia",), _candidatos_tranvia),
        ("bizi", ("bizi",), _candidatos_bizi),
    ]
    # La fuente TPA/tren necesita el contexto de la app Flask
    # (llama a la vista de paradas); se captura y se empuja en
    # su hilo. Sin contexto (tests de módulo) va tal cual.
    try:
        from flask import current_app
        app_flask = current_app._get_current_object()
    except Exception:
        app_flask = None

    def _con_contexto(funcion):
        if app_flask is None:
            return funcion(lat, lon, radio_busqueda)
        with app_flask.app_context():
            return funcion(lat, lon, radio_busqueda)

    candidatos = []
    fuentes_sin_dato = []
    ejecutor = ThreadPoolExecutor(max_workers=len(fuentes))
    futuros = [(clave, nombres,
                ejecutor.submit(_con_contexto, funcion))
               for clave, nombres, funcion in fuentes]
    ejecutor.shutdown(wait=False)
    limite_global = _monotonico() + ESPERA_GLOBAL
    for clave, nombres, futuro in futuros:
        try:
            espera = min(ESPERA_FUENTE.get(clave, 10),
                         max(0.0, limite_global - _monotonico()))
            candidatos.extend(futuro.result(timeout=espera))
        except Exception:
            # Incluye el timeout de espera: la fuente sigue en
            # segundo plano calentando su caché.
            fuentes_sin_dato.extend(nombres)
    candidatos.sort(key=lambda c: c["distancia_m"])

    if radio_m is not None:
        radio_usado = radio_m
    else:
        radio_usado = RADIO_MAX
        for radio in (RADIO_POR_DEFECTO, 3000, RADIO_MAX):
            dentro = sum(1 for c in candidatos
                         if c["distancia_m"] <= radio)
            if dentro >= MINIMO_PARA_NO_AMPLIAR:
                radio_usado = radio
                break

    dentro = [c for c in candidatos
              if c["distancia_m"] <= radio_usado]
    resultados = []
    por_modo = {}
    for candidato in dentro:
        modo = candidato["modo"]
        if por_modo.get(modo, 0) >= TOPES_POR_MODO.get(modo, 10):
            continue
        por_modo[modo] = por_modo.get(modo, 0) + 1
        resultados.append(candidato)
        if len(resultados) >= limite:
            break

    _enriquecer_tiempos_urbanos(resultados, fuentes_sin_dato)

    atribuciones = list(atribuciones_extra)
    if any(r["modo"] in ("urbano", "tranvia", "bizi")
           for r in resultados):
        atribuciones.append(urbanos.ATRIBUCION)
    if any(r["modo"] == "tren" for r in resultados):
        atribuciones.append(cercanias.ATRIBUCION)
    atribuciones = list(dict.fromkeys(atribuciones))

    lugar = {"nombre": nombre_lugar, "lat": lat, "lon": lon}
    if detalle_lugar:
        lugar["detalle"] = detalle_lugar
    return {
        "lugar": lugar,
        "radio_m": radio_usado,
        "resultados": resultados,
        "total": len(dentro),
        "atribuciones": atribuciones,
        "fuentes_sin_dato": fuentes_sin_dato,
    }


def payload_cerca_de(direccion=None, lat=None, lon=None, nombre=None,
                     radio_m=None, limite=None):
    """Valida los parámetros de la query y busca cerca del lugar.

    Todo llega como texto de la query (o None). ``nombre`` es el
    nombre del lugar elegido en las sugerencias, para enseñarlo
    tal cual junto a su lat/lon.
    """
    radio = None
    if radio_m not in (None, ""):
        try:
            radio = float(radio_m)
        except (TypeError, ValueError):
            raise ErrorBuscador("radio_m no válido", 400)
        if radio <= 0:
            raise ErrorBuscador("radio_m debe ser positivo", 400)
        radio = int(max(100, min(RADIO_MAX, radio)))
    limite_int = 30
    if limite not in (None, ""):
        try:
            limite_int = int(limite)
        except (TypeError, ValueError):
            raise ErrorBuscador("limite no válido", 400)
        if limite_int < 1:
            raise ErrorBuscador("limite debe ser 1 o más", 400)
        limite_int = min(50, limite_int)

    tiene_lat = lat not in (None, "")
    tiene_lon = lon not in (None, "")
    if tiene_lat or tiene_lon:
        if not (tiene_lat and tiene_lon):
            raise ErrorBuscador(
                "Indica lat= y lon= juntos, o direccion=", 400)
        try:
            lat_f, lon_f = float(lat), float(lon)
        except (TypeError, ValueError):
            raise ErrorBuscador("lat/lon no válidos", 400)
        if not (-90 <= lat_f <= 90 and -180 <= lon_f <= 180):
            raise ErrorBuscador("lat/lon fuera de rango", 400)
        nombre_lugar = (str(nombre or "").strip()
                        or "Tu ubicación")[:120]
        return buscar_cerca_de(lat_f, lon_f, nombre_lugar,
                               radio_m=radio, limite=limite_int)
    if direccion and str(direccion).strip():
        lugar = geocodificar(direccion)
        return buscar_cerca_de(
            lugar["lat"], lugar["lon"], lugar["nombre"],
            detalle_lugar=lugar.get("detalle", ""),
            radio_m=radio, limite=limite_int,
            atribuciones_extra=(ATRIBUCION_OSM,))
    raise ErrorBuscador(
        "Indica direccion= (dirección o lugar con nombre) "
        "o lat= y lon= (ubicación actual o sugerencia elegida).",
        400)
