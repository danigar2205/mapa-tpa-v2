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

import copy
import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests

from . import cercanias as cercanias
from . import urbanos_zaragoza as urbanos

from pathlib import Path as _Path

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
# Presupuesto alineado con la app (corta cerca-de a 12 s): antes
# tpa_tren esperaba 18 s y el global 20 s, así que la respuesta
# llegaba siempre tarde y la app decía «Sin conexión» aunque el
# favorito cargara (2026-12-30). Mejor parcial rotulado a tiempo
# (fuentes_sin_dato) que completo cuando ya nadie escucha.
ESPERA_FUENTE = {"tpa_tren": 5, "urbano": 5, "tranvia": 5,
                 "bizi": 5}
ESPERA_TIEMPOS_URBANOS = 1.5
ESPERA_GLOBAL = 6.5
# Caché corta por zona (~11 m): el GPS se mueve unos metros y
# cada lectura repetía las cuatro fuentes. Completa 60 s;
# parcial solo 5 s para no esconder la recuperación de una fuente.
TTL_CERCA_DE = 60
TTL_CERCA_DE_PARCIAL = 5
_cache_cerca_de = {}
_candados_cerca_de = {}
_bloqueo_candados_cerca_de = threading.Lock()
# Nominatim va en serie (1 petición/segundo con candado): teclear
# genera varias consultas y las últimas esperaban en cola detrás
# de las anteriores (medido 2026-12-29: «Puerto Venecia» 20 s y
# vacío, «Hospital Miguel Servet» 14,6 s; la app corta a los 8 s).
# Las sugerencias tienen presupuesto propio: cola corta, timeout
# HTTP corto y, si la cola está ocupada, respuesta parcial vacía
# al momento para que la app reintente con el texto ya completo
# en vez de quedarse esperando a consultas ya superadas.
TIMEOUT_NOMINATIM = 6
TIMEOUT_NOMINATIM_SUGERENCIAS = 3
ESPERA_COLA_SUGERENCIAS = 1.2
# Un fallo de Nominatim se recuerda un momento: repetir la misma
# consulta al instante solo alarga la cola para los demás.
TTL_FALLO_NOMINATIM = 30
# Planificador (origen/destino por lugar): solo valen paradas
# TPA y estaciones de tren, y la más cercana puede estar lejos
# (Puerto Venecia: la primera planificable está a 2,9 km, fuera
# del radio de 1500/5000 de /cerca-de). Radio amplio y solo esa
# fuente: sin urbano/tranvía/Bizi ni tiempos municipales.
RADIO_PLANIFICADOR = 20000
CAPITALES = {
    "zaragoza": (41.6488, -0.8891, "-0.97,41.70,-0.81,41.60"),
    "huesca": (42.1401, -0.4087, "-0.49,42.19,-0.33,42.09"),
    "teruel": (40.3456, -1.1065, "-1.19,40.40,-1.02,40.30"),
}
TIPOS_OSM_ES = {
    "square": "plaza", "hospital": "hospital", "station": "estación",
    "school": "centro educativo", "university": "universidad",
    "park": "parque",
    "residential": "calle", "house": "dirección",
    "suburb": "barrio", "neighbourhood": "barrio",
}
# Nodos menores del mismo sitio (el parking bajo la Plaza España,
# la parada de taxi del hospital, el poste...): no son el lugar
# buscado y van detrás del sitio principal aunque estén más
# cerca del centro o de la ubicación. Si la consulta pide eso
# («parking Plaza España»), deja de ser auxiliar.
TIPOS_AUXILIARES = {
    "parking", "bicycle_parking", "motorcycle_parking", "taxi",
    "bus_stop", "tram_stop", "platform", "stop_position",
    "entrance", "board", "information", "atm", "fuel",
    "charging_station", "toilets", "bench", "waste_basket",
    "post_box", "telephone", "vending_machine", "recycling",
}
_PALABRAS_AUXILIAR_EN_CONSULTA = {
    "parking": ("parking", "aparcamiento", "garaje"),
    "bicycle_parking": ("aparcabicis", "aparcamiento"),
    "taxi": ("taxi",),
    "bus_stop": ("parada", "poste", "bus"),
    "tram_stop": ("parada", "tranvia"),
    "fuel": ("gasolinera",),
    "atm": ("cajero",),
    "charging_station": ("cargador", "carga"),
}


class ErrorBuscador(Exception):
    """Error con código HTTP para la ruta (400/404/502)."""

    def __init__(self, mensaje, codigo_http=400):
        super().__init__(mensaje)
        self.mensaje = mensaje
        self.codigo_http = codigo_http


class _FuenteSinDato(Exception):
    """Una fuente de transporte no responde: se sigue sin ella."""


class _ColaNominatimOcupada(Exception):
    """La cola serie de Nominatim no se ha liberado a tiempo.

    Solo para sugerencias: se devuelve una respuesta parcial
    vacía y la app reintenta, en vez de encolar otra consulta
    detrás de las que el tecleo ya ha superado.
    """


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


def _peticion_http(url, params, cabeceras, timeout=TIMEOUT_NOMINATIM):
    """GET JSON (costura para los tests, que no tocan la red)."""
    respuesta = requests.get(url, params=params, headers=cabeceras,
                             timeout=timeout)
    respuesta.raise_for_status()
    return respuesta.json()


def _clave_nominatim(params):
    """Clave de caché con el texto normalizado.

    «Puerto Venecia», «puerto  venecia» y « puerto venecia » son
    la misma consulta: una sola entrada y una sola petición.
    """
    normalizados = dict(params)
    if "q" in normalizados:
        normalizados["q"] = " ".join(
            str(normalizados["q"]).casefold().split())
    return tuple(sorted(normalizados.items()))


def _de_cache_nominatim(clave):
    """(hay, datos) de la caché sin tocar el candado serie.

    Antes la caché se miraba dentro del candado: hasta una
    respuesta ya guardada esperaba detrás de la petición en
    curso. Datos None = fallo reciente recordado (TTL corto).
    """
    entrada = _cache_nominatim.get(clave)
    if not entrada:
        return False, None
    edad = _monotonico() - entrada[0]
    if entrada[1] is None:
        return (edad < TTL_FALLO_NOMINATIM), None
    return (edad < TTL_NOMINATIM), entrada[1]


def _nominatim(params, timeout_http=TIMEOUT_NOMINATIM,
               espera_cola=None):
    """Consulta a Nominatim cacheada 24 h y a 1 petición/segundo.

    El candado se mantiene durante la espera y la petición: dos
    hilos nunca preguntan a la vez ni más rápido de 1/segundo.
    Con ``espera_cola`` (sugerencias al teclear) no se encola sin
    límite: si el candado no se libera en ese tiempo se levanta
    _ColaNominatimOcupada y quien llama devuelve parcial vacío.
    """
    global _ultima_peticion_nominatim
    clave = _clave_nominatim(params)
    hay, datos = _de_cache_nominatim(clave)
    if hay:
        if datos is None:
            raise ErrorBuscador(
                "El buscador de lugares no responde ahora; "
                "prueba otra vez en un momento.", 502)
        return datos
    if espera_cola is None:
        _candado_nominatim.acquire()
    elif not _candado_nominatim.acquire(timeout=espera_cola):
        raise _ColaNominatimOcupada()
    try:
        # Otro hilo pudo resolverla mientras esperábamos cola.
        hay, datos = _de_cache_nominatim(clave)
        if hay:
            if datos is None:
                raise ErrorBuscador(
                    "El buscador de lugares no responde ahora; "
                    "prueba otra vez en un momento.", 502)
            return datos
        espera = _ultima_peticion_nominatim + 1.0 - _monotonico()
        if espera > 0:
            _dormir(espera)
        # Cuenta desde el inicio de la petición, falle o no.
        _ultima_peticion_nominatim = _monotonico()
        try:
            datos = _peticion_http(
                NOMINATIM_URL, params,
                {"User-Agent": USER_AGENT,
                 "Accept": "application/json"},
                timeout=timeout_http)
        except Exception:
            if len(_cache_nominatim) >= 512:
                _cache_nominatim.clear()
            _cache_nominatim[clave] = (_monotonico(), None)
            raise ErrorBuscador(
                "El buscador de lugares no responde ahora; "
                "prueba otra vez en un momento.", 502)
        if not isinstance(datos, list):
            _cache_nominatim[clave] = (_monotonico(), None)
            raise ErrorBuscador(
                "El buscador de lugares no responde ahora; "
                "prueba otra vez en un momento.", 502)
        if len(_cache_nominatim) >= 512:
            _cache_nominatim.clear()
        _cache_nominatim[clave] = (_monotonico(), datos)
        return datos
    finally:
        _candado_nominatim.release()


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


def _sin_tildes(texto):
    import unicodedata
    texto = unicodedata.normalize(
        "NFKD", str(texto or "").casefold())
    return "".join(c for c in texto
                   if not unicodedata.combining(c))


def _coords(item):
    try:
        return float(item["lat"]), float(item["lon"])
    except (KeyError, TypeError, ValueError):
        return None


def _capital_en_consulta(texto):
    palabras = [w for w in re.split(
        r"[^a-z0-9]+", _sin_tildes(texto)) if w]
    capital = next((w for w in reversed(palabras)
                    if w in CAPITALES and len(palabras) > 1), None)
    if not capital:
        return None, texto
    sin_capital = " ".join(
        w for w in str(texto).split()
        if _sin_tildes(w).strip(".,;") != capital).strip()
    return capital, sin_capital or texto


def _es_auxiliar(tipo, consulta=""):
    """True si el tipo OSM es un nodo menor del sitio buscado.

    «Plaza España Zaragoza» devolvía primero el parking
    subterráneo (amenity/parking) por estar unos metros más
    cerca del centro que la plaza: el auxiliar va detrás del
    sitio principal, antes de mirar la distancia. Si la
    consulta nombra el auxiliar, no se demota.
    """
    tipo = str(tipo or "")
    if tipo not in TIPOS_AUXILIARES:
        return False
    palabras = set(re.split(r"[^a-z0-9]+", _sin_tildes(consulta)))
    pedidas = _PALABRAS_AUXILIAR_EN_CONSULTA.get(tipo, ())
    return not any(p in palabras for p in pedidas)


def _variantes_consulta(texto):
    """Variantes con/sin «de» tras plaza/calle/avenida...

    Nominatim casa «Plaza España» en Zaragoza solo con el
    parking; la plaza central consta como «Plaza de España»
    (highway/pedestrian). Sin la variante, el sitio principal
    ni siquiera entra en los resultados.
    """
    palabras = str(texto or "").split()
    if len(palabras) < 2:
        return [texto]
    primera = _sin_tildes(palabras[0]).strip(".,;")
    segunda = _sin_tildes(palabras[1]).strip(".,;")
    genericas = {"plaza", "calle", "avenida", "paseo", "glorieta",
                 "camino", "parque", "ronda", "travesia"}
    if primera not in genericas:
        return [texto]
    if segunda in ("de", "del"):
        return [texto, " ".join([palabras[0]] + palabras[2:])]
    if segunda in ("la", "el", "los", "las"):
        return [texto]
    return [texto, " ".join([palabras[0], "de"] + palabras[1:])]


def _consultas_capital(sin_capital, capital, limite):
    """Consultas acotadas a la capital, con variantes de nombre."""
    return [{
        "q": variante, "format": "jsonv2", "limit": limite,
        "countrycodes": "es",
        "viewbox": CAPITALES[capital][2], "bounded": 1,
        "addressdetails": 1, "accept-language": "es"}
        for variante in _variantes_consulta(sin_capital)]


def _hay_principal_en_capital(datos, capital, consulta=""):
    """¿Ya hay un sitio principal de la capital en los datos?

    Si lo hay, no hace falta la consulta general sin acotar
    (otra vuelta a la cola serie de Nominatim): con ella solo
    entrarían homónimos de pueblos de la provincia.
    """
    for item in datos or []:
        if not isinstance(item, dict):
            continue
        direccion = item.get("address") or {}
        ciudad = _sin_tildes(direccion.get("city")
                             or direccion.get("town")
                             or direccion.get("village")
                             or direccion.get("municipality") or "")
        if ciudad == capital and not _es_auxiliar(
                item.get("type"), consulta):
            return True
    return False


def _orden_capital(item, capital, consulta=""):
    if not capital:
        return (0, 0, 0, 0)
    coords = _coords(item) if isinstance(item, dict) else None
    if coords is None:
        return (9, 9, 9, 10 ** 9)
    direccion = item.get("address") or {}
    ciudad = _sin_tildes(direccion.get("city")
                         or direccion.get("town")
                         or direccion.get("village")
                         or direccion.get("municipality") or "")
    suburbio = str(direccion.get("suburb")
                   or direccion.get("city_district")
                   or direccion.get("borough") or "").strip()
    centro = CAPITALES[capital]
    distancia = _distancia_m(centro[0], centro[1], coords[0], coords[1])
    # San Juan de Mozarrifar consta como ciudad Zaragoza en OSM:
    # es distrito rural, no el centro que pide «... Zaragoza».
    rural = 1 if suburbio and distancia > 6000 else 0
    # El auxiliar (parking, taxi, poste) detrás del sitio
    # principal, antes de comparar distancias.
    auxiliar = 1 if _es_auxiliar(item.get("type"), consulta) else 0
    return (0 if ciudad == capital else 1, rural, auxiliar,
            int(distancia))


# Sitios de transporte que la gente busca como lugar y que
# Nominatim ordena mal («Zaragoza intermodal» devolvía una
# peluquería llamada Intermodal 42 antes que la estación) o
# tarda en resolver. Coordenadas de las propias paradas del
# servidor; respuesta inmediata sin tocar la cola de Nominatim.
LUGARES_CONOCIDOS = [
    (("intermodal",), "Zaragoza. Estación Intermodal",
     "Estación de autobuses y trenes Delicias, Zaragoza",
     41.659593, -0.910664),
    (("delicias",), "Zaragoza Delicias",
     "Estación de tren y autobuses, Zaragoza",
     41.6586576, -0.9112693),
]


def _lugares_conocidos(texto, punto=None):
    palabras = [w for w in re.split(r"[^a-z0-9]+", _sin_tildes(texto)) if w]
    salida = []
    for claves, nombre, detalle, lat, lon in LUGARES_CONOCIDOS:
        if not all(c in palabras for c in claves):
            continue
        if claves == ("delicias",) and "zaragoza" not in palabras and len(palabras) > 1:
            continue
        lugar = {"nombre": nombre, "detalle": detalle, "lat": lat,
                 "lon": lon, "tipo": "station", "clase": "railway",
                 "id": None, "tipo_es": "estación"}
        if punto is not None:
            lugar["distancia_m"] = int(round(_distancia_m(punto[0], punto[1], lat, lon)))
        salida.append(lugar)
    return salida

_LOCALIDADES_PROPIAS = None


def _localidades_propias():
    """Pueblos con parada, del índice guardado: buscar «nuez»
    no debe depender de la cola de Nominatim ni de que el
    servidor esté caliente (2026-12-31)."""
    global _LOCALIDADES_PROPIAS
    if _LOCALIDADES_PROPIAS is not None:
        return _LOCALIDADES_PROPIAS
    salida = {}
    try:
        paradas = __import__("json").loads((
            _Path(__file__).resolve().parent.parent
            / "data" / "indice_cercania.json"
        ).read_text(encoding="utf-8"))["paradas"]
        for parada in paradas:
            loc = str(parada.get("localidad") or "").strip()
            if not loc or loc in salida:
                continue
            try:
                lat, lon = float(parada["lat"]), float(parada["lon"])
            except (KeyError, TypeError, ValueError):
                continue
            salida[loc] = (lat, lon, str(parada.get("name") or ""))
    except Exception:
        salida = {}
    _LOCALIDADES_PROPIAS = salida
    return salida


def _pueblos_propios(texto, punto=None):
    palabras = [w for w in re.split(r"[^a-z0-9]+",
                _sin_tildes(texto)) if w]
    if not palabras:
        return []
    salida = []
    for loc, (lat, lon, parada) in _localidades_propias().items():
        loc_norm = _sin_tildes(loc)
        tokens_loc = [w for w in re.split(r"[^a-z0-9]+", loc_norm) if w]
        if not all(any(t.startswith(w) for t in tokens_loc)
                   for w in palabras):
            continue
        lugar = {"nombre": loc,
                 "detalle": "Pueblo · " + parada if parada else "Pueblo",
                 "lat": lat, "lon": lon, "tipo": "village",
                 "clase": "place", "id": None, "tipo_es": "pueblo"}
        if punto is not None:
            lugar["distancia_m"] = int(round(
                _distancia_m(punto[0], punto[1], lat, lon)))
        salida.append(lugar)
    salida.sort(key=lambda l: (len(l["nombre"]), l["nombre"]))
    return salida[:6]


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
    conocidos = _lugares_conocidos(texto)
    if conocidos:
        return {k: conocidos[0][k] for k in ("nombre", "detalle", "lat", "lon")}
    capital, sin_capital = _capital_en_consulta(texto)
    consultas = []
    if capital and sin_capital.casefold() != texto.casefold():
        consultas.extend(_consultas_capital(sin_capital, capital, 8))
    general = {
        "q": texto, "format": "jsonv2",
        "limit": 8,
        "countrycodes": "es", "viewbox": VIEWBOX_ARAGON,
        "bounded": 0, "addressdetails": 1,
        "accept-language": "es"}
    datos = []
    try:
        for params in consultas:
            try:
                datos.extend(_nominatim(params, espera_cola=2.0))
            except ErrorBuscador:
                pass
        # Con el sitio principal de la capital ya en mano, la
        # consulta general solo traería homónimos de la
        # provincia: se ahorra la vuelta a Nominatim.
        if not (capital and _hay_principal_en_capital(
                datos, capital, texto)):
            try:
                datos.extend(_nominatim(general, espera_cola=2.0))
            except ErrorBuscador:
                if not datos:
                    raise
    except _ColaNominatimOcupada:
        raise ErrorBuscador(
            "El buscador de lugares está ocupado un momento; "
            "prueba otra vez.", 502)
    if capital:
        datos = sorted(
            datos, key=lambda i: _orden_capital(i, capital, texto))
    else:
        # Sin capital: auxiliar y boundary administrativo detrás
        # del sitio/barrio habitado con el mismo nombre exacto.
        def _orden_geo(i):
            if not isinstance(i, dict):
                return (9, 9, 9)
            nombre_i, _ = _nombre_y_detalle(i)
            exacto = _sin_tildes(nombre_i) == _sin_tildes(texto)
            rango = {"suburb": 0, "neighbourhood": 0,
                     "administrative": 9}.get(i.get("type"), 5)
            return (1 if _es_auxiliar(i.get("type"), texto) else 0,
                    0 if exacto else 1,
                    rango if exacto else 5)
        datos = sorted(datos, key=_orden_geo)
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
    conocidos = _lugares_conocidos(texto, punto)
    if conocidos:
        return {"lugares": conocidos, "atribuciones": [ATRIBUCION_OSM]}
    # Pueblos propios solo de respaldo: como atajo tapaban
    # barrios (Santa Isabel) y sitios (hospital) que Nominatim
    # resuelve mejor; si Nominatim está ocupado/caído o no
    # devuelve nada, «nuez» sale de nuestros datos.
    pueblos = _pueblos_propios(texto, punto)
    capital_consulta, sin_capital = _capital_en_consulta(texto)
    consultas = []
    if capital_consulta and punto is None and \
            sin_capital.casefold() != texto.casefold():
        consultas.extend(_consultas_capital(
            sin_capital, capital_consulta, 12))
    general = {
        "q": texto, "format": "jsonv2", "limit": 12,
        "countrycodes": "es", "viewbox": viewbox,
        "bounded": bounded, "addressdetails": 1,
        "accept-language": "es"}
    try:
        datos = []
        for params in consultas:
            try:
                datos.extend(_nominatim(
                    params,
                    timeout_http=TIMEOUT_NOMINATIM_SUGERENCIAS,
                    espera_cola=ESPERA_COLA_SUGERENCIAS))
            except ErrorBuscador:
                pass
        # Con el sitio principal de la capital ya en mano, la
        # consulta general solo traería homónimos de la
        # provincia (y otra vuelta a la cola de Nominatim).
        if not (capital_consulta and punto is None
                and _hay_principal_en_capital(
                    datos, capital_consulta, texto)):
            try:
                datos.extend(_nominatim(
                    general,
                    timeout_http=TIMEOUT_NOMINATIM_SUGERENCIAS,
                    espera_cola=ESPERA_COLA_SUGERENCIAS))
            except ErrorBuscador:
                if not datos and not pueblos:
                    raise
    except _ColaNominatimOcupada:
        if pueblos:
            return {"lugares": pueblos,
                    "atribuciones": [ATRIBUCION_OSM]}
        # Parcial vacío y rápido: la app reintenta con el texto
        # ya completo en vez de esperar en la cola serie.
        return {"lugares": [], "parcial": True,
                "motivo": "El buscador de lugares está ocupado "
                          "un momento.",
                "atribuciones": [ATRIBUCION_OSM]}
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
        direccion = item.get("address") or {}
        ciudad = str(direccion.get("city")
                     or direccion.get("town")
                     or direccion.get("village")
                     or direccion.get("municipality")
                     or "").strip()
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
        lugar["_ciudad"] = ciudad
        lugar["_suburbio"] = str(
            direccion.get("suburb")
            or direccion.get("city_district")
            or direccion.get("borough") or "").strip()
        if lugar["tipo"] in TIPOS_OSM_ES:
            lugar["tipo_es"] = TIPOS_OSM_ES[lugar["tipo"]]
        elif lugar["tipo"] in ("pedestrian", "living_street") and \
                _sin_tildes(nombre).startswith("plaza"):
            # La Plaza de España central consta en OSM como
            # highway/pedestrian, no place/square: es la plaza.
            lugar["tipo_es"] = "plaza"
        lugares.append(lugar)
    # «Plaza España Zaragoza» daba primero la de Morata de Jalón:
    # Nominatim casa «Zaragoza» con la provincia. Si la consulta
    # nombra una capital, manda el lugar cuya ciudad es esa, no
    # el de un pueblo de su provincia. Y el mismo sitio repetido
    # como nodo menor (la parada de taxi del Hospital Miguel
    # Servet salía como el hospital) se queda con su mejor tipo.
    palabras = [w for w in re.split(
        r"[^a-z0-9]+", _sin_tildes(texto)) if w]
    capital = next((w for w in reversed(palabras)
                    if w in ("zaragoza", "huesca", "teruel")
                    and len(palabras) > 1), None)
    rango_tipo = {"hospital": 0, "square": 0, "station": 0,
                  "suburb": 0, "neighbourhood": 0, "locality": 1,
                  "city": 1, "town": 1, "village": 1,
                  "university": 1, "school": 1, "park": 2,
                  "pedestrian": 2, "living_street": 3,
                  "residential": 4, "tertiary": 4,
                  "administrative": 9,
                  "taxi": 9, "bus_stop": 9, "parking": 8,
                  "tram_stop": 9, "platform": 9, "board": 9}
    def _orden(lugar):
        ciudad_norm = _sin_tildes(lugar.get("_ciudad") or "")
        no_es_capital = bool(capital) and ciudad_norm != capital
        distancia_capital = 0
        rural = 0
        if capital:
            centro = CAPITALES[capital]
            distancia_capital = int(_distancia_m(
                centro[0], centro[1], lugar["lat"], lugar["lon"]))
            rural = 1 if lugar.get("_suburbio") and \
                distancia_capital > 6000 else 0
        # El auxiliar (parking bajo la plaza, taxi del hospital)
        # detrás del sitio principal, antes que la distancia:
        # estar unos metros más cerca no lo convierte en el lugar.
        auxiliar = 1 if _es_auxiliar(lugar["tipo"], texto) else 0
        # «Santa Isabel»: el boundary administrativo (centroide
        # en el campo) quedaba primero por estar unos metros
        # más cerca del usuario que el barrio habitado, y el
        # planificador no encontraba paradas junto a ese punto.
        # Con nombre exacto manda el tipo de lugar, no la
        # distancia.
        exacto = _sin_tildes(lugar["nombre"]) == _sin_tildes(texto)
        return (1 if no_es_capital else 0, rural, auxiliar,
                0 if exacto else 1,
                rango_tipo.get(lugar["tipo"], 5) if exacto else 5,
                lugar.get("distancia_m", 0) if punto
                else distancia_capital,
                rango_tipo.get(lugar["tipo"], 5))
    lugares.sort(key=_orden)
    vistos_nombre_ciudad = {}
    unicos = []
    for lugar in lugares:
        # «Plaza España» (parking) y «Plaza de España» (la plaza)
        # son el mismo sitio: la clave ignora de/del/la/el.
        nombre_clave = " ".join(
            w for w in re.split(r"[^a-z0-9]+",
                                _sin_tildes(lugar["nombre"]))
            if w and w not in ("de", "del", "la", "el", "los",
                               "las"))
        clave = (nombre_clave,
                 _sin_tildes(lugar.get("_ciudad") or ""))
        anteriores = vistos_nombre_ciudad.get(clave, [])
        # Solo es el mismo sitio si además está al lado: Plaza
        # España centro y Plaza España de San Juan constan ambas
        # como ciudad Zaragoza, pero son sitios distintos.
        anterior = next((a for a in anteriores
                         if _distancia_m(a["lat"], a["lon"],
                                         lugar["lat"], lugar["lon"])
                         <= (5000 if "administrative" in
                             (a["tipo"], lugar["tipo"]) else 500)),
                        None)
        if anterior is not None and clave[1]:
            # Mismo sitio: se queda el tipo principal
            # (hospital/plaza) frente al nodo menor (taxi).
            if rango_tipo.get(lugar["tipo"], 5) < \
                    rango_tipo.get(anterior["tipo"], 5):
                unicos[unicos.index(anterior)] = lugar
                anteriores[anteriores.index(anterior)] = lugar
            continue
        vistos_nombre_ciudad.setdefault(clave, []).append(lugar)
        unicos.append(lugar)
    for lugar in unicos:
        lugar.pop("_ciudad", None)
        lugar.pop("_suburbio", None)
    return {"lugares": unicos[:6],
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


def _candidatos_tpa_tren(lat, lon, radio_m, limite=50):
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
                          "limite": str(limite),
                          "sin_esperar": "1"}):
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
    payload = urbanos.payload_urbanos(esperar=False)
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


def _enriquecer_tiempos_urbanos(resultados, fuentes_sin_dato,
                                presupuesto_s=None):
    """Tiempos solo para los 3 postes urbanos más cercanos.

    En paralelo y con presupuesto de espera: un poste cuyo tiempo
    no llega se queda «Sin dato de tiempos ahora», sin bloquear
    la respuesta decenas de segundos.
    """
    urbanos_todos = [r for r in resultados
                     if r["modo"] == "urbano"]
    cercanos = [r for r in urbanos_todos
                if re.fullmatch(r"(tuzsa|rural)-[A-Za-z0-9_-]{1,12}",
                                 str(r.get("id") or ""))][:3]
    # Los demás postes no quedan con el detalle vacío (parecía
    # que no hubiera dato): se dice que sus minutos se consultan
    # en su parada, sin afirmar que no venga autobús.
    for poste in urbanos_todos:
        if poste not in cercanos and not poste.get("detalle"):
            poste["detalle"] = "Minutos en su parada"
    if not cercanos:
        return
    ejecutor = ThreadPoolExecutor(max_workers=len(cercanos))
    futuros = {ejecutor.submit(urbanos.payload_tiempos, poste["id"]):
               poste for poste in cercanos}
    ejecutor.shutdown(wait=False)
    espera = (ESPERA_TIEMPOS_URBANOS if presupuesto_s is None
              else max(0.0, min(ESPERA_TIEMPOS_URBANOS,
                                presupuesto_s)))
    limite_espera = _monotonico() + espera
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
    payload = urbanos.payload_bizi(esperar=False)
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
            partes.append(urbanos.texto_bicis(bicis))
        if anclajes is not None:
            partes.append(urbanos.texto_anclajes(anclajes))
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
    payload = urbanos.payload_tranvia(esperar=False)
    if not payload.get("disponible"):
        raise _FuenteSinDato("tranvía sin dato")
    candidatos = []
    for parada in payload.get("paradas") or []:
        dentro = _dentro(lat, lon, parada.get("lat"),
                         parada.get("lon"), radio_m)
        if dentro is None:
            continue
        distancia, lat_p, lon_p = dentro
        detalle = (_texto_tiempos(parada.get("destinos") or parada.get("tiempos"))
                   or "Parada de tranvía")
        candidatos.append(_candidato(
            "tranvia", parada.get("nombre") or "", lat_p, lon_p,
            distancia, parada.get("lineas"), detalle,
            parada.get("id"), numero=parada.get("numero")))
    return candidatos


# ------------------------------------------------------------------
# Cerca de un punto: mezcla de fuentes ordenada por distancia.
# ------------------------------------------------------------------
def candidatos_todos_modos(lat, lon, radio_m=1500, presupuesto_s=7):
    """Accesos de todos los modos cerca de un punto, para alternativas.

    Paralelo y con presupuesto corto; minutos urbanos solo en los
    tres postes más cercanos (las paradas de subida candidatas
    del planificador). Una fuente caída se anota, no tumba
    el resto ni se inventa su dato.
    """
    try:
        from flask import current_app
        app_flask = current_app._get_current_object()
    except Exception:
        app_flask = None
    fuentes = [
        ("tpa_tren", ("tpa", "tren"), _candidatos_tpa_tren),
        ("urbano", ("urbano",), _candidatos_urbanos),
        ("tranvia", ("tranvia",), _candidatos_tranvia),
        ("bizi", ("bizi",), _candidatos_bizi),
    ]
    def ejecutar(funcion):
        if app_flask is None:
            return funcion(lat, lon, radio_m)
        with app_flask.app_context():
            return funcion(lat, lon, radio_m)
    candidatos, sin_dato = [], []
    ejecutor = ThreadPoolExecutor(max_workers=len(fuentes))
    futuros = [(nombres, ejecutor.submit(ejecutar, funcion))
               for _clave, nombres, funcion in fuentes]
    ejecutor.shutdown(wait=False)
    limite = _monotonico() + max(0.5, presupuesto_s * 0.65)
    for nombres, futuro in futuros:
        try:
            candidatos.extend(futuro.result(
                timeout=max(0.0, limite - _monotonico())))
        except Exception:
            sin_dato.extend(nombres)
    candidatos.sort(key=lambda c: c["distancia_m"])
    topes = {"tpa": 8, "tren": 4, "urbano": 8,
             "tranvia": 4, "bizi": 8}
    por_modo, salida = {}, []
    for candidato in candidatos:
        modo = candidato["modo"]
        if por_modo.get(modo, 0) >= topes.get(modo, 6):
            continue
        por_modo[modo] = por_modo.get(modo, 0) + 1
        salida.append(candidato)
    # Minutos reales solo en los tres postes urbanos más
    # cercanos, en paralelo.
    postes = [c for c in salida if c["modo"] == "urbano"
              and re.fullmatch(r"(tuzsa|rural)-[A-Za-z0-9_-]{1,12}",
                               str(c.get("id") or ""))][:3]
    if postes:
        ejecutor = ThreadPoolExecutor(max_workers=len(postes))
        futuros = {ejecutor.submit(urbanos.payload_tiempos, p["id"]): p
                   for p in postes}
        ejecutor.shutdown(wait=False)
        limite = _monotonico() + max(0.3, presupuesto_s * 0.35)
        for futuro, poste in futuros.items():
            try:
                payload = futuro.result(
                    timeout=max(0.0, limite - _monotonico()))
            except Exception:
                payload = {"disponible": False}
            if payload.get("disponible"):
                poste["detalle"] = (
                    _texto_tiempos(payload.get("destinos"))
                    or "Sin tiempos en este momento")
            elif not poste.get("detalle"):
                poste["detalle"] = "Sin dato de tiempos ahora"
    return salida, list(dict.fromkeys(sin_dato))


def buscar_cerca_de(lat, lon, nombre_lugar="Tu ubicación",
                    detalle_lugar="", radio_m=None, limite=30,
                    atribuciones_extra=(), solo_planificador=False):
    """Cerca de un punto, con caché por zona y single-flight.

    Sin esto cada reintento de la app (cada 6 s) lanzaba otra
    vez las cuatro fuentes en paralelo y las copias se robaban
    la CPU gratuita: la respuesta tardaba 19 s en producción y
    la app ya había cortado. La clave redondea a ~11 m; el
    nombre/coordenadas del lugar se reponen en cada respuesta.
    """
    clave = (round(float(lat), 4), round(float(lon), 4), radio_m,
             limite, bool(solo_planificador),
             tuple(atribuciones_extra))
    entrada = _cache_cerca_de.get(clave)
    if entrada is not None and _monotonico() - entrada[0] < entrada[2]:
        payload = copy.deepcopy(entrada[1])
        payload["lugar"] = {"nombre": nombre_lugar, "lat": lat,
                            "lon": lon}
        if detalle_lugar:
            payload["lugar"]["detalle"] = detalle_lugar
        return payload
    with _bloqueo_candados_cerca_de:
        candado = _candados_cerca_de.setdefault(clave, threading.Lock())
    if not candado.acquire(blocking=False):
        # Reintentos de la app no encolan hilos de gunicorn tras
        # una búsqueda en curso: copia anterior si la hay o 503
        # inmediato para que reintente, sin tumbar el servidor.
        entrada = _cache_cerca_de.get(clave)
        if entrada is not None:
            payload = copy.deepcopy(entrada[1])
            payload["lugar"] = {"nombre": nombre_lugar, "lat": lat,
                                "lon": lon}
            if detalle_lugar:
                payload["lugar"]["detalle"] = detalle_lugar
            return payload
        raise ErrorBuscador(
            "Está tardando más de lo normal. Inténtalo otra vez.", 503)
    try:
        entrada = _cache_cerca_de.get(clave)
        if entrada is not None and _monotonico() - entrada[0] < entrada[2]:
            payload = copy.deepcopy(entrada[1])
            payload["lugar"] = {"nombre": nombre_lugar, "lat": lat,
                                "lon": lon}
            if detalle_lugar:
                payload["lugar"]["detalle"] = detalle_lugar
            return payload
        payload = _buscar_cerca_de_sin_cache(
            lat, lon, nombre_lugar, detalle_lugar, radio_m, limite,
            atribuciones_extra, solo_planificador)
        ttl = (TTL_CERCA_DE_PARCIAL if payload.get("fuentes_sin_dato")
               else TTL_CERCA_DE)
        if len(_cache_cerca_de) >= 128:
            _cache_cerca_de.clear()
        _cache_cerca_de[clave] = (_monotonico(),
                                  copy.deepcopy(payload), ttl)
        return payload
    finally:
        candado.release()


def _buscar_cerca_de_sin_cache(lat, lon, nombre_lugar="Tu ubicación",
                    detalle_lugar="", radio_m=None, limite=30,
                    atribuciones_extra=(), solo_planificador=False):
    """Transporte cerca de (lat, lon).

    Sin ``radio_m`` se empieza en 1500 m y se amplía a 3000/5000
    si hay menos de 5 resultados. Con ``radio_m`` se respeta.
    Con ``solo_planificador`` solo se pregunta a la fuente
    TPA/tren (lo único que el planificador acepta como origen o
    destino) y el radio por defecto es RADIO_PLANIFICADOR, sin
    recortar a 1500/3000/5000: la parada planificable más
    cercana a un lugar de Zaragoza puede estar a varios km y
    hay que devolverla con su distancia, no esconderla.
    """
    if solo_planificador:
        radio_busqueda = (radio_m if radio_m is not None
                          else RADIO_PLANIFICADOR)
    else:
        radio_busqueda = radio_m if radio_m is not None else RADIO_MAX
    # Se resuelven aquí dentro para que los tests puedan simular
    # cada fuente con monkeypatch sobre el módulo.
    fuentes = [
        ("tpa_tren", ("tpa", "tren"), _candidatos_tpa_tren),
        ("urbano", ("urbano",), _candidatos_urbanos),
        ("tranvia", ("tranvia",), _candidatos_tranvia),
        ("bizi", ("bizi",), _candidatos_bizi),
    ]
    if solo_planificador:
        fuentes = fuentes[:1]
    # La fuente TPA/tren necesita el contexto de la app Flask
    # (llama a la vista de paradas); se captura y se empuja en
    # su hilo. Sin contexto (tests de módulo) va tal cual.
    try:
        from flask import current_app
        app_flask = current_app._get_current_object()
    except Exception:
        app_flask = None

    def _con_contexto(funcion):
        # En modo planificador solo hacen falta las más cercanas:
        # pedir 50 a /paradas?cerca= con radio de 20 km en frío
        # tardó 18 s medidos; con el doble del límite basta y
        # sobra (la búsqueda ya ordena por distancia).
        if solo_planificador and funcion is _candidatos_tpa_tren:
            limite_fuente = max(12, min(50, limite * 2))
            if app_flask is None:
                return funcion(lat, lon, radio_busqueda,
                               limite_fuente)
            with app_flask.app_context():
                return funcion(lat, lon, radio_busqueda,
                               limite_fuente)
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
    inicio = _monotonico()
    limite_global = inicio + ESPERA_GLOBAL
    for clave, nombres, futuro in futuros:
        try:
            # Planificador: responder antes con fuentes_sin_dato
            # deja que caiga a su respaldo en vez de quedarse
            # esperando en silencio.
            tope = (7.5 if solo_planificador
                    else ESPERA_FUENTE.get(clave, 5))
            # Reservar el enriquecimiento de tiempos urbanos
            # dentro del presupuesto global, no sumarlo después.
            reserva = 0 if solo_planificador else ESPERA_TIEMPOS_URBANOS
            espera = min(tope, max(0.0, limite_global - reserva
                                   - _monotonico()))
            candidatos.extend(futuro.result(timeout=espera))
        except Exception:
            # Incluye el timeout de espera: la fuente sigue en
            # segundo plano calentando su caché.
            fuentes_sin_dato.extend(nombres)
    candidatos.sort(key=lambda c: c["distancia_m"])

    if radio_m is not None or solo_planificador:
        radio_usado = radio_busqueda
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

    _enriquecer_tiempos_urbanos(
        resultados, fuentes_sin_dato,
        presupuesto_s=max(0.0, limite_global - _monotonico()))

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
                     radio_m=None, limite=None, modos=None):
    """Valida los parámetros de la query y busca cerca del lugar.

    Todo llega como texto de la query (o None). ``nombre`` es el
    nombre del lugar elegido en las sugerencias, para enseñarlo
    tal cual junto a su lat/lon. ``modos=planificador`` (o
    ``tpa,tren``) limita a paradas TPA y estaciones de tren con
    radio amplio: es la resolución de un lugar a la parada
    planificable más cercana para origen/destino de Viajar.
    """
    modos_norm = str(modos or "").strip().casefold().replace(" ", "")
    if modos_norm in ("", "todos"):
        solo_planificador = False
    elif modos_norm in ("planificador", "tpa,tren", "tren,tpa",
                        "tpa", "tren"):
        solo_planificador = True
    else:
        raise ErrorBuscador(
            "modos no válido: usa modos=planificador o déjalo "
            "sin poner para todos los modos.", 400)
    radio = None
    if radio_m not in (None, ""):
        try:
            radio = float(radio_m)
        except (TypeError, ValueError):
            raise ErrorBuscador("radio_m no válido", 400)
        if radio <= 0:
            raise ErrorBuscador("radio_m debe ser positivo", 400)
        tope_radio = (RADIO_PLANIFICADOR if solo_planificador
                      else RADIO_MAX)
        radio = int(max(100, min(tope_radio, radio)))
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
                               radio_m=radio, limite=limite_int,
                               solo_planificador=solo_planificador)
    if direccion and str(direccion).strip():
        lugar = geocodificar(direccion)
        return buscar_cerca_de(
            lugar["lat"], lugar["lon"], lugar["nombre"],
            detalle_lugar=lugar.get("detalle", ""),
            radio_m=radio, limite=limite_int,
            atribuciones_extra=(ATRIBUCION_OSM,),
            solo_planificador=solo_planificador)
    raise ErrorBuscador(
        "Indica direccion= (dirección o lugar con nombre) "
        "o lat= y lon= (ubicación actual o sugerencia elegida).",
        400)
