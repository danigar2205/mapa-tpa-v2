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

Renfe en Aragon: las 83 estaciones aragonesas (``renfe:<id>``) son
nodos mas del grafo y sus viajes reales entran por fecha como un
vehiculo mas (``tipo: "bus"`` por compatibilidad, ``modo: "tren"``;
el autobus lleva ``modo: "autobus"``): Cercanias C1 de
``data/cercanias_c1.json`` y Regional/Avant/AVE de
``data/renfe_aragon.json``, solo con paradas aragonesas (ninguna
estacion ni destino de fuera de Aragon se ofrece). El tren que el
GTFS de Cercanias ensena como C1 y en realidad es Regional entra
una sola vez, como Regional (los ``c1_suprimidos`` del recorte LD
no se agregan). Cada tramo de tren lleva ``tipo_tren``,
``numero_tren``, ``necesita_reserva`` (AVE/Avant) y
``aviso_billete`` (solo AVE/Avant), sin precios ni plazas. El tren si
puede hacer trayectos dentro de Zaragoza entre sus estaciones; un
tramo de autobus TPA que suba y baje ambos en Zaragoza ciudad sigue
prohibido, y si origen y destino estan ambos en Zaragoza no se
ofrece ningun tramo de autobus (solo tren y a pie, sin rodeos por
un pueblo). El combinado autobus+tren cambia en la Intermodal: la
parada de autobus y Delicias (tren) son nodos distintos unidos por
un enlace interno a pie honesto de unos 650 m y 8 min (no los
~116 m en linea recta entre coordenadas); ese enlace es de la
propia estacion y no
depende del radio a pie entre paradas. Enlace minimo honesto al
cambiar de vehiculo (ademas del paseo): 5 min para subir a un tren
tras otro vehiculo, 3 min de tren a autobus y 1 min entre
autobuses; en la Intermodal, autobus->tren exige 8 min andando +
5 de margen. Toda opcion/tramo/respuesta con tren lleva la
atribucion de Renfe (CC BY 4.0).

Algoritmo: Dijkstra de llegada mas temprana sobre el grafo
tiempo-dependiente, con etiquetas Pareto por nodo (llegada,
transbordos): una llegada 2 min antes con un transbordo mas no
descarta la ruta directa. El primer bus no cuenta como transbordo
aunque vaya precedido de un tramo a pie. Las opciones se enumeran
por primera salida (siguiente salida del nodo origen) en vez de por
llegada mas temprana, para no perder salidas anteriores que llegan
despues; de cada primera salida se devuelve su frontera Pareto
(llegada, transbordos). Max. 2 transbordos por defecto.

Tiempo real (cualquier concesión en el feed): ``aplicar_tiempo_real`` desplaza las horas de
los tramos con el retraso de TripUpdates; si el ajuste hace perder
un transbordo, la opcion se descarta. Sin estimacion, el tramo queda
programado (nunca se inventa un retraso).

Presentacion de opciones (auditoria 2026-12-12, grupos 7 y 14):
sin hora (todo el dia, el modo acordado) la lista va en orden
cronologico estricto por hora de salida; con hora en la peticion se
preserva el comportamiento anterior (las 3 de llegada mas temprana,
ordenadas por llegada). Los duplicados exactos (misma salida, llegada,
paradas y horas de transbordo y misma demanda, aunque cambie la
linea) se fusionan en una opcion y la otra linea queda anotada en
``lineas_alternativas``. La mejor opcion entre las devueltas va
marcada con ``es_mejor`` (llegada mas temprana; desempate: menor
duracion, menos transbordos y, por ultimo, lineas en orden
alfabetico) sin reordenar la lista. Cada transbordo lleva su espera
en ``transbordos_detalle`` con aviso si es corta (<10 min de espera
tras el posible tramo a pie) o larga (>=60 min). El detalle lleva la
fecha del viaje y, por tramo en bus, ``paradas_detalle`` con la hora
de paso de cada parada segun el dataset (sin hora = ``hora: None`` y
``sin_hora: True``; nunca se interpola: el dataset no trae marca
``timepoint``, asi que no se puede saber si una hora GTFS viene
interpolada y ``hora_estimada`` queda ``None`` en las horas del
dataset; solo es ``True`` cuando el tiempo real desplaza la hora).
"""
from __future__ import annotations

import copy
import bisect
import heapq
import json
import math
from pathlib import Path as _Path
from datetime import date as _date
from datetime import datetime as _datetime
from datetime import timedelta as _timedelta

from .. import state as state
from ..data import datasets as datasets
from . import demanda as demanda
from . import horarios as horarios

VELOCIDAD_A_PIE_M_S = 5000.0 / 3600.0  # 5 km/h
RADIO_A_PIE_M_DEFECTO = 400
RADIO_A_PIE_M_MAX = 800
# Acceso desde/hasta un punto geográfico elegido (dirección, lugar,
# urbano/tranvía/Bizi o ubicación): no se obliga a la parada más
# cercana ni se descarta el punto si la primera planificable está
# algo lejos. El tramo a pie inicial/final puede llegar a 5 km y
# va rotulado con distancia/duración estimadas en línea recta;
# los transbordos entre paradas siguen con max_a_pie_m (<=800).
RADIO_ACCESO_GEO_M = 5000
MAX_TRANSBORDOS_DEFECTO = 2
MAX_TRANSBORDOS_MAX = 3
MAX_OPCIONES = 3
# Sin hora (todo el día): se devuelven todas las salidas del día, con
# este tope de seguridad para no eternizar la búsqueda.
MAX_OPCIONES_DIA = 40
TIEMPO_MIN_TRANSBORDO_S = 60  # entre bajar de un bus y subir al siguiente
# Enlace minimo honesto con tren (ademas del paseo): subir a un tren
# tras otro vehiculo exige mas margen que entre autobuses; bajar de
# un tren a un autobus, un margen intermedio. No es una hora limite
# de embarque oficial de Renfe: es el margen de planificacion.
TIEMPO_MIN_SUBIR_TREN_S = 5 * 60
TIEMPO_MIN_TREN_A_BUS_S = 3 * 60
# Aviso de transbordo corto: menos de estos minutos de espera entre
# llegar (y andar, si hay tramo a pie) y que salga el siguiente bus.
UMBRAL_TRANSBORDO_CORTO_MIN = 10
# Espera larga en un transbordo: a partir de estos minutos de espera.
UMBRAL_ESPERA_LARGA_MIN = 60
CRITERIO_MEJOR_OPCION = (
    "Mejor opción entre las devueltas: llegada más temprana; "
    "en caso de empate, menor duración y menos transbordos.")
# Misma parada fisica: mismo nombre normalizado a esta distancia o
# menos en linea recta. Cubre marquesinas registradas con coordenadas
# que difieren decenas de metros (Huesca T01/T04, 59 m) y no solo
# unos metros (Alagón T13/T14, 7 m).
UMBRAL_FUSION_FISICA_M = 100
CONCESIONES = sorted(datasets.CONCESIONES_REVISADAS)
# Renfe en Aragon (mismos valores que app/cercanias.py; el dominio
# lee los JSON directamente para seguir sin Flask).
CONCESION_RENFE = "RENFE"
LINEA_CERCANIAS = "C1"
# Daniel, 2026-12-28: fuera AVE y Avant; quedan C1 y Regional
# (mismo filtro que app/cercanias.py, reversible).
TIPOS_TREN = ("C1", "Regional")
OPERADORES_TIPO = {
    "C1": "Renfe Cercanías",
    "Regional": "Renfe Regional",
    "Avant": "Renfe Avant",
    "AVE": "Renfe AVE",
}
COLORES_TIPO = {
    "C1": "#D90724",
    "Regional": "#007A33",
    "Avant": "#6C3483",
    "AVE": "#5B2D8E",
}
NOMBRES_TIPO = {
    "C1": "Cercanías C1 Casetas - Miraflores",
    "Regional": "Regional (solo trayectos en Aragón)",
    "Avant": "Avant (solo trayectos en Aragón)",
    "AVE": "AVE (solo trayectos en Aragón)",
}
NECESITA_RESERVA = {"C1": False, "Regional": False,
                    "Avant": True, "AVE": True}
AVISOS_BILLETE = {
    "C1": None,
    "Regional": None,
    "Avant": ("Necesita reserva: compra el billete con plaza "
              "antes de viajar."),
    "AVE": ("Necesita reserva: compra el billete con plaza "
            "antes de viajar."),
}
OPERADOR_CERCANIAS = OPERADORES_TIPO["C1"]
COLOR_CERCANIAS = COLORES_TIPO["C1"]
ATRIBUCION_RENFE = "Datos: Renfe Operadora, CC BY 4.0"
NOMBRE_INTERMODAL_BUS = "Zaragoza. Estación Intermodal"
ESTACION_DELICIAS_TREN = "04040"
# Enlace interno Intermodal (autobus) <-> Delicias (tren): caminar
# dentro de la estacion son unos 650 m / 8 min, no la distancia en
# linea recta entre las coordenadas de ambos nodos (~116 m).
ENLACE_INTERMODAL_DISTANCIA_M = 650
ENLACE_INTERMODAL_DURACION_S = 8 * 60
_RUTA_CERCANIAS = (_Path(__file__).resolve().parent.parent.parent
                   / "data" / "cercanias_c1.json")
_RUTA_RENFE_ARAGON = (_Path(__file__).resolve().parent.parent.parent
                      / "data" / "renfe_aragon.json")
_DATOS_CERCANIAS = None
_DATOS_RENFE_ARAGON = None


def _datos_cercanias():
    """Datos C1 del JSON (cacheados; {} si el fichero no esta)."""
    global _DATOS_CERCANIAS
    if _DATOS_CERCANIAS is None:
        try:
            _DATOS_CERCANIAS = json.loads(
                _RUTA_CERCANIAS.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _DATOS_CERCANIAS = {}
    return _DATOS_CERCANIAS


def _datos_renfe_aragon():
    """Datos Regional/Avant/AVE solo Aragon ({} si no estan)."""
    global _DATOS_RENFE_ARAGON
    if _DATOS_RENFE_ARAGON is None:
        try:
            _DATOS_RENFE_ARAGON = json.loads(
                _RUTA_RENFE_ARAGON.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _DATOS_RENFE_ARAGON = {}
    return _DATOS_RENFE_ARAGON


def _estaciones_tren():
    """Las 83 estaciones aragonesas con sus tipos (o las 6 C1)."""
    datos_ld = _datos_renfe_aragon()
    if datos_ld.get("estaciones"):
        ids_c1 = {str(e.get("id") or "")
                  for e in _datos_cercanias().get("estaciones", [])}
        estaciones = []
        for estacion in datos_ld["estaciones"]:
            tipos = [t for t in (estacion.get("tipos") or [])
                     if t in TIPOS_TREN]
            if str(estacion.get("id") or "") in ids_c1 \
                    and LINEA_CERCANIAS not in tipos:
                tipos = [LINEA_CERCANIAS] + tipos
            estaciones.append(dict(estacion, tipos=tipos))
        return estaciones
    return [dict(e, tipos=[LINEA_CERCANIAS])
            for e in _datos_cercanias().get("estaciones", [])]


def _numero_tren_c1(trip_id):
    texto = str(trip_id or "")
    if "L" in texto and texto.endswith("C1"):
        return texto.split("L", 1)[1][:-2].lstrip("0") or None
    return None


def _atribucion_renfe():
    return str(_datos_cercanias().get("atribucion")
               or ATRIBUCION_RENFE)


class EntradaNoValida(ValueError):
    """La peticion trae un campo con formato incorrecto (400)."""


class ParadaNoEncontrada(LookupError):
    """El origen o el destino no existe o no tiene parada cerca (404)."""



def _formato_espera(minutos):
    minutos = max(0, int(minutos or 0))
    if minutos < 60:
        return f"{minutos} min"
    horas, resto = divmod(minutos, 60)
    return f"{horas} h {resto} min" if resto else f"{horas} h"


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
_REJILLA_NODOS = None         # rejilla espacial de los nodos base
_VECINOS_A_PIE_CACHE = {}     # (clave nodo, radio) -> vecinos base


def _normalizar_nombre_fisico(nombre):
    """Nombre para comparar paradas fisicas: minusculas y espacios
    colapsados. El GTFS y los PDF escriben la misma marquesina con
    distinta capitalización (Huesca: «Estación de autobuses» en el
    GTFS de la T01 y «Estación de Autobuses» en el PDF de la T04).
    """
    if not nombre:
        return None
    normalizado = " ".join(str(nombre).split()).casefold()
    return normalizado or None


def _misma_parada_fisica(nombre1, lat1, lon1, nombre2, lat2, lon2):
    """Dos registros son la misma parada fisica: mismo nombre
    normalizado y a UMBRAL_FUSION_FISICA_M o menos en linea recta.
    Nombres distintos nunca fusionan, aunque compartan coordenadas
    (p. ej. «Huesca. P. Bus / frente estación de autobuses», en el
    mismo punto que la Estación de Autobuses, es otra parada).
    """
    n1 = _normalizar_nombre_fisico(nombre1)
    n2 = _normalizar_nombre_fisico(nombre2)
    if not n1 or n1 != n2:
        return False
    try:
        return (_distancia_m(float(lat1), float(lon1),
                             float(lat2), float(lon2))
                <= UMBRAL_FUSION_FISICA_M)
    except (TypeError, ValueError):
        return False


def _clusters_paradas_fisicas(por_nombre):
    """Agrupa registros por cercania dentro de cada nombre.

    por_nombre: {nombre_normalizado: [(clave, lat, lon), ...]}.
    Devuelve listas de claves: cada lista es un grupo de registros
    de la misma parada fisica (union-find: se unen los pares a
    UMBRAL_FUSION_FISICA_M o menos; la cadena puede encadenar, como
    en una marquesina larga).
    """
    grupos = []
    for puntos in por_nombre.values():
        padre = {clave: clave for clave, _, _ in puntos}

        def raiz(x):
            while padre[x] != x:
                padre[x] = padre[padre[x]]
                x = padre[x]
            return x

        for i, (c1, lat1, lon1) in enumerate(puntos):
            for c2, lat2, lon2 in puntos[i + 1:]:
                # Mismo nombre normalizado (ya agrupado por clave):
                # solo falta la cercanía.
                try:
                    cerca = (_distancia_m(float(lat1), float(lon1),
                                          float(lat2), float(lon2))
                             <= UMBRAL_FUSION_FISICA_M)
                except (TypeError, ValueError):
                    cerca = False
                if cerca and raiz(c1) != raiz(c2):
                    padre[raiz(c2)] = raiz(c1)
        por_raiz = {}
        for clave, _, _ in puntos:
            por_raiz.setdefault(raiz(clave), []).append(clave)
        grupos.extend(por_raiz.values())
    return grupos


def _clave_fisica_nodo(nombre, lat, lon):
    """Clave de parada fisica: el nombre normalizado.

    La misma que en app/api/paradas.py (``_clave_fisica``). La clave
    ya no lleva coordenadas: dos concesiones pueden registrar la
    misma marquesina con coordenadas que difieren decenas de metros
    (Huesca T01/T04, 59 m; Alagón T13/T14, 7 m); la cercanía se
    comprueba aparte con ``_misma_parada_fisica`` (<=100 m). Sin
    nombre no hay clave fisica. lat/lon se aceptan por compatibilidad
    con las llamadas existentes y no forman parte de la clave.
    """
    return _normalizar_nombre_fisico(nombre)


def _construir_nodos():
    """Nodos (paradas fusionadas) de las concesiones revisadas."""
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
                        # Localidades de todos los registros del
                        # grupo fusionado (regla Zaragoza ciudad:
                        # si alguna es Zaragoza, cuenta como dentro).
                        "localidades": {
                            loc for loc in [
                                horarios.extraer_localidad_parada_gtfs(
                                    parada.get("name"))]
                            if loc},
                        "lat": parada.get("lat"),
                        "lon": parada.get("lon"),
                        "concesion": codigo,
                        "lineas": set(),
                        "modo": "autobus",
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
    # Fusion fisica: dos registros de la misma marquesina en
    # concesiones distintas son un solo nodo. Mismo nombre
    # normalizado (sin distinguir mayúsculas) y a <=100 m: Alagón
    # T13/T14, 7 m; Huesca T01/T04, 59 m y con la «A» de Autobuses
    # en mayúscula en el PDF de la T04. Sin fusionarlos, el
    # planificador los trata como paradas distintas y planea andar
    # de un registro al otro.
    por_nombre = {}
    for clave, nodo in nodos.items():
        fisica = _clave_fisica_nodo(
            nodo.get("name"), nodo.get("lat"), nodo.get("lon"))
        if fisica is None:
            continue
        por_nombre.setdefault(fisica, []).append(
            (clave, nodo.get("lat"), nodo.get("lon")))
    for claves in _clusters_paradas_fisicas(por_nombre):
        if len(claves) < 2:
            continue
        destino = sorted(claves)[0]
        for otra in sorted(claves)[1:]:
            otro = nodos.pop(otra)
            nodo_destino = nodos[destino]
            nodo_destino["stop_ids"] = (
                set(nodo_destino["stop_ids"]) | set(otro["stop_ids"]))
            nodo_destino["lineas"] = (
                set(nodo_destino["lineas"]) | set(otro["lineas"]))
            nodo_destino["localidades"] = (
                set(nodo_destino.get("localidades") or set())
                | set(otro.get("localidades") or set()))
            for sid in otro["stop_ids"]:
                id_a_nodo[sid] = destino
    # Estaciones de tren en Aragon: nodos propios (nunca se
    # fusionan con una parada de autobus: Delicias tren y la
    # Intermodal de autobus se unen con el enlace interno a pie;
    # en Huesca/Calatayud/Teruel el cambio autobus<->tren es el
    # paseo generico en linea recta entre nodos cercanos). El id
    # publico es «renfe:<id>»; el id pelado tambien resuelve si no
    # choca con una parada de autobus. Ninguna estacion de fuera
    # de Aragon existe como nodo: no se puede pedir ni ofrecer.
    clave_intermodal_bus = None
    for clave, nodo in nodos.items():
        if nodo.get("name") == NOMBRE_INTERMODAL_BUS:
            clave_intermodal_bus = clave
            nodo["tiene_trenes"] = True
            nodo["modos"] = ["autobus", "tren"]
    clave_delicias_tren = None
    for estacion in _estaciones_tren():
        renfe_id = str(estacion.get("id") or "")
        stop_id = str(estacion.get("stop_id") or ("renfe:" + renfe_id))
        if not renfe_id or not stop_id:
            continue
        clave = "parada:" + stop_id
        nodos[clave] = {
            "stop_id": stop_id,
            "stop_ids": {stop_id},
            "name": str(estacion.get("nombre") or ""),
            "localidad": estacion.get("localidad"),
            "localidades": {estacion["localidad"]}
            if estacion.get("localidad") else set(),
            "lat": estacion.get("lat"),
            "lon": estacion.get("lon"),
            "concesion": CONCESION_RENFE,
            "lineas": set(estacion.get("tipos") or [LINEA_CERCANIAS]),
            "tipos_tren": list(estacion.get("tipos")
                               or [LINEA_CERCANIAS]),
            "modo": "tren",
            "renfe_id": renfe_id,
            "atribucion": _atribucion_renfe(),
        }
        id_a_nodo[stop_id] = clave
        if renfe_id not in id_a_nodo:
            id_a_nodo[renfe_id] = clave
        if renfe_id == ESTACION_DELICIAS_TREN:
            clave_delicias_tren = clave
    for nodo in nodos.values():
        nodo["stop_ids"] = sorted(nodo["stop_ids"])
        nodo["lineas"] = sorted(nodo["lineas"])
    return {"nodos": nodos, "id_a_nodo": id_a_nodo,
            "clave_intermodal_bus": clave_intermodal_bus,
            "clave_delicias_tren": clave_delicias_tren}


def obtener_nodos():
    """Nodos (cacheados): paradas fusionadas de las concesiones
    revisadas y las estaciones de tren en Aragon."""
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


def _obtener_rejilla(nodos):
    """Rejilla cacheada de los nodos base, mas los virtuales geo.

    Reconstruirla en cada Dijkstra (una por primera salida del dia)
    era una parte grande de la espera del planificador. Los nodos
    base no cambian en el proceso; un origen/destino por
    coordenadas se anade sobre una copia, sin tocar la cache.
    """
    global _REJILLA_NODOS
    if _REJILLA_NODOS is None:
        _REJILLA_NODOS = _construir_rejilla(obtener_nodos()["nodos"])
    extras = {clave: nodo for clave, nodo in nodos.items()
              if clave.startswith("geo:")}
    if not extras:
        return _REJILLA_NODOS
    rejilla = dict(_REJILLA_NODOS)
    for clave, nodo in extras.items():
        if nodo.get("lat") is None or nodo.get("lon") is None:
            continue
        celda = (int(nodo["lat"] // 0.005), int(nodo["lon"] // 0.005))
        rejilla[celda] = list(rejilla.get(celda, [])) + [clave]
    return rejilla


def _es_enlace_intermodal(nodo_a, nodo_b):
    """True si el par es Intermodal (autobus) <-> Delicias (tren)."""
    def es_bus_intermodal(nodo):
        return (nodo.get("modo") == "autobus"
                and nodo.get("name") == NOMBRE_INTERMODAL_BUS)

    def es_delicias_tren(nodo):
        return (nodo.get("modo") == "tren"
                and str(nodo.get("renfe_id") or "")
                == ESTACION_DELICIAS_TREN)

    return ((es_bus_intermodal(nodo_a) and es_delicias_tren(nodo_b))
            or (es_delicias_tren(nodo_a) and es_bus_intermodal(nodo_b)))


def _vecinos_a_pie(nodo, nodos, rejilla, radio_m, clave_nodo=None,
                   cacheable=False, geo_extras=()):
    """Nodos a pie: [(clave, distancia_m, duracion_s, enlace_interno)].

    Genericos: nodos distintos a <= radio_m en linea recta a
    5 km/h. Excepcion: el enlace interno Intermodal (autobus) <->
    Delicias (tren) siempre existe (es dentro de la misma
    estacion, no un paseo entre paradas del criterio max_a_pie_m)
    y dura unos 8 min / 650 m aunque las coordenadas disten
    ~116 m en linea recta: nunca un transbordo de 0-2 min.
    """
    lat, lon = nodo.get("lat"), nodo.get("lon")
    if lat is None or lon is None:
        return []
    # Los vecinos entre nodos base no cambian: en un dia completo se
    # pedian decenas de miles de veces para el mismo nodo y radio.
    clave_cache = None
    es_geo = bool(clave_nodo and clave_nodo.startswith("geo:"))
    if cacheable and clave_nodo and not es_geo:
        clave_cache = (clave_nodo, int(radio_m or 0))
        if clave_cache in _VECINOS_A_PIE_CACHE:
            vecinos = list(_VECINOS_A_PIE_CACHE[clave_cache])
            # El punto geo (origen/destino por coordenadas) no va
            # en la cache base: se anade al vuelo, son 1-2 nodos.
            # Sin esto, cacheable se apagaba con cualquier geo y
            # cada Dijkstra recalculaba decenas de miles de
            # vecinos (Mi ubicacion -> Calatayud: 47 s en vivo).
            for clave_g, otro in geo_extras:
                if otro.get("lat") is None or otro.get("lon") is None:
                    continue
                dist = _distancia_m(lat, lon, otro["lat"], otro["lon"])
                if dist <= RADIO_ACCESO_GEO_M:
                    dist_m = round(dist)
                    vecinos.append((clave_g, dist_m,
                                    int(dist_m / VELOCIDAD_A_PIE_M_S),
                                    False))
            return vecinos
    # Celdas a revisar: 0.005 grados ~ 500 m; el radio maximo es 800 m.
    # Se revisa al menos el entorno del enlace interno (116 m).
    radio_busqueda = max(int(radio_m or 0), 200,
                         RADIO_ACCESO_GEO_M if es_geo else 0)
    dlat = radio_busqueda / 111000.0
    dlon = radio_busqueda / (111000.0 * max(
        0.2, abs(math.cos(math.radians(lat)))))
    lat0, lat1 = int((lat - dlat) // 0.005), int((lat + dlat) // 0.005)
    lon0, lon1 = int((lon - dlon) // 0.005), int((lon + dlon) // 0.005)
    vecinos = []
    nodo_enlace = (
        (nodo.get("modo") == "autobus"
         and nodo.get("name") == NOMBRE_INTERMODAL_BUS)
        or (nodo.get("modo") == "tren"
            and str(nodo.get("renfe_id") or "")
            == ESTACION_DELICIAS_TREN))
    for cx in range(lat0, lat1 + 1):
        for cy in range(lon0, lon1 + 1):
            for clave in rejilla.get((cx, cy), []):
                otro = nodos[clave]
                if otro is nodo:
                    continue
                if otro.get("lat") is None or otro.get("lon") is None:
                    continue
                if nodo_enlace and _es_enlace_intermodal(nodo, otro):
                    vecinos.append((clave,
                                    ENLACE_INTERMODAL_DISTANCIA_M,
                                    ENLACE_INTERMODAL_DURACION_S, True))
                    continue
                dist = _distancia_m(lat, lon, otro["lat"], otro["lon"])
                limite = (RADIO_ACCESO_GEO_M
                          if es_geo or clave.startswith("geo:")
                          else radio_m)
                if dist <= limite:
                    dist_m = round(dist)
                    vecinos.append((clave, dist_m,
                                    int(dist_m / VELOCIDAD_A_PIE_M_S),
                                    False))
    if clave_cache is not None:
        if len(_VECINOS_A_PIE_CACHE) >= 20000:
            _VECINOS_A_PIE_CACHE.clear()
        _VECINOS_A_PIE_CACHE[clave_cache] = [
            v for v in vecinos if not v[0].startswith("geo:")]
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
            # Una parada sin ninguna hora en esta expedicion se
            # conserva en el recorrido para poder ensenarla como
            # «sin hora» en el detalle; nunca se le interpola una
            # hora ni se puede subir/bajar en ella (sin hora no hay
            # salida que ofrecer: ver salidas_por_nodo y _dijkstra).
            if segundos_salida is None and segundos_llegada is None:
                segundos_salida = segundos_llegada = None
            elif segundos_salida is None:
                segundos_salida = segundos_llegada
            elif segundos_llegada is None:
                segundos_llegada = segundos_salida
            nodo = id_a_nodo.get(str(registro.get("stop_id") or ""))
            if nodo is None:
                continue
            try:
                direccion_registro = int(registro.get("direction_id"))
            except (TypeError, ValueError):
                direccion_registro = None
            por_viaje.setdefault(trip_id, {
                "trip_id": trip_id,
                "concesion": codigo,
                "modo": "autobus",
                "route_id": str(registro.get("route_id") or ""),
                "service_id": str(registro.get("service_id") or ""),
                "direction_id": direccion_registro,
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
            # Cruce de medianoche escrito 00:03 en vez de 24:03
            # (T11-05): segundos absolutos, si no el Dijkstra
            # descarta el tramo por llegada < salida.
            ajustados = horarios.desenvolver_segundos_viaje(
                [p["salida_s"] for p in viaje["paradas"]])
            for parada_viaje, ajustado in zip(
                    viaje["paradas"], ajustados):
                if ajustado is None or parada_viaje["salida_s"] is None:
                    continue
                delta = ajustado - parada_viaje["salida_s"]
                if delta:
                    parada_viaje["salida_s"] = ajustado
                    if parada_viaje["llegada_s"] is not None:
                        parada_viaje["llegada_s"] += delta
            info_ruta = rutas.get(viaje["route_id"], {})
            viaje["short_name"] = str(info_ruta.get("short_name", "") or "")
            viaje["long_name"] = str(info_ruta.get("long_name", "") or "")
            # Demanda por expedición (T14-53 06:23): solo ese viaje es
            # a la demanda, no toda la línea; el teléfono es el de la
            # expedición y la nota la de la línea (solo se enseña si el
            # viaje es a la demanda).
            expedicion_demanda = None
            primera_con_hora = next(
                (p for p in viaje["paradas"] if p["salida_s"] is not None),
                None)
            if info_ruta.get("a_demanda_expediciones") and primera_con_hora:
                hora_origen = _segundos_a_hhmm(
                    primera_con_hora["salida_s"])
                expedicion_demanda = demanda.expedicion_a_la_demanda(
                    info_ruta, viaje.get("direction_id"), hora_origen)
            viaje["a_demanda"] = (
                bool(info_ruta.get("a_demanda"))
                or expedicion_demanda is not None
            )
            viaje["telefono_reserva"] = str(
                (expedicion_demanda or {}).get("telefono")
                or info_ruta.get("telefono_reserva", "") or "")
            viaje["nota_reserva"] = str(info_ruta.get("nota_reserva", "") or "")
            viaje["paradas_a_demanda"] = {
                str(v) for v in (info_ruta.get("a_demanda_paradas") or [])
                if v
            }
            # Demanda solo en un sentido (T02-22 Parzán: roja en la
            # ida, amarilla en la vuelta): el detalle por sentido
            # manda sobre la unión.
            viaje["paradas_a_demanda_sentido"] = {
                str(sid): {int(d) for d in direcciones}
                for sid, direcciones in (
                    info_ruta.get("a_demanda_paradas_sentido")
                    or {}).items()
            }
            viajes[trip_id] = viaje
            for idx, parada in enumerate(viaje["paradas"]):
                if parada["salida_s"] is None:
                    continue  # Sin hora no se puede subir en ella.
                salidas_por_nodo.setdefault(parada["nodo"], []).append(
                    (trip_id, idx, parada["salida_s"]))
    _agregar_viajes_cercanias(viajes, salidas_por_nodo, fecha,
                              id_a_nodo)
    for salidas in salidas_por_nodo.values():
        salidas.sort(key=lambda item: item[2])
    return {"viajes": viajes, "salidas_por_nodo": salidas_por_nodo,
            "deps_por_nodo": {
                clave: [item[2] for item in salidas]
                for clave, salidas in salidas_por_nodo.items()}}


def _agregar_viajes_cercanias(viajes, salidas_por_nodo, fecha,
                              id_a_nodo):
    """Viajes de tren de la fecha: C1 + Regional/Avant/AVE.

    Cada viaje de los JSON ya es de una fecha concreta (calendario
    resuelto al recortar los GTFS de Renfe) y trae solo paradas
    aragonesas: solo se puede subir/bajar en ellas. El tren que el
    GTFS de Cercanias ensena como C1 y es Regional entra una sola
    vez como Regional: los C1 de ``c1_suprimidos`` no se agregan.
    Fuera de la vigencia de cada JSON no hay viajes de ese tipo
    ese dia: no se inventan.
    """
    fecha_iso = fecha.isoformat()
    datos_ld = _datos_renfe_aragon()
    suprimidos = {str(x.get("c1_trip_id") or "")
                  for x in (datos_ld.get("c1_suprimidos") or [])
                  if isinstance(x, dict)}

    def _agregar(registro, tipo, long_name):
        trip_id = str(registro.get("trip_id") or "")
        if not trip_id:
            return
        paradas = []
        for secuencia, parada in enumerate(registro.get("paradas") or []):
            try:
                estacion_id, llegada_s, salida_s = parada
                llegada_s = int(llegada_s)
                salida_s = int(salida_s)
            except (TypeError, ValueError):
                return
            stop_id = "renfe:" + str(estacion_id)
            nodo = id_a_nodo.get(stop_id)
            if nodo is None:
                return
            paradas.append({
                "nodo": nodo,
                "stop_id": stop_id,
                "secuencia": secuencia,
                "llegada_s": llegada_s,
                "salida_s": salida_s,
            })
        if len(paradas) < 2:
            return
        try:
            direccion = int(registro.get("direccion"))
        except (TypeError, ValueError):
            direccion = None
        viaje = {
            "trip_id": trip_id,
            "concesion": CONCESION_RENFE,
            "modo": "tren",
            "tipo_tren": tipo,
            "numero_tren": (registro.get("numero_tren")
                            or _numero_tren_c1(trip_id)),
            "necesita_reserva": bool(NECESITA_RESERVA.get(tipo)),
            "aviso_billete": AVISOS_BILLETE.get(tipo),
            "viene_de_fuera_de_aragon": bool(
                registro.get("viene_de_fuera")),
            "continua_fuera_de_aragon": bool(
                registro.get("continua_fuera_de_aragon")),
            "destino_real": registro.get("destino_real"),
            "origen_real": registro.get("origen_real"),
            "route_id": str(registro.get("route_id") or (
                (registro.get("route_ids") or [""])[0])),
            "service_id": str(registro.get("service_id") or ""),
            "direction_id": direccion,
            "paradas": paradas,
            "short_name": tipo,
            "long_name": long_name,
            "operador": OPERADORES_TIPO.get(tipo, "Renfe"),
            "color": COLORES_TIPO.get(tipo, COLOR_CERCANIAS),
            "atribucion": _atribucion_renfe(),
            "a_demanda": False,
            "telefono_reserva": "",
            "nota_reserva": "",
            "paradas_a_demanda": set(),
            "paradas_a_demanda_sentido": {},
        }
        # Clave interna unica por viaje-fecha: no pisa un autobus
        # ni otra relacion LD con el mismo trip_id en otra fecha.
        clave_viaje = "renfe:" + trip_id + "@" + fecha_iso
        if clave_viaje in viajes:
            clave_viaje += "#" + str(len(viajes))
        viajes[clave_viaje] = viaje
        for idx, parada in enumerate(paradas):
            salidas_por_nodo.setdefault(parada["nodo"], []).append(
                (clave_viaje, idx, parada["salida_s"]))

    datos_c1 = _datos_cercanias()
    nombres_ruta = {
        str(r.get("route_id") or ""): str(r.get("nombre_largo") or "")
        for r in datos_c1.get("rutas", [])}
    for registro in datos_c1.get("viajes", []):
        if registro.get("fecha") != fecha_iso:
            continue
        if str(registro.get("trip_id") or "") in suprimidos:
            continue  # Es un Regional: entra abajo, una sola vez.
        _agregar(registro, LINEA_CERCANIAS, nombres_ruta.get(
            str(registro.get("route_id") or ""),
            NOMBRES_TIPO[LINEA_CERCANIAS]))
    for registro in datos_ld.get("viajes", []):
        if registro.get("fecha") != fecha_iso:
            continue
        tipo = str(registro.get("tipo_tren") or "")
        if tipo not in TIPOS_TREN or tipo == LINEA_CERCANIAS:
            continue
        _agregar(registro, tipo, NOMBRES_TIPO.get(tipo, tipo))


def obtener_viajes(fecha):
    """Viajes activos en la fecha (cacheados por fecha ISO)."""
    clave = fecha.isoformat()
    if clave not in _INDICE_VIAJES_POR_FECHA:
        if len(_INDICE_VIAJES_POR_FECHA) >= 8:
            _INDICE_VIAJES_POR_FECHA.clear()
        _INDICE_VIAJES_POR_FECHA[clave] = _construir_viajes(fecha)
    return _INDICE_VIAJES_POR_FECHA[clave]


_INDICE_CONTEO = None  # (autobus por concesion/servicio, tren por fecha)


def _indice_conteo():
    """Índice ligero para contar expediciones sin construir viajes.

    Construir los viajes de un día entero cuesta ~0,3 s en local y
    varios segundos en la CPU gratuita de Render; el calendario de
    un mes lo hacía 31 veces (10 s medidos en vivo el 2026-12-28).
    Aquí solo se cuentan trip_id distintos por servicio activo y
    viajes de tren por fecha, con el mismo criterio de suprimidos.
    """
    global _INDICE_CONTEO
    if _INDICE_CONTEO is not None:
        return _INDICE_CONTEO
    autobus = {}
    for codigo in CONCESIONES:
        dataset = state.obtener_dataset_gtfs(codigo)
        horario = dataset.get("schedule", {})
        por_servicio = {}
        for registro in horario.get("stop_times", []):
            trip_id = str(registro.get("trip_id") or "")
            servicio = str(registro.get("service_id") or "")
            if trip_id and servicio:
                por_servicio.setdefault(servicio, set()).add(trip_id)
        autobus[codigo] = (horario, {
            servicio: len(trips)
            for servicio, trips in por_servicio.items()})
    datos_ld = _datos_renfe_aragon()
    suprimidos = {str(x.get("c1_trip_id") or "")
                  for x in (datos_ld.get("c1_suprimidos") or [])
                  if isinstance(x, dict)}
    tren = {}
    for registro in _datos_cercanias().get("viajes", []):
        if str(registro.get("trip_id") or "") in suprimidos:
            continue
        fecha = str(registro.get("fecha") or "")
        if fecha:
            tren[fecha] = tren.get(fecha, 0) + 1
    for registro in datos_ld.get("viajes", []):
        tipo = str(registro.get("tipo_tren") or "")
        if tipo not in TIPOS_TREN or tipo == LINEA_CERCANIAS:
            continue
        fecha = str(registro.get("fecha") or "")
        if fecha:
            tren[fecha] = tren.get(fecha, 0) + 1
    _INDICE_CONTEO = (autobus, tren)
    return _INDICE_CONTEO


def contar_expediciones(fecha):
    """(expediciones de autobús, de tren) programadas ese día."""
    autobus_por_concesion, tren_por_fecha = _indice_conteo()
    autobuses = 0
    for horario, por_servicio in autobus_por_concesion.values():
        for servicio, cuenta in por_servicio.items():
            if horarios.servicio_activo_gtfs(servicio, fecha, horario):
                autobuses += cuenta
    return autobuses, tren_por_fecha.get(fecha.isoformat(), 0)


def _rango_vigencia():
    """(primera, ultima) fecha cubierta por los calendarios GTFS."""
    inicios, fines = [], []
    for codigo in CONCESIONES:
        dataset = state.obtener_dataset_gtfs(codigo)
        horario = dataset.get("schedule", {})
        for servicio in horario.get("services", {}).values():
            try:
                inicios.append(_datetime.strptime(
                    str(servicio.get("start_date", "")), "%Y%m%d").date())
                fines.append(_datetime.strptime(
                    str(servicio.get("end_date", "")), "%Y%m%d").date())
            except (TypeError, ValueError):
                pass
        for excepcion in horario.get("exceptions", []):
            try:
                fines.append(_datetime.strptime(
                    str(excepcion.get("date", "")), "%Y%m%d").date())
            except (TypeError, ValueError):
                pass
    if not inicios:
        return None
    return (min(inicios), max(fines))


def _vigencia_maxima():
    rango = _rango_vigencia()
    return rango[1] if rango else None


def _viajes_prometedores(destino_clave, destino_nodo, fecha,
                         max_transbordos, radio_a_pie_m,
                         permitir_autobus=True):
    """Viajes que pueden llegar al destino con <= max_transbordos.

    Alcance inverso sin horarios (generoso: ignora las horas): un
    viaje promete si sirve al destino, a una parada de un viaje que
    lo sirve, etc., o a un vecino a pie de una de esas paradas.
    Sirve para no probar cada salida del dia en todo_el_dia (I2).
    """
    indice_nodos = obtener_nodos()
    nodos = dict(indice_nodos["nodos"])
    if destino_clave.startswith("geo:"):
        nodos[destino_clave] = destino_nodo
    rejilla = _obtener_rejilla(nodos)
    indice_viajes = obtener_viajes(fecha)
    viajes = indice_viajes["viajes"]
    alcanzables = {destino_clave}
    nodo_destino = nodos.get(destino_clave)
    if nodo_destino is not None:
        for vecino, *_resto in _vecinos_a_pie(
                nodo_destino, nodos, rejilla, radio_a_pie_m,
                clave_nodo=destino_clave,
                cacheable=True):
            alcanzables.add(vecino)
    # S_0 = destino y sus vecinos a pie; S_{i+1} = S_i mas las paradas
    # de los viajes que sirven S_i (y sus vecinos). Tras m+1 rondas,
    # los viajes que sirven S_m son los que llegan con <= m
    # transbordos: se devuelve el conjunto de la ultima ronda, no el
    # de la siguiente (una ronda de mas lo hincha a casi toda la red).
    sirven = set()
    for _ in range(max_transbordos + 1):
        sirven = {tid for tid, v in viajes.items()
                  if (permitir_autobus or v.get("modo") == "tren")
                  and any(p["nodo"] in alcanzables
                          for p in v["paradas"])}
        nuevos = set()
        for tid in sirven:
            for p in viajes[tid]["paradas"]:
                nuevos.add(p["nodo"])
        ampliados = set(alcanzables) | nuevos
        for clave_nodo in nuevos:
            nodo = nodos.get(clave_nodo)
            if nodo is None:
                continue
            for vecino, *_resto in _vecinos_a_pie(
                    nodo, nodos, rejilla, radio_a_pie_m,
                    clave_nodo=clave_nodo,
                    cacheable=True,
                    geo_extras=((destino_clave, destino_nodo),)
                    if destino_clave.startswith("geo:") else ()):
                ampliados.add(vecino)
        if ampliados == alcanzables:
            break
        alcanzables = ampliados
    return sirven


def _primeras_salidas(origen_clave, origen_nodo, fecha, salida_min_s,
                      prometedores, radio_a_pie_m,
                      permitir_autobus=True):
    """Primeras subidas posibles desde el origen, por hora de salida.

    Devuelve [(dep_s, trip_id, idx, nodo_abordaje)]. Solo subidas
    con parada posterior (no el final del viaje) y a las que se
    llega a pie desde el origen (vecinos directos y vecinos de
    vecinos, con la distancia en linea recta como cota inferior del
    camino a pie). Por viaje, la subida factible mas temprana.
    """
    indice_nodos = obtener_nodos()
    nodos = dict(indice_nodos["nodos"])
    if origen_clave.startswith("geo:"):
        nodos[origen_clave] = origen_nodo
    rejilla = _obtener_rejilla(nodos)
    indice_viajes = obtener_viajes(fecha)
    viajes = indice_viajes["viajes"]
    salidas_por_nodo = indice_viajes["salidas_por_nodo"]
    # nodos_abordaje: clave -> segundos a pie (cota inferior) para
    # llegar a subir alli; el enlace interno Intermodal-Delicias
    # cuenta sus 8 min reales, no la linea recta.
    nodos_abordaje = {origen_clave: 0}
    lat_o, lon_o = origen_nodo.get("lat"), origen_nodo.get("lon")
    if lat_o is not None and lon_o is not None:
        nivel1 = _vecinos_a_pie(
            origen_nodo, nodos, rejilla, radio_a_pie_m,
            clave_nodo=origen_clave,
            cacheable=True)
        for vecino, _dist, duracion_s, _enlace in nivel1:
            nodos_abordaje[vecino] = duracion_s
        for vecino, *_resto in nivel1:
            nodo_v = nodos.get(vecino)
            if nodo_v is None:
                continue
            for vecino2, *_resto2 in _vecinos_a_pie(
                    nodo_v, nodos, rejilla, radio_a_pie_m,
                    clave_nodo=vecino,
                    cacheable=True):
                if vecino2 not in nodos_abordaje:
                    otro = nodos.get(vecino2)
                    if otro is None or otro.get("lat") is None:
                        continue
                    nodos_abordaje[vecino2] = int(_distancia_m(
                        lat_o, lon_o, otro["lat"], otro["lon"])
                        / VELOCIDAD_A_PIE_M_S)
    por_viaje = {}
    for clave_nodo, a_pie_s in nodos_abordaje.items():
        for trip_id, idx, dep_s in salidas_por_nodo.get(clave_nodo, []):
            if trip_id not in prometedores:
                continue
            if dep_s < salida_min_s + a_pie_s:
                continue
            viaje = viajes.get(trip_id)
            if viaje is None or idx + 1 >= len(viaje["paradas"]):
                continue
            if not permitir_autobus and viaje.get("modo") != "tren":
                continue
            anterior = por_viaje.get(trip_id)
            if anterior is None or dep_s < anterior[0]:
                por_viaje[trip_id] = (dep_s, trip_id, idx, clave_nodo)
    return sorted(por_viaje.values(), key=lambda c: (c[0], c[1]))


def _llegada_abs(opcion):
    """Llegada en segundos absolutos (con +1 dia si corresponde)."""
    segundos = _hhmm_a_segundos(opcion["llegada"]) or 0
    if opcion.get("llegada_dia_siguiente"):
        segundos += 86400
    return segundos


def _primera_salida_bus(opcion):
    """Hora de salida del primer bus de la opcion (o la salida)."""
    for tramo in opcion.get("tramos", []):
        if tramo.get("tipo") == "bus":
            return tramo["desde"]["hora"]
    return opcion["salida"]


def _salida_abs(opcion):
    """Salida en segundos absolutos desde las 00:00 de la fecha.

    Se deriva de la llegada absoluta menos la duracion (las horas
    publicas son HH:MM y una salida pasada la medianoche saldria
    como 00:xx); la precision es de minuto, como las horas GTFS.
    """
    return _llegada_abs(opcion) - int(opcion.get("duracion_min") or 0) * 60


def _lineas_opcion(opcion):
    return tuple(str(t.get("linea") or "")
                 for t in opcion.get("tramos", []) if t.get("tipo") == "bus")


def _clave_orden_cronologico(opcion):
    """Orden todo-el-dia: salida ascendente; desempate determinista
    por llegada, duracion, transbordos, lineas y viajes."""
    return (_salida_abs(opcion), _llegada_abs(opcion),
            int(opcion.get("duracion_min") or 0),
            int(opcion.get("transbordos") or 0),
            _lineas_opcion(opcion),
            tuple(str(t.get("trip_id") or "")
                  for t in opcion.get("tramos", [])))


def _clave_mejor_opcion(opcion):
    """Criterio de mejor opcion: llegada mas temprana; desempate
    menor duracion, menos transbordos, salida mas temprana y lineas
    en orden alfabetico (determinista)."""
    return (_llegada_abs(opcion), int(opcion.get("duracion_min") or 0),
            int(opcion.get("transbordos") or 0), _salida_abs(opcion),
            _lineas_opcion(opcion),
            tuple(str(t.get("trip_id") or "")
                  for t in opcion.get("tramos", [])))


def _clave_duplicado(opcion):
    """Identidad de un viaje de cara al viajero: salida, llegada,
    paradas y horas de cada tramo (incluidos los transbordos) y
    demanda (con telefono y nota). La linea, la concesion, el viaje
    concreto y las paradas intermedias NO forman parte: dos lineas
    que hacen el mismo viaje a la misma hora (p. ej. T13-01 y T13-02
    Zaragoza->Calatayud 16:45->17:52) son un duplicado exacto y la
    otra linea se anota en ``lineas_alternativas``. Distinta hora,
    distinto transbordo o distinta demanda = opcion distinta."""
    tramos = []
    for tramo in opcion.get("tramos", []):
        desde = tramo.get("desde") or {}
        hasta = tramo.get("hasta") or {}
        tramos.append((
            tramo.get("tipo"),
            # Un tren y un autobus nunca son el mismo duplicado.
            tramo.get("modo") or ("autobus"
                                  if tramo.get("tipo") == "bus"
                                  else None),
            # Avant y AVE a la misma hora son productos distintos:
            # no se fusionan como duplicado.
            tramo.get("tipo_tren"),
            desde.get("stop_id") or desde.get("name"),
            desde.get("hora"), desde.get("fecha"),
            hasta.get("stop_id") or hasta.get("name"),
            hasta.get("hora"), hasta.get("fecha"),
            bool(tramo.get("a_demanda")),
            tramo.get("telefono") or "",
            tramo.get("nota") or "",
            tramo.get("distancia_m") if tramo.get("tipo") == "a_pie" else None,
        ))
    return (opcion.get("salida"), opcion.get("llegada"),
            bool(opcion.get("llegada_dia_siguiente")),
            int(opcion.get("duracion_min") or 0),
            int(opcion.get("transbordos") or 0),
            bool(opcion.get("a_demanda")), tuple(tramos))


def _alternativas_de(opcion, representante):
    """Lineas de ``opcion`` que difieren de la representante, por
    tramo en bus, con sus paradas para no perder el detalle (las
    intermedias pueden diferir entre lineas duplicadas)."""
    alternativas = []
    tramos_rep = representante.get("tramos", [])
    for indice, tramo in enumerate(opcion.get("tramos", [])):
        if tramo.get("tipo") != "bus":
            continue
        rep = tramos_rep[indice] if indice < len(tramos_rep) else {}
        if (tramo.get("linea") == rep.get("linea")
                and tramo.get("trip_id") == rep.get("trip_id")):
            continue
        alternativas.append({
            "tramo_indice": indice,
            "linea": tramo.get("linea"),
            "concesion": tramo.get("concesion"),
            "modo": tramo.get("modo") or "autobus",
            "trip_id": tramo.get("trip_id"),
            "paradas": list(tramo.get("paradas") or []),
            "paradas_detalle": copy.deepcopy(
                tramo.get("paradas_detalle") or []),
        })
    return alternativas


def _fusionar_duplicadas(opciones):
    """Fusiona duplicados exactos (ver ``_clave_duplicado``).

    La representante es determinista: la de lineas en orden
    alfabetico (T13-01 antes que T13-02), luego concesion y viaje.
    Las demas lineas quedan en ``lineas_alternativas`` de la
    representante (sin repetir), incluidas las que ya trajera.
    """
    grupos = {}
    orden = []
    for opcion in opciones:
        clave = _clave_duplicado(opcion)
        if clave not in grupos:
            grupos[clave] = []
            orden.append(clave)
        grupos[clave].append(opcion)
    fusionadas = []
    for clave in orden:
        grupo = grupos[clave]
        representante = copy.deepcopy(min(
            grupo,
            key=lambda o: (_lineas_opcion(o),
                           tuple(str(t.get("concesion") or "")
                                 for t in o.get("tramos", [])),
                           tuple(str(t.get("trip_id") or "")
                                 for t in o.get("tramos", [])))))
        alternativas = []
        vistas = set()
        candidatas = list(representante.get("lineas_alternativas") or [])
        for opcion in grupo:
            candidatas.extend(opcion.get("lineas_alternativas") or [])
            if opcion is not representante:
                candidatas.extend(_alternativas_de(opcion, representante))
        for alternativa in candidatas:
            clave_alt = (alternativa.get("tramo_indice"),
                         alternativa.get("linea"),
                         alternativa.get("concesion"),
                         alternativa.get("trip_id"))
            # La propia linea representante no es alternativa.
            indice = alternativa.get("tramo_indice")
            tramos_rep = representante.get("tramos", [])
            if isinstance(indice, int) and 0 <= indice < len(tramos_rep):
                rep = tramos_rep[indice]
                if (alternativa.get("linea") == rep.get("linea")
                        and alternativa.get("trip_id") == rep.get("trip_id")):
                    continue
            if clave_alt in vistas:
                continue
            vistas.add(clave_alt)
            alternativas.append(copy.deepcopy(alternativa))
        alternativas.sort(key=lambda a: (a.get("tramo_indice") or 0,
                                         str(a.get("linea") or ""),
                                         str(a.get("trip_id") or "")))
        representante["lineas_alternativas"] = alternativas
        fusionadas.append(representante)
    return fusionadas


def _hora_abs_en_secuencia(hora, cursor_s):
    """HH:MM a segundos absolutos sin retroceder respecto a cursor."""
    segundos = _hhmm_a_segundos(hora)
    if segundos is None:
        return None
    while cursor_s is not None and segundos < cursor_s - 43200:
        segundos += 86400
    return segundos


def _resumen_modos(tramos):
    """(hay_tren, modos en orden de uso) de los tramos vehiculo."""
    modos = []
    for tramo in tramos or []:
        if tramo.get("tipo") != "bus":
            continue
        modo = tramo.get("modo") or "autobus"
        if modo not in modos:
            modos.append(modo)
    return ("tren" in modos), modos


def _anotar_modos_opcion(opcion):
    hay_tren, modos = _resumen_modos(opcion.get("tramos"))
    opcion["hay_tren"] = hay_tren
    opcion["modos"] = modos
    opcion["atribucion"] = _atribucion_renfe() if hay_tren else None
    opcion["atribucion_renfe"] = opcion["atribucion"]
    return opcion


def _anotar_transbordos(opcion):
    """Calcula ``transbordos_detalle`` y avisos de una opcion.

    Por cada cambio de bus: ``tiempo_conexion_min`` es de bajar a
    subir; ``espera_min`` descuenta el posible tramo a pie entre
    paradas (la espera real en la parada de salida). Aviso de
    transbordo corto si ``espera_min`` < UMBRAL_TRANSBORDO_CORTO_MIN
    (10); espera larga si >= UMBRAL_ESPERA_LARGA_MIN (60). Tambien
    deja ``espera_previa_min``/``transbordo_corto_previo``/
    ``aviso_transbordo_previo`` en cada tramo en bus (None/False en
    el primero) para pintar el aviso entre tramos.
    """
    detalle = []
    avisos = []
    cursor_s = None
    bus_anterior = None       # (tramo, llegada_abs_s)
    a_pie_entre_min = 0
    a_pie_entre_m = 0
    enlace_interno_entre = False
    for tramo in opcion.get("tramos", []):
        desde_s = _hora_abs_en_secuencia(
            (tramo.get("desde") or {}).get("hora"), cursor_s)
        hasta_s = _hora_abs_en_secuencia(
            (tramo.get("hasta") or {}).get("hora"), desde_s)
        if tramo.get("tipo") == "a_pie":
            if bus_anterior is not None:
                a_pie_entre_min += int(tramo.get("duracion_min") or 0)
                a_pie_entre_m += int(tramo.get("distancia_m") or 0)
                if tramo.get("enlace_interno"):
                    enlace_interno_entre = True
        elif tramo.get("tipo") == "bus":
            tramo["espera_previa_min"] = None
            tramo["transbordo_corto_previo"] = False
            tramo["aviso_transbordo_previo"] = None
            if bus_anterior is not None and desde_s is not None:
                tramo_ant, llegada_ant_s = bus_anterior
                conexion_min = max(0, round((desde_s - llegada_ant_s) / 60))
                espera_min = max(0, conexion_min - a_pie_entre_min)
                corto = espera_min < UMBRAL_TRANSBORDO_CORTO_MIN
                larga = espera_min >= UMBRAL_ESPERA_LARGA_MIN
                aviso = None
                if corto:
                    aviso = (f"Transbordo corto: solo {espera_min} min "
                             f"de espera en "
                             f"{(tramo.get('desde') or {}).get('name')}.")
                elif larga:
                    aviso = (f"Espera larga: {_formato_espera(espera_min)} en "
                             f"{(tramo.get('desde') or {}).get('name')}.")
                if aviso:
                    avisos.append(aviso)
                tramo["espera_previa_min"] = espera_min
                tramo["transbordo_corto_previo"] = corto
                tramo["aviso_transbordo_previo"] = aviso
                detalle.append({
                    "indice": len(detalle) + 1,
                    # Nombre en texto plano además del objeto
                    # parada {name, stop_id, hora, fecha}: pintar
                    # «Transbordo en » + td.parada daba
                    # «[object Object]» en el frontend.
                    "parada_nombre": (
                        (tramo.get("desde") or {}).get("name") or ""),
                    "parada": copy.deepcopy(tramo.get("desde") or {}),
                    "parada_llegada": copy.deepcopy(
                        tramo_ant.get("hasta") or {}),
                    "parada_salida": copy.deepcopy(tramo.get("desde") or {}),
                    "llega": (tramo_ant.get("hasta") or {}).get("hora"),
                    "sale": (tramo.get("desde") or {}).get("hora"),
                    "linea_llegada": tramo_ant.get("linea"),
                    "linea_salida": tramo.get("linea"),
                    "concesion_llegada": tramo_ant.get("concesion"),
                    "concesion_salida": tramo.get("concesion"),
                    "modo_llegada": tramo_ant.get("modo") or "autobus",
                    "modo_salida": tramo.get("modo") or "autobus",
                    "enlace_interno": enlace_interno_entre,
                    "tiempo_conexion_min": conexion_min,
                    "a_pie_min": a_pie_entre_min,
                    "a_pie_m": a_pie_entre_m,
                    "espera_min": espera_min,
                    "transbordo_corto": corto,
                    "espera_larga": larga,
                    "tipo_espera": ("corta" if corto else
                                    "larga" if larga else "normal"),
                    "aviso": aviso,
                })
            bus_anterior = (tramo, hasta_s)
            a_pie_entre_min = 0
            a_pie_entre_m = 0
            enlace_interno_entre = False
        if hasta_s is not None:
            cursor_s = hasta_s
    opcion["transbordos_detalle"] = detalle
    opcion["avisos"] = avisos
    opcion["tiene_transbordo_corto"] = any(
        d["transbordo_corto"] for d in detalle)
    opcion["espera_total_min"] = sum(d["espera_min"] for d in detalle)
    _anotar_modos_opcion(opcion)
    return opcion


def finalizar_opciones(opciones, fecha=None, todo_el_dia=True):
    """Deja las opciones listas para la respuesta (idempotente).

    Fusiona duplicados exactos, anota fecha y transbordos, ordena
    (todo el dia: cronologico por salida; con hora: por llegada,
    como antes) y marca la mejor con ``es_mejor``/``motivo_mejor``
    sin reordenar por ella. Se aplica en el dominio y otra vez en
    la API tras el ajuste de tiempo real, porque un retraso
    puede desordenar la lista, crear duplicados o cambiar la mejor.
    """
    opciones = _fusionar_duplicadas(list(opciones or []))
    for opcion in opciones:
        fecha_opcion = fecha or opcion.get("fecha")
        if isinstance(fecha_opcion, _date):
            fecha_texto = fecha_opcion.isoformat()
            fecha_obj = fecha_opcion
        else:
            fecha_texto = fecha_opcion
            try:
                fecha_obj = _datetime.strptime(
                    str(fecha_texto), "%Y-%m-%d").date()
            except (TypeError, ValueError):
                fecha_obj = None
        if fecha_texto:
            opcion["fecha"] = fecha_texto
            if fecha_obj is not None:
                llegada_fecha = fecha_obj
                if opcion.get("llegada_dia_siguiente"):
                    llegada_fecha = fecha_obj + _timedelta(days=1)
                opcion["fecha_llegada"] = llegada_fecha.isoformat()
        opcion.setdefault("lineas_alternativas", [])
        _anotar_transbordos(opcion)
        opcion["es_mejor"] = False
        opcion["motivo_mejor"] = None
    if todo_el_dia:
        opciones.sort(key=_clave_orden_cronologico)
    else:
        opciones.sort(key=lambda o: (_llegada_abs(o),
                                     int(o.get("duracion_min") or 0),
                                     int(o.get("transbordos") or 0),
                                     _lineas_opcion(o)))
    if opciones:
        mejor = min(opciones, key=_clave_mejor_opcion)
        mejor["es_mejor"] = True
        empatadas = [o for o in opciones
                     if _llegada_abs(o) == _llegada_abs(mejor)]
        if len(empatadas) > 1:
            mejor["motivo_mejor"] = (
                f"Llegada más temprana ({mejor['llegada']}); entre las "
                f"{len(empatadas)} opciones que llegan a esa hora, la "
                f"de menor duración ({mejor['duracion_min']} min) y "
                f"menos transbordos.")
        else:
            mejor["motivo_mejor"] = (
                f"Llegada más temprana ({mejor['llegada']}).")
    return opciones


def _indice_mejor(opciones):
    for indice, opcion in enumerate(opciones):
        if opcion.get("es_mejor"):
            return indice
    return None


def _filtrar_dominadas(opciones):
    """Quita opciones con transbordo dominadas en todo por otra:
    salir mas tarde (o a la vez), llegar antes (o a la vez) y con
    menos transbordos. Las directas (0 transbordos) nunca se quitan:
    en todo_el_dia cada salida directa es una salida del dia (I2),
    y en hora la de menos duracion entre iguales ya se ordena aparte
    (M10: alli las de igual llegada y mismos transbordos se quedan).
    """
    if len(opciones) < 2:
        return opciones

    def salida_abs(o):
        return _llegada_abs(o) - o["duracion_min"] * 60

    keep = []
    for a in opciones:
        if a["transbordos"] == 0:
            keep.append(a)
            continue
        dominada = False
        for b in opciones:
            if b is a:
                continue
            if (salida_abs(b) >= salida_abs(a)
                    and _llegada_abs(b) <= _llegada_abs(a)
                    and b["transbordos"] < a["transbordos"]):
                dominada = True
                break
        if not dominada:
            keep.append(a)
    return keep


def _seleccionar_con_hora(opciones):
    """3 opciones con hora: se prefieren salidas distintas (la mejor
    de cada hora de salida); si hay menos de 3, se completan con
    variantes de la misma salida (p. ej. la directa Tiermas-Jaca).
    Ordenadas por llegada (desempate: menos duracion)."""
    if len(opciones) <= MAX_OPCIONES:
        return sorted(opciones,
                      key=lambda o: (_llegada_abs(o), o["duracion_min"]))
    mejores = {}
    for opcion in opciones:
        clave_dep = _primera_salida_bus(opcion)
        actual = mejores.get(clave_dep)
        if (actual is None
                or (_llegada_abs(opcion), opcion["duracion_min"])
                < (_llegada_abs(actual), actual["duracion_min"])):
            mejores[clave_dep] = opcion
    distintas = sorted(mejores.values(),
                       key=lambda o: (_llegada_abs(o), o["duracion_min"]))
    elegidas = distintas[:MAX_OPCIONES]
    if len(elegidas) < MAX_OPCIONES:
        ids_elegidas = {id(o) for o in elegidas}
        resto = [o for o in opciones if id(o) not in ids_elegidas]
        resto.sort(key=lambda o: (_llegada_abs(o), o["duracion_min"]))
        elegidas.extend(resto[:MAX_OPCIONES - len(elegidas)])
        elegidas.sort(key=lambda o: (_llegada_abs(o), o["duracion_min"]))
    return elegidas


def _ordenar_opciones(opciones, todo_el_dia):
    """Orden final: todo el dia, cronologico estricto por salida
    (desempate determinista, ver ``_clave_orden_cronologico``);
    con hora se preserva el orden anterior por llegada (M10:
    desempate por menor duracion). Antes todo-el-dia agrupaba por
    llegada y la lista salia desordenada (auditoria 2026-12-12:
    Calatayud->Fraga 08:30, 06:30, 13:35, 10:45...)."""
    if not todo_el_dia:
        opciones.sort(key=lambda o: (_llegada_abs(o), o["duracion_min"]))
        return opciones
    opciones.sort(key=_clave_orden_cronologico)
    return opciones


def _agregar_opciones(opciones, vistos, fronteras, estimaciones_rt,
                      fecha=None):
    """Convierte fronteras (listas de tramos) en opciones publicas."""
    for tramos in fronteras:
        if not tramos:
            continue
        opcion = _tramos_a_opcion(tramos, fecha=fecha)
        if opcion is None:
            continue
        clave_opcion = (opcion["salida"], opcion["llegada"],
                        tuple(t.get("trip_id") for t in opcion["tramos"]))
        if clave_opcion in vistos:
            continue
        vistos.add(clave_opcion)
        if estimaciones_rt:
            opcion = aplicar_tiempo_real_a_opcion(opcion, estimaciones_rt)
            if opcion is None:
                # Transbordo perdido por el retraso: se descarta.
                continue
        opciones.append(opcion)


def _buscar_ruta_existe(origen_clave, origen_nodo, destino_clave,
                        destino_nodo, fecha, salida_min_s, max_transbordos,
                        radio_a_pie_m, evitar_a_demanda,
                        permitir_autobus=True):
    """True si hay alguna ruta (busqueda sin forzar primera salida)."""
    fronteras = _buscar_una_opcion(
        origen_clave, origen_nodo, destino_clave, destino_nodo, fecha,
        salida_min_s, max_transbordos, radio_a_pie_m, evitar_a_demanda,
        permitir_autobus=permitir_autobus)
    return bool(fronteras)


def _proxima_fecha_con_servicio(origen_clave, origen_nodo, destino_clave,
                                destino_nodo, fecha, max_transbordos,
                                radio_a_pie_m, evitar_a_demanda,
                                permitir_autobus=True):
    """Primera fecha posterior con ruta (max. 14 dias, en vigencia)."""
    rango = _rango_vigencia()
    fin = rango[1] if rango else None
    dia = fecha + _timedelta(days=1)
    for _ in range(14):
        if fin is not None and dia > fin:
            return None
        if _buscar_ruta_existe(origen_clave, origen_nodo, destino_clave,
                                destino_nodo, dia, 0, max_transbordos,
                                radio_a_pie_m, evitar_a_demanda,
                                permitir_autobus=permitir_autobus):
            return dia
        dia += _timedelta(days=1)
    return None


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
        if clave is None and str(
                punto.get("concesion") or "").upper() == CONCESION_RENFE:
            # Estacion de tren con id pelado y concesion RENFE.
            clave = id_a_nodo.get("renfe:" + str(stop_id).strip())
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
            if mejor is None or dist < mejor[0]:
                mejor = (dist, clave)
        if mejor is None or mejor[0] > RADIO_ACCESO_GEO_M:
            raise ParadaNoEncontrada(
                "No hay ninguna parada planificable a menos de "
                f"{RADIO_ACCESO_GEO_M // 1000} km en línea recta de "
                "ese punto. Prueba con el pueblo o con una parada.")
        nodo_cercano = nodos[mejor[1]]
        nombre = str(punto.get("nombre") or punto.get("name")
                     or "Mi ubicación").strip()[:160] or "Mi ubicación"
        # Zaragoza ciudad por coordenadas: un punto en Plaza España
        # es Zaragoza aunque la parada TPA más cercana sea de un
        # barrio rural; Casetas/Cartuja quedan fuera de esta caja.
        en_zaragoza = (41.58 <= lat <= 41.72
                       and -0.98 <= lon <= -0.78)
        localidades = ({"Zaragoza"} if en_zaragoza else set(
            nodo_cercano.get("localidades") or set()))
        localidad = (str(punto.get("localidad") or "").strip()
                     or ("Zaragoza" if en_zaragoza
                         else nodo_cercano.get("localidad")))
        virtual = {"stop_id": None, "stop_ids": [], "name": nombre,
                   "localidad": localidad, "lat": lat, "lon": lon,
                   "localidades": localidades,
                   "concesion": None, "lineas": [], "modo": None,
                   "es_punto_geo": True,
                   "distancia_parada_cercana_m": round(mejor[0])}
        return "geo:" + f"{lat:.6f},{lon:.6f}", virtual
    raise EntradaNoValida(
        "El punto debe indicar stop_id o lat/lon.")


def _punto_publico(clave, nodo):
    publico = {
        "stop_id": nodo.get("stop_id"),
        "name": nodo.get("name"),
        "localidad": nodo.get("localidad"),
        "lat": nodo.get("lat"),
        "lon": nodo.get("lon"),
        "concesion": nodo.get("concesion"),
        "lineas": list(nodo.get("lineas") or []),
        "modo": nodo.get("modo"),
    }
    if clave.startswith("geo:") or nodo.get("es_punto_geo"):
        publico["es_punto_geo"] = True
    if nodo.get("tiene_trenes"):
        publico["tiene_trenes"] = True
        publico["modos"] = list(nodo.get("modos") or ["autobus", "tren"])
    if nodo.get("modo") == "tren":
        publico["tipos_tren"] = list(nodo.get("tipos_tren") or [])
        publico["atribucion"] = _atribucion_renfe()
        publico["atribucion_renfe"] = publico["atribucion"]
    return publico


# ---------------------------------------------------------------------------
# Dijkstra de llegada mas temprana (una opcion)
# ---------------------------------------------------------------------------

def _dijkstra(origen_clave, origen_nodo, destino_clave, destino_nodo,
               fecha, salida_min_s, max_transbordos, radio_a_pie_m,
               evitar_a_demanda, primer_boarding=None,
               permitir_autobus=True):
    """Dijkstra tiempo-dependiente con etiquetas Pareto por nodo.

    Etiqueta por (nodo, nº de buses subidos): (llegada, a_pie, padre).
    Dos etiquetas con distinto nº de buses no se dominan entre si:
    una llegada 2 min antes con un transbordo mas no descarta la
    ruta directa (I3b). Lo que cuenta como transbordo es el nº de
    buses subidos: el primer bus cuenta 0 aunque vaya precedido de
    un tramo a pie (I3a).

    ``primer_boarding``: (trip_id, idx) que debe ser el primer bus
    (enumeracion por primera salida, I2); None = cualquier bus.
    ``permitir_autobus=False`` (origen y destino en Zaragoza): solo
    tren y a pie. En cualquier caso un tramo de autobus que suba y
    baje ambos en Zaragoza ciudad nunca se ofrece; el tren si.

    Devuelve la frontera Pareto en el destino: lista de
    (n_buses, llegada_s, aristas) ordenada por (llegada, n_buses),
    o [] si no hay ruta.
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
    deps_por_nodo = indice_viajes.get("deps_por_nodo") or {}
    # Rejilla cacheada; los nodos virtuales geo se anaden en copia.
    rejilla = _obtener_rejilla(nodos)
    hay_geo = (origen_clave.startswith("geo:")
               or destino_clave.startswith("geo:"))

    # mejor[nodo][n_buses] = (llegada_s, a_pie_m, padre); padre =
    # ((nodo_anterior, n_buses_anterior), arista) o None.
    mejor = {origen_clave: {0: (salida_min_s, 0, None)}}
    heap = [((salida_min_s, 0, 0), origen_clave, 0)]
    while heap:
        (llegada, n_buses, a_pie), clave, k = heapq.heappop(heap)
        etiqueta = mejor.get(clave, {}).get(k)
        if etiqueta is None or etiqueta[0] != llegada or etiqueta[1] != a_pie:
            continue  # Etiqueta obsoleta: ya hay una mejor para (nodo, buses).
        # Salida anticipada: el destino tiene su frontera completa y
        # nada de lo que queda en la cola puede mejorarla (las
        # llegadas solo crecen; una etiqueta futura solo importaria
        # con menos buses que el minimo del destino, y con 0-1 buses
        # ya cubiertos eso es imposible salvo el paseo, que se
        # descarta si llega mas tarde que un bus).
        etiquetas_destino = mejor.get(destino_clave)
        if etiquetas_destino:
            k_min_destino = min(etiquetas_destino)
            max_lleg_destino = max(e[0] for e in etiquetas_destino.values())
            siguiente = heap[0][0][0] if heap else None
            if (k_min_destino <= 1 and siguiente is not None
                    and siguiente > max_lleg_destino):
                break
        nodo = nodos.get(clave)
        if nodo is None:
            continue
        padre = etiqueta[2]
        # Modo del vehiculo del que se viene (tambien tras un tramo
        # a pie, que lo arrastra en su arista): decide el enlace
        # minimo honesto al subir al siguiente.
        modo_previo = None
        if padre and padre[1]["tipo"] == "bus":
            modo_previo = viajes[padre[1]["trip_id"]].get("modo")
        elif padre and padre[1]["tipo"] == "a_pie":
            modo_previo = padre[1].get("vehiculo_previo_modo")
        # A pie hasta nodos cercanos (incluye el destino).
        for vecino, dist, duracion_s, enlace in _vecinos_a_pie(
                nodo, nodos, rejilla, radio_a_pie_m,
                clave_nodo=clave, cacheable=True,
                geo_extras=((destino_clave, destino_nodo),)
                if destino_clave.startswith("geo:") else ()):
            if vecino == origen_clave:
                continue
            t2 = llegada + duracion_s
            actual = mejor.get(vecino, {}).get(n_buses)
            if actual is None or (t2, a_pie + dist) < (actual[0], actual[1]):
                mejor.setdefault(vecino, {})[n_buses] = (
                    t2, a_pie + dist,
                    ((clave, n_buses), {"tipo": "a_pie",
                                        "distancia_m": dist,
                                        "duracion_s": duracion_s,
                                        "enlace_interno": enlace,
                                        "vehiculo_previo_modo":
                                            modo_previo}))
                heapq.heappush(heap, ((t2, n_buses, a_pie + dist),
                                       vecino, n_buses))
        # Subir a un viaje que pare aqui (max. transbordos).
        # Salidas ordenadas por hora: bisect hasta la llegada, no
        # barrer todo el dia en cada etiqueta (Zaragoza: cientos).
        _salidas = salidas_por_nodo.get(clave, [])
        _deps = deps_por_nodo.get(clave)
        _desde = (bisect.bisect_left(_deps, llegada)
                  if _deps is not None else 0)
        for trip_id, idx, dep_s in _salidas[_desde:]:
            if (primer_boarding is not None and n_buses == 0
                    and (trip_id, idx) != primer_boarding):
                continue
            viaje_candidato = viajes[trip_id]
            # Enlace minimo honesto (ademas del paseo): subir a un
            # tren tras otro vehiculo, 5 min; de tren a autobus,
            # 3 min; entre autobuses, 1 min. El primer vehiculo
            # no exige margen.
            if n_buses == 0:
                min_transbordo = 0
            elif viaje_candidato.get("modo") == "tren":
                min_transbordo = TIEMPO_MIN_SUBIR_TREN_S
            elif modo_previo == "tren":
                min_transbordo = TIEMPO_MIN_TREN_A_BUS_S
            else:
                min_transbordo = TIEMPO_MIN_TRANSBORDO_S
            if dep_s < llegada + min_transbordo:
                continue
            if (primer_boarding is not None and n_buses == 0
                    and (trip_id, idx) != primer_boarding):
                continue
            viaje = viajes[trip_id]
            if not permitir_autobus and viaje.get("modo") != "tren":
                continue
            nuevos_buses = n_buses + 1
            if nuevos_buses - 1 > max_transbordos:
                continue
            # Autobus TPA dentro de Zaragoza ciudad: prohibido subir
            # y bajar ambos dentro (el tren si puede).
            bus_desde_zaragoza = (
                viaje.get("modo") != "tren"
                and _en_zaragoza_ciudad(nodo))
            for j in range(idx + 1, len(viaje["paradas"])):
                parada_fin = viaje["paradas"][j]
                if bus_desde_zaragoza and _en_zaragoza_ciudad(
                        nodos.get(parada_fin["nodo"]) or {}):
                    continue
                if evitar_a_demanda and _tramo_es_a_demanda(
                        viaje, viaje["paradas"][idx:j + 1]):
                    continue
                arr = parada_fin["llegada_s"]
                if arr is None:
                    continue  # Sin hora no se puede bajar en ella.
                # Un viaje no puede llegar antes de salir del origen.
                if arr < dep_s:
                    continue
                actual = mejor.get(parada_fin["nodo"], {}).get(nuevos_buses)
                if actual is None or (arr, a_pie) < (actual[0], actual[1]):
                    mejor.setdefault(parada_fin["nodo"], {})[nuevos_buses] = (
                        arr, a_pie,
                        ((clave, n_buses),
                         {"tipo": "bus", "trip_id": trip_id,
                          "desde_idx": idx, "hasta_idx": j}))
                    heapq.heappush(heap, ((arr, nuevos_buses, a_pie),
                                           parada_fin["nodo"], nuevos_buses))
    etiquetas_destino = mejor.get(destino_clave)
    if not etiquetas_destino:
        return []
    # Frontera Pareto en (llegada, buses): por llegada creciente, una
    # etiqueta solo sobrevive si usa menos buses que todas las
    # anteriores (que llegan antes o a la vez que ella).
    ordenadas = sorted(etiquetas_destino.items(),
                       key=lambda kv: (kv[1][0], kv[0]))
    frontera = []
    min_buses_visto = None
    for k, (lleg, _a_pie, _padre) in ordenadas:
        if min_buses_visto is not None and k >= min_buses_visto:
            continue
        min_buses_visto = k if min_buses_visto is None else min(
            min_buses_visto, k)
        frontera.append((k, lleg))
    cadenas = []
    for k, lleg in frontera:
        aristas = []
        clave_actual, k_actual = destino_clave, k
        while (clave_actual, k_actual) != (origen_clave, 0):
            etiqueta = mejor.get(clave_actual, {}).get(k_actual)
            if etiqueta is None or etiqueta[2] is None:
                aristas = None
                break
            (prev_clave, prev_k), arista = etiqueta[2]
            aristas.append((prev_clave, clave_actual, arista))
            clave_actual, k_actual = prev_clave, prev_k
        if aristas is None:
            continue
        aristas.reverse()
        cadenas.append((k, lleg, aristas))
    # Solo a pie: si hay opcion en bus, el paseo no aporta nada (el
    # Dijkstra antiguo devolvia solo la llegada mas temprana).
    if any(any(a[2]["tipo"] == "bus" for a in c[2]) for c in cadenas):
        cadenas = [c for c in cadenas
                   if any(a[2]["tipo"] == "bus" for a in c[2])]
    cadenas.sort(key=lambda c: (c[1], c[0]))
    return cadenas


def _buscar_una_opcion(origen_clave, origen_nodo, destino_clave,
                       destino_nodo, fecha, salida_min_s, max_transbordos,
                       radio_a_pie_m, evitar_a_demanda,
                       primer_boarding=None, permitir_autobus=True):
    """Frontera Pareto de rutas: lista de listas de tramos.

    Cada elemento es una opcion no dominada en (llegada, transbordos).
    Con ``primer_boarding`` (trip_id, idx) todas comparten esa primera
    subida; sin el, son las opciones de llegada mas temprana. Lista
    vacia si no hay ruta. Ordenada por llegada.
    """
    indice_viajes = obtener_viajes(fecha)
    viajes = indice_viajes["viajes"]
    indice_nodos = obtener_nodos()
    nodos = dict(indice_nodos["nodos"])
    if origen_clave.startswith("geo:"):
        nodos[origen_clave] = origen_nodo
    if destino_clave.startswith("geo:"):
        nodos[destino_clave] = destino_nodo
    cadenas = _dijkstra(origen_clave, origen_nodo, destino_clave,
                        destino_nodo, fecha, salida_min_s, max_transbordos,
                        radio_a_pie_m, evitar_a_demanda,
                        primer_boarding=primer_boarding,
                        permitir_autobus=permitir_autobus)
    opciones = []
    for _k, _lleg, aristas in cadenas:
        tramos = _aristas_a_tramos(aristas, nodos, viajes, salida_min_s,
                                   fecha=fecha)
        if tramos:
            opciones.append(tramos)
    return opciones


def _parada_es_a_demanda(viaje, stop_id):
    """Demanda de una parada en este viaje (línea, parada y sentido)."""
    if viaje.get("a_demanda"):
        return True
    if str(stop_id) not in (viaje.get("paradas_a_demanda") or set()):
        return False
    sentidos = (viaje.get("paradas_a_demanda_sentido") or {}).get(
        str(stop_id))
    if sentidos is None:
        return True
    return viaje.get("direction_id") in sentidos


def _tramo_es_a_demanda(viaje, paradas_tramo):
    """Demanda si la línea/expedición es entera o si se sube o se
    baja en una parada a la demanda.

    Pasar de largo por una parada a la demanda intermedia (Concud en
    la T11-01 Teruel–Zaragoza) no exige reserva: marcar todo el
    tramo a la demanda engañaba y «evitar a demanda» quitaba
    opciones que no necesitan reserva.
    """
    if viaje["a_demanda"]:
        return True
    if not paradas_tramo:
        return False
    return (_parada_es_a_demanda(viaje, paradas_tramo[0]["stop_id"])
            or _parada_es_a_demanda(viaje, paradas_tramo[-1]["stop_id"]))


def _fecha_de_segundos(fecha, segundos):
    """Fecha ISO de un instante en segundos desde las 00:00 de
    ``fecha`` (las horas GTFS 24:xx caen al dia siguiente)."""
    if fecha is None or segundos is None:
        return None
    if isinstance(fecha, str):
        try:
            fecha = _datetime.strptime(fecha, "%Y-%m-%d").date()
        except ValueError:
            return None
    return (fecha + _timedelta(days=int(segundos) // 86400)).isoformat()


def _paradas_detalle(viaje, paradas_tramo, nodos, fecha):
    """Detalle de paradas de un tramo en bus, en orden de recorrido.

    ``hora`` es la de salida en origen e intermedias y la de llegada
    en destino; ``hora_llegada``/``hora_salida`` van aparte. Solo
    horas del dataset: una parada sin hora en esta expedicion lleva
    ``hora: None`` y ``sin_hora: True`` (nunca se interpola). El
    dataset no trae marca ``timepoint``, asi que no se puede saber
    si una hora viene interpolada del GTFS: ``hora_estimada`` es
    ``None`` (desconocido) en las horas del dataset y solo pasa a
    ``True`` si el tiempo real desplaza la hora.
    """
    detalle = []
    ultimo = len(paradas_tramo) - 1
    for indice, parada in enumerate(paradas_tramo):
        llegada_s = parada.get("llegada_s")
        salida_s = parada.get("salida_s")
        hora_s = llegada_s if indice == ultimo else salida_s
        if hora_s is None:
            hora_s = salida_s if indice == ultimo else llegada_s
        sin_hora = hora_s is None
        detalle.append({
            "stop_id": parada.get("stop_id"),
            "name": nodos[parada["nodo"]].get("name") or "",
            "modo": viaje.get("modo") or "autobus",
            "hora": None if sin_hora else _segundos_a_hhmm(hora_s),
            "hora_llegada": (None if llegada_s is None
                             else _segundos_a_hhmm(llegada_s)),
            "hora_salida": (None if salida_s is None
                            else _segundos_a_hhmm(salida_s)),
            "fecha": _fecha_de_segundos(fecha, hora_s),
            "dia_siguiente": bool(hora_s is not None and hora_s >= 86400),
            "sin_hora": sin_hora,
            "hora_estimada": False if sin_hora else None,
            "es_origen": indice == 0,
            "es_destino": indice == ultimo,
            "es_intermedia": 0 < indice < ultimo,
            "a_demanda": _parada_es_a_demanda(
                viaje, parada.get("stop_id")),
        })
    return detalle


def _aristas_a_tramos(aristas, nodos, viajes, salida_min_s, fecha=None):
    """Convierte la cadena de aristas en tramos publicos (bus/a_pie)."""
    tramos = []
    for anterior, clave, arista in aristas:
        nodo_desde = nodos[anterior]
        nodo_hasta = nodos[clave]
        if arista["tipo"] == "a_pie":
            dist = arista["distancia_m"]
            duracion_s = int(arista.get("duracion_s")
                             or int(dist / VELOCIDAD_A_PIE_M_S))
            enlace_interno = bool(arista.get("enlace_interno"))
            hora_desde = tramos[-1]["_hasta_s"] if tramos else salida_min_s
            tramos.append({
                "tipo": "a_pie",
                "modo": "a_pie",
                "enlace_interno": enlace_interno,
                "desde": {"stop_id": nodo_desde.get("stop_id"),
                          "name": nodo_desde.get("name"),
                          "modo": nodo_desde.get("modo"),
                          "hora": _segundos_a_hhmm(hora_desde),
                          "fecha": _fecha_de_segundos(fecha, hora_desde)},
                "hasta": {"stop_id": nodo_hasta.get("stop_id"),
                          "name": nodo_hasta.get("name"),
                          "modo": nodo_hasta.get("modo"),
                          "hora": _segundos_a_hhmm(hora_desde + duracion_s),
                          "fecha": _fecha_de_segundos(
                              fecha, hora_desde + duracion_s)},
                "fecha_salida": _fecha_de_segundos(fecha, hora_desde),
                "fecha_llegada": _fecha_de_segundos(
                    fecha, hora_desde + duracion_s),
                "duracion_min": max(0, round(duracion_s / 60)),
                "distancia_m": dist,
                "a_demanda": False,
                "telefono": "",
                "nota": ("Transbordo dentro de la estación: camina "
                         "entre la Intermodal de autobuses y Delicias "
                         "(tren), unos 8 minutos."
                         if enlace_interno else ""),
                "_desde_s": hora_desde,
                "_hasta_s": hora_desde + duracion_s,
            })
            continue
        viaje = viajes[arista["trip_id"]]
        paradas_tramo = viaje["paradas"][arista["desde_idx"]:arista["hasta_idx"] + 1]
        dep_s = paradas_tramo[0]["salida_s"]
        arr_s = paradas_tramo[-1]["llegada_s"]
        a_demanda = _tramo_es_a_demanda(viaje, paradas_tramo)
        modo = viaje.get("modo") or "autobus"
        tramo_vehiculo = {
            # tipo "bus" por compatibilidad; el modo distingue.
            "tipo": "bus",
            "modo": modo,
            "linea": viaje["short_name"],
            "concesion": viaje["concesion"],
            "trip_id": viaje["trip_id"],
            "desde": {"stop_id": nodo_desde.get("stop_id"),
                      "name": nodo_desde.get("name"),
                      "modo": nodo_desde.get("modo") or modo,
                      "hora": _segundos_a_hhmm(dep_s),
                      "fecha": _fecha_de_segundos(fecha, dep_s)},
            "hasta": {"stop_id": nodo_hasta.get("stop_id"),
                      "name": nodo_hasta.get("name"),
                      "modo": nodo_hasta.get("modo") or modo,
                      "hora": _segundos_a_hhmm(arr_s),
                      "fecha": _fecha_de_segundos(fecha, arr_s)},
            "fecha_salida": _fecha_de_segundos(fecha, dep_s),
            "fecha_llegada": _fecha_de_segundos(fecha, arr_s),
            "duracion_min": max(0, round((arr_s - dep_s) / 60)),
            "paradas": [nodos[p["nodo"]].get("name") or ""
                        for p in paradas_tramo],
            "paradas_detalle": _paradas_detalle(
                viaje, paradas_tramo, nodos, fecha),
            "a_demanda": a_demanda,
            "telefono": viaje["telefono_reserva"] if a_demanda else "",
            "nota": viaje["nota_reserva"] if a_demanda else "",
            "tiempo_real": False,
            "retraso_segundos": None,
            "_desde_s": dep_s,
            "_hasta_s": arr_s,
        }
        if modo == "tren":
            tipo_tren = viaje.get("tipo_tren") or LINEA_CERCANIAS
            tramo_vehiculo["tipo_tren"] = tipo_tren
            tramo_vehiculo["numero_tren"] = viaje.get("numero_tren")
            tramo_vehiculo["necesita_reserva"] = bool(
                viaje.get("necesita_reserva"))
            tramo_vehiculo["aviso_billete"] = viaje.get(
                "aviso_billete")
            tramo_vehiculo["continua_fuera_de_aragon"] = bool(
                viaje.get("continua_fuera_de_aragon")
                and arista["hasta_idx"] == len(viaje["paradas"]) - 1)
            tramo_vehiculo["destino_real"] = \
                viaje.get("destino_real")
            tramo_vehiculo["operador"] = viaje.get(
                "operador") or OPERADORES_TIPO.get(tipo_tren, "Renfe")
            tramo_vehiculo["color"] = viaje.get(
                "color") or COLORES_TIPO.get(tipo_tren, COLOR_CERCANIAS)
            tramo_vehiculo["nombre_largo"] = viaje.get("long_name") or ""
            tramo_vehiculo["atribucion"] = _atribucion_renfe()
            tramo_vehiculo["atribucion_renfe"] = _atribucion_renfe()
        tramos.append(tramo_vehiculo)
    # El tramo a pie inicial (origen geo, o cambio de nodo en la misma
    # parada como Delicias T01/T13) se hace justo antes del primer
    # bus, no a la hora de la consulta: el planificador no hace
    # esperar en la parada. En todo_el_dia la busqueda parte de las
    # 00:00 y sin este ajuste la salida saldria a las 00:00.
    for i, tramo in enumerate(tramos):
        if tramo["tipo"] == "bus":
            if i > 0:
                espera = tramo["_desde_s"] - tramos[i - 1]["_hasta_s"]
                if espera > 0:
                    for previo in tramos[:i]:
                        previo["_desde_s"] += espera
                        previo["_hasta_s"] += espera
                        previo["desde"]["hora"] = _segundos_a_hhmm(
                            previo["_desde_s"])
                        previo["hasta"]["hora"] = _segundos_a_hhmm(
                            previo["_hasta_s"])
                        previo["desde"]["fecha"] = _fecha_de_segundos(
                            fecha, previo["_desde_s"])
                        previo["hasta"]["fecha"] = _fecha_de_segundos(
                            fecha, previo["_hasta_s"])
                        previo["fecha_salida"] = previo["desde"]["fecha"]
                        previo["fecha_llegada"] = previo["hasta"]["fecha"]
            break
    return tramos


def _tramos_a_opcion(tramos, fecha=None):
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
    salida_s = tramos[0]["_desde_s"]
    llegada_s = tramos[-1]["_hasta_s"]
    duracion = max(0, round((llegada_s - salida_s) / 60))
    publicos = []
    for tramo in tramos:
        publico = {k: v for k, v in tramo.items() if not k.startswith("_")}
        publicos.append(publico)
    llegada_dia_siguiente = llegada_s >= 86400 or llegada_s < salida_s
    return {
        "salida": salida,
        "llegada": llegada,
        "salida_programada": salida,
        "llegada_programada": llegada,
        # Fecha del viaje (detalle) y de la llegada si cae al dia
        # siguiente; la de nivel superior ya iba en la respuesta.
        "fecha": (fecha.isoformat() if isinstance(fecha, _date)
                  else fecha),
        "fecha_llegada": _fecha_de_segundos(fecha, llegada_s),
        # La llegada cae al dia siguiente (M9): el GTFS codifica las
        # horas pasada la medianoche como 24:xx, asi que la llegada
        # absoluta supera las 24 h (o es menor que la salida).
        "llegada_dia_siguiente": llegada_dia_siguiente,
        "salida_dia_siguiente": salida_s >= 86400,
        "duracion_min": duracion,
        "transbordos": max(0, sum(1 for t in tramos if t["tipo"] == "bus") - 1),
        "tiempo_real": any(t.get("tiempo_real") for t in tramos),
        "a_demanda": any(t.get("a_demanda") for t in tramos),
        "hay_tren": _resumen_modos(publicos)[0],
        "modos": _resumen_modos(publicos)[1],
        "atribucion": (_atribucion_renfe()
                       if _resumen_modos(publicos)[0] else None),
        "atribucion_renfe": (_atribucion_renfe()
                             if _resumen_modos(publicos)[0] else None),
        # Campos de presentacion que rellena finalizar_opciones.
        "es_mejor": False,
        "motivo_mejor": None,
        "lineas_alternativas": [],
        "transbordos_detalle": [],
        "avisos": [],
        "tiene_transbordo_corto": False,
        "espera_total_min": 0,
        "tramos": publicos,
    }


# ---------------------------------------------------------------------------
# Tiempo real (cualquier concesión en el feed): ajuste puro de un tramo
# ---------------------------------------------------------------------------

def aplicar_tiempo_real_a_tramo(tramo, estimaciones):
    """Desplaza las horas de un tramo con su retraso GTFS-RT.

    ``estimaciones``: {trip_id: retraso_segundos}. Sin estimacion, el
    tramo queda programado (tiempo_real False). Devuelve una copia.
    """
    copia = copy.deepcopy(tramo)
    retraso = None
    if tramo.get("concesion") and tramo.get("trip_id"):
        # Clave por concesion primero: un trip_id de Renfe nunca
        # desplaza un autobus ni al reves.
        retraso = (estimaciones or {}).get(
            (tramo["concesion"], tramo["trip_id"]))
        if retraso is None:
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

    def desplazar(punto, campo="hora", ajustar_fecha=True):
        segundos = _hhmm_a_segundos(punto.get(campo))
        if segundos is None:
            return
        punto[campo] = _segundos_a_hhmm(segundos + retraso)
        if ajustar_fecha and punto.get("fecha"):
            dias = (segundos + retraso) // 86400
            if dias:
                try:
                    base = _datetime.strptime(
                        punto["fecha"], "%Y-%m-%d").date()
                    punto["fecha"] = (
                        base + _timedelta(days=dias)).isoformat()
                except (TypeError, ValueError):
                    pass

    for extremo in ("desde", "hasta"):
        punto = dict(copia.get(extremo) or {})
        desplazar(punto)
        copia[extremo] = punto
    copia["fecha_salida"] = (copia.get("desde") or {}).get(
        "fecha", copia.get("fecha_salida"))
    copia["fecha_llegada"] = (copia.get("hasta") or {}).get(
        "fecha", copia.get("fecha_llegada"))
    # Las horas intermedias se desplazan con el mismo retraso del
    # viaje y quedan marcadas como estimadas (tiempo real).
    for parada in copia.get("paradas_detalle") or []:
        if parada.get("sin_hora"):
            continue
        for campo in ("hora", "hora_llegada", "hora_salida"):
            desplazar(parada, campo, ajustar_fecha=(campo == "hora"))
        parada["hora_estimada"] = True
    copia["tiempo_real"] = True
    copia["retraso_segundos"] = retraso
    return copia


def aplicar_tiempo_real_a_opcion(opcion, estimaciones):
    """Ajusta una opcion con RT; None si el ajuste rompe un transbordo.

    Conserva los campos de la opcion (fecha, detalle, alternativas)
    y recalcula transbordos/avisos; la marca de mejor se limpia
    porque puede cambiar con el retraso (la repone
    ``finalizar_opciones`` sobre la lista completa). Las lineas
    alternativas de un tramo desplazado se retiran si su viaje no
    lleva el mismo retraso: ya no consta que salgan a la misma hora.
    """
    if not estimaciones:
        return opcion
    tramos = []
    hora_anterior_s = None
    primera_salida_s = None
    modo_previo = None
    for tramo in opcion["tramos"]:
        ajustado = aplicar_tiempo_real_a_tramo(tramo, estimaciones)
        desde_s = _hora_abs_en_secuencia(
            ajustado["desde"]["hora"], hora_anterior_s)
        hasta_s = _hora_abs_en_secuencia(
            ajustado["hasta"]["hora"], desde_s)
        if desde_s is None or hasta_s is None:
            return None
        if ajustado["tipo"] == "a_pie":
            # El tramo a pie empieza cuando se baja del bus anterior:
            # un retraso lo desplaza, no lo rompe.
            if hora_anterior_s is not None:
                duracion = max(0, hasta_s - desde_s)
                desde_s = hora_anterior_s
                hasta_s = desde_s + duracion
                ajustado["desde"]["hora"] = _segundos_a_hhmm(desde_s)
                ajustado["hasta"]["hora"] = _segundos_a_hhmm(hasta_s)
                if opcion.get("fecha"):
                    ajustado["desde"]["fecha"] = _fecha_de_segundos(
                        opcion["fecha"], desde_s)
                    ajustado["hasta"]["fecha"] = _fecha_de_segundos(
                        opcion["fecha"], hasta_s)
                    ajustado["fecha_salida"] = ajustado["desde"]["fecha"]
                    ajustado["fecha_llegada"] = ajustado["hasta"]["fecha"]
        elif hora_anterior_s is not None:
            # Transbordo perdido por el retraso: la opcion no vale.
            # Mismo enlace minimo honesto que al planificar.
            if ajustado.get("modo") == "tren":
                margen = TIEMPO_MIN_SUBIR_TREN_S
            elif modo_previo == "tren":
                margen = TIEMPO_MIN_TREN_A_BUS_S
            else:
                margen = TIEMPO_MIN_TRANSBORDO_S
            if desde_s < hora_anterior_s + margen:
                return None
        if primera_salida_s is None:
            primera_salida_s = desde_s
        if ajustado["tipo"] != "a_pie":
            modo_previo = ajustado.get("modo")
        tramos.append(ajustado)
        hora_anterior_s = hasta_s
    if not tramos:
        return None
    ajustada = copy.deepcopy(opcion)
    ajustada.update({
        "salida": tramos[0]["desde"]["hora"],
        "llegada": tramos[-1]["hasta"]["hora"],
        # Para pintar la programada tachada con la prevista debajo.
        "salida_programada": opcion.get("salida_programada")
        or opcion.get("salida"),
        "llegada_programada": opcion.get("llegada_programada")
        or opcion.get("llegada"),
        # Las horas RT son HH:MM del dia: la llegada es del dia
        # siguiente cuando su hora absoluta supera la medianoche o
        # es anterior a la de salida.
        "llegada_dia_siguiente": (
            bool(opcion.get("llegada_dia_siguiente"))
            or hora_anterior_s >= 86400
            or hora_anterior_s < primera_salida_s),
        "duracion_min": max(
            0, round((hora_anterior_s - primera_salida_s) / 60)),
        "transbordos": opcion["transbordos"],
        "tiempo_real": any(t.get("tiempo_real") for t in tramos),
        "a_demanda": opcion.get("a_demanda", False),
        "tramos": tramos,
        "es_mejor": False,
        "motivo_mejor": None,
    })
    if ajustada.get("fecha"):
        try:
            fecha_obj = _datetime.strptime(
                ajustada["fecha"], "%Y-%m-%d").date()
            if ajustada["llegada_dia_siguiente"]:
                fecha_obj += _timedelta(days=1)
            ajustada["fecha_llegada"] = fecha_obj.isoformat()
        except (TypeError, ValueError):
            pass
    alternativas = []
    for alternativa in ajustada.get("lineas_alternativas") or []:
        indice = alternativa.get("tramo_indice")
        tramo = (tramos[indice]
                 if isinstance(indice, int) and 0 <= indice < len(tramos)
                 else None)
        if tramo is not None and tramo.get("tiempo_real"):
            retraso_alt = (estimaciones or {}).get(
                (alternativa.get("concesion"),
                 alternativa.get("trip_id")))
            if retraso_alt is None:
                retraso_alt = (estimaciones or {}).get(
                    alternativa.get("trip_id"))
            if retraso_alt != tramo.get("retraso_segundos"):
                continue
        alternativas.append(alternativa)
    ajustada["lineas_alternativas"] = alternativas
    return _anotar_transbordos(ajustada)


# ---------------------------------------------------------------------------
# Entrada principal
# ---------------------------------------------------------------------------

def _en_zaragoza_ciudad(nodo):
    """True si la parada (o su grupo fusionado) es de Zaragoza ciudad.

    Criterio con los datos que hay: localidad extraída del nombre
    igual a «Zaragoza» en algún registro del grupo. Un punto geo
    hereda las localidades de su parada más cercana.
    """
    if nodo is not None and "_en_zaragoza_ciudad" in nodo:
        return nodo["_en_zaragoza_ciudad"]
    localidades = set((nodo or {}).get("localidades") or set())
    if (nodo or {}).get("localidad"):
        localidades.add(nodo["localidad"])
    resultado = any(str(loc).strip().casefold() == "zaragoza"
                    for loc in localidades)
    if nodo is not None:
        nodo["_en_zaragoza_ciudad"] = resultado
    return resultado


def _servicio_sin_hora_publicada(clave_nodo, fecha):
    """(linea, telefono) si en la fecha pasa por el nodo una
    expedición a la demanda sin hora publicada (Alhambras/Olmos en
    la T09-22), o None. Sirve para no decir «no hay servicio»
    cuando sí lo hay pero el horario oficial no da la hora."""
    for viaje in obtener_viajes(fecha)["viajes"].values():
        for parada in viaje["paradas"]:
            if (parada["nodo"] == clave_nodo
                    and parada["salida_s"] is None
                    and _parada_es_a_demanda(viaje, parada["stop_id"])):
                return (viaje.get("short_name") or "",
                        viaje.get("telefono_reserva") or "")
    return None


def _vigencia_cercanias():
    """Vigencia conjunta de trenes en Aragon (C1 + LD)."""
    rangos = []
    for datos in (_datos_cercanias(), _datos_renfe_aragon()):
        vigencia = datos.get("vigencia") or {}
        try:
            rangos.append((
                _datetime.strptime(str(vigencia["desde"]),
                                   "%Y-%m-%d").date(),
                _datetime.strptime(str(vigencia["hasta"]),
                                   "%Y-%m-%d").date()))
        except (KeyError, TypeError, ValueError):
            continue
    if not rangos:
        return None
    return (min(r[0] for r in rangos), max(r[1] for r in rangos))


def planificar(origen, destino, fecha, hora=None, criterios=None,
               estimaciones_rt=None, todo_el_dia=False):
    """Planifica origen -> destino. Devuelve el payload publico.

    ``fecha``: date; ``hora``: "HH:MM" (salida mas temprana) o None
    (desde las 00:00); ``todo_el_dia``: True devuelve todas las
    salidas del dia (desde ``hora`` si se da, si no desde las 00:00)
    en vez de solo las 3 primeras; ``criterios``: {max_transbordos
    (0-3), max_a_pie_m (0-800), evitar_a_demanda (bool)}.
    ``estimaciones_rt``: {trip_id: retraso_s} o
    {(concesion, trip_id): retraso_s} para hoy (None = sin RT).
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
    if max_transbordos == 3:
        # Enumerar con 3 transbordos desde un punto geo multiplica
        # candidatos (310 desde Zaragoza) y en Render cortaba por
        # timeout. Con <=2 casi siempre hay opciones de todo el
        # dia; el 3er transbordo solo se busca si con 2 no hay
        # opciones o no cubren la tarde.
        resultado_2 = planificar(
            origen, destino, fecha, hora,
            {**criterios, "max_transbordos": 2},
            estimaciones_rt=estimaciones_rt,
            todo_el_dia=todo_el_dia)
        opciones_2 = resultado_2.get("opciones") or []
        ultima_salida = max(
            (op.get("salida") or "" for op in opciones_2),
            default="")
        if opciones_2 and (not todo_el_dia
                           or ultima_salida >= "16:00"):
            return resultado_2

    origen_clave, origen_nodo = resolver_punto(origen, radio_a_pie_m)
    destino_clave, destino_nodo = resolver_punto(destino, radio_a_pie_m)
    # Un punto geo es un nodo virtual: el Dijkstra parte de el y el
    # primer tramo es a pie hasta la parada (con su tiempo real).

    ambos_zaragoza = (_en_zaragoza_ciudad(origen_nodo)
                      and _en_zaragoza_ciudad(destino_nodo))
    # Dentro de Zaragoza solo tren y a pie: ningun tramo de autobus
    # TPA, tampoco saliendo a un pueblo y volviendo.
    permitir_autobus = not ambos_zaragoza
    extremo_tren = (origen_nodo.get("modo") == "tren"
                    or destino_nodo.get("modo") == "tren")
    base = {
        "origen": _punto_publico(origen_clave, origen_nodo),
        "destino": _punto_publico(destino_clave, destino_nodo),
        "fecha": fecha.isoformat(),
        "hora": hora_texto,
        "todo_el_dia": bool(todo_el_dia),
        # Indice en ``opciones`` de la marcada ``es_mejor`` (None si
        # no hay opciones) y el criterio con el que se marca.
        "mejor_opcion_indice": None,
        "criterio_mejor_opcion": CRITERIO_MEJOR_OPCION,
    }
    if extremo_tren:
        base["atribucion"] = _atribucion_renfe()
        base["atribucion_renfe"] = _atribucion_renfe()
        base["alertas_cercanias"] = []
        base["alertas_renfe"] = []

    if (ambos_zaragoza and not extremo_tren
            and origen_clave != destino_clave):
        # Regla de Daniel (2026-12-13): en las líneas del TPA no se
        # hacen trayectos dentro de Zaragoza ciudad (Clínico ->
        # estación es para los urbanos). Criterio: localidad
        # «Zaragoza» de la parada o de algún registro de su grupo
        # fusionado; los barrios rurales con localidad propia en los
        # datos (Casetas, Cartuja Baja) quedan fuera: Daniel lo
        # confirmó el 2026-12-13, quedan fuera de Zaragoza a estos
        # efectos y los trayectos desde/hacia ellos se permiten.
        # Entrar, salir y transbordar en Zaragoza viniendo de un
        # pueblo y yendo a otro sigue permitido. El tren si va
        # entre sus estaciones de Zaragoza: si un extremo es una
        # estacion, la busqueda sigue solo con tren y a pie.
        return {**base, "opciones": [],
                "motivo": ("Dentro de Zaragoza no se puede viajar en "
                           "las líneas interurbanas TPA: son para "
                           "salir o entrar de la ciudad."),
                "sugerencia": ("Mira las alternativas de ciudad: "
                               "a pie, Bizi, autobús urbano, tranvía "
                               "y tren entre estaciones.")}
    if origen_clave == destino_clave:
        # Misma parada (también fusionada: p. ej. Alagón T13/T14):
        # no hay trayecto que ofrecer, ni siquiera a pie.
        return {**base, "opciones": [],
                "motivo": "El origen y el destino son la misma parada.",
                "sugerencia": "Elige otra parada como destino."}

    indice_viajes = obtener_viajes(fecha)
    if not indice_viajes["viajes"]:
        # Sin ningun viaje en la red ese dia: casi siempre fuera de
        # vigencia (M13). Se distingue antes del inicio (se cita el
        # inicio, nunca el fin) y despues del fin (se cita el fin).
        rango = _rango_vigencia()
        if rango is None:
            motivo = "No hay servicio en la red TPA ese día."
        elif fecha < rango[0]:
            motivo = ("No hay servicio en la red TPA ese día. La vigencia "
                      "de los horarios oficiales empieza el "
                      f"{rango[0].isoformat()}.")
        elif fecha > rango[1]:
            motivo = ("No hay servicio en la red TPA ese día. La vigencia "
                      "de los horarios oficiales termina el "
                      f"{rango[1].isoformat()}.")
        else:
            motivo = "No hay servicio en la red TPA ese día."
        proxima = _proxima_fecha_con_servicio(
            origen_clave, origen_nodo, destino_clave, destino_nodo, fecha,
            max_transbordos, radio_a_pie_m, evitar_a_demanda,
            permitir_autobus=permitir_autobus)
        if proxima is not None:
            sugerencia = ("La próxima fecha con servicio es el "
                          f"{proxima.isoformat()}.")
        else:
            sugerencia = ("No hay ruta en los próximos 14 días con "
                          "los criterios elegidos. Prueba con otra "
                          "fecha dentro de la vigencia.")
        return {**base, "opciones": [], "motivo": motivo,
                "sugerencia": sugerencia,
                "proxima_fecha_disponible":
                    proxima.isoformat() if proxima else None}

    # Enumerar por primera salida (I2): cada primera subida factible
    # desde el origen se prueba con su frontera Pareto (I3b). Con
    # hora se devuelven las 3 de llegada mas temprana; todo el dia,
    # todas las salidas del dia (tope de seguridad: 40).
    prometedores = _viajes_prometedores(
        destino_clave, destino_nodo, fecha, max_transbordos, radio_a_pie_m,
        permitir_autobus=permitir_autobus)
    candidatos = _primeras_salidas(
        origen_clave, origen_nodo, fecha, salida_min_s, prometedores,
        radio_a_pie_m, permitir_autobus=permitir_autobus)
    opciones = []
    vistos = set()
    max_candidatos = 400 if todo_el_dia else 100
    lista_candidatos = candidatos[:max_candidatos]
    if todo_el_dia and len(lista_candidatos) > 120:
        # Desde un punto geo en Zaragoza hay 300+ primeras
        # subidas prometedoras y enumerarlas todas en Render
        # cortaba por timeout. Directos: todos. Con transbordo:
        # la primera de cada linea/parada/hora (las demas de esa
        # hora llegan dominadas casi siempre y el filtrado las
        # quitaba); asi quedan salidas de todo el dia.
        _nodos = dict(obtener_nodos()["nodos"])
        if destino_clave.startswith("geo:"):
            _nodos[destino_clave] = destino_nodo
        _rejilla = _obtener_rejilla(_nodos)
        _destino_set = {destino_clave} | {
            v for v, *_r in _vecinos_a_pie(
                destino_nodo, _nodos, _rejilla, radio_a_pie_m,
                clave_nodo=destino_clave, cacheable=True)}
        _viajes = indice_viajes["viajes"]
        _vistos_grupo = set()
        _podados = []
        for _dep, _tid, _idx, _nodo in lista_candidatos:
            _viaje = _viajes.get(_tid) or {}
            _directo = any(
                parada["nodo"] in _destino_set
                for parada in _viaje.get("paradas", [])[_idx + 1:])
            if not _directo:
                _grupo = (_viaje.get("short_name")
                          or _viaje.get("route_id"),
                          _nodo, _dep // 3600)
                if _grupo in _vistos_grupo:
                    continue
                _vistos_grupo.add(_grupo)
            _podados.append((_dep, _tid, _idx, _nodo))
        lista_candidatos = _podados
    for i, (_dep, trip_id, idx, _nodo) in enumerate(lista_candidatos):
        fronteras = _buscar_una_opcion(
            origen_clave, origen_nodo, destino_clave, destino_nodo, fecha,
            salida_min_s, max_transbordos, radio_a_pie_m,
            evitar_a_demanda, primer_boarding=(trip_id, idx),
            permitir_autobus=permitir_autobus)
        _agregar_opciones(opciones, vistos, fronteras, estimaciones_rt,
                          fecha=fecha)
        if not todo_el_dia and len(opciones) >= MAX_OPCIONES:
            # Con hora basta con las 3 de llegada mas temprana entre
            # salidas distintas: una salida posterior no puede llegar
            # antes que la 3a si sale despues de ella. Se para al ver
            # la primera que ya no mejora (sobre opciones filtradas,
            # que son las que se devuelven).
            filtradas = _filtrar_dominadas(opciones)
            mejores = {}
            for o in filtradas:
                clave_dep = _primera_salida_bus(o)
                actual = mejores.get(clave_dep)
                if (actual is None
                        or (_llegada_abs(o), o["duracion_min"])
                        < (_llegada_abs(actual), actual["duracion_min"])):
                    mejores[clave_dep] = o
            distintas = sorted(
                mejores.values(),
                key=lambda o: (_llegada_abs(o), o["duracion_min"]))
            if len(distintas) >= MAX_OPCIONES:
                tercera = _llegada_abs(distintas[MAX_OPCIONES - 1])
                siguiente = (lista_candidatos[i + 1][0]
                             if i + 1 < len(lista_candidatos) else None)
                if siguiente is None or siguiente > tercera:
                    break
    if not opciones:
        # Red de seguridad: la enumeracion solo mira subidas a pie
        # desde el origen (y sus vecinos); una ruta con una primera
        # subida mas lejana (a pie en cadena) la encuentra la
        # busqueda sin forzar.
        fronteras = _buscar_una_opcion(
            origen_clave, origen_nodo, destino_clave, destino_nodo, fecha,
            salida_min_s, max_transbordos, radio_a_pie_m, evitar_a_demanda,
            permitir_autobus=permitir_autobus)
        _agregar_opciones(opciones, vistos, fronteras, estimaciones_rt,
                          fecha=fecha)

    if not opciones:
        # Motivos que distinguen la causa (M1): ya no quedan salidas
        # hoy / no hay ruta con los criterios / no hay servicio.
        sin_hora = (_servicio_sin_hora_publicada(origen_clave, fecha)
                    or _servicio_sin_hora_publicada(destino_clave, fecha))
        vigencia_c1 = _vigencia_cercanias() if extremo_tren else None
        if vigencia_c1 and not (vigencia_c1[0] <= fecha
                                <= vigencia_c1[1]):
            motivo = ("No hay trenes en Aragón ese día: los "
                      "horarios de Renfe disponibles van del "
                      f"{vigencia_c1[0].isoformat()} al "
                      f"{vigencia_c1[1].isoformat()}.")
            sugerencia = ("Prueba con una fecha dentro de esos "
                          "horarios o con una parada de autobús.")
        elif ambos_zaragoza and extremo_tren:
            motivo = ("Dentro de Zaragoza el autobús de estas líneas "
                      "no se puede usar: el tren sí "
                      "va entre sus estaciones (Delicias, Portillo, "
                      "Goya y Miraflores), pero no hay una conexión "
                      "así entre esos dos puntos ese día.")
            sugerencia = ("Elige dos estaciones de tren o "
                          "una parada de fuera de Zaragoza.")
        elif _rango_vigencia() and not (
                _rango_vigencia()[0] <= fecha <= _rango_vigencia()[1]):
            # Fuera de la vigencia de autobuses puede seguir habiendo
            # trenes (su vigencia es otra): si no salio ruta, el
            # motivo cita el limite de autobuses que corresponda.
            rango = _rango_vigencia()
            if fecha < rango[0]:
                motivo = ("No hay servicio en la red TPA ese día. La "
                          "vigencia de los horarios oficiales empieza "
                          f"el {rango[0].isoformat()}.")
            else:
                motivo = ("No hay servicio en la red TPA ese día. La "
                          "vigencia de los horarios oficiales termina "
                          f"el {rango[1].isoformat()}.")
            sugerencia = ("Prueba con otra fecha dentro de la "
                          "vigencia.")
        elif sin_hora:
            linea_sin_hora, telefono_sin_hora = sin_hora
            motivo = (
                "Ese trayecto pasa por una parada a la demanda sin "
                "hora publicada en el horario oficial"
                + (f" (línea {linea_sin_hora})" if linea_sin_hora else "")
                + ": no se puede planificar con una hora que no "
                "consta. Hay que reservar"
                + (f" en el {telefono_sin_hora}" if telefono_sin_hora
                   else "")
                + " y allí confirman la hora de paso.")
            sugerencia = ("Llama para reservar o elige una parada "
                          "cercana con hora publicada.")
        elif evitar_a_demanda:
            motivo = ("No hay ruta sin tramos a la demanda entre esas "
                      "paradas: la única conexión exige reserva previa.")
            sugerencia = ("Quita la opción «Evitar tramos a la demanda» "
                          "para ver la ruta con su teléfono de reserva.")
        elif _buscar_ruta_existe(
                origen_clave, origen_nodo, destino_clave, destino_nodo,
                fecha, 0, max_transbordos, radio_a_pie_m, False,
                permitir_autobus=permitir_autobus):
            motivo = (f"Ya no quedan salidas de {origen_nodo.get('name')} "
                      f"a {destino_nodo.get('name')} el "
                      f"{fecha.isoformat()} después de las "
                      f"{hora_texto}.")
            sugerencia = "Prueba mañana o con otra fecha."
        elif _buscar_ruta_existe(
                origen_clave, origen_nodo, destino_clave, destino_nodo,
                fecha, 0, MAX_TRANSBORDOS_MAX, RADIO_A_PIE_M_MAX, False,
                permitir_autobus=permitir_autobus):
            # Hay ruta ese día relajando criterios (p. ej. con
            # transbordo), pero eso no quita que otro día cercano la
            # haya cumpliendo los elegidos (Trasobares -> Illueca sin
            # transbordo: lunes no, jueves sí): la próxima fecha se
            # busca igualmente abajo, con los criterios elegidos.
            motivo = (f"No hay ruta de {origen_nodo.get('name')} a "
                      f"{destino_nodo.get('name')} ese día con los "
                      f"criterios elegidos.")
            sugerencia = ("Prueba con más transbordos o más distancia "
                          "a pie.")
        else:
            motivo = (f"No hay servicio de {origen_nodo.get('name')} a "
                      f"{destino_nodo.get('name')} ese día.")
            sugerencia = ("Prueba con otra fecha o con una parada "
                          "cercana.")
        # Sea cual sea la causa, si en los próximos 14 días hay ruta
        # cumpliendo los criterios elegidos se sugiere esa fecha
        # siempre (antes solo en la rama «sin servicio»: en la de
        # «criterios» nunca salía, aunque la hubiera).
        proxima = _proxima_fecha_con_servicio(
            origen_clave, origen_nodo, destino_clave, destino_nodo,
            fecha, max_transbordos, radio_a_pie_m, evitar_a_demanda,
            permitir_autobus=permitir_autobus)
        if proxima is not None:
            sugerencia = (f"La próxima fecha con servicio es el "
                          f"{proxima.isoformat()}. " + sugerencia)
        elif not sin_hora:
            sugerencia = ("No hay ruta en los próximos 14 días con "
                          "los criterios elegidos. " + sugerencia)
        return {**base, "opciones": [], "motivo": motivo,
                "sugerencia": sugerencia,
                "proxima_fecha_disponible":
                    proxima.isoformat() if proxima else None}

    # Duplicados exactos fuera antes de filtrar/seleccionar, para
    # que no ocupen sitio en el tope del dia ni en las 3 con hora
    # (la otra linea queda en lineas_alternativas).
    opciones = _fusionar_duplicadas(opciones)
    opciones = _filtrar_dominadas(opciones)
    if todo_el_dia:
        opciones = _ordenar_opciones(opciones, True)[:limite_opciones]
    else:
        opciones = _seleccionar_con_hora(opciones)
    # Orden final, fecha, espera de transbordos y mejor marcada.
    opciones = finalizar_opciones(opciones, fecha=fecha,
                                  todo_el_dia=todo_el_dia)
    # Origen geo: el primer tramo a pie ya viene del Dijkstra (el nodo
    # virtual es el origen de la busqueda); no hay que anteponer nada.
    if any(opcion.get("hay_tren") for opcion in opciones):
        base["atribucion"] = _atribucion_renfe()
        base["atribucion_renfe"] = _atribucion_renfe()
        base.setdefault("alertas_cercanias", [])
        base.setdefault("alertas_renfe", [])
    return {**base, "opciones": opciones,
            "mejor_opcion_indice": _indice_mejor(opciones),
            "motivo": None, "sugerencia": None}
