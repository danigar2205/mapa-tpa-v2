"""Rutas de paradas de la API v2: busqueda, detalle y salidas unificadas.

Blueprint propio con el mismo prefijo /api/v2 (se registra junto al resto
en create_app). Reutiliza los helpers de api.v2 (mapa fusionado, horarios
programados como funcion pura).
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
import threading
import time
import unicodedata
from datetime import datetime, timedelta

from flask import Blueprint, current_app, jsonify, request

from .. import cercanias as cercanias
from .. import urbanos_zaragoza as urbanos_zgz
from .. import config as config
from .. import state as state
from ..data import datasets as datasets
from ..dominio import demanda as demanda
from ..dominio import horarios as horarios
from ..dominio import recorrido as recorrido
from ..gtfsrt import llegadas as llegadas
from ..gtfsrt import registro as registro_rt
from ..cache_swr import CacheSWR
from .v2 import (_construir_mapa, _error, _payload_bytes,
                 _servir_bytes, obtener_horarios_parada)

bp_paradas = Blueprint("api_v2_paradas", __name__, url_prefix="/api/v2")


def _normalizar_texto(valor):
    """Texto sin tildes y en minusculas, para buscar sin depender de tildes."""
    texto = unicodedata.normalize("NFKD", str(valor or "").casefold())
    return "".join(c for c in texto if not unicodedata.combining(c))


def _tokenizar_consulta(texto):
    """Palabras de la consulta normalizadas (tildes fuera, guiones,
    espacios y otros signos como separadores): «T13 01», «T13-01» y
    «T13_01» son la misma consulta; «Zaragoza Calatayud» son dos
    palabras, en cualquier orden."""
    texto_norm = _normalizar_texto(texto)
    return [t for t in re.split(r"[^a-z0-9]+", texto_norm) if t]


def _tokens_en_texto(tokens, *textos):
    """True si cada token aparece (subcadena) en alguno de los textos
    dados (normalizados y con el tipo de vía canonizado). Los tokens
    pueden repartirse entre textos: «Zaragoza Calatayud» casa con una
    parada de Zaragoza servida por una linea «Calatayud - Zaragoza»."""
    normalizados = [_canonizar_via(_normalizar_texto(t))
                    for t in textos if t]
    return all(
        any(token in texto for texto in normalizados)
        for token in tokens
    )


# Equivalencias de tipo de vía: el GTFS abrevia («Av. Zaragoza, 21»,
# «Avda. Pirineos, 13», «Pso. Isabel la Católica, 2», «C/Mayor») y el
# usuario escribe la palabra entera («Avenida Zaragoza»): sin
# equivalencia la parada no aparecía. Se canoniza a la palabra
# completa tanto en la consulta como en los textos buscados.
_EQUIVALENCIAS_VIA = {
    "av": "avenida",
    "avda": "avenida",
    "c": "calle",
    "pso": "paseo",
    "pza": "plaza",
    "ctra": "carretera",
    "gta": "glorieta",
    "cmno": "camino",
    "urb": "urbanizacion",
    "pol": "poligono",
    "ind": "industrial",
}
_PATRONES_VIA = [
    (re.compile(r"\bpol\.?\s*ind\.?\b"), "poligono industrial"),
    (re.compile(r"\bavda\.?\b"), "avenida"),
    (re.compile(r"\bav\.?\b"), "avenida"),
    (re.compile(r"\bc/"), "calle "),
    (re.compile(r"\bpso\.?\b"), "paseo"),
    (re.compile(r"\bpza\.?\b"), "plaza"),
    (re.compile(r"\bctra\.?\b"), "carretera"),
    (re.compile(r"\bgta\.?\b"), "glorieta"),
    (re.compile(r"\bcmno\.?\b"), "camino"),
    (re.compile(r"\burb\.?\b"), "urbanizacion"),
    (re.compile(r"\bpol\.?\b"), "poligono"),
    (re.compile(r"\bind\.?\b"), "industrial"),
]


def _canonizar_via(texto_norm):
    """Texto normalizado con el tipo de vía en palabra completa."""
    for patron, palabra in _PATRONES_VIA:
        texto_norm = patron.sub(palabra, texto_norm)
    # La abreviatura puede dejar su punto («av. zaragoza» ->
    # «avenida. zaragoza»): fuera, para que la frase case.
    return re.sub(
        r"\b(avenida|calle|paseo|plaza|carretera|glorieta|camino|"
        r"urbanizacion|poligono|industrial)\.",
        r"\1", texto_norm)


def _canonizar_tokens(tokens):
    """Tokens de la consulta con el tipo de vía en palabra completa."""
    return [_EQUIVALENCIAS_VIA.get(t, t) for t in tokens]


# Alias coloquiales de paradas reales: palabra buscada -> palabras del
# nombre oficial GTFS. «Delicias» es la Estación Intermodal de
# Zaragoza; «Intermodal» ya funciona por nombre. No inventar alias:
# solo nombres que corresponden a paradas reales.
ALIAS_PARADAS = {
    "delicias": ("estacion", "intermodal"),
}


def _variantes_tokens(tokens):
    """Listas de tokens a probar: la consulta tal cual y, si alguna
    palabra es un alias conocido, la consulta con el alias expandido
    a las palabras del nombre oficial (I5)."""
    variantes = [tokens]
    expandidos = []
    cambio = False
    for token in tokens:
        if token in ALIAS_PARADAS:
            expandidos.extend(ALIAS_PARADAS[token])
            cambio = True
        else:
            expandidos.append(token)
    if cambio:
        variantes.append(expandidos)
    return variantes


_PALABRAS_VACIAS_BUSQUEDA = {
    "de", "del", "la", "las", "el", "los", "en", "y", "a",
}


def _tokens_en_nombre(tokens, *textos):
    """AND estricto: cada palabra de la consulta (sin vacías) debe
    ser prefijo de alguna palabra del nombre/localidad/líneas.

    Antes los tokens podían repartirse entre el nombre y el nombre
    largo de la línea, y «Avenida Zaragoza» devolvía paradas con
    solo «Avenida» en un pueblo de una línea a Zaragoza, y
    «Alagón Marquesina» devolvía Bardallur/Belchite. El corredor
    (nombre largo) queda como reserva si no hay ningún AND.
    """
    utiles = [t for t in tokens
              if t not in _PALABRAS_VACIAS_BUSQUEDA] or list(tokens)
    palabras = []
    for texto in textos:
        if texto:
            palabras.extend(_tokenizar_consulta(
                _canonizar_via(_normalizar_texto(texto))))
    return all(any(
        palabra == token if token.isdigit()
        else palabra.startswith(token) for palabra in palabras)
               for token in utiles)


_CACHE_BUSQUEDA_PARADAS = {}
# Single-flight de búsqueda: sin esto, cada reintento de la app
# lanzaba otra exploración completa de las 15 concesiones y las
# copias se robaban la CPU (estampida tras despliegue).
_LOCK_BUSQUEDA_PARADAS = threading.Lock()
_CANDADOS_BUSQUEDA_PARADAS = {}
_INDICE_CERCANIA = None
_LOCK_INDICE_CERCANIA = threading.Lock()
_CACHE_SALIDAS_FUTURAS = {}
# Salidas de hoy: construirlas (grupo Intermodal con trenes y RT)
# cuesta ~2,5 s en vivo en la CPU gratuita; la web y la app las
# piden repetidas. Caché corta de 15 s: las horas son absolutas y
# la cuenta atrás se recalcula en el cliente.
_CACHE_SALIDAS_HOY = CacheSWR(
    ttl_segundos=15, max_obsoleto_segundos=180, max_entradas=256)
_TTL_SALIDAS_HOY_S = 15


def _validar_limite(valor_texto, por_defecto=20):
    """limite de la API: entero entre 1 y 50 (M12). Devuelve
    (limite, mensaje_de_error): limite=0 o negativo ya no se silencia
    a 1, es un 400; por encima de 50 se recorta (comportamiento
    anterior)."""
    try:
        limite = int(valor_texto if valor_texto is not None
                     else str(por_defecto))
    except (TypeError, ValueError):
        return None, "limite no válido"
    if limite < 1:
        return None, "limite debe ser 1 o más (máximo 50)"
    return min(50, limite), None




def _distancia_m(lat1, lon1, lat2, lon2):
    """Distancia haversine en metros (linea recta, sin calles)."""
    radio = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = (math.sin(dp / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2)
    return 2 * radio * math.asin(math.sqrt(a))




def _ids_fusionados(dataset, stop_id):
    """Todos los stop_id del marcador (fusionado) de una parada."""
    ids = {str(stop_id)}
    for paradas in dataset["map"].get("stops", {}).values():
        for parada in paradas:
            grupo = {
                str(v) for v in (parada.get("stop_ids") or [
                    parada.get("id") or parada.get("stop_id") or ""]) if v
            }
            if str(stop_id) in grupo:
                ids |= grupo
    return ids




def _parada_en_mapa(dataset, codigo, stop_id):
    """Parada fusionada (con lineas y stop_ids) o None si no existe."""
    rutas, paradas = _construir_mapa(dataset, codigo)
    for parada in paradas:
        ids = {str(parada.get("id") or parada.get("stop_id") or "")}
        ids |= {str(v) for v in (parada.get("stop_ids") or []) if v}
        if str(stop_id) in ids:
            return parada, rutas
    return None, rutas




def _normalizar_nombre_fisico(nombre):
    """Nombre para comparar paradas fisicas: minusculas y espacios
    colapsados. El GTFS y los PDF escriben la misma marquesina con
    distinta capitalización (Huesca: «Estación de autobuses» en el
    GTFS de la T01 y «Estación de Autobuses» en el PDF de la T04).
    La misma que en app/dominio/planificador.py.
    """
    if not nombre:
        return None
    normalizado = " ".join(str(nombre).split()).casefold()
    return normalizado or None


# Misma parada fisica: mismo nombre normalizado a esta distancia o
# menos en linea recta. Cubre marquesinas registradas con coordenadas
# que difieren decenas de metros (Huesca T01/T04, 59 m) y no solo
# unos metros (Alagón T13/T14, 7 m). La misma que en
# app/dominio/planificador.py (UMBRAL_FUSION_FISICA_M).
UMBRAL_FUSION_FISICA_M = 100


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


def _clave_fisica(nombre, lat, lon):
    """Clave de parada fisica: el nombre normalizado.

    La misma que en app/dominio/planificador.py
    (``_clave_fisica_nodo``). La clave ya no lleva coordenadas: dos
    concesiones pueden registrar la misma marquesina con coordenadas
    que difieren decenas de metros (Huesca T01/T04, 59 m; Alagón
    T13/T14, 7 m); la cercanía se comprueba aparte con
    ``_misma_parada_fisica`` (<=100 m). Sin nombre no hay clave
    fisica. lat/lon se aceptan por compatibilidad con las llamadas
    existentes y no forman parte de la clave.
    """
    return _normalizar_nombre_fisico(nombre)


def _grupo_fisico_parada(nombre, lat, lon, codigos=None):
    """Miembros de la misma parada fisica en cada concesion revisada.

    Devuelve [{concesion, stop_id, stop_ids, lineas,
    a_demanda_exclusiva, lat, lon}] con el mismo nombre normalizado
    y a 100 m o menos en linea recta. Nunca inventa paradas: solo
    agrupa las que ya existen con el mismo nombre en la misma
    ubicacion aproximada.
    """
    if _normalizar_nombre_fisico(nombre) is None:
        return []
    codigos = codigos or sorted(datasets.CONCESIONES_REVISADAS)
    grupo = []
    for codigo in codigos:
        dataset = state.obtener_dataset_gtfs(codigo)
        _, paradas = _construir_mapa(dataset, codigo)
        for parada in paradas:
            if not _misma_parada_fisica(
                    nombre, lat, lon, parada.get("name"),
                    parada.get("lat"), parada.get("lon")):
                continue
            grupo.append({
                "concesion": codigo,
                "stop_id": str(parada.get("id") or parada.get("stop_id") or ""),
                "stop_ids": list(parada.get("stop_ids") or [
                    parada.get("id") or parada.get("stop_id") or ""]),
                "lineas": list(parada.get("lineas", [])),
                "a_demanda_exclusiva": bool(
                    parada.get("a_demanda_exclusiva")),
                "lat": parada.get("lat"),
                "lon": parada.get("lon"),
            })
    return grupo


def _resolver_miembro_grupo(stop_id, concesion_objetivo):
    """Miembro de la parada física en la concesión pedida, o None.

    El buscador devuelve un stop_id representante del grupo (p. ej.
    el de la T01 en la Intermodal); pedir sus salidas con
    concesion=T05 daba 404 aunque la T05 para en esa misma parada.
    Se resuelve al registro de la concesión pedida dentro del
    grupo físico. Devuelve (concesion, dataset, parada, rutas).
    """
    for codigo in sorted(datasets.CONCESIONES_REVISADAS):
        dataset = state.obtener_dataset_gtfs(codigo)
        parada, _ = _parada_en_mapa(dataset, codigo, stop_id)
        if parada is None:
            continue
        for miembro in _grupo_fisico_parada(
                parada.get("name"), parada.get("lat"),
                parada.get("lon")):
            if miembro["concesion"] != concesion_objetivo:
                continue
            dataset_m = state.obtener_dataset_gtfs(
                miembro["concesion"])
            parada_m, rutas_m = _parada_en_mapa(
                dataset_m, miembro["concesion"], miembro["stop_id"])
            if parada_m is not None:
                return (miembro["concesion"], dataset_m,
                        parada_m, rutas_m)
        return None
    return None


def _claves_cluster_busqueda(resultados):
    """Id de cluster por fila de búsqueda: mismo nombre normalizado
    y a UMBRAL_FUSION_FISICA_M o menos en linea recta (union-find
    dentro de cada nombre). Las filas sin nombre devuelven None (no
    se agrupan). El id es el índice del primer miembro del cluster,
    estable dentro de la llamada. Autobús y tren nunca se fusionan
    en una fila aunque compartan nombre y sitio («Teruel. Estación
    de tren» es parada de autobús y estación Regional: son dos
    filas, cada una con sus salidas).
    """
    claves = [None] * len(resultados)
    por_nombre = {}
    for indice, item in enumerate(resultados):
        clave = _clave_fisica(item.get("name"), item.get("lat"),
                              item.get("lon"))
        if clave is None:
            continue
        por_nombre.setdefault(
            (clave, item.get("modo") or "autobus"), []).append(indice)
    for indices in por_nombre.values():
        padre = {i: i for i in indices}

        def raiz(x):
            while padre[x] != x:
                padre[x] = padre[padre[x]]
                x = padre[x]
            return x

        for pos, i in enumerate(indices):
            for j in indices[pos + 1:]:
                try:
                    cerca = (_distancia_m(
                        float(resultados[i].get("lat")),
                        float(resultados[i].get("lon")),
                        float(resultados[j].get("lat")),
                        float(resultados[j].get("lon")))
                        <= UMBRAL_FUSION_FISICA_M)
                except (TypeError, ValueError):
                    cerca = False
                if cerca and raiz(i) != raiz(j):
                    padre[raiz(j)] = raiz(i)
        for i in indices:
            claves[i] = raiz(i)
    return claves



def _con_resultados_zaragoza(payload, tokens, concesion_param,
                             localidad_param, punto):
    """Añade urbano/tranvía/Bizi al buscador principal.

    Integrados en la misma respuesta (clave ``zaragoza``), sin
    sección aparte: «Coso», «Avenida Academia» o «Plaza España»
    encuentran también la parada urbana, la del tranvía y la
    estación Bizi, con minutos/bicis reales. No se guarda en la
    caché de búsqueda (lleva dato en vivo) y una fuente caída
    no tumba la búsqueda TPA/tren: se anota en
    ``fuentes_sin_dato_zaragoza``. Con concesión, localidad o
    cercanía no se mezcla (ahí manda ese filtro; la cercanía ya
    tiene /cerca-de con todos los modos)."""
    if concesion_param or localidad_param or punto is not None:
        return payload
    # Consultas de estación/localidad ya resueltas por TPA/tren:
    # no despertar las tres fuentes municipales. Al teclear,
    # cada búsqueda lanzaba urbano+tranvía+Bizi y en la CPU
    # gratuita eso encolaba hasta colgar también raíz/registro
    # (2026-12-29 23:42, «Zaragoza intermodal» sin respuesta).
    if set(tokens) & {"intermodal", "delicias", "estacion",
                      "tren", "renfe", "c1", "regional"}:
        return payload
    paradas_payload = payload.get("paradas") or []
    if paradas_payload and "zaragoza" not in tokens and tokens[:2] != ["plaza", "espana"]:
        localidades = {_normalizar_texto(i.get("localidad") or "")
                       for i in paradas_payload}
        if localidades and "zaragoza" not in localidades:
            return payload
    try:
        resultados, sin_dato = urbanos_zgz.buscar_zaragoza(tokens)
    except Exception:
        resultados, sin_dato = [], ["urbano", "tranvia", "bizi"]
    if not resultados and not sin_dato:
        return payload
    payload = dict(payload)
    # «Plaza España Zaragoza» con resultados reales de ciudad:
    # las homónimas de pueblos no deben salir como paradas TPA
    # antes que Zaragoza; quedan lugares/ciudad y, si las hay,
    # paradas TPA de la propia capital.
    if (resultados and len(tokens) >= 3
            and tokens[-1] in ("zaragoza", "huesca", "teruel")):
        payload["paradas"] = [
            i for i in payload.get("paradas") or []
            if _normalizar_texto(i.get("localidad") or "") == tokens[-1]]
        payload["total"] = len(payload["paradas"])
        payload["truncado"] = False
        payload["hay_mas"] = False
        payload["localidades"] = [
            x for x in payload.get("localidades") or []
            if _normalizar_texto(x.get("localidad") or "") == tokens[-1]]
        payload["total_localidades"] = len(payload["localidades"])
    payload["zaragoza"] = resultados
    if resultados:
        payload["atribucion_zaragoza"] = urbanos_zgz.ATRIBUCION
    if sin_dato:
        payload["fuentes_sin_dato_zaragoza"] = sin_dato
    return payload


def _indice_cercania():
    """Índice estático de paradas TPA+tren ya fusionadas.

    Se construye una vez por despliegue (precalentado al
    arrancar): antes cada búsqueda por cercanía recorría las
    15 concesiones, clusterizaba la misma parada física y
    calculaba localidades/relevancia para quedarse con unas
    decenas; en la CPU gratuita eso pasaba de 18 s y cerca-de
    llegaba tarde a la app («Sin conexión», 2026-12-30).
    Consultar el índice es solo caja envolvente + distancia.
    """
    global _INDICE_CERCANIA
    if _INDICE_CERCANIA is not None:
        return _INDICE_CERCANIA
    with _LOCK_INDICE_CERCANIA:
        if _INDICE_CERCANIA is not None:
            return _INDICE_CERCANIA
        try:
            guardado = json.loads((
                Path(__file__).resolve().parent.parent.parent
                / "data" / "indice_cercania.json"
            ).read_text(encoding="utf-8"))["paradas"]
            if guardado:
                _INDICE_CERCANIA = guardado
                return guardado
        except Exception:
            pass
        resultados = []
        for codigo in sorted(datasets.CONCESIONES_REVISADAS):
            dataset = state.obtener_dataset_gtfs(codigo)
            _rutas, paradas = _construir_mapa(dataset, codigo)
            for parada in paradas:
                try:
                    lat = float(parada.get("lat"))
                    lon = float(parada.get("lon"))
                except (TypeError, ValueError):
                    continue
                resultados.append({
                    "stop_id": str(parada.get("id")
                                   or parada.get("stop_id") or ""),
                    "stop_ids": list(parada.get("stop_ids") or [
                        parada.get("id")
                        or parada.get("stop_id") or ""]),
                    "name": str(parada.get("name", "")),
                    "localidad": parada.get("localidad"),
                    "lat": lat, "lon": lon,
                    "concesion": codigo,
                    "lineas": list(parada.get("lineas", [])),
                    "modo": "autobus",
                    "a_demanda_exclusiva": bool(
                        parada.get("a_demanda_exclusiva")),
                })
        for item_tren in cercanias.buscar_estaciones(
                [], None, None, None):
            resultados.append(dict(item_tren))
        # Misma parada física entre concesiones: una sola fila,
        # fusionada una vez aquí y no en cada petición.
        claves = _claves_cluster_busqueda(resultados)
        grupos, orden = {}, []
        for item, clave in zip(resultados, claves):
            if clave is None:
                item["concesiones"] = [item["concesion"]]
                orden.append(item)
                continue
            grupo = grupos.get(clave)
            if grupo is None:
                grupo = dict(item)
                grupo["stop_ids"] = list(item.get("stop_ids", []))
                grupo["lineas"] = list(item.get("lineas", []))
                grupo["concesiones"] = [item["concesion"]]
                grupos[clave] = grupo
                orden.append(grupo)
                continue
            for sid in item.get("stop_ids", []):
                if sid and sid not in grupo["stop_ids"]:
                    grupo["stop_ids"].append(sid)
            for linea in item.get("lineas", []):
                if linea not in grupo["lineas"]:
                    grupo["lineas"].append(linea)
            if item["concesion"] not in grupo["concesiones"]:
                grupo["concesiones"].append(item["concesion"])
            grupo["a_demanda_exclusiva"] = (
                grupo.get("a_demanda_exclusiva")
                and item.get("a_demanda_exclusiva"))
        _INDICE_CERCANIA = orden
        return orden


def precalentar_indice_cercania():
    _indice_cercania()


def indice_cercania_listo():
    return _INDICE_CERCANIA is not None


_PRECALENTANDO_INDICE = False


def lanzar_precalentado_indice():
    """Precalienta en segundo plano una sola vez; cerca-de en
    frío responde parcial sin esperar al candado del índice."""
    global _PRECALENTANDO_INDICE
    if _INDICE_CERCANIA is not None or _PRECALENTANDO_INDICE:
        return
    _PRECALENTANDO_INDICE = True

    def _hilo():
        global _PRECALENTANDO_INDICE
        try:
            _indice_cercania()
        except Exception:
            pass
        finally:
            _PRECALENTANDO_INDICE = False

    threading.Thread(target=_hilo, daemon=True,
                     name="indice-cercania").start()


def _buscar_cercania_indice(punto, radio, limite):
    """Paradas TPA+tren cerca de un punto desde el índice."""
    dlat_max = radio / 111_320.0
    cos_lat = max(0.2, math.cos(math.radians(punto[0])))
    dlon_max = radio / (111_320.0 * cos_lat)
    resultados = []
    for plantilla in _indice_cercania():
        lat, lon = plantilla.get("lat"), plantilla.get("lon")
        if lat is None or lon is None:
            continue
        if (abs(lat - punto[0]) > dlat_max
                or abs(lon - punto[1]) > dlon_max):
            continue
        dist = _distancia_m(punto[0], punto[1], lat, lon)
        if dist > radio:
            continue
        item = dict(plantilla)
        item["stop_ids"] = list(plantilla.get("stop_ids") or [])
        item["lineas"] = list(plantilla.get("lineas") or [])
        item["concesiones"] = list(
            plantilla.get("concesiones") or [item.get("concesion")])
        item["distancia_m"] = round(dist)
        resultados.append(item)
    resultados.sort(key=lambda i: i["distancia_m"])
    localidades, por_localidad = [], {}
    for item in resultados:
        loc = item.get("localidad")
        if not loc:
            continue
        entrada = por_localidad.get(loc)
        if entrada is None:
            entrada = {
                "localidad": loc, "total": 0,
                "parada_principal": {
                    "stop_id": item["stop_id"],
                    "name": item["name"],
                    "concesion": item["concesion"],
                    "concesiones": list(item["concesiones"]),
                    "lineas": list(item["lineas"]),
                    "modo": item.get("modo", "autobus"),
                },
            }
            por_localidad[loc] = entrada
            localidades.append(entrada)
        entrada["total"] += 1
    payload = {
        "paradas": resultados[:limite],
        "total": len(resultados),
        "truncado": len(resultados) > limite,
        "hay_mas": len(resultados) > limite,
        "limite": limite,
        "localidad": None,
        "localidades": localidades[:20],
        "total_localidades": len(localidades),
    }
    if any(i.get("modo") == "tren" for i in resultados):
        payload["atribucion_renfe"] = cercanias.ATRIBUCION
    return payload


@bp_paradas.route("/paradas", methods=["GET"])
def buscar_paradas():
    """Busqueda de paradas por texto y/o cercania (nuevo en v2).

    ?q= texto (nombre, localidad o linea), ?cerca=lat,lon con ?radio_m=
    (por defecto 2000 m), ?concesion= para limitar, ?limite= (max. 50).
    ?localidad=<exacta> devuelve TODAS las paradas de esa localidad
    (sin capar a 50; total/hay_mas explicitos), con concesiones,
    lineas y marca de demanda: es la lista completa del pueblo que
    pide la vista /localidad/<pueblo>, que buscando por nombre se
    truncaba en pueblos grandes.
    """
    texto = (request.args.get("q") or "").strip()
    localidad_param = (request.args.get("localidad") or "").strip()
    cerca = (request.args.get("cerca") or "").strip()
    try:
        radio = float(request.args.get("radio_m", "2000"))
    except ValueError:
        return _error("radio_m no válido", 400)
    limite, error_limite = _validar_limite(
        request.args.get("limite", "20"))
    if error_limite is not None:
        return _error(error_limite, 400)
    concesion_param = (request.args.get("concesion") or "").upper()
    punto = None
    if cerca:
        try:
            lat_txt, lon_txt = cerca.split(",", 1)
            punto = (float(lat_txt), float(lon_txt))
        except ValueError:
            return _error("cerca debe ser lat,lon", 400)
    if not texto and punto is None and not localidad_param:
        return _error(
            "Indica q=, cerca=lat,lon o localidad=<exacta>", 400)
    # M12: una consulta de 1 carácter es ruido (el buscador y el
    # autocompletado del planificador ya exigen 2 en el frontend).
    tokens = _tokenizar_consulta(texto) if texto else []
    if texto and len("".join(tokens)) < 2:
        return _error(
            "La búsqueda necesita al menos 2 caracteres", 400)
    # Tipo de vía en palabra completa («Av. Zaragoza» y «Avenida
    # Zaragoza» son la misma consulta).
    tokens = _canonizar_tokens(tokens)
    # Texto normalizado para ordenar por relevancia (una palabra) o
    # para comparar la localidad exacta.
    texto_norm = " ".join(tokens)
    # Trenes en Aragón en conjunto: sin concesión (o con RENFE)
    # las 83 estaciones aragonesas aparecen junto a las paradas de
    # autobús; ninguna de fuera de Aragón está en los datos.
    # con una concesión Txx, solo autobús.
    incluir_trenes = concesion_param in ("", cercanias.CONCESION)
    codigos = ([] if concesion_param == cercanias.CONCESION
               else [concesion_param] if concesion_param
               else sorted(datasets.CONCESIONES_REVISADAS))
    for codigo in codigos:
        if codigo not in datasets.CATALOGO_CONCESIONES:
            return _error("Concesión no reconocida", 404)
        if codigo not in datasets.CONCESIONES_REVISADAS:
            # M12: concesión conocida pero no revisada -> 400 con
            # explicación (no un 200 con []).
            return _error(
                "Concesión no revisada (en preparación): " + codigo, 400)
    # Coordenadas redondeadas a ~11 m para la clave: el GPS se
    # mueve unos metros entre lecturas y con la clave exacta la
    # caché nunca acertaba en «Cerca de ti».
    cerca_clave = (f"{punto[0]:.4f},{punto[1]:.4f}"
                   if punto is not None else cerca)
    clave_cache = (" ".join(tokens), cerca_clave, radio, limite,
                   concesion_param,
                   _normalizar_texto(localidad_param))
    if clave_cache in _CACHE_BUSQUEDA_PARADAS:
        return jsonify(_con_resultados_zaragoza(
            _CACHE_BUSQUEDA_PARADAS[clave_cache], tokens,
            concesion_param, localidad_param, punto))
    # Cercanía sin texto ni concesión: índice precalculado, sin
    # lock de búsqueda ni escaneo de concesiones.
    if punto is not None and not tokens and not localidad_param \
            and not concesion_param:
        if not indice_cercania_listo() and request.args.get("sin_esperar") == "1":
            lanzar_precalentado_indice()
            return _error(
                "Está tardando más de lo normal. Inténtalo otra vez.", 503)
        payload = _buscar_cercania_indice(punto, radio, limite)
        if len(_CACHE_BUSQUEDA_PARADAS) >= 128:
            _CACHE_BUSQUEDA_PARADAS.clear()
        _CACHE_BUSQUEDA_PARADAS[clave_cache] = payload
        return jsonify(payload)
    # Single-flight por clave, no global: una búsqueda lenta no
    # bloquea las demás; solo se deduplica la misma consulta.
    with _LOCK_BUSQUEDA_PARADAS:
        candado = _CANDADOS_BUSQUEDA_PARADAS.setdefault(
            clave_cache, threading.Lock())
    with candado:
        payload = _CACHE_BUSQUEDA_PARADAS.get(clave_cache)
        if payload is None:
            payload = _buscar_paradas_calcular(
                tokens, texto_norm, localidad_param, punto, radio,
                limite, concesion_param, incluir_trenes, codigos,
                clave_cache)
    # El enriquecimiento municipal va FUERA del lock: si no, una
    # búsqueda por texto esperando al Ayuntamiento bloqueaba
    # también las búsquedas por cercanía de cerca-de.
    return jsonify(_con_resultados_zaragoza(
        payload, tokens, concesion_param, localidad_param, punto))


def _buscar_paradas_calcular(tokens, texto_norm, localidad_param,
                             punto, radio, limite,
                             concesion_param, incluir_trenes,
                             codigos, clave_cache):
    variantes = _variantes_tokens(tokens)
    resultados = []
    for codigo in codigos:
        dataset = state.obtener_dataset_gtfs(codigo)
        rutas_mapa, paradas = _construir_mapa(dataset, codigo)
        rutas_por_nombre = {r["short_name"]: r for r in rutas_mapa}
        # Nombre largo de cada línea, para consultas de varias
        # palabras que describen un corredor («Zaragoza Calatayud»).
        largos_por_linea = {
            str(info.get("short_name", "")): str(info.get("long_name", ""))
            for info in dataset["map"].get("routes", {}).values()
        }
        # Caja envolvente del radio: rechazar por lat/lon antes
        # de extraer localidad/tokenizar. Sin esto, una búsqueda
        # por cercanía recorría las ~4.200 paradas de Aragón con
        # regex y haversine para quedarse con unas decenas.
        if punto is not None:
            dlat_max = radio / 111_320.0
            cos_lat = max(0.2, math.cos(math.radians(punto[0])))
            dlon_max = radio / (111_320.0 * cos_lat)
        for parada in paradas:
            distancia_previa = None
            if punto is not None and not tokens and not localidad_param:
                try:
                    lat_p = float(parada.get("lat"))
                    lon_p = float(parada.get("lon"))
                except (TypeError, ValueError):
                    continue
                if (abs(lat_p - punto[0]) > dlat_max or
                        abs(lon_p - punto[1]) > dlon_max):
                    continue
                distancia_previa = _distancia_m(
                    punto[0], punto[1], lat_p, lon_p)
                if distancia_previa > radio:
                    continue
            nombre = str(parada.get("name", ""))
            localidad = parada.get("localidad")
            if localidad is None and "localidad" not in parada:
                localidad = horarios.extraer_localidad_parada_gtfs(nombre)
            if localidad_param and (
                    _normalizar_texto(localidad or "")
                    != _normalizar_texto(localidad_param)):
                continue
            es_corredor = False
            if tokens:
                lineas_parada = list(parada.get("lineas", []))
                textos_base = [nombre, localidad] + lineas_parada
                hay = any(
                    _tokens_en_nombre(variante, *textos_base)
                    for variante in variantes
                )
                if not hay and len(tokens) > 1:
                    # Reserva corredor («Zaragoza Calatayud»): solo
                    # se usa si ninguna parada cumple el AND en su
                    # nombre/localidad/líneas.
                    textos_corredor = textos_base + [
                        largos_por_linea.get(linea, "")
                        for linea in lineas_parada
                    ]
                    hay = any(
                        _tokens_en_nombre(variante, *textos_corredor)
                        for variante in variantes
                    )
                    es_corredor = hay
                if not hay:
                    continue
            item = {
                "stop_id": str(parada.get("id") or parada.get("stop_id") or ""),
                "stop_ids": list(parada.get("stop_ids") or [
                    parada.get("id") or parada.get("stop_id") or ""]),
                "name": nombre,
                "localidad": localidad,
                "lat": parada.get("lat"),
                "lon": parada.get("lon"),
                "concesion": codigo,
                "lineas": list(parada.get("lineas", [])),
                "modo": "autobus",
                "a_demanda_exclusiva": bool(
                    parada.get("a_demanda_exclusiva")),
            }
            if localidad_param:
                # Marca de demanda de la lista del pueblo: alguna
                # linea/sentido a la demanda en esta parada (la
                # exclusiva ya va aparte; una mixta no es exclusiva
                # pero hay que reservar en esa linea).
                ids_parada = {
                    str(parada.get("id")
                        or parada.get("stop_id") or "")} | {
                    str(v) for v in (parada.get("stop_ids") or [])
                    if v}
                item["a_demanda"] = any(
                    bool((rutas_por_nombre.get(linea) or {}).get(
                        "a_demanda"))
                    or any(
                        demanda.parada_a_la_demanda(
                            rutas_por_nombre.get(linea) or {}, sid,
                            direccion)
                        for sid in ids_parada
                        for direccion in (0, 1))
                    for linea in item["lineas"])
            item["_corredor"] = es_corredor
            if punto is not None:
                if distancia_previa is not None:
                    dist = distancia_previa
                else:
                    try:
                        dist = _distancia_m(
                            punto[0], punto[1],
                            float(item["lat"]), float(item["lon"]))
                    except (TypeError, ValueError):
                        continue
                if dist > radio:
                    continue
                item["distancia_m"] = round(dist)
            resultados.append(item)
    if incluir_trenes:
        # Estaciones de tren: casan por nombre/localidad y por
        # tipo («C1», «regional», «avant», «ave», «tren»); en
        # cerca/localidad como una parada
        # más. No se fusionan con la parada de autobús del mismo
        # pueblo (nombre distinto), salvo la mezcla de salidas de
        # la Intermodal/Delicias en grupo.
        for item_tren in cercanias.buscar_estaciones(
                tokens, localidad_param or None, punto, radio):
            item_tren["_corredor"] = False
            if localidad_param:
                item_tren["a_demanda"] = False
            resultados.append(item_tren)
    if any(not item.get("_corredor") for item in resultados):
        resultados = [item for item in resultados
                      if not item.get("_corredor")]
    for item in resultados:
        item.pop("_corredor", None)
    # Misma parada fisica en varias concesiones: una sola fila, con
    # las lineas y los ids de todas (p. ej. Alagón Marquesina en T13
    # y T14, con coordenadas que difieren 7 m; Huesca Estación en
    # T01 y T04, 59 m y distinta capitalización). El limite se aplica
    # a las filas ya fusionadas, no a los duplicados.
    claves_cluster = _claves_cluster_busqueda(resultados)
    grupos = {}
    orden_grupos = []
    for item, clave in zip(resultados, claves_cluster):
        if clave is None:
            orden_grupos.append(item)
            item["concesiones"] = [item["concesion"]]
            continue
        grupo = grupos.get(clave)
        if grupo is None:
            grupo = dict(item)
            grupo["stop_ids"] = list(item.get("stop_ids", []))
            grupo["lineas"] = list(item.get("lineas", []))
            grupo["concesiones"] = [item["concesion"]]
            grupos[clave] = grupo
            orden_grupos.append(grupo)
            continue
        for sid in item.get("stop_ids", []):
            if sid and sid not in grupo["stop_ids"]:
                grupo["stop_ids"].append(sid)
        for linea in item.get("lineas", []):
            if linea not in grupo["lineas"]:
                grupo["lineas"].append(linea)
        if item["concesion"] not in grupo["concesiones"]:
            grupo["concesiones"].append(item["concesion"])
        # Exclusiva solo si lo es en TODAS las concesiones del
        # grupo: si otra línea normal para en la misma marquesina,
        # no es exclusivamente a la demanda.
        grupo["a_demanda_exclusiva"] = (
            grupo["a_demanda_exclusiva"] and item["a_demanda_exclusiva"])
        if "a_demanda" in item:
            grupo["a_demanda"] = bool(
                grupo.get("a_demanda") or item["a_demanda"])
        if item.get("distancia_m") is not None:
            anterior = grupo.get("distancia_m")
            grupo["distancia_m"] = (
                item["distancia_m"] if anterior is None
                else min(anterior, item["distancia_m"]))
    resultados = orden_grupos
    # «Plaza España Zaragoza»: la capital al final manda; las
    # plazas homónimas de pueblos no deben tapar Zaragoza ciudad.
    # Si no queda ninguna de Zaragoza, se conserva el respaldo.
    if (punto is None and len(tokens) >= 3
            and tokens[-1] in ("zaragoza", "huesca", "teruel")):
        de_capital = [i for i in resultados
                      if _normalizar_texto(i.get("localidad") or "")
                      == tokens[-1]]
        if de_capital:
            resultados = de_capital
    if punto is not None:
        resultados.sort(key=lambda i: i.get("distancia_m", 0))
    elif texto_norm:
        # Con texto se ordena por relevancia. Con varias palabras
        # manda el nombre: primero las paradas cuyo nombre contiene
        # la frase entera («Avenida Zaragoza» -> las paradas de esa
        # calle en Zuera, Nuez de Ebro, ... y no las avenidas de
        # Zaragoza ciudad), luego las que contienen todas las
        # palabras en el nombre, luego las de la localidad buscada
        # («Zaragoza Calatayud»: primero las paradas de Zaragoza y de
        # Calatayud, no las del corredor en orden alfabético). Con
        # una sola palabra manda la localidad exacta (al buscar
        # «Zaragoza», las de Zaragoza ciudad antes que las calles de
        # pueblos que se llaman Zaragoza). Alfabético dentro de cada
        # grupo.
        def _relevancia(item):
            localidad_norm = _normalizar_texto(item.get("localidad") or "")
            nombre_norm = " ".join(
                _normalizar_texto(item.get("name") or "").split())
            nombre_canon = _canonizar_via(nombre_norm)
            localidad_exacta = bool(localidad_norm) and (
                localidad_norm == texto_norm
                or localidad_norm in tokens)
            # Parada principal de la localidad buscada (Daniel,
            # 2026-12-13: «Zaragoza» -> Estación Intermodal la
            # primera; generaliza a la estación de autobuses /
            # terminal de Huesca, Teruel, Calatayud, Fraga, Ejea,
            # Alcañiz...). Solo cuando la consulta es la localidad
            # (exacta o su principio: «Ejea» -> Ejea de los
            # Caballeros), nunca con una calle («Avenida Zaragoza»
            # sigue devolviendo las calles exactas primero).
            localidad_buscada = bool(localidad_norm) and (
                localidad_norm == texto_norm
                or localidad_norm.startswith(texto_norm + " ")
                or (len(tokens) == 1 and len(texto_norm) >= 4
                    and localidad_norm.startswith(texto_norm)))
            detalle = nombre_norm
            if ". " in nombre_norm:
                detalle = nombre_norm.split(". ", 1)[1].strip()
            elif localidad_norm and nombre_norm.startswith(
                    localidad_norm):
                detalle = nombre_norm[len(localidad_norm):].strip(" .-")
            es_principal = localidad_buscada and (
                detalle in ("estacion intermodal",
                            "estacion de autobuses", "estacion",
                            "estacion de tren",
                            "terminal de autobuses")
                or detalle.startswith("estacion intermodal")
                or detalle.startswith("terminal de autobuses"))
            nombre_exacto = nombre_norm.rstrip(".") == texto_norm
            if nombre_exacto:
                grupo = -2
            elif es_principal:
                grupo = -1
            elif len(tokens) > 1:
                if texto_norm in nombre_canon:
                    grupo = 0
                elif all(t in nombre_canon for t in tokens):
                    grupo = 1
                elif localidad_exacta:
                    grupo = 2
                elif nombre_canon.startswith(texto_norm):
                    grupo = 3
                else:
                    grupo = 4
            elif localidad_exacta:
                grupo = 0
            elif tokens and tokens[0] in nombre_canon:
                grupo = 1
            else:
                grupo = 2
            # Entre dos clusters de la misma estación principal
            # (Intermodal a 198 m) manda el que más concesiones y
            # líneas reúne; el resto, alfabético como antes.
            desempate = (
                (-len(item.get("concesiones") or []),
                 -len(item.get("lineas") or []))
                if grupo < 0 else (0, 0))
            if texto_norm == "delicias" and nombre_norm == \
                    "zaragoza. estacion intermodal":
                # «Delicias» es la Intermodal (sus salidas de grupo
                # ya mezclan los trenes): sigue siendo la primera,
                # con la estación de tren justo detrás.
                return (-2, (0, 0), "", "")
            if item.get("modo") == "tren" and texto_norm in (
                    "casetas", "utebo", "delicias", "portillo",
                    "goya", "miraflores"):
                # La estación de tren es la parada principal de ese
                # nombre («Goya»/«Miraflores» no deben devolver
                # antes una calle de otro pueblo).
                return (-1, (0, 0), "", "")
            if item.get("modo") == "tren" and texto_norm in (
                    "c1", "cercanias"):
                # «C1»/«Cercanías»: las 6 estaciones en orden de
                # línea, Casetas -> Miraflores.
                est = cercanias.estacion(item.get("renfe_id")) or {}
                return (0, (0, est.get("orden", 99)), "", "")
            if item.get("modo") == "tren" and texto_norm in (
                    "tren", "renfe", "regional", "avant", "ave",
                    "estacion"):
                # Por tipo: primero las 6 de la C1 en orden de
                # línea y después el resto por localidad.
                est = cercanias.estacion(item.get("renfe_id")) or {}
                es_c1 = cercanias.LINEA in (est.get("tipos") or [])
                return (0, (0 if es_c1 else 1,
                            est.get("orden", 99) if es_c1 else 0),
                        item.get("localidad") or "",
                        item.get("name") or "")
            return (grupo, desempate, item.get("localidad") or "",
                    item.get("name") or "")
        resultados.sort(key=_relevancia)
    else:
        resultados.sort(key=lambda i: (i["localidad"] or "", i["name"]))
    # Localidades de los resultados (para la sección LOCALIDADES
    # del buscador): en orden de relevancia, con su parada
    # principal (la primera de esa localidad en el ranking; en
    # Zaragoza, la Estación Intermodal).
    localidades = []
    por_localidad = {}
    for item in resultados:
        loc = item.get("localidad")
        if not loc:
            continue
        entrada = por_localidad.get(loc)
        if entrada is None:
            entrada = {
                "localidad": loc,
                "total": 0,
                "parada_principal": {
                    "stop_id": item["stop_id"],
                    "name": item["name"],
                    "concesion": item["concesion"],
                    "concesiones": list(item.get("concesiones") or []),
                    "lineas": list(item.get("lineas") or []),
                    "modo": item.get("modo", "autobus"),
                },
            }
            por_localidad[loc] = entrada
            localidades.append(entrada)
        entrada["total"] += 1
    if localidad_param:
        # Lista completa del pueblo: sin capar a 50.
        payload_paradas = resultados
        truncado = False
    else:
        payload_paradas = resultados[:limite]
        truncado = len(resultados) > limite
    payload = {
        "paradas": payload_paradas,
        # Sin esto el truncado a 50 era invisible para el cliente.
        "total": len(resultados),
        "truncado": truncado,
        "hay_mas": truncado,
        "limite": None if localidad_param else limite,
        "localidad": localidad_param or None,
        "localidades": localidades[:20],
        "total_localidades": len(localidades),
    }
    if any(item.get("modo") == "tren" for item in resultados):
        payload["atribucion_renfe"] = cercanias.ATRIBUCION
    if len(_CACHE_BUSQUEDA_PARADAS) >= 128:
        _CACHE_BUSQUEDA_PARADAS.clear()
    _CACHE_BUSQUEDA_PARADAS[clave_cache] = payload
    return payload




@bp_paradas.route("/paradas/<stop_id>", methods=["GET"])
def get_parada(stop_id):
    """Detalle de una parada sin descargar la concesion entera (nuevo).

    Una estación de tren (stop_id renfe:<id>) devuelve su detalle
    con la misma forma y sus tipos; la Intermodal añade los trenes a
    sus líneas y marca que también hay trenes, sin meter RENFE en
    concesiones/paradas_fisicas (favoritos y grupo quedan como
    estaban: la mezcla de salidas la hace ?grupo=1 en el servidor).
    """
    concesion_param = (request.args.get("concesion") or "").upper()
    estacion_renfe = cercanias.normalizar_id_estacion(stop_id)
    if estacion_renfe is not None or concesion_param == cercanias.CONCESION:
        if estacion_renfe is None or concesion_param not in (
                "", cercanias.CONCESION):
            return _error("Parada no encontrada", 404)
        est = cercanias.estacion(estacion_renfe)
        tipos = list(est.get("tipos") or [cercanias.LINEA])
        payload = cercanias.estacion_payload(est)
        payload.update({
            "paradas_fisicas": [{
                "concesion": cercanias.CONCESION,
                "stop_id": est["stop_id"],
                "stop_ids": [est["stop_id"]],
                "modo": "tren",
            }],
            "linea_concesion": {tipo: cercanias.CONCESION
                                for tipo in tipos},
            "demanda_por_linea": [{
                "linea": tipo,
                "tipo_tren": tipo,
                "necesita_reserva": bool(
                    cercanias.NECESITA_RESERVA.get(tipo)),
                "aviso_billete": cercanias.AVISOS_BILLETE.get(tipo),
                "a_demanda": False,
                "a_demanda_por_sentido": {"0": False, "1": False},
                "a_demanda_expediciones": [],
                "telefono": "",
                "nota": "",
            } for tipo in tipos],
            "modos": ["tren"],
            "tiene_trenes": True,
            "vigencia": cercanias.vigencia(),
            "vigencia_cercanias": cercanias.vigencia_cercanias(),
            "vigencia_ld": cercanias.vigencia_ld(),
            "atribucion_renfe": cercanias.ATRIBUCION,
        })
        return jsonify(payload)
    codigos = ([concesion_param] if concesion_param
               else sorted(datasets.CONCESIONES_REVISADAS))
    for codigo in codigos:
        if codigo not in datasets.CATALOGO_CONCESIONES:
            return _error("Concesión no reconocida", 404)
        if codigo not in datasets.CONCESIONES_REVISADAS:
            # I1: concesión no revisada -> 404, aunque la parada
            # exista en sus datos. Los grupos fusionados que se
            # devuelven solo incluyen concesiones revisadas
            # (_grupo_fisico_parada itera CONCESIONES_REVISADAS), así
            # que un grupo como Delicias sigue funcionando.
            return _error(
                "Concesión no revisada (en preparación)", 404)
    halladas = []
    for codigo in codigos:
        dataset = state.obtener_dataset_gtfs(codigo)
        parada, rutas = _parada_en_mapa(dataset, codigo, stop_id)
        if parada is not None:
            halladas.append((codigo, dataset, parada, rutas))
    if not halladas and concesion_param:
        # stop_id representante de otro miembro del grupo físico:
        # se resuelve al registro de la concesión pedida.
        miembro = _resolver_miembro_grupo(stop_id, concesion_param)
        if miembro is not None:
            halladas.append(miembro)
    if not halladas:
        return _error("Parada no encontrada", 404)
    if len(halladas) > 1 and not concesion_param:
        return _error(
            "La parada existe en varias concesiones: indica ?concesion=",
            400,
            concesiones=[c for c, _, _, _ in halladas])
    codigo, dataset, parada, rutas = halladas[0]
    nombre = str(parada.get("name", ""))
    # Misma parada fisica en otras concesiones (mismo nombre y misma
    # ubicacion aproximada): se devuelven sus lineas y sus ids para
    # que la vista de parada ensene las salidas de todas.
    grupo = _grupo_fisico_parada(nombre, parada.get("lat"),
                                 parada.get("lon"))
    lineas_grupo = list(parada.get("lineas", []))
    linea_concesion = {linea: codigo for linea in lineas_grupo}
    paradas_fisicas = [{
        "concesion": codigo,
        "stop_id": str(parada.get("id") or parada.get("stop_id") or ""),
        "stop_ids": list(parada.get("stop_ids") or [
            parada.get("id") or parada.get("stop_id") or ""]),
    }]
    stop_ids_grupo = list(paradas_fisicas[0]["stop_ids"])
    a_demanda_grupo = bool(parada.get("a_demanda_exclusiva"))
    rutas_por_concesion = {codigo: {r["short_name"]: r for r in rutas}}
    for miembro in grupo:
        if miembro["concesion"] == codigo:
            continue
        paradas_fisicas.append({
            "concesion": miembro["concesion"],
            "stop_id": miembro["stop_id"],
            "stop_ids": list(miembro["stop_ids"]),
        })
        for sid in miembro["stop_ids"]:
            if sid and sid not in stop_ids_grupo:
                stop_ids_grupo.append(sid)
        for linea in miembro["lineas"]:
            if linea not in lineas_grupo:
                lineas_grupo.append(linea)
            linea_concesion.setdefault(linea, miembro["concesion"])
        a_demanda_grupo = (a_demanda_grupo
                           and miembro["a_demanda_exclusiva"])
        if miembro["concesion"] not in rutas_por_concesion:
            datos_miembro = state.obtener_dataset_gtfs(miembro["concesion"])
            rutas_miembro, _ = _construir_mapa(datos_miembro,
                                               miembro["concesion"])
            rutas_por_concesion[miembro["concesion"]] = {
                r["short_name"]: r for r in rutas_miembro}
    rutas_por_nombre = rutas_por_concesion[codigo]
    demanda_por_linea = []
    for linea in lineas_grupo:
        info = rutas_por_concesion.get(
            linea_concesion.get(linea, codigo), {}).get(linea) or {}
        ids_linea = []
        for miembro in paradas_fisicas:
            if miembro["concesion"] == linea_concesion.get(linea, codigo):
                ids_linea = miembro["stop_ids"]
        # Cualquiera de los ids del grupo en esta concesión puede
        # ser el marcado a la demanda (antes solo se miraba el
        # primero y Parzán/Blesa/Alhambras salían como no demanda).
        por_sentido = {
            str(direccion): any(
                demanda.parada_a_la_demanda(info, sid, direccion)
                for sid in ids_linea)
            for direccion in (0, 1)
        }
        a_demanda_linea = any(por_sentido.values())
        expediciones_demanda = list(
            info.get("a_demanda_expediciones") or [])
        demanda_por_linea.append({
            "linea": linea,
            "a_demanda": a_demanda_linea,
            "a_demanda_por_sentido": por_sentido,
            "a_demanda_expediciones": expediciones_demanda,
            # Teléfono/nota si la línea tiene demanda en alguna
            # parada (el aviso del tramo lo necesita aunque esta
            # parada no sea a la demanda, p. ej. Hispanidad en la
            # T13-05 hacia Tierga-Purujosa).
            "telefono": (
                (info.get("telefono_reserva", "") or "")
                if (a_demanda_linea or expediciones_demanda
                    or info.get("paradas_a_demanda")
                    or info.get("a_demanda")) else ""),
            "nota": (
                (info.get("nota_reserva", "") or "")
                if (a_demanda_linea or expediciones_demanda
                    or info.get("paradas_a_demanda")
                    or info.get("a_demanda")) else ""),
        })
    # Intermodal = Delicias: paran C1, Regional, Avant y AVE. Los
    # tipos se suman a las líneas (con su concesión en
    # linea_concesion) y se marca tiene_trenes, pero RENFE no
    # entra en concesiones ni en
    # paradas_fisicas: el grupo de autobús y los favoritos guardados
    # no cambian, y las salidas ?grupo=1 ya mezclan los trenes.
    es_intermodal = nombre == cercanias.NOMBRE_INTERMODAL_BUS
    if es_intermodal:
        for tipo in cercanias.TIPOS_TREN:
            if tipo in lineas_grupo:
                continue
            lineas_grupo.append(tipo)
            linea_concesion[tipo] = cercanias.CONCESION
            demanda_por_linea.append({
                "linea": tipo,
                "tipo_tren": tipo,
                "necesita_reserva": bool(
                    cercanias.NECESITA_RESERVA.get(tipo)),
                "aviso_billete": cercanias.AVISOS_BILLETE.get(tipo),
                "a_demanda": False,
                "a_demanda_por_sentido": {"0": False, "1": False},
                "a_demanda_expediciones": [],
                "telefono": "",
                "nota": "",
            })
    payload = {
        "stop_id": str(parada.get("id") or parada.get("stop_id") or ""),
        "stop_ids": stop_ids_grupo,
        "name": nombre,
        "localidad": horarios.extraer_localidad_parada_gtfs(nombre),
        "lat": parada.get("lat"),
        "lon": parada.get("lon"),
        "concesion": codigo,
        "concesiones": [m["concesion"] for m in paradas_fisicas],
        "paradas_fisicas": paradas_fisicas,
        "lineas": lineas_grupo,
        "linea_concesion": linea_concesion,
        "a_demanda_exclusiva": a_demanda_grupo,
        "demanda_por_linea": demanda_por_linea,
        "modo": "autobus",
        "modos": ["autobus", "tren"] if es_intermodal else ["autobus"],
        "tiene_trenes": es_intermodal,
    }
    if es_intermodal:
        est_delicias = cercanias.estacion(
            cercanias.ESTACION_INTERMODAL)
        payload["trenes"] = {
            "concesion": cercanias.CONCESION,
            "linea": cercanias.LINEA,
            "tipos_tren": list(est_delicias.get("tipos")
                               or cercanias.TIPOS_TREN),
            "lineas": list(est_delicias.get("tipos")
                           or cercanias.TIPOS_TREN),
            "stop_id": est_delicias["stop_id"],
            "estacion": est_delicias["nombre"],
            "nombre_oficial": est_delicias["nombre_oficial"],
            "vigencia": cercanias.vigencia(),
        }
        payload["atribucion_renfe"] = cercanias.ATRIBUCION
    return jsonify(payload)




def _mezclar_tiempo_real(salidas, concesion, stop_id, stop_ids_texto):
    """Mezcla las llegadas en tiempo real en la lista de salidas.

    Actualiza por trip_id las salidas programadas y anade las que
    solo trae el feed en vivo. Devuelve
    (tiempo_real_disponible, actualizado). Solo se llama para hoy y
    para concesiones preparadas para tiempo real (las 15: el
    feed es único y cada entidad se identifica por concesión).
    """
    dataset = state.obtener_dataset_gtfs(concesion)
    ids = _ids_fusionados(dataset, stop_id)
    ids_param = {v.strip() for v in
                 (stop_ids_texto or "").split(",") if v.strip()}
    ids |= ids_param
    # Presupuesto de tiempo real: las salidas programadas no pueden
    # quedarse esperando al feed. Medido el 2026-12-13 en la
    # Intermodal (grupo de 9 concesiones, hoy): 3,5 s en local en
    # frío por la descarga GTFS-RT (una fuente devuelve HTML y se
    # reintenta), y en el servidor gratuito eso pasa del timeout de
    # 20 s del navegador y la parada enseñaba «No se pudieron
    # cargar las salidas» con Reintentar. Como en el planificador:
    # si el feed no responde en 1,5 s, salen las programadas tal
    # cual (nunca se inventa un retraso) y el tiempo real llegará
    # en la siguiente carga, ya con la caché del feed caliente.
    from concurrent.futures import ThreadPoolExecutor
    executor = ThreadPoolExecutor(max_workers=1)
    futuro = executor.submit(
        llegadas.obtener_llegadas_en_tiempo_real, stop_id, concesion, ids)
    try:
        rt = futuro.result(timeout=1.5)
    except Exception:
        executor.shutdown(wait=False, cancel_futures=True)
        # Aunque el feed no responda en presupuesto, el registro de
        # pasos observados sigue mandando: una expedición adelantada
        # que ya pasó no debe reaparecer como programada.
        rt = {"llegadas": [], "tiempo_real_disponible": False,
              "actualizado": None}
    else:
        executor.shutdown(wait=False)
    rutas_por_nombre = {}
    ruta_id_por_nombre = {}
    for route_id, info in dataset["map"].get("routes", {}).items():
        nombre = str(info.get("short_name", "")).upper()
        rutas_por_nombre[nombre] = info
        ruta_id_por_nombre[nombre] = route_id
    # Tramos a la demanda por ruta y sentido (perezoso, una vez por
    # ruta): igual que en las salidas programadas, también para las
    # llegadas que solo trae el tiempo real (M8).
    tramos_por_ruta = {}

    def _tramo_a_demanda_rt(linea_corta, direccion):
        info = rutas_por_nombre.get(str(linea_corta or "").upper())
        route_id = ruta_id_por_nombre.get(str(linea_corta or "").upper())
        if not info or not route_id:
            return []
        if route_id not in tramos_por_ruta:
            tramos_por_ruta[route_id] = {
                sentido_rec["direccion"]:
                    sentido_rec.get("tramos_a_demanda", [])
                for sentido_rec in recorrido.sentidos_recorrido_linea(
                    dataset, route_id, info)
            }
        if direccion is None:
            return []
        return tramos_por_ruta[route_id].get(direccion, [])

    # Ocurrencias por viaje: una misma expedición puede pasar dos
    # veces por la parada. Retirar «el trip_id» ocultaría también la
    # segunda pasada futura; se retira solo la ocurrencia pasada.
    candidatas_por_trip = {}
    for salida in salidas:
        trip_salida = salida.get("trip_id")
        if not trip_salida:
            continue
        if salida.get("concesion") not in (None, concesion):
            continue
        candidatas_por_trip.setdefault(trip_salida, []).append(salida)
    for candidatas in candidatas_por_trip.values():
        candidatas.sort(key=lambda s: s.get("timestamp") or 0)
    retirar = set()

    def _retirar_primera_ocurrencia(trip):
        for candidata in candidatas_por_trip.get(trip, []):
            if id(candidata) not in retirar:
                retirar.add(id(candidata))
                return candidata
        return None

    # Registro de pasos observados: si ya consta el paso, la salida
    # programada futura (autobús adelantado) no reaparece aunque el
    # feed ya no publique la parada o no responda en presupuesto.
    ahora_epoch = time.time()
    hoy = datetime.now(config.ZONA_HORARIA).date()
    ocurrencias_programadas = {}
    if candidatas_por_trip:
        for registro_horario in dataset.get("schedule", {}).get(
                "stop_times", []):
            trip_registro = registro_horario.get("trip_id")
            if trip_registro not in candidatas_por_trip:
                continue
            if str(registro_horario.get("stop_id")) not in ids:
                continue
            segundos = horarios.segundos_horario_gtfs(
                registro_horario.get("departure_time")
                or registro_horario.get("arrival_time"))
            if segundos is None:
                continue
            base_dia = datetime.combine(
                hoy, datetime.min.time(), tzinfo=config.ZONA_HORARIA)
            for desplazamiento in (0, 1):
                instante = base_dia + timedelta(
                    days=desplazamiento, seconds=segundos)
                ocurrencias_programadas.setdefault(
                    trip_registro, []).append(int(instante.timestamp()))
    for trip, candidatas in candidatas_por_trip.items():
        epochs = []
        for stop_id_registro in ids:
            try:
                epoch = registro_rt.hora_real_paso(
                    trip, stop_id_registro)
            except Exception:
                epoch = None
            if epoch is not None and epoch <= ahora_epoch:
                epochs.append(int(epoch))
        if not epochs:
            continue
        epoch_paso = min(epochs)
        ocurrencias = ocurrencias_programadas.get(trip) or []
        if ocurrencias:
            programada_cercana = min(
                ocurrencias, key=lambda ts: abs(ts - epoch_paso))
            for candidata in candidatas:
                if abs((candidata.get("timestamp") or 0)
                       - programada_cercana) <= 120:
                    retirar.add(id(candidata))
                    break
        else:
            candidata = candidatas[0]
            timestamp_candidata = candidata.get("timestamp") or 0
            if epoch_paso <= timestamp_candidata \
                    and timestamp_candidata - epoch_paso <= 3600:
                retirar.add(id(candidata))

    for llegada in rt.get("llegadas", []):
        trip = llegada.get("trip_id")
        pasado = bool(llegada.get("pasado"))
        if pasado:
            # I11: un autobús adelantado que ya pasó por esta parada
            # no se muestra como «Llegando» ni vuelve a salir con el
            # horario programado. La marca puede venir del evento
            # pasado o de que el feed ya solo publica paradas
            # posteriores a esta.
            if trip:
                _retirar_primera_ocurrencia(trip)
            continue
        candidatas = [
            s for s in candidatas_por_trip.get(trip, [])
            if id(s) not in retirar
        ] if trip else []
        if candidatas:
            timestamp_llegada = llegada.get("timestamp")
            base = (
                min(candidatas,
                    key=lambda s: abs(
                        (s.get("timestamp") or 0)
                        - timestamp_llegada))
                if timestamp_llegada else candidatas[0])
            base["hora"] = llegada.get("hora") or base["hora"]
            base["minutos"] = llegada.get("minutos")
            base["timestamp"] = llegada.get("timestamp") or base["timestamp"]
            base["retraso_segundos"] = llegada.get("retraso_segundos")
            base["destino"] = llegada.get("destino") or base["destino"]
            base["sentido"] = llegada.get("sentido") or base["sentido"]
            base["vehicle_id"] = llegada.get("vehicle_id")
            base["pasado"] = False
            base["fuente"] = "Tiempo real"
        else:
            info_ruta = rutas_por_nombre.get(
                str(llegada.get("linea", "")).upper(), {})
            direccion_rt = llegada.get("direction_id")
            if direccion_rt not in (0, 1):
                try:
                    direccion_rt = int(llegada.get("direccion"))
                except (TypeError, ValueError):
                    direccion_rt = None
                if direccion_rt not in (0, 1):
                    direccion_rt = None
            hoy_iso = datetime.now(config.ZONA_HORARIA).date().isoformat()
            linea_rt = llegada.get("linea")
            salidas.append({
                "modo": "autobus",
                "linea": linea_rt,
                "concesion": concesion,
                "route_id": ruta_id_por_nombre.get(
                    str(linea_rt or "").upper()),
                "fecha": hoy_iso,
                "enlace_linea": (
                    f"/linea/{concesion}/{linea_rt}"
                    f"?fecha={hoy_iso}&expedicion={trip}"
                    if linea_rt and trip else None),
                "destino": llegada.get("destino"),
                "sentido": llegada.get("sentido"),
                "headsign": llegada.get("headsign"),
                "hora": llegada.get("hora"),
                "minutos": llegada.get("minutos"),
                "timestamp": llegada.get("timestamp"),
                "retraso_segundos": llegada.get("retraso_segundos"),
                "fuente": "Tiempo real",
                "trip_id": trip,
                "direccion": llegada.get("direccion", ""),
                "direction_id": llegada.get("direction_id"),
                "vehicle_id": llegada.get("vehicle_id"),
                "pasado": False,
                "a_demanda": bool(demanda.parada_a_la_demanda(
                    info_ruta, stop_id, direccion_rt)),
                "telefono_reserva": info_ruta.get("telefono_reserva", "") or "",
                "nota_reserva": info_ruta.get("nota_reserva", "") or "",
                "tramo_a_demanda": _tramo_a_demanda_rt(
                    llegada.get("linea"), direccion_rt),
            })
    if retirar:
        salidas[:] = [s for s in salidas if id(s) not in retirar]
    return (bool(rt.get("tiempo_real_disponible")),
            rt.get("actualizado"))


@bp_paradas.route("/paradas/<stop_id>/salidas", methods=["GET"])
def get_salidas_parada(stop_id):
    """Salidas de hoy con caché SWR (15 s fresco, obsoleto hasta
    3 min sirviendo al instante mientras se refresca detrás).

    Antes la caché de hoy era un dict con TTL: al caducar, la
    siguiente petición pagaba la reconstrucción entera (~2,5 s en
    vivo la Intermodal con trenes+RT) y las que llegaran durante
    la reconstrucción también, en paralelo, saturando los hilos.
    Las horas son absolutas y la cuenta atrás se recalcula en el
    cliente, así que servir 15-180 s obsoleto mientras refresca
    no enseña ninguna hora inventada. Otros días van directos
    (futuros ya cacheados dentro; pasados no se cachean)."""
    concesion_raw = (request.args.get("concesion") or "").upper()
    fecha_param = request.args.get("fecha")
    stop_ids_param = request.args.get("stop_ids", "")
    grupo_param = request.args.get("grupo", "")
    hoy_iso = datetime.now(config.ZONA_HORARIA).date().isoformat()
    if fecha_param and fecha_param != hoy_iso:
        return _salidas_parada_sin_cache(
            stop_id, concesion_raw, fecha_param, stop_ids_param,
            grupo_param)
    clave = (str(stop_id), concesion_raw, grupo_param,
             stop_ids_param, hoy_iso)
    aplicacion = current_app._get_current_object()

    def construir():
        with aplicacion.app_context():
            resultado = _salidas_parada_sin_cache(
                stop_id, concesion_raw, fecha_param,
                stop_ids_param, grupo_param)
            if isinstance(resultado, tuple):
                respuesta, codigo = resultado
            else:
                respuesta, codigo = resultado, 200
            return codigo, _payload_bytes(respuesta.get_json())

    codigo, entrada = _CACHE_SALIDAS_HOY.obtener(
        clave, construir, cachear=lambda v: v[0] == 200)
    return _servir_bytes(entrada, cache_control="no-store"), codigo


def _salidas_parada_sin_cache(stop_id, concesion_raw, fecha_param,
                              stop_ids_param, grupo_param):
    """Salidas unificadas: fusiona RT + programado en el backend (nuevo).

    Deduplica por trip_id y manda el tiempo real en hora/minutos/retraso.
    Solo el dia actual mezcla RT; otros dias son solo programados.
    Con ?grupo=1 la parada es la misma parada fisica en varias
    concesiones (p. ej. Alagón en T13 y T14) y se devuelven las
    salidas de todas, ordenadas por hora y con su concesion.

    Trenes en Aragón en conjunto: una estación renfe:<id>
    devuelve sus trenes, y la Intermodal con ?grupo=1 mezcla
    autobuses, C1, Regional, Avant y AVE por hora
    de Delicias ordenados por hora, distinguidos por ``modo``, con
    alertas_cercanias y atribucion_renfe cuando hay trenes/alertas.
    """
    estacion_renfe = cercanias.normalizar_id_estacion(stop_id)
    if estacion_renfe is not None \
            or concesion_raw == cercanias.CONCESION:
        if estacion_renfe is None or concesion_raw not in (
                "", cercanias.CONCESION):
            return jsonify({"error": "Parada no encontrada",
                            "salidas": []}), 404
        codigo_tren, payload_tren = cercanias.salidas_estacion(
            estacion_renfe, fecha_param)
        respuesta = jsonify(payload_tren)
        respuesta.headers["Cache-Control"] = "no-store"
        return respuesta, codigo_tren
    concesion = concesion_raw or "T05"
    if concesion not in datasets.CATALOGO_CONCESIONES:
        return jsonify({"error": "Concesión no reconocida",
                        "salidas": []}), 404
    if concesion not in datasets.CONCESIONES_REVISADAS:
        # I1: concesión no revisada -> 404 por enlace profundo.
        return jsonify({"error": "Concesión no revisada (en preparación)",
                        "salidas": []}), 404
    hoy_iso = datetime.now(config.ZONA_HORARIA).date().isoformat()
    clave_cache_salidas = None
    if fecha_param:
        try:
            fecha_cache = datetime.strptime(
                fecha_param, "%Y-%m-%d").date()
        except ValueError:
            fecha_cache = None
        if (fecha_cache is not None
                and fecha_cache > datetime.now(
                    config.ZONA_HORARIA).date()):
            clave_cache_salidas = (
                str(stop_id), concesion, fecha_param,
                grupo_param, stop_ids_param)
            if clave_cache_salidas in _CACHE_SALIDAS_FUTURAS:
                respuesta = jsonify(
                    _CACHE_SALIDAS_FUTURAS[clave_cache_salidas])
                respuesta.headers["Cache-Control"] = "no-store"
                return respuesta
    grupo = (grupo_param or "").strip() in (
        "1", "true", "si", "sí")
    miembros = [{"concesion": concesion, "stop_id": stop_id,
                 "stop_ids": stop_ids_param}]
    dataset_base = state.obtener_dataset_gtfs(concesion)
    parada_base, _ = _parada_en_mapa(dataset_base, concesion, stop_id)
    if parada_base is None:
        # Id representante de otro miembro del grupo físico.
        miembro = _resolver_miembro_grupo(stop_id, concesion)
        if miembro is not None:
            parada_base = miembro[2]
            miembros = [{
                "concesion": concesion,
                "stop_id": str(parada_base.get("id")
                               or parada_base.get("stop_id") or ""),
                "stop_ids": ",".join(
                    parada_base.get("stop_ids") or []),
            }]
    if grupo:
        if parada_base is not None:
            hallados = _grupo_fisico_parada(
                parada_base.get("name"), parada_base.get("lat"),
                parada_base.get("lon"))
            if len(hallados) > 1:
                miembros = [{
                    "concesion": m["concesion"],
                    "stop_id": m["stop_id"],
                    "stop_ids": ",".join(m["stop_ids"]),
                } for m in hallados]
    es_intermodal = bool(
        parada_base is not None
        and parada_base.get("name") == cercanias.NOMBRE_INTERMODAL_BUS)
    mezclar_trenes = bool(grupo and es_intermodal)
    # Trenes en paralelo a los horarios de autobús del grupo: el
    # feed de Renfe no debe sumar su espera a la del grupo.
    futuro_trenes = None
    executor_trenes = None
    if mezclar_trenes:
        from concurrent.futures import ThreadPoolExecutor
        executor_trenes = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="renfe-salidas")
        futuro_trenes = executor_trenes.submit(
            cercanias.salidas_estacion,
            cercanias.ESTACION_INTERMODAL, fecha_param)
    salidas = []
    fecha = None
    vigencias = []
    payloads = []
    concesiones_sin_horarios = []
    primer_error = None
    for miembro in miembros:
        estado_h, payload_h = obtener_horarios_parada(
            miembro["stop_id"], miembro["concesion"],
            fecha_param, miembro["stop_ids"])
        if estado_h != 200:
            if primer_error is None:
                primer_error = (estado_h, payload_h)
            if miembro is miembros[0] and not mezclar_trenes:
                return jsonify(payload_h), estado_h
            # Una concesión del grupo sin horarios en la fecha (p.
            # ej. T06 caduca el 2027-01-02 y el resto el 03) no
            # desaparece en silencio: se declara y su vigencia
            # cuenta para el mínimo del grupo.
            concesiones_sin_horarios.append(miembro["concesion"])
            if payload_h.get("vigencia_gtfs_hasta"):
                vigencias.append(payload_h["vigencia_gtfs_hasta"])
            continue
        fecha = payload_h["fecha"]
        if payload_h.get("vigencia_gtfs_hasta"):
            vigencias.append(payload_h["vigencia_gtfs_hasta"])
        payloads.append(payload_h)
        for salida in payload_h["horarios"]:
            salida["concesion"] = miembro["concesion"]
            salida["modo"] = "autobus"
            salidas.append(salida)
    # Trenes de Delicias mezclados en el grupo de la Intermodal.
    # También si todas las concesiones de autobús están fuera de
    # vigencia en la fecha pero Renfe sí tiene horarios (la vigencia
    # de Renfe llega más lejos): se sirven los trenes y las
    # concesiones de autobús quedan declaradas sin horarios.
    payload_tren = None
    if mezclar_trenes:
        try:
            codigo_tren, payload_tren = futuro_trenes.result(
                timeout=12.0)
        except Exception:
            codigo_tren, payload_tren = 503, {
                "error": "Tiempo real de Renfe no disponible",
                "salidas": []}
        finally:
            executor_trenes.shutdown(wait=False, cancel_futures=True)
        if codigo_tren == 200:
            fecha = fecha or payload_tren["fecha"]
            payloads.append(payload_tren)
            salidas.extend(payload_tren["salidas"])
        elif not payloads:
            # Ni autobús ni trenes en la fecha: el error de trenes
            # explica la vigencia Renfe; si la fecha ya pasó, ambos
            # dicen lo mismo.
            return jsonify(payload_tren), codigo_tren
        else:
            # Hay autobuses: se sirven sin trenes y el fallo Renfe
            # queda declarado en mensaje_tiempo_real_cercanias.
            payload_tren = {
                "alertas_cercanias": [],
                "tiempo_real_disponible": False,
                "actualizado": None,
                "mensaje_tiempo_real": payload_tren.get("error"),
                "vigencia_gtfs_hasta": payload_tren.get(
                    "vigencia_gtfs_hasta"),
            }
    if fecha is None:
        if primer_error is not None:
            return jsonify(primer_error[1]), primer_error[0]
        return jsonify({"error": "Parada no encontrada",
                        "salidas": []}), 404
    # Sin duplicados exactos entre miembros del grupo, pero la
    # segunda pasada real de una expedición por la misma parada a
    # otra hora (Mora de Rubielos 06:55 y 07:19 en la T09-02) es
    # otra salida: la clave lleva la hora, no solo el trip_id.
    vistos = set()
    unicas = []
    for salida in salidas:
        trip = salida.get("trip_id")
        clave = (salida.get("concesion"), trip,
                 salida.get("timestamp"), salida.get("destino"))
        if trip and clave in vistos:
            continue
        if trip:
            vistos.add(clave)
        unicas.append(salida)
    salidas = unicas
    salidas.sort(key=lambda s: s.get("timestamp") or 0)
    hoy = datetime.now(config.ZONA_HORARIA).date().isoformat()
    rt_disponible = False
    actualizado = None
    if fecha == hoy:
        # En paralelo: el feed es único (parseo cacheado) y cada
        # mezcla tiene su presupuesto de 1,5 s; en serie, un grupo
        # de 9 concesiones esperaría 9 presupuestos seguidos.
        from concurrent.futures import ThreadPoolExecutor
        miembros_rt = [
            m for m in miembros
            if m["concesion"] in datasets.CONCESIONES_CON_TIEMPO_REAL]
        if miembros_rt:
            with ThreadPoolExecutor(
                    max_workers=min(9, len(miembros_rt))) as executor:
                resultados = list(executor.map(
                    lambda m: _mezclar_tiempo_real(
                        salidas, m["concesion"], m["stop_id"],
                        m["stop_ids"]),
                    miembros_rt))
            for disponible, act in resultados:
                rt_disponible = rt_disponible or disponible
                actualizado = actualizado or act
        salidas.sort(key=lambda s: s.get("timestamp") or 0)
    # Fusión veraz del estado del grupo (auditoría 2026-12-12, grupo 2):
    # la próxima fecha es la MENOR entre concesiones (Fraga: T05 el
    # domingo 13, no T04 el lunes 14); «terminado hoy» si alguna tuvo
    # servicio hoy; «sin servicio en esta fecha» solo si lo dicen todas.
    proximas = [pl.get("proxima_fecha_servicio")
                or pl.get("proxima_fecha_disponible") for pl in payloads]
    proximas = [f for f in proximas if f]
    proxima = min(proximas) if proximas else None
    proximas_salidas = [pl["proxima_salida"] for pl in payloads
                        if pl.get("proxima_salida")]
    proxima_salida = (min(proximas_salidas,
                          key=lambda x: (x.get("fecha") or "",
                                         x.get("hora") or ""))
                      if proximas_salidas else None)
    sin_hora_publicada = [
        entrada for pl in payloads
        for entrada in (pl.get("sin_hora_publicada") or [])]
    if salidas:
        estado_servicio = "con_salidas"
        mensaje = None
        motivo = None
    elif sin_hora_publicada:
        # Hay servicio a la demanda sin hora publicada en la fecha
        # (Alhambras/Olmos en la T09-22): no es «sin servicio».
        estado_servicio = "sin_hora_publicada"
        motivo = next(
            (pl.get("motivo_sin_salidas") for pl in payloads
             if pl.get("estado_servicio") == "sin_hora_publicada"
             and pl.get("motivo_sin_salidas")), None)
        mensaje = (motivo or {}).get("texto") or next(
            (pl.get("mensaje") for pl in payloads
             if pl.get("estado_servicio") == "sin_hora_publicada"),
            None)
        proxima = None
        proxima_salida = None
    elif fecha == hoy and any(
            pl.get("servicio_en_fecha") for pl in payloads):
        # Hubo salidas hoy pero ya no queda ninguna pendiente: la
        # última pudo pasar adelantada y retirarse por tiempo real
        # o por el registro, aunque su hora programada fuera futura.
        estado_servicio = "terminado_hoy"
        mensaje = "El servicio de hoy ya ha terminado en esta parada."
        motivo = None
    elif any(pl.get("estado_servicio") == "terminado_hoy"
             or pl.get("terminado_hoy") for pl in payloads):
        estado_servicio = "terminado_hoy"
        mensaje = "El servicio de hoy ya ha terminado en esta parada."
        motivo = None
    elif payloads and all(
            pl.get("estado_servicio") == "sin_servicio_en_fecha"
            for pl in payloads):
        estado_servicio = "sin_servicio_en_fecha"
        motivos = [pl.get("motivo_sin_salidas") for pl in payloads
                   if pl.get("motivo_sin_salidas")]
        codigos = {m.get("codigo") for m in motivos}
        if len(codigos) == 1 and motivos:
            motivo = motivos[0]
            mensaje = motivo.get("texto")
        else:
            motivo = {"codigo": "sin_servicio_en_fecha",
                      "texto": "Esta parada no tiene servicio en esta fecha."}
            mensaje = motivo["texto"]
    else:
        estado_servicio = "sin_servicio_en_fecha"
        mensaje = next((pl.get("mensaje") for pl in payloads
                        if pl.get("mensaje")), None)
        motivo = next((pl.get("motivo_sin_salidas") for pl in payloads
                       if pl.get("motivo_sin_salidas")), None)
    alertas_cercanias = (payload_tren.get("alertas_cercanias") or []
                         if payload_tren else [])
    hay_trenes = any(s.get("modo") == "tren" for s in salidas)
    payload_salidas = {
        "fecha": fecha,
        "stop_id": str(stop_id),
        "tiempo_real_disponible": bool(
            rt_disponible
            or (payload_tren
                and payload_tren.get("tiempo_real_disponible"))),
        "actualizado": actualizado,
        "vigencia_gtfs_hasta": (
            min(vigencias) if vigencias
            else payload_tren.get("vigencia_gtfs_hasta")
            if payload_tren else None),
        "proxima_fecha_disponible": proxima,
        "proxima_fecha_servicio": proxima,
        "proxima_salida": proxima_salida,
        "estado_servicio": estado_servicio,
        "servicio_en_fecha": any(pl.get("servicio_en_fecha")
                                 for pl in payloads),
        "terminado_hoy": estado_servicio == "terminado_hoy",
        "motivo_sin_salidas": motivo,
        "mensaje": mensaje,
        "sin_hora_publicada": sin_hora_publicada,
        "salidas": salidas,
        "concesiones": [m["concesion"] for m in miembros] + (
            [cercanias.CONCESION] if mezclar_trenes else []),
        "concesiones_sin_horarios": concesiones_sin_horarios,
        "modo": "autobus",
        "modos": ["autobus", "tren"] if mezclar_trenes else ["autobus"],
        "tiene_trenes": es_intermodal,
    }
    if mezclar_trenes and payload_tren is not None:
        payload_salidas["alertas_cercanias"] = alertas_cercanias
        payload_salidas["alertas_renfe"] = alertas_cercanias
        payload_salidas["tipos_tren"] = list(cercanias.TIPOS_TREN)
        payload_salidas["tiempo_real_cercanias_disponible"] = bool(
            payload_tren.get("tiempo_real_disponible"))
        payload_salidas["tiempo_real_renfe_disponible"] = bool(
            payload_tren.get("tiempo_real_disponible"))
        payload_salidas["actualizado_cercanias"] = payload_tren.get(
            "actualizado")
        payload_salidas["mensaje_tiempo_real_cercanias"] = \
            payload_tren.get("mensaje_tiempo_real")
        payload_salidas["vigencia_renfe_hasta"] = payload_tren.get(
            "vigencia_gtfs_hasta")
        if hay_trenes or alertas_cercanias:
            payload_salidas["atribucion_renfe"] = cercanias.ATRIBUCION
    if clave_cache_salidas is not None:
        if len(_CACHE_SALIDAS_FUTURAS) >= 256:
            _CACHE_SALIDAS_FUTURAS.clear()
        _CACHE_SALIDAS_FUTURAS[clave_cache_salidas] = payload_salidas
    respuesta = jsonify(payload_salidas)
    respuesta.headers["Cache-Control"] = "no-store"
    return respuesta


