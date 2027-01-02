"""Modulo generado a partir de app.py (v1 + mapa en vivo).

La logica es la de la v1; solo cambia la organizacion en modulos.
"""
from __future__ import annotations

import base64
import fcntl
import gzip
import hashlib
import hmac
import html
import json
import math
import os
import re
import smtplib
import ssl
import threading
import time
import unicodedata
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed, wait, FIRST_COMPLETED
from datetime import datetime, timedelta
from email.message import EmailMessage
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests
from flask import Blueprint, Response, current_app, jsonify, request, session as flask_session

try:
    import redis
except ImportError:  # pragma: no cover - Redis es opcional en local
    redis = None

from .. import buscador_lugar as buscador_lugar
from ..cache_swr import CacheSWR
from .. import cercanias as cercanias
from .. import desvios_oficiales as desvios_oficiales
from .. import urbanos_zaragoza as urbanos
from .. import config as config
from .. import state as state
from ..data import catalogo as catalogo
from ..data import correcciones as correcciones
from ..data import datasets as datasets
from ..data import indice as indice
from ..dominio import demanda as demanda
from ..dominio import horarios as horarios
from ..dominio import recorrido as recorrido
from ..gtfsrt import avisos as avisos_rt
from ..gtfsrt import cliente as cliente
from ..gtfsrt import identidad as identidad_rt
from ..gtfsrt import llegadas as llegadas
from ..gtfsrt import registro as registro_rt
from ..gtfsrt import vehiculos as vehiculos

bp = Blueprint("api_v2", __name__, url_prefix="/api/v2")

# Caché de recorridos de fechas futuras: datos estáticos del
# dataset, sin RT ni registro.
_CACHE_RECORRIDO_FUTURO = {}
_CACHE_ESTADO_DATOS = None  # (vigencia_hasta, version) estáticos por despliegue

# --- Cachés de rendimiento (2026-12-13, CPU gratuita de Render) ---
# Respuestas JSON estáticas (mapa, catálogo, líneas) serializadas y
# comprimidas una sola vez por despliegue; recorridos de hoy (sin
# RT) por minuto y foto del feed, porque el estado en curso/próxima
# solo cambia al cambiar el minuto; viajes/sentidos/coordenadas por
# línea, porque los datasets no cambian sin redespliegue.
_CACHE_BYTES_ESTATICOS = {}
_CACHE_RECORRIDO_HOY = {}
_CACHE_VIAJES_LINEA = {}
_CACHE_INDICE_STOP_TIMES = {}
_CACHE_SENTIDOS = {}
_CACHE_COORDENADAS = {}
_CACHE_MAPA_CONSTRUIDO = {}
_CANDADOS_MAPA_CONSTRUIDO = {}
_BLOQUEO_CANDADOS_MAPA = threading.Lock()


_BLOQUEO_BYTES_ESTATICOS = threading.Lock()
_CANDADOS_BYTES_ESTATICOS = {}


def _respuesta_bytes(clave, construir):
    """JSON estático cacheado como bytes (crudo y gzip nivel 6 una
    sola vez); servirlo no cuesta CPU de serialización ni gzip.

    Single-flight por clave: la primera ráfaga tras un despliegue
    no construye el mismo payload N veces en paralelo (planos son
    las 352 líneas). ETag + Cache-Control corto con
    stale-while-revalidate: el navegador revalida con un 304 sin
    cuerpo en vez de bajar otra vez decenas de KB, y tras un
    despliegue el dato nuevo llega en como mucho un minuto."""
    entrada = _CACHE_BYTES_ESTATICOS.get(clave)
    if entrada is None:
        with _BLOQUEO_BYTES_ESTATICOS:
            candado = _CANDADOS_BYTES_ESTATICOS.setdefault(
                clave, threading.Lock())
        with candado:
            entrada = _CACHE_BYTES_ESTATICOS.get(clave)
            if entrada is None:
                payload = construir()
                crudo = json.dumps(
                    payload, ensure_ascii=False,
                    separators=(",", ":")).encode("utf-8")
                etag = '"' + hashlib.sha256(
                    crudo).hexdigest()[:32] + '"'
                entrada = (crudo,
                           gzip.compress(crudo, compresslevel=6),
                           etag)
                if len(_CACHE_BYTES_ESTATICOS) >= 512:
                    _CACHE_BYTES_ESTATICOS.clear()
                _CACHE_BYTES_ESTATICOS[clave] = entrada
    crudo, comprimido, etag = entrada
    cabeceras = {
        "Cache-Control": "public, max-age=60, "
                         "stale-while-revalidate=3600",
        "ETag": etag,
        "Vary": "Accept-Encoding",
    }
    if (request.headers.get("If-None-Match") or "").strip() \
            .removeprefix("W/") == etag:
        return Response(status=304, headers=cabeceras)
    if "gzip" in (request.headers.get("Accept-Encoding") or ""):
        cabeceras["Content-Encoding"] = "gzip"
        return Response(comprimido, mimetype="application/json",
                        headers=cabeceras)
    return Response(crudo, mimetype="application/json",
                    headers=cabeceras)


def _payload_bytes(payload):
    # Nivel 1: este gzip se hace en caliente (recorrido de hoy por
    # minuto); a nivel 6 costaba mucha CPU gratuita por casi el
    # mismo tamaño.
    crudo = json.dumps(payload, ensure_ascii=False,
                       separators=(",", ":")).encode("utf-8")
    return crudo, gzip.compress(crudo, compresslevel=1)


def _servir_bytes(entrada, cache_control=None):
    crudo, comprimido = entrada[0], entrada[1]
    cabeceras = {"Vary": "Accept-Encoding"}
    if cache_control:
        cabeceras["Cache-Control"] = cache_control
    if "gzip" in (request.headers.get("Accept-Encoding") or ""):
        cabeceras["Content-Encoding"] = "gzip"
        return Response(comprimido, mimetype="application/json",
                        headers=cabeceras)
    return Response(crudo, mimetype="application/json",
                    headers=cabeceras)

def _con_presupuesto(funcion, segundos, defecto):
    """Ejecuta funcion() con presupuesto duro de tiempo.

    Ninguna descarga del feed GTFS-RT puede quedarse en el camino
    de la petición: en vivo (2026-12-13 14:50) el recorrido T05 de
    hoy tardaba >60 s esperando al feed y con la CPU gratuita los
    hilos se saturaban hasta colgar portada y estado. Si el feed
    no responde en el presupuesto se degrada a lo programado (sin
    inventar retrasos) y el hilo de fondo deja la caché caliente
    para la siguiente carga."""
    from concurrent.futures import ThreadPoolExecutor
    executor = ThreadPoolExecutor(max_workers=1,
                                  thread_name_prefix="rt-presupuesto")
    futuro = executor.submit(funcion)
    try:
        return futuro.result(timeout=segundos)
    except Exception:
        return defecto
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def _construir_mapa(dataset, codigo):
    """Rutas y paradas fusionadas de una codigo (logica de /api/mapa v1).

    Devuelve (rutas, paradas). La regla del rojo exclusivo vive aqui y la
    usan tambien la busqueda y el detalle de parada.
    """
    dataset = state.obtener_dataset_gtfs(codigo)
    # Estático por despliegue y de solo lectura para los llamadores:
    # sin caché, el grupo físico de una parada lo reconstruía para
    # las 15 concesiones en cada petición.
    entrada = _CACHE_MAPA_CONSTRUIDO.get(codigo)
    if entrada is not None and entrada[0] is dataset:
        return entrada[1]
    # Single-flight por concesión: tras un despliegue, varias
    # búsquedas a la vez reconstruían los 15 mapas en paralelo y
    # se robaban la CPU gratuita entre sí (cerca-de >18 s y la
    # app cortaba a 8 s diciendo «Sin conexión», 2026-12-30).
    with _BLOQUEO_CANDADOS_MAPA:
        candado = _CANDADOS_MAPA_CONSTRUIDO.setdefault(
            codigo, threading.Lock())
    with candado:
        entrada = _CACHE_MAPA_CONSTRUIDO.get(codigo)
        if entrada is not None and entrada[0] is dataset:
            return entrada[1]
        return _construir_mapa_sin_cache(dataset, codigo)


def _construir_mapa_sin_cache(dataset, codigo):
    mapa = dataset["map"]
    rutas = []
    paradas_por_id = {}
    for route_id, info in mapa.get("routes", {}).items():
        rutas.append({
            "route_id": route_id,
            "short_name": info.get("short_name", codigo),
            "long_name": info.get("long_name", ""),
            "color": "#" + str(info.get("color", "2563EB")).lstrip("#"),
            "a_demanda": bool(info.get("a_demanda")),
            "telefono_reserva": info.get("telefono_reserva", "") or "",
            "nota_reserva": info.get("nota_reserva", "") or "",
            "paradas_a_demanda": list(info.get("a_demanda_paradas") or []),
            "a_demanda_paradas": list(
                info.get("a_demanda_paradas") or []),
            "a_demanda_paradas_sentido": dict(
                info.get("a_demanda_paradas_sentido") or {}),
            "a_demanda_expediciones": list(
                info.get("a_demanda_expediciones") or []),
        })
        nombre_linea = info.get("short_name", codigo)
        for parada_original in mapa.get("stops", {}).get(nombre_linea, []):
            parada = dict(parada_original)
            parada["concesion"] = codigo
            parada["modo"] = "autobus"
            stop_id = str(parada.get("id") or parada.get("stop_id") or "")
            if not stop_id:
                continue
            if stop_id not in paradas_por_id:
                parada["lineas"] = []
                paradas_por_id[stop_id] = parada
            if nombre_linea not in paradas_por_id[stop_id]["lineas"]:
                paradas_por_id[stop_id]["lineas"].append(nombre_linea)

    paradas = list(paradas_por_id.values())
    rutas_por_nombre = {r["short_name"]: r for r in rutas}
    for parada in paradas:
        parada["lineas"].sort()
        # Localidad una sola vez por despliegue: buscar paradas la
        # extraía con regex para las ~4.200 paradas en cada
        # petición sin caché.
        if "localidad" not in parada:
            parada["localidad"] = horarios.extraer_localidad_parada_gtfs(
                parada.get("name", ""))
        # Rojo en el mapa solo si la parada es exclusivamente a la
        # demanda: todas las líneas que paran en ella son a la demanda
        # para esa parada. Una parada mixta (p. ej. Blesa: la T12-20
        # normal y la T12-53 a la demanda, o Calatayud Estación: solo
        # la T13-68 a la demanda) no va en rojo; la demanda se indica
        # en el popup de la parada y en el recorrido de cada línea.
        ids_parada = {
            str(parada.get("id") or parada.get("stop_id") or "")
        } | {
            str(valor) for valor in (parada.get("stop_ids") or []) if valor
        }
        ids_parada.discard("")
        exclusiva = True
        for nombre_linea in parada["lineas"]:
            info = rutas_por_nombre.get(nombre_linea) or {}
            if bool(info.get("a_demanda")):
                continue
            # Demanda en los DOS sentidos: Parzán (T02-22) solo es
            # a la demanda en la ida; en la vuelta se sube sin
            # reservar, así que no es exclusivamente a la demanda.
            if not all(
                    any(demanda.parada_a_la_demanda(info, sid, direccion)
                        for sid in ids_parada)
                    for direccion in (0, 1)):
                exclusiva = False
                break
        parada["a_demanda_exclusiva"] = bool(parada["lineas"]) and exclusiva

    if len(_CACHE_MAPA_CONSTRUIDO) >= 64:
        _CACHE_MAPA_CONSTRUIDO.clear()
    _CACHE_MAPA_CONSTRUIDO[codigo] = (dataset, (rutas, paradas))
    return rutas, paradas


def precalentar_mapas_busqueda():
    """Construye una vez los mapas de las 15 concesiones y carga
    los datos de tren, en el hilo de arranque: la primera
    búsqueda/cerca-de de Daniel no paga ese coste ni lo paga N
    veces por estampida de caché tras un despliegue."""
    for codigo in sorted(datasets.CONCESIONES_REVISADAS):
        _construir_mapa(state.obtener_dataset_gtfs(codigo), codigo)
    cercanias.buscar_estaciones([], None, None, None)


@bp.route("/concesiones/<linea>/mapa", methods=["GET"])
def get_mapa_lineas(linea):
    """Devuelve las paradas GTFS y las líneas que pasan por cada una."""
    concesion = linea.upper()
    if concesion == cercanias.CONCESION:
        return jsonify(cercanias.mapa_payload())
    if concesion not in datasets.CATALOGO_CONCESIONES:
        return jsonify({"error": "Concesión no reconocida", "routes": [], "stops": []}), 404
    if concesion not in datasets.CONCESIONES_REVISADAS:
        # Concesión no revisada contra sus horarios oficiales: no se
        # expone por enlace profundo (I1). El catálogo público
        # (/api/v2/concesiones) la sigue listando como «En preparación».
        return jsonify({"error": "Concesión no revisada (en preparación)",
                        "routes": [], "stops": []}), 404

    dataset = state.obtener_dataset_gtfs(concesion)

    def _payload_mapa():
        rutas, paradas = _construir_mapa(dataset, concesion)
        return {
            "concesion": concesion,
            "routes": rutas,
            "stops": paradas,
            "funciones": {
                "paradas": dataset["has_map"],
                "horarios": dataset["has_schedules"],
                "tiempo_real": dataset["has_realtime"],
            },
        }

    return _respuesta_bytes(("mapa", concesion), _payload_mapa)


def _vigencia_payload(horario, hoy):
    """Vigencia de los horarios oficiales, lista para el usuario.

    ``vigencia_caducada`` es True cuando hoy ya pasó el último día de
    los horarios disponibles: en ese caso el frontend no debe
    presentarlos como vigentes. El texto no usa jerga («GTFS» fuera).
    """
    desde, hasta = horarios.ventana_vigencia(horario)
    caducada = bool(hasta and hoy > hasta)
    if hasta is None:
        texto = "No hay horarios oficiales disponibles."
    elif caducada:
        texto = (
            "Los horarios oficiales disponibles terminaron el "
            + horarios.fecha_larga(hasta)
            + "; ya no están vigentes."
        )
    else:
        texto = (
            "Horarios oficiales hasta el "
            + horarios.fecha_larga(hasta) + "."
        )
    return {
        "desde": desde.isoformat() if desde else None,
        "hasta": hasta.isoformat() if hasta else None,
        "vigente": bool(hasta) and not caducada,
        "caducada": caducada,
        "texto": texto,
    }


@bp.route("/lineas/<concesion>/<linea>/recorrido", methods=["GET"])
def get_recorrido_linea(concesion, linea):
    """Recorrido ordenado de una línea, con expediciones y demanda.

    Vista de la línea: paradas en orden de recorrido por sentido,
    lista de expediciones de la fecha en cada sentido y las horas de
    paso de la expedición mostrada (la elegida con ?expedicion=<trip_id>,
    o la en curso, o la próxima por salir). ?fecha= por defecto hoy;
    ?expedicion= acepta también el alias ?trip_id=. Los campos
    históricos (hora_proxima, servicio_hoy, terminado,
    proxima_fecha_disponible, vigencia_gtfs_hasta) se conservan; los
    nuevos distinguen en curso de próxima (nunca en el pasado),
    terminado hoy de sin servicio, parada sin paso en la expedición
    de parada sin hora publicada, y vigencia caducada de vigente.
    """
    codigo = str(concesion or "").upper()
    if codigo == cercanias.CONCESION:
        # Trenes en Aragón con la misma forma de recorrido que
        # autobús: C1 por sentidos; Regional/Avant/AVE como red
        # de expediciones del día, solo paradas aragonesas.
        tipo = next((t for t in cercanias.TIPOS_TREN
                     if t.upper() == str(linea or "").upper()), None)
        if tipo is None:
            return jsonify({"error": "Línea no encontrada"}), 404
        codigo_http, payload = cercanias.recorrido_tipo(
            tipo,
            request.args.get("fecha"),
            request.args.get("expedicion")
            or request.args.get("trip_id"))
        respuesta = jsonify(payload)
        respuesta.headers["Cache-Control"] = "no-store"
        return respuesta, codigo_http
    if codigo not in datasets.CATALOGO_CONCESIONES:
        return jsonify({"error": "Concesión no reconocida"}), 404
    if codigo not in datasets.CONCESIONES_REVISADAS:
        # Concesión no revisada contra sus horarios oficiales: no se
        # expone por enlace profundo (I1).
        return jsonify({"error": "Concesión no revisada (en preparación)"}), 404
    dataset = state.obtener_dataset_gtfs(codigo)
    mapa = dataset["map"]
    nombre_buscado = str(linea or "").upper()
    info_ruta = None
    route_id = None
    for rid, info in mapa.get("routes", {}).items():
        if str(info.get("short_name", "")).upper() == nombre_buscado:
            info_ruta = info
            route_id = rid
            break
    if info_ruta is None:
        return jsonify({"error": "Línea no encontrada"}), 404

    # ?fecha= (por defecto hoy): fecha pasada o fuera de la vigencia
    # de los horarios oficiales -> 400 con mensaje claro y próxima
    # fecha con servicio de la línea (nunca se inventan horas).
    ahora = datetime.now(config.ZONA_HORARIA)
    hoy = ahora.date()
    fecha_texto = request.args.get("fecha")
    try:
        fecha = (
            datetime.strptime(fecha_texto, "%Y-%m-%d").date()
            if fecha_texto else hoy
        )
    except ValueError:
        return jsonify({"error": "Fecha no válida"}), 400
    horario = dataset.get("schedule", {})
    vigencia = _vigencia_payload(horario, hoy)
    vigencia_fecha = horarios.obtener_vigencia_gtfs(horario)
    vigencia_hasta = vigencia["hasta"]
    servicios_ruta = {
        str(registro.get("service_id"))
        for registro in horario.get("stop_times", [])
        if str(registro.get("route_id")) == str(route_id)
        and registro.get("service_id")
    }
    if fecha < hoy or (vigencia_fecha and fecha > vigencia_fecha):
        if vigencia["caducada"] and fecha >= hoy:
            mensaje = vigencia["texto"]
            inicio_busqueda = None
        elif fecha < hoy:
            mensaje = (
                "La fecha ya pasó: el recorrido solo está disponible "
                "desde hoy hasta el final de los horarios oficiales."
                + (" " + vigencia["texto"] if vigencia_hasta else "")
            )
            inicio_busqueda = hoy
        else:
            mensaje = (
                "La fecha está fuera de la vigencia de los horarios "
                "oficiales. " + vigencia["texto"]
            )
            inicio_busqueda = None
        proxima = None
        if inicio_busqueda is not None and vigencia_fecha \
                and inicio_busqueda <= vigencia_fecha:
            proxima = horarios.obtener_proxima_fecha_servicio_gtfs(
                horario, servicios_ruta, inicio_busqueda, vigencia_fecha)
        return jsonify({
            "error": mensaje,
            "fecha": fecha.isoformat(),
            "vigencia": vigencia,
            "vigencia_caducada": vigencia["caducada"],
            "vigencia_gtfs_hasta": vigencia_hasta,
            "proxima_fecha_servicio": (
                proxima.isoformat() if proxima else None),
            "proxima_fecha_disponible": (
                proxima.isoformat() if proxima else None),
        }), 400

    expedicion_param = (request.args.get("expedicion")
                        or request.args.get("trip_id"))
    clave_cache_recorrido = None
    cache_recorrido = None
    if fecha > hoy:
        clave_cache_recorrido = (
            codigo, nombre_buscado, fecha.isoformat(),
            expedicion_param or "")
        cache_recorrido = _CACHE_RECORRIDO_FUTURO
    elif fecha == hoy:
        # Hoy, cualquier concesión puede llevar previsión RT y
        # pasos registrados si el feed la publica. Caché por
        # minuto + foto del feed + pasos registrados: si llega
        # una foto nueva o un paso nuevo, la clave cambia y no se
        # sirve un recorrido viejo; sin novedades no se recalcula.
        with state.FOTO_GTFSRT_COND:
            foto_tu = state.FOTO_GTFSRT.get(
                ("tripupdates",
                 (config.fuentes_gtfsrt().get("tripupdates")
                  or [""])[0]))
            foto_epoch = int(foto_tu["epoch"]) if foto_tu else 0
            # La posición GPS también decide paradas pasadas: una
            # foto nueva de posiciones invalida el recorrido.
            foto_vp = state.FOTO_GTFSRT.get(
                ("vehiclepositions",
                 (config.fuentes_gtfsrt().get("vehiclepositions")
                  or [""])[0]))
            foto_vp_epoch = int(foto_vp["epoch"]) if foto_vp else 0
        try:
            pasos = registro_rt.estado_registrador().get(
                "pasos_registrados", 0)
        except Exception:
            pasos = 0
        clave_cache_recorrido = (
            codigo, nombre_buscado, fecha.isoformat(),
            expedicion_param or "", ahora.strftime("%H:%M"),
            foto_epoch, foto_vp_epoch, pasos)
        cache_recorrido = _CACHE_RECORRIDO_HOY
    if clave_cache_recorrido is not None \
            and clave_cache_recorrido in cache_recorrido:
        return _servir_bytes(cache_recorrido[clave_cache_recorrido])
    detalle = _detalle_expediciones_linea(
        dataset, route_id, info_ruta, fecha, ahora, expedicion_param)
    elegida_info = detalle["elegida_info"]
    if elegida_info is not None and not elegida_info["encontrada"]:
        return jsonify({
            "error": "La expedición indicada no pertenece a esta línea.",
            "fecha": fecha.isoformat(),
            "expedicion_elegida": elegida_info,
            "vigencia": vigencia,
            "vigencia_caducada": vigencia["caducada"],
            "vigencia_gtfs_hasta": vigencia_hasta,
        }), 404

    # Sentidos base cacheados (copia profunda por petición: el
    # handler anota horas/demanda sobre las paradas) y coordenadas
    # por concesión calculadas una sola vez.
    import copy as _copy
    clave_sentidos = (codigo, nombre_buscado)
    base_sentidos = _CACHE_SENTIDOS.get(clave_sentidos)
    if base_sentidos is None:
        base_sentidos = recorrido.sentidos_recorrido_linea(
            dataset, route_id, info_ruta)
        if len(_CACHE_SENTIDOS) >= 512:
            _CACHE_SENTIDOS.clear()
        _CACHE_SENTIDOS[clave_sentidos] = base_sentidos
    sentidos = _copy.deepcopy(base_sentidos)
    coordenadas = _CACHE_COORDENADAS.get(codigo)
    if coordenadas is None:
        coordenadas = {}
        for paradas_linea in mapa.get("stops", {}).values():
            for parada in paradas_linea:
                sid = str(parada.get("id") or parada.get("stop_id") or "")
                if sid and sid not in coordenadas:
                    coordenadas[sid] = parada
        _CACHE_COORDENADAS[codigo] = coordenadas
    _previsiones_por_viaje = {}
    _vehiculos_por_viaje = {}
    # Presupuesto total de tiempo real para toda la petición (los
    # dos sentidos comparten la misma fecha límite).
    _limite_rt = time.monotonic() + 1.5
    for sentido in sentidos:
        direccion = sentido.get("direccion")
        det = detalle["sentidos"].get(direccion) or {}
        mostrada = det.get("mostrada_viaje")
        no_circula = bool(det.get("elegida_no_circula"))
        # Demanda por expedición de la mostrada (T14-53 06:23): solo
        # esa expedición es a la demanda.
        expedicion_demanda = None
        if info_ruta.get("a_demanda_expediciones") and mostrada:
            expedicion_demanda = demanda.expedicion_a_la_demanda(
                info_ruta, direccion, mostrada.get("hora_salida"))
        # Las horas son de UNA expedición, que puede ordenar sus
        # paradas distinto que la línea (I10). Las paradas que sirve
        # se reordenan a su secuencia dentro de sus huecos; las demás
        # quedan en su sitio. Así las horas salen monótonas sin tocar
        # el orden de la línea en recorrido.py.
        orden_exp = mostrada["orden"] if mostrada and not no_circula else None
        if orden_exp:
            # Por ocurrencia: una parada repetida en la expedición
            # (circular, Mora en la T09-02) ocupa cada uno de sus
            # huecos en su orden, no todos en el primero.
            paradas = sentido.get("paradas", [])
            disponibles = {}
            for parada in paradas:
                disponibles.setdefault(
                    str(parada.get("id")), []).append(parada)
            servidas_en_orden = []
            for sid_exp in orden_exp:
                cola = disponibles.get(str(sid_exp)) or []
                if cola:
                    servidas_en_orden.append(cola.pop(0))
            servidas_ids = {id(p) for p in servidas_en_orden}
            huecos = [i for i, p in enumerate(paradas)
                      if id(p) in servidas_ids]
            for i, p in zip(huecos, servidas_en_orden):
                paradas[i] = p
        # Ocurrencias de la expedición mostrada por parada, en orden:
        # la n-ésima aparición de la parada en el recorrido recibe la
        # hora de la n-ésima pasada de la expedición (la llegada de
        # la circular en su parada final, la segunda pasada por Mora).
        ocurrencias = {}
        if mostrada and not no_circula:
            for posicion, sid_exp in enumerate(mostrada["orden"]):
                ocurrencias.setdefault(str(sid_exp), []).append(posicion)
        # Hoy, expedición mostrada (actual o ya pasada): paso
        # real registrado y previsión RT por parada, en cualquier
        # concesión que el feed publique. Solo hoy; fuera de ahí
        # no se añaden campos. Nunca se inventa: sin paso
        # registrado no hay hora real, y la previsión del feed va
        # rotulada como previsión.
        previsiones_rt = {}
        es_rt_hoy = (fecha == hoy
                     and mostrada is not None and not no_circula)
        if es_rt_hoy:
            # Una sola espera de presupuesto por viaje, no una por
            # sentido (antes el recorrido pagaba 2 x 1,5 s).
            if mostrada["trip_id"] not in _previsiones_por_viaje:
                restante = _limite_rt - time.monotonic()
                _previsiones_por_viaje[mostrada["trip_id"]] = (
                    _con_presupuesto(
                        lambda: vehiculos
                        .obtener_actualizaciones_viaje_tripupdates(
                            codigo, mostrada["trip_id"]) or {},
                        restante, {})
                    if restante > 0.05 else {})
            previsiones_rt = _previsiones_por_viaje[mostrada["trip_id"]]
        # Posiciones que el feed todavía publica por delante. Si una
        # parada anterior ya no viene y sí viene una posterior, el
        # autobús ya la pasó aunque su hora programada sea futura
        # (expedición adelantada: GMV retira las paradas pasadas).
        posiciones_previsiones = []
        posiciones_por_parada = {
            sid_exp: list(posiciones)
            for sid_exp, posiciones in ocurrencias.items()}
        if es_rt_hoy:
            for sid_prevision in previsiones_rt:
                posiciones = ocurrencias.get(str(sid_prevision)) or []
                if posiciones:
                    posiciones_previsiones.append(min(posiciones))
        # Vehículo en vivo de la expedición mostrada, con el mismo
        # presupuesto: su posición manda sobre el reloj programado
        # para decidir qué paradas ya quedaron atrás (tras un corte
        # del feed puede reaparecer ya en destino).
        vehiculo_rt = None
        if es_rt_hoy:
            if mostrada["trip_id"] not in _vehiculos_por_viaje:
                restante = _limite_rt - time.monotonic()
                _vehiculos_por_viaje[mostrada["trip_id"]] = (
                    _con_presupuesto(
                        lambda: vehiculos
                        .obtener_vehiculo_viaje_gtfsrt(
                            codigo, mostrada["trip_id"]),
                        restante, None)
                    if restante > 0.05 else None)
            vehiculo_rt = _vehiculos_por_viaje[mostrada["trip_id"]]
        _entradas_expedicion = []
        for parada in sentido.get("paradas", []):
            sid = str(parada.get("id") or "")
            info_parada = coordenadas.get(sid) or {}
            parada["localidad"] = horarios.extraer_localidad_parada_gtfs(
                parada.get("name", ""))
            parada["lat"] = info_parada.get("lat")
            parada["lon"] = info_parada.get("lon")
            hora = None
            instante = None
            posicion_exp = None
            if mostrada and not no_circula:
                cola = ocurrencias.get(sid) or []
                if cola:
                    posicion_exp = cola.pop(0)
                    hora = mostrada["horas_ocurrencias"][posicion_exp]
                    instante = mostrada["instantes_ocurrencias"][
                        posicion_exp]
            # hora_proxima se conserva por compatibilidad: es la hora
            # de paso de la expedición mostrada, que puede ir en
            # curso; ya_paso dice si esa hora ya quedó atrás.
            parada["hora_proxima"] = hora
            parada["hora_paso"] = hora
            parada["ya_paso"] = bool(
                fecha == hoy and instante is not None
                and instante < ahora)
            # Por qué no hay hora (para explicar o quitar el «—»):
            # no para en esta expedición (variante), para pero el
            # horario oficial no publica su hora, la expedición
            # elegida no circula en la fecha, o no hay expedición
            # mostrada en la fecha (sin servicio o terminado hoy).
            if hora is not None:
                motivo = None
            elif no_circula:
                motivo = "expedicion_no_circula_en_la_fecha"
            elif mostrada is None:
                motivo = (
                    "servicio_terminado_hoy"
                    if det.get("terminado_hoy")
                    else "sin_servicio_en_la_fecha")
            elif posicion_exp is not None:
                motivo = "hora_no_publicada"
            else:
                motivo = "no_para_en_esta_expedicion"
            parada["motivo_sin_hora"] = motivo
            parada["para_en_expedicion"] = bool(
                mostrada and not no_circula
                and posicion_exp is not None)
            # Demanda por expedición (T14-53 06:23): campo propio para
            # no tocar "a_demanda" (por parada o línea).
            parada["a_demanda_expedicion"] = bool(
                expedicion_demanda is not None
                and parada["para_en_expedicion"])
            parada["a_demanda_en_expedicion"] = bool(
                parada.get("a_demanda")
                or parada["a_demanda_expedicion"])
            parada["dia_siguiente"] = bool(
                instante is not None and instante.date() > fecha)
            if posicion_exp is not None:
                _entradas_expedicion.append(
                    (posicion_exp, parada, instante))
            if es_rt_hoy and parada["para_en_expedicion"]:
                ahora_epoch = ahora.timestamp()
                epoch_real = None
                paso_reg = None
                try:
                    paso_reg = registro_rt.paso_registrado(
                        mostrada["trip_id"], sid)
                except Exception:
                    paso_reg = None
                if paso_reg is not None:
                    epoch_real = paso_reg.get("epoch")
                else:
                    try:
                        epoch_real = registro_rt.hora_real_paso(
                            mostrada["trip_id"], sid)
                    except Exception:
                        epoch_real = None
                if epoch_real is not None and posicion_exp is not None:
                    # El registro guarda un paso por viaje/parada: si
                    # la expedición pasa dos veces, pertenece a la
                    # ocurrencia programada más cercana, no a ambas.
                    posiciones_sid = posiciones_por_parada.get(sid) or []
                    if len(posiciones_sid) > 1:
                        cercana = min(
                            posiciones_sid,
                            key=lambda pos: abs(
                                mostrada["instantes_ocurrencias"][pos]
                                .timestamp() - epoch_real)
                            if mostrada["instantes_ocurrencias"][pos]
                            else float("inf"))
                        if cercana != posicion_exp:
                            epoch_real = None
                if epoch_real is not None and epoch_real <= ahora_epoch:
                    # Paso observado: pasada aunque la hora programada
                    # todavía no haya llegado (iba adelantado).
                    parada["ya_paso"] = True
                    parada["hora_real_paso"] = datetime.fromtimestamp(
                        int(epoch_real), config.ZONA_HORARIA
                    ).strftime("%H:%M")
                    parada["tiene_paso_registrado"] = True
                    # Fuente del paso: observado o estimado
                    # (texto corto «pasó sobre las HH:MM ·
                    # estimado», nunca como hora real).
                    if paso_reg is not None:
                        parada["fuente_paso"] = paso_reg.get("fuente")
                        if paso_reg.get("estimado"):
                            parada["paso_estimado"] = True
                        if paso_reg.get("estimado_gps"):
                            parada["paso_estimado_gps"] = True
                    if instante is not None:
                        diferencia = int(
                            epoch_real - instante.timestamp())
                        parada["diferencia_real_segundos"] = diferencia
                        parada["diferencia_segundos"] = diferencia
                else:
                    prevision = previsiones_rt.get(sid)
                    epoch_previsto = (
                        prevision[0] if prevision else None)
                    if (epoch_previsto is not None
                            and epoch_previsto <= ahora_epoch):
                        # La previsión ya quedó atrás: se enseña
                        # estimada, nunca hora real, y se guarda en
                        # el registro para que no desaparezca al
                        # terminar el servicio (2026-12-20).
                        parada["ya_paso"] = True
                        parada["paso_detectado_rt"] = True
                        parada["hora_real_paso"] = \
                            datetime.fromtimestamp(
                                int(epoch_previsto),
                                config.ZONA_HORARIA
                            ).strftime("%H:%M")
                        parada["fuente_paso"] = "prevision"
                        parada["paso_estimado"] = True
                        if instante is not None:
                            diferencia = int(
                                epoch_previsto
                                - instante.timestamp())
                            parada["diferencia_real_segundos"] = \
                                diferencia
                            parada["diferencia_segundos"] = diferencia
                        if not (posicion_exp == 0
                                and instante is not None
                                and epoch_previsto
                                < instante.timestamp() - 120):
                            try:
                                if registro_rt.registrar_paso(
                                        mostrada["trip_id"], sid,
                                        int(epoch_previsto),
                                        fuente="prevision"):
                                    registro_rt.guardar_registro_pronto()
                            except Exception:
                                pass
                    elif (epoch_previsto is not None
                            and epoch_previsto > ahora_epoch):
                        hora_prevista = datetime.fromtimestamp(
                            int(epoch_previsto), config.ZONA_HORARIA
                        ).strftime("%H:%M")
                        parada["hora_prevista_rt"] = hora_prevista
                        parada["hora_prevista"] = hora_prevista
                        if instante is not None:
                            diferencia = int(
                                epoch_previsto - instante.timestamp())
                            parada["diferencia_prevista_segundos"] = (
                                diferencia)
                            parada["diferencia_segundos"] = diferencia
                    elif (sid not in previsiones_rt
                            and posicion_exp is not None
                            and any(posicion > posicion_exp
                                    for posicion
                                    in posiciones_previsiones)):
                        parada["ya_paso"] = True
                        parada["paso_detectado_rt"] = True
        # Frontera monótona de paradas pasadas: registro, feed y
        # posición GPS mandan sobre el reloj programado. Sin esto,
        # tras un corte del feed la «próxima» avanzaba según el
        # horario (La Puebla, luego Lugarico) con el autobús ya en
        # Delicias. Sin hora registrada no se inventa: la parada
        # queda pasada «sin registro de paso».
        if es_rt_hoy and _entradas_expedicion:
            frontera = -1
            for posicion_exp, parada, _inst in _entradas_expedicion:
                if parada.get("tiene_paso_registrado") or \
                        parada.get("paso_detectado_rt"):
                    frontera = max(frontera, posicion_exp)
            if posiciones_previsiones:
                frontera = max(
                    frontera, min(posiciones_previsiones) - 1)
            ordenadas = sorted(
                _entradas_expedicion, key=lambda e: e[0])
            frontera_gps = vehiculos.frontera_pasada_por_gps(
                [{"lat": p.get("lat"), "lon": p.get("lon")}
                 for _pos, p, _inst in ordenadas],
                vehiculo_rt, ahora.timestamp(),
                [inst.timestamp() if inst else None
                 for _pos, _p, inst in ordenadas])
            # La frontera GPS viene en índices de la lista ordenada;
            # se traduce a posición de expedición.
            if frontera_gps is not None:
                frontera = max(
                    frontera, ordenadas[frontera_gps][0])
            if frontera >= 0 or frontera_gps is not None:
                _posiciones_posteriores = [
                    pos for pos, _p, _i in _entradas_expedicion
                    if pos > frontera]
                _posicion_proxima = (
                    min(_posiciones_posteriores)
                    if _posiciones_posteriores else None)
                for posicion_exp, parada, _inst in _entradas_expedicion:
                    if posicion_exp <= frontera:
                        parada["ya_paso"] = True
                        parada["es_proxima"] = False
                        if not parada.get("hora_real_paso"):
                            parada["paso_detectado_rt"] = True
                            if frontera_gps is not None and \
                                    posicion_exp <= \
                                    ordenadas[frontera_gps][0]:
                                parada["paso_detectado_gps"] = True
                            # Previsión vieja de una parada ya
                            # superada: no se enseña como futura.
                            parada.pop("hora_prevista_rt", None)
                            parada.pop("hora_prevista", None)
                            parada.pop(
                                "diferencia_prevista_segundos", None)
                    elif frontera_gps is not None:
                        # La posición dice que aún no ha llegado,
                        # aunque su hora programada ya pasara
                        # (retraso): la próxima sale de la posición,
                        # no del reloj.
                        parada["ya_paso"] = False
                        parada.pop("paso_detectado_rt", None)
                        parada["es_proxima"] = bool(
                            posicion_exp == _posicion_proxima)
        # Texto corto de paso para la app, tal cual: «pasó a las
        # HH:MM · hora real», «pasó sobre las HH:MM · estimado» o
        # «ya pasó · sin registro de paso». Solo con evidencia de
        # tiempo real o servicio terminado: el reloj programado
        # solo no basta para decir que ya pasó.
        if es_rt_hoy:
            for _pos, parada, _inst in _entradas_expedicion:
                evidencia = bool(
                    parada.get("tiene_paso_registrado")
                    or parada.get("paso_detectado_rt")
                    or previsiones_rt or vehiculo_rt
                    or det.get("terminado_hoy"))
                if not (parada.get("ya_paso") and evidencia):
                    parada["texto_paso"] = None
                    parada["nota_paso"] = None
                    continue
                parada["texto_paso"] = vehiculos.texto_paso(
                    parada.get("hora_real_paso"),
                    bool(parada.get("paso_estimado")
                         or parada.get("paso_estimado_gps")
                         or parada.get("fuente_paso")
                         in ("gps", "prevision")),
                    True)
                parada["nota_paso"] = (
                    parada["texto_paso"]
                    if "sin registro" in parada["texto_paso"]
                    else None)
        # Expediciones y estado de este sentido.
        sentido["expediciones"] = det.get("expediciones", [])
        sentido["expedicion_mostrada"] = det.get("expedicion_mostrada")
        sentido["expedicion_en_curso"] = det.get("expedicion_en_curso")
        sentido["proxima_expedicion"] = det.get("proxima_expedicion")
        sentido["servicio_en_fecha"] = bool(det.get("servicio_en_fecha"))
        sentido["terminado_hoy"] = bool(det.get("terminado_hoy"))
        sentido["proxima_fecha_servicio"] = det.get(
            "proxima_fecha_servicio")
        # Demanda de la expedición mostrada (si la hay): el aviso vive
        # en el sentido, no a nivel de línea.
        mostrada_payload = det.get("expedicion_mostrada") or {}
        proxima_payload = det.get("proxima_expedicion") or {}
        sentido["expedicion_mostrada_a_demanda"] = bool(
            expedicion_demanda is not None
            or mostrada_payload.get("a_demanda")
            or mostrada_payload.get("a_demanda_paradas"))
        # La próxima es otra expedición: su demanda es la suya, no
        # la de la mostrada (T14-53: mostrada 06:23 a la demanda,
        # próxima 07:45 normal, y al revés).
        sentido["proxima_expedicion_a_demanda"] = bool(
            proxima_payload.get("a_demanda")
            or proxima_payload.get("a_demanda_paradas"))
        if sentido["proxima_expedicion_a_demanda"]:
            sentido["proxima_expedicion_hora"] = (
                proxima_payload.get("hora_salida") or "")
        telefono_sentido = (
            mostrada_payload.get("telefono_reserva")
            if sentido["expedicion_mostrada_a_demanda"] else "")
        if not telefono_sentido and sentido[
                "proxima_expedicion_a_demanda"]:
            telefono_sentido = proxima_payload.get("telefono_reserva")
        if telefono_sentido:
            sentido["telefono_reserva"] = telefono_sentido
            sentido["nota_reserva"] = (
                mostrada_payload.get("nota_reserva")
                or proxima_payload.get("nota_reserva")
                or str(info_ruta.get("nota_reserva", "") or ""))

    # Estado de la línea en la fecha, con el mismo criterio que la
    # parada: sin servicio, terminado hoy o con servicio.
    if detalle["terminado"]:
        estado_servicio = "terminado_hoy"
        mensaje = "El servicio de hoy ya ha terminado."
    elif not detalle["servicio_en_fecha"]:
        estado_servicio = "sin_servicio_en_fecha"
        mensaje = (
            "Sin servicio en esta fecha. Esta línea circula: "
            + detalle["dias_circulacion"]["texto"] + ".")
    else:
        estado_servicio = "con_servicio"
        mensaje = None
    # Primera expedición futura de la línea (cualquier sentido).
    proximas_linea = [
        s["proxima_expedicion"] for s in detalle["sentidos"].values()
        if s.get("proxima_expedicion")
    ]
    proxima_linea = (
        min(proximas_linea,
            key=lambda e: (e["fecha"] or "", e["hora_salida"] or ""))
        if proximas_linea else None)

    payload_recorrido = {
        "modo": "autobus",
        "concesion": codigo,
        "linea": info_ruta.get("short_name", nombre_buscado),
        "long_name": info_ruta.get("long_name", ""),
        "operador": catalogo.OPERADORES.get(codigo, ""),
        "color": "#" + str(info_ruta.get("color", "2563EB")).lstrip("#"),
        "a_demanda": bool(info_ruta.get("a_demanda")),
        "telefono_reserva": info_ruta.get("telefono_reserva", "") or "",
        "nota_reserva": info_ruta.get("nota_reserva", "") or "",
        "paradas_a_demanda": list(info_ruta.get("a_demanda_paradas") or []),
        "a_demanda_expediciones": list(
            info_ruta.get("a_demanda_expediciones") or []),
        "fecha": fecha.isoformat(),
        # I8 + auditoría 2026-12-12: «sin servicio ese día» y «el
        # servicio de hoy ya terminó» son estados distintos, y la
        # próxima fecha/hora se da también cuando terminó hoy.
        "servicio_hoy": detalle["servicio_en_fecha"],
        "servicio_en_fecha": detalle["servicio_en_fecha"],
        "terminado": detalle["terminado"],
        "servicio_terminado_hoy": detalle["terminado"],
        "estado_servicio": estado_servicio,
        "mensaje": mensaje,
        "dias_circulacion": detalle["dias_circulacion"],
        # Vigencia de ESTA línea (primera/última fecha con
        # servicio) frente a la de la concesión en "vigencia":
        # T10-01 acaba el 22-12 aunque la T10 llegue al 02-01.
        "servicio_desde": detalle["dias_circulacion"].get(
            "servicio_desde"),
        "servicio_hasta": detalle["dias_circulacion"].get(
            "servicio_hasta"),
        "vigencia_concesion": vigencia,
        "proxima_expedicion": proxima_linea,
        "proxima_fecha_servicio": detalle["proxima_fecha_servicio"],
        "proxima_fecha_disponible": detalle["proxima_fecha_servicio"],
        "expedicion_elegida": elegida_info,
        "vigencia": vigencia,
        "vigencia_caducada": vigencia["caducada"],
        "vigencia_gtfs_hasta": vigencia_hasta,
        "sentidos": sentidos,
    }
    if clave_cache_recorrido is not None:
        if len(cache_recorrido) >= 512:
            cache_recorrido.clear()
        entrada = _payload_bytes(payload_recorrido)
        cache_recorrido[clave_cache_recorrido] = entrada
        return _servir_bytes(entrada)
    return jsonify(payload_recorrido)


@bp.route("/concesiones", methods=["GET"])
def get_concesiones():
    """Catálogo público: activa solo las concesiones revisadas (ver
    CONCESIONES_REVISADAS en gtfs_datasets.py) que tengan datos cargados."""
    return _respuesta_bytes(
        ("concesiones",),
        lambda: {"concesiones": catalogo.construir_catalogo_publico_v2(
            state.GTFS_DATASETS)})


@bp.route("/paradas/<stop_id>/llegadas", methods=["GET"])
def get_llegadas_parada(stop_id):
    """Próximas llegadas para una parada de una concesión."""
    estacion_renfe = cercanias.normalizar_id_estacion(stop_id)
    if estacion_renfe is not None or (
            request.args.get("concesion", "").upper()
            == cercanias.CONCESION):
        if estacion_renfe is None:
            return jsonify({"error": "Parada no encontrada",
                            "llegadas": []}), 404
        codigo_http, payload = cercanias.salidas_estacion(
            estacion_renfe)
        if codigo_http != 200:
            return jsonify(payload), codigo_http
        return jsonify({
            "llegadas": payload["salidas"],
            "tiempo_real_disponible":
                payload["tiempo_real_disponible"],
            "actualizado": payload["actualizado"],
            "alertas_cercanias": payload["alertas_cercanias"],
            "alertas_renfe": payload["alertas_cercanias"],
            "tipos_tren": payload.get("tipos_tren"),
            "mensaje": payload["mensaje_tiempo_real"]
            or payload["mensaje"],
            "atribucion_renfe": cercanias.ATRIBUCION,
        })
    concesion = request.args.get("concesion", "T05").upper()
    puerta = _puerta_i1_v2(concesion)
    if puerta is not None:
        return puerta
    dataset = state.obtener_dataset_gtfs(concesion)
    ids_disponibles = set()
    for paradas in dataset["map"].get("stops", {}).values():
        for parada in paradas:
            ids_disponibles.update(
                str(valor) for valor in (parada.get("stop_ids") or [
                    parada.get("id") or parada.get("stop_id") or ""
                ]) if valor
            )

    if str(stop_id) not in ids_disponibles:
        return jsonify({"error": "Parada no encontrada", "llegadas": []}), 404

    ids_solicitados = {str(stop_id)}
    ids_parametro = request.args.get("stop_ids", "")
    ids_solicitados.update(
        valor.strip() for valor in ids_parametro.split(",") if valor.strip()
    )
    ids_consultados = ids_solicitados.intersection(ids_disponibles)
    return jsonify(_con_presupuesto(
        lambda: llegadas.obtener_llegadas_en_tiempo_real(
            stop_id, concesion, ids_consultados),
        2.5, {"llegadas": [], "tiempo_real_disponible": False}))


def obtener_horarios_parada(stop_id, concesion="T05", fecha_texto=None,
                            stop_ids_texto=""):
    """Salidas programadas de una parada (funcion pura).

    Devuelve (codigo_http, payload) con la misma forma que
    GET /api/paradas/<id>/horarios de la v1.
    """
    concesion = str(concesion or "T05").upper()
    dataset = state.obtener_dataset_gtfs(concesion)
    horario = dataset["schedule"]
    ids_disponibles = set()
    for paradas in dataset["map"].get("stops", {}).values():
        for parada in paradas:
            ids_disponibles.update(
                str(valor) for valor in (parada.get("stop_ids") or [
                    parada.get("id") or parada.get("stop_id") or ""
                ]) if valor
            )
    ids_solicitados = {str(stop_id)}
    ids_parametro = stop_ids_texto or ""
    ids_solicitados.update(valor.strip() for valor in ids_parametro.split(",") if valor.strip())
    ids_consultados = ids_solicitados.intersection(ids_disponibles)
    if str(stop_id) not in ids_disponibles:
        return 404, {"error": "Parada no encontrada", "horarios": []}

    # Nombres del marcador fusionado: se ocultan los servicios cuyo destino
    # vuelve a ser exactamente esta misma parada/estación.
    nombres_parada_marcada = set()
    for paradas in dataset["map"].get("stops", {}).values():
        for parada in paradas:
            ids_parada = {
                str(valor) for valor in (parada.get("stop_ids") or [
                    parada.get("id") or parada.get("stop_id") or ""
                ]) if valor
            }
            if ids_parada.intersection(ids_consultados):
                nombres_parada_marcada.add(
                    horarios.normalizar_nombre_parada_gtfs(parada.get("name"))
                )

    vigencia_fecha = horarios.obtener_vigencia_gtfs(horario)
    vigencia_hasta = vigencia_fecha.isoformat() if vigencia_fecha else None
    ahora = datetime.now(config.ZONA_HORARIA)
    hoy = ahora.date()
    vigencia = _vigencia_payload(horario, hoy)

    try:
        fecha = (
            datetime.strptime(fecha_texto, "%Y-%m-%d").date()
            if fecha_texto else hoy
        )
    except ValueError:
        return 400, {
            "error": "Fecha no válida",
            "horarios": [],
            "vigencia": vigencia,
            "vigencia_caducada": vigencia["caducada"],
            "vigencia_gtfs_hasta": vigencia_hasta
        }

    fecha_fuera_de_vigencia = (
        fecha > vigencia_fecha if vigencia_fecha else fecha > hoy
    )
    if fecha < hoy or fecha_fuera_de_vigencia:
        if vigencia["caducada"] and fecha >= hoy:
            mensaje_error = vigencia["texto"]
        else:
            mensaje_error = (
                "La fecha debe estar entre hoy y el final de los "
                "horarios oficiales disponibles. " + vigencia["texto"]
            )
        return 400, {
            "error": mensaje_error,
            "horarios": [],
            "vigencia": vigencia,
            "vigencia_caducada": vigencia["caducada"],
            "vigencia_gtfs_hasta": vigencia_hasta
        }

    salidas_programadas = []
    servicios_en_parada = set()
    # Salidas que la parada tiene en la fecha, contadas antes de
    # retirar las ya pasadas: distingue «hoy hubo servicio y ya
    # terminó» de «ese día no hay servicio» (auditoría 2026-12-12:
    # Calatayud un sábado por la noche decía que no había salidas
    # cuando la T13-01 sí había circulado).
    salidas_en_fecha = 0
    # Pasos por la parada sin hora publicada en la fecha (paradas a
    # la demanda del PDF sin hora impresa, p. ej. Alhambras/Olmos en
    # la T09-22 y Valdelinares en la T09-03): hay servicio, pero no
    # se puede enseñar una hora que el horario oficial no da.
    sin_hora_en_fecha = []
    # Candidatas para la próxima salida tras la fecha (primera de la
    # próxima fecha con servicio), sin releer el horario.
    candidatas = []
    # Origen de cada viaje (dirección y hora de su primera parada),
    # para la demanda por expedición (T14-53 06:23).
    origenes = demanda.origenes_viaje(horario)
    # Tramos a la demanda por ruta y sentido (perezoso, una vez por ruta):
    # el popup enseña el tramo aunque la parada pulsada no sea a la
    # demanda (p. ej. desde Calatayud en la T13-08, Tierga–Purujosa).
    tramos_por_ruta = {}
    # Índice de viajes una sola vez: resolver el sentido por
    # registro lo reconstruía escaneando todos los stop_times
    # (salidas de grupo de la Intermodal: ~1,5 s).
    indice_viajes_parada = indice.construir_indice_viajes_gtfs(dataset)
    sentido_por_viaje = {}
    # Segundos absolutos por registro de los viajes que tocan la
    # parada: cruce de medianoche escrito 00:03 en vez de 24:03
    # (T11-05 en Cariñena). Sin esto esa salida salía la primera
    # del día y la próxima salida podía ser esa misma.
    viajes_interes = {
        str(r.get("trip_id") or "")
        for r in horario.get("stop_times", [])
        if str(r.get("stop_id")) in ids_consultados
    }
    pasos_por_viaje = {}
    for registro in horario.get("stop_times", []):
        trip_registro = str(registro.get("trip_id") or "")
        if trip_registro not in viajes_interes:
            continue
        try:
            secuencia_registro = int(registro.get("stop_sequence") or 0)
        except (TypeError, ValueError):
            secuencia_registro = 0
        pasos_por_viaje.setdefault(trip_registro, []).append((
            secuencia_registro, id(registro),
            horarios.segundos_horario_gtfs(
                registro.get("departure_time")
                or registro.get("arrival_time"))))
    segundos_ajustados = {}
    for pasos in pasos_por_viaje.values():
        pasos.sort(key=lambda paso: paso[0])
        for (_, id_registro, _), ajustado in zip(
                pasos,
                horarios.desenvolver_segundos_viaje(
                    [paso[2] for paso in pasos])):
            if ajustado is not None:
                segundos_ajustados[id_registro] = ajustado
    for registro in horario.get("stop_times", []):
        if str(registro.get("stop_id")) not in ids_consultados:
            continue
        # La última parada de cada expedición no es una salida hacia sí misma.
        if horarios.es_ultima_parada_viaje_gtfs(dataset, registro):
            continue

        segundos = segundos_ajustados.get(
            id(registro),
            horarios.segundos_horario_gtfs(
                registro.get("departure_time")
                or registro.get("arrival_time")))

        info_ruta = horario.get("routes", {}).get(registro.get("route_id"), {})
        destino = horarios.resolver_destino_horario_gtfs(
            concesion, registro, info_ruta, dataset
        )
        # Circular (T15-50, T11-58): la salida del origen tiene por
        # destino final la misma parada, pero es una salida real.
        origen_circular = horarios.es_origen_circular_gtfs(
            dataset, registro)
        if (horarios.normalizar_nombre_parada_gtfs(destino)
                in nombres_parada_marcada and not origen_circular):
            continue

        # Sentido de la salida programada: el headsign puede ser el nombre
        # genérico del corredor («Fraga - Zaragoza por Pueblos»), idéntico
        # en ambos sentidos, así que el sentido es la localidad de la última
        # parada del viaje (Fraga o Zaragoza). Sin esto, todas las salidas
        # de T05-01 se agrupaban juntas y la de las 19:42 a Zaragoza no se
        # distinguía de las de las 16:46 y 18:31 a Fraga. El destino que se
        # enseña es esa localidad, igual que en las llegadas en tiempo real,
        # para que el emparejamiento entre programado y tiempo real funcione.
        try:
            direccion_registro = int(registro.get("direction_id"))
        except (TypeError, ValueError):
            direccion_registro = None
        clave_sentido = (str(registro.get("trip_id") or ""),
                         direccion_registro, destino)
        if clave_sentido not in sentido_por_viaje:
            sentido_por_viaje[clave_sentido] = (
                horarios.resolver_sentido_llegada_gtfs(
                    dataset, registro.get("trip_id"),
                    direccion_registro, destino,
                    indice_viajes=indice_viajes_parada))
        sentido, headsign, direccion_final = sentido_por_viaje[
            clave_sentido]
        if origen_circular:
            # «→ Ejea» desde Ejea no dice nada: el destino que se
            # enseña es el rótulo completo de la circular
            # («Ejea - El Sabinar - Ejea»).
            sentido = (headsign or info_ruta.get("long_name")
                       or sentido)

        service_id = registro.get("service_id")
        if service_id:
            servicios_en_parada.add(str(service_id))
        if segundos is None:
            # Parada a la demanda sin hora impresa en el PDF: cuenta
            # como servicio en la fecha y se explica con su teléfono,
            # sin inventar una hora de paso.
            if horarios.servicio_activo_gtfs(service_id, fecha, horario):
                salidas_en_fecha += 1
                linea_sin_hora = info_ruta.get("short_name", concesion)
                if not any(
                        s["trip_id"] == registro.get("trip_id")
                        for s in sin_hora_en_fecha):
                    sin_hora_en_fecha.append({
                        "concesion": concesion,
                        "linea": linea_sin_hora,
                        "fecha": fecha.isoformat(),
                        "destino": sentido,
                        "sentido": sentido,
                        "trip_id": registro.get("trip_id"),
                        "a_demanda": demanda.parada_a_la_demanda(
                            info_ruta, registro.get("stop_id"),
                            direccion_registro),
                        "telefono_reserva": (
                            info_ruta.get("telefono_reserva", "") or ""),
                        "nota_reserva": (
                            info_ruta.get("nota_reserva", "") or ""),
                        "enlace_linea": (
                            "/linea/" + quote(concesion, safe="")
                            + "/" + quote(str(linea_sin_hora), safe="")
                            + "?fecha=" + fecha.isoformat()
                            + "&expedicion="
                            + quote(str(registro.get("trip_id") or ""),
                                    safe="")),
                    })
            continue
        expedicion_demanda_candidata = None
        if info_ruta.get("a_demanda_expediciones"):
            origen_candidata = origenes.get(
                str(registro.get("trip_id") or ""))
            if origen_candidata is not None:
                expedicion_demanda_candidata = (
                    demanda.expedicion_a_la_demanda(
                        info_ruta, origen_candidata[1],
                        origen_candidata[2]))
        candidatas.append({
            "service_id": service_id,
            "segundos": segundos,
            "linea": info_ruta.get("short_name", concesion),
            "destino": sentido,
            "trip_id": registro.get("trip_id"),
            # La próxima salida (favoritos) también avisa si hay que
            # reservar: demanda de línea/parada/sentido y también
            # por expedición (T14-53 06:23).
            "a_demanda": bool(
                demanda.parada_a_la_demanda(
                    info_ruta, registro.get("stop_id"),
                    direccion_registro)
                or expedicion_demanda_candidata is not None),
            "telefono_reserva": (
                str((expedicion_demanda_candidata or {}).get(
                    "telefono") or "")
                if expedicion_demanda_candidata is not None
                else info_ruta.get("telefono_reserva", "") or ""),
        })
        if not horarios.servicio_activo_gtfs(service_id, fecha, horario):
            continue
        salidas_en_fecha += 1

        instante = datetime.combine(
            fecha, datetime.min.time(), tzinfo=config.ZONA_HORARIA
        ) + timedelta(seconds=segundos)
        # Una salida programada ya pasada no se muestra como "Llegando":
        # si su hora ya pasó, se retira (antes se conservaba hasta 1 min).
        if fecha == hoy and instante < ahora:
            continue

        # Tramo a la demanda de esta línea en este sentido (solo si la
        # línea es parcial en ese sentido; si es entera o no tiene
        # demanda, la lista queda vacía).
        route_id_registro = registro.get("route_id")
        if route_id_registro not in tramos_por_ruta:
            tramos_por_ruta[route_id_registro] = {
                sentido_rec["direccion"]: sentido_rec
                for sentido_rec in recorrido.sentidos_recorrido_linea(
                    dataset, route_id_registro, info_ruta
                )
            }
        direccion_tramo = (
            direccion_registro
            if direccion_registro is not None
            else direccion_final
        )
        # Tramo de ESTA expedición y aguas abajo de esta parada:
        # el del sentido entero anunciaba demanda falsa (Aranda
        # 13:30 con tramo Oseja sin parar en Oseja; Vía Hispanidad
        # hacia Zaragoza con Oseja ya pasada).
        tramo_a_demanda = []
        sentido_rec = tramos_por_ruta[route_id_registro].get(
            direccion_tramo) if direccion_tramo is not None else None
        if sentido_rec:
            paradas_sentido = sentido_rec.get("paradas") or []
            ids_sentido = [str(x.get("id") or "") for x in paradas_sentido]
            id_actual = str(registro.get("stop_id") or "")
            if id_actual in ids_sentido:
                indice_actual = ids_sentido.index(id_actual)
                ids_viaje = {
                    str(r.get("stop_id") or "")
                    for r in horario.get("stop_times", [])
                    if str(r.get("trip_id") or "")
                    == str(registro.get("trip_id") or "")}
                for tramo in sentido_rec.get("tramos_a_demanda") or []:
                    nombres = tramo.get("paradas") or []
                    cortas = tramo.get("paradas_cortas") or []
                    quedan = []
                    quedan_cortas = []
                    for i, parada_s in enumerate(paradas_sentido):
                        if i < indice_actual:
                            continue
                        if not parada_s.get("a_demanda"):
                            continue
                        if str(parada_s.get("id") or "") not in ids_viaje:
                            continue
                        if parada_s.get("name") not in nombres:
                            continue
                        quedan.append(parada_s.get("name"))
                        pos = nombres.index(parada_s.get("name"))
                        quedan_cortas.append(
                            cortas[pos] if pos < len(cortas)
                            else parada_s.get("name"))
                    if quedan:
                        tramo_a_demanda.append({
                            **tramo,
                            "desde": quedan[0],
                            "hasta": quedan[-1],
                            "desde_corto": quedan_cortas[0],
                            "hasta_corto": quedan_cortas[-1],
                            "paradas": quedan,
                            "paradas_cortas": quedan_cortas,
                        })

        # Demanda por expedición (T14-53 06:23): solo esa expedición
        # es a la demanda, no toda la línea. En una línea con demanda
        # por expedición, el teléfono y la nota solo viajan en esa
        # salida; las demás no llevan ni teléfono ni nota.
        expedicion_demanda = None
        if info_ruta.get("a_demanda_expediciones"):
            origen = origenes.get(str(registro.get("trip_id") or ""))
            if origen is not None:
                expedicion_demanda = demanda.expedicion_a_la_demanda(
                    info_ruta, origen[1], origen[2])
        a_demanda_salida = (
            demanda.parada_a_la_demanda(
                info_ruta, registro.get("stop_id"), direccion_tramo)
            or expedicion_demanda is not None
        )
        if info_ruta.get("a_demanda_expediciones"):
            # Teléfono/nota también si la parada es a la demanda
            # aunque la expedición no lo sea entera (Aguatón:
            # salidas a demanda sin teléfono).
            telefono_salida = (
                str((expedicion_demanda or {}).get("telefono") or "")
                or (str(info_ruta.get("telefono_reserva", "") or "")
                    if a_demanda_salida else "")
            )
            nota_salida = (
                str(info_ruta.get("nota_reserva", "") or "")
                if (expedicion_demanda is not None
                    or a_demanda_salida) else ""
            )
        else:
            telefono_salida = info_ruta.get("telefono_reserva", "") or ""
            nota_salida = info_ruta.get("nota_reserva", "") or ""

        linea_salida = info_ruta.get("short_name", concesion)
        salidas_programadas.append({
            # Identidad inequívoca de la salida (auditoría 2026-12-12,
            # grupo 1): concesión, línea, fecha y trip_id viajan en
            # cada salida, también sin grupo de paradas fusionadas.
            # El frontend construye el enlace con estos campos
            # (/linea/<concesion>/<linea>?fecha=<fecha>
            # &expedicion=<trip_id>), nunca con la concesión de la
            # vista ni con la fecha de hoy; enlace_linea ya lo trae
            # montado.
            "modo": "autobus",
            "concesion": concesion,
            "linea": linea_salida,
            "route_id": registro.get("route_id"),
            "fecha": fecha.isoformat(),
            "enlace_linea": (
                "/linea/" + quote(concesion, safe="")
                + "/" + quote(str(linea_salida), safe="")
                + "?fecha=" + fecha.isoformat()
                + "&expedicion="
                + quote(str(registro.get("trip_id") or ""), safe="")
            ),
            "destino": sentido,
            "sentido": sentido,
            "headsign": headsign,
            "hora": instante.strftime("%H:%M"),
            # 24:05 / 00:03 de madrugada: la fecha de la salida es
            # el día siguiente al de servicio (fecha/enlace).
            "dia_siguiente": instante.date() > fecha,
            "fecha_salida": instante.date().isoformat(),
            "timestamp": int(instante.timestamp()),
            "a_demanda": a_demanda_salida,
            "telefono_reserva": telefono_salida,
            "nota_reserva": nota_salida,
            "tramo_a_demanda": tramo_a_demanda,
            "direccion": str(
                direccion_final
                if direccion_final is not None
                else registro.get("direction_id", "")
            ),
            "direction_id": direccion_final,
            "trip_id": registro.get("trip_id"),
            "fuente": "Horario oficial"
        })

    salidas_programadas.sort(key=lambda item: item["timestamp"])
    # Sin duplicados exactos: dos paradas del PDF mapeadas al mismo
    # stop_id con la misma hora (Almonacid de la Cuba y su cruce en
    # la T12-51) son una sola salida. La segunda pasada real de una
    # expedición por la misma parada a otra hora (Mora de Rubielos
    # 06:55 y 07:19 en la T09-02) se conserva.
    vistas = set()
    unicas = []
    for salida in salidas_programadas:
        clave = (salida["trip_id"], salida["timestamp"],
                 salida["destino"])
        if clave in vistas:
            continue
        vistas.add(clave)
        unicas.append(salida)
    salidas_programadas = unicas

    # Estado del servicio en la fecha, con el mismo criterio que la
    # vista de línea: con salidas, terminado hoy (hubo y ya pasaron
    # todas) o sin servicio en la fecha (ese día no circula nada por
    # esta parada en esta concesión). El motivo solo se afirma cuando
    # se deduce de las fechas reales de circulación.
    dias_parada = horarios.resumen_dias_circulacion(
        horario, servicios_en_parada)
    if salidas_programadas:
        estado_servicio = "con_salidas"
        motivo_codigo = None
        mensaje = None
    elif sin_hora_en_fecha:
        # Hay servicio en la fecha, pero el horario oficial no
        # publica la hora de paso por esta parada (a la demanda):
        # no es «sin servicio» ni se inventa una hora.
        estado_servicio = "sin_hora_publicada"
        motivo_codigo = "sin_hora_publicada"
        primera = sin_hora_en_fecha[0]
        mensaje = (
            "La línea " + str(primera["linea"])
            + " pasa por esta parada a la demanda en esta fecha, "
            "pero el horario oficial no publica su hora de paso."
            + (" Reserva: " + primera["telefono_reserva"] + "."
               if primera["telefono_reserva"] else ""))
    elif salidas_en_fecha and fecha == hoy:
        estado_servicio = "terminado_hoy"
        motivo_codigo = "servicio_terminado_hoy"
        mensaje = "El servicio de hoy ya ha terminado en esta parada."
    else:
        estado_servicio = "sin_servicio_en_fecha"
        if fecha.weekday() >= 5 and not dias_parada["circula_sabados"] \
                and not dias_parada["circula_domingos"]:
            motivo_codigo = "sin_servicio_fin_de_semana"
            mensaje = (
                "Esta parada no tiene servicio los fines de semana. "
                "Tiene servicio: " + dias_parada["texto"] + ".")
        elif dias_parada["categorias"] == ["dias_concretos"]:
            motivo_codigo = "solo_dias_concretos"
            mensaje = (
                "Sin servicio en esta parada en la fecha "
                "seleccionada. Tiene servicio: "
                + dias_parada["texto"] + ".")
        else:
            motivo_codigo = "sin_servicio_en_fecha"
            mensaje = (
                "Sin servicio en esta parada en la fecha "
                "seleccionada. Tiene servicio: "
                + dias_parada["texto"] + ".")

    proxima_fecha = None
    proxima_salida = None
    if not salidas_programadas and not sin_hora_en_fecha \
            and vigencia_fecha and fecha < vigencia_fecha:
        proxima_fecha = horarios.obtener_proxima_fecha_servicio_gtfs(
            horario,
            servicios_en_parada,
            fecha + timedelta(days=1),
            vigencia_fecha
        )
        if proxima_fecha is not None:
            candidatas_proxima = [
                c for c in candidatas
                if horarios.servicio_activo_gtfs(
                    c["service_id"], proxima_fecha, horario)
            ]
            if candidatas_proxima:
                primera = min(candidatas_proxima,
                              key=lambda c: c["segundos"])
                proxima_salida = {
                    "fecha": proxima_fecha.isoformat(),
                    "fecha_salida": (
                        proxima_fecha
                        + timedelta(days=primera["segundos"] // 86400)
                    ).isoformat(),
                    "dia_siguiente": primera["segundos"] >= 86400,
                    "hora": "%02d:%02d" % (
                        (primera["segundos"] // 3600) % 24,
                        (primera["segundos"] % 3600) // 60),
                    "concesion": concesion,
                    "linea": primera["linea"],
                    "destino": primera["destino"],
                    "trip_id": primera["trip_id"],
                    "a_demanda": bool(primera.get("a_demanda")),
                    "telefono_reserva": (
                        primera.get("telefono_reserva", "")
                        if primera.get("a_demanda") else ""),
                }

    return 200, {
        "fecha": fecha.isoformat(),
        "concesion": concesion,
        "horarios": salidas_programadas,
        "sin_hora_publicada": sin_hora_en_fecha,
        "estado_servicio": estado_servicio,
        "servicio_en_fecha": salidas_en_fecha > 0,
        "terminado_hoy": estado_servicio == "terminado_hoy",
        "motivo_sin_salidas": (
            {"codigo": motivo_codigo, "texto": mensaje}
            if motivo_codigo else None),
        "dias_circulacion": dias_parada,
        "vigencia": vigencia,
        "vigencia_caducada": vigencia["caducada"],
        "vigencia_gtfs_hasta": vigencia_hasta,
        "proxima_fecha_servicio": (
            proxima_fecha.isoformat() if proxima_fecha else None
        ),
        "proxima_fecha_disponible": (
            proxima_fecha.isoformat() if proxima_fecha else None
        ),
        "proxima_salida": proxima_salida,
        "mensaje": mensaje
    }


@bp.route("/paradas/<stop_id>/horarios", methods=["GET"])
def get_horarios_parada(stop_id):
    """Devuelve salidas programadas para la concesión solicitada."""
    estacion_renfe = cercanias.normalizar_id_estacion(stop_id)
    if estacion_renfe is not None or (
            request.args.get("concesion", "").upper()
            == cercanias.CONCESION):
        if estacion_renfe is None:
            return jsonify({"error": "Parada no encontrada",
                            "horarios": []}), 404
        estado, payload = cercanias.salidas_estacion(
            estacion_renfe, request.args.get("fecha"))
        if estado == 200:
            payload = dict(payload)
            payload["horarios"] = payload["salidas"]
        return jsonify(payload), estado
    puerta = _puerta_i1_v2(request.args.get("concesion", "T05"))
    if puerta is not None:
        return puerta
    estado, payload = obtener_horarios_parada(
        stop_id,
        request.args.get("concesion", "T05"),
        request.args.get("fecha"),
        request.args.get("stop_ids", ""),
    )
    return jsonify(payload), estado


# ---------------------------------------------------------------------------
# Endpoints nuevos de la API v2 (DESIGN.md §3.2)
# ---------------------------------------------------------------------------

def _viajes_linea(dataset, route_id, fecha=None):
    """Viajes de una línea, agrupados por trip_id.

    Con ``fecha`` solo los que circulan ese día; sin fecha, todos los
    del dataset (para hermanas de otra fecha y días de circulación).
    Cada viaje: dirección, service_id, hora de salida del origen y de
    llegada al destino, horas por parada (con su instante si hay
    fecha), paradas servidas sin hora publicada y pasos en orden.
    Nunca se inventa una hora: una parada servida sin hora válida va
    en ``paradas_sin_hora``, distinta de una parada en la que la
    expedición no para (que simplemente no está en el viaje).
    """
    # Cacheado por (dataset, ruta, fecha): los viajes de una línea
    # son datos estáticos; sin caché cada recorrido reescaneaba los
    # stop_times de toda la concesión (8.216 en la T01) dos o tres
    # veces. Los dicts devueltos se tratan como solo lectura.
    clave_viajes = (id(dataset), str(route_id),
                    fecha.isoformat() if fecha else None)
    cacheados = _CACHE_VIAJES_LINEA.get(clave_viajes)
    if cacheados is not None and cacheados[0] is dataset:
        return cacheados[1]
    horario = dataset.get("schedule", {})
    nombres = dict((dataset.get("lookup") or {}).get("stops", {}) or {})
    viajes = {}
    for indice, registro in _stop_times_ruta(dataset, route_id):
        if fecha is not None and not horarios.servicio_activo_gtfs(
                registro.get("service_id"), fecha, horario):
            continue
        try:
            direccion = int(registro.get("direction_id"))
        except (TypeError, ValueError):
            continue
        if direccion not in (0, 1):
            continue
        trip_id = str(registro.get("trip_id") or "")
        sid = str(registro.get("stop_id") or "")
        if not trip_id or not sid:
            continue
        viaje = viajes.setdefault(trip_id, {
            "trip_id": trip_id,
            "service_id": registro.get("service_id"),
            "direccion": direccion,
            "horas": {},
            "instantes": {},
            "segundos": {},
            # Última pasada por parada: en una circular el origen es
            # también el término y su hora de llegada es la mayor.
            "segundos_ultima": {},
            "instantes_ultima": {},
            "paradas_sin_hora": set(),
            "pasos": [],
        })
        segundos = horarios.segundos_horario_gtfs(
            registro.get("departure_time") or registro.get("arrival_time"))
        instante = None
        if segundos is not None and fecha is not None:
            instante = datetime.combine(
                fecha, datetime.min.time(),
                tzinfo=config.ZONA_HORARIA,
            ) + timedelta(seconds=segundos)
        # Paso con su secuencia y su hora: una parada repetida en el
        # viaje (circular, Mora en la T09-02) tiene una ocurrencia
        # por pasada, cada una con su hora.
        viaje["pasos"].append((
            indice, registro.get("stop_sequence"), sid,
            segundos, instante))
        if segundos is None:
            viaje["paradas_sin_hora"].add(sid)
            continue
        if sid not in viaje["segundos"] or segundos < viaje["segundos"][sid]:
            viaje["segundos"][sid] = segundos
            viaje["horas"][sid] = "%02d:%02d" % (
                (segundos // 3600) % 24, (segundos % 3600) // 60)
            if instante is not None:
                viaje["instantes"][sid] = instante
        if (sid not in viaje["segundos_ultima"]
                or segundos > viaje["segundos_ultima"][sid]):
            viaje["segundos_ultima"][sid] = segundos
            if instante is not None:
                viaje["instantes_ultima"][sid] = instante
    for viaje in viajes.values():
        # Orden real de paradas por ocurrencia (misma regla que
        # recorrido.py): la circular acaba en su parada final (el
        # origen otra vez) y una parada repetida queda en cada sitio.
        pasos = horarios.ordenar_pasos_viaje(
            dataset, viaje["trip_id"], viaje["pasos"])
        orden = [paso[2] for paso in pasos]
        viaje["orden"] = orden
        # Cruce de medianoche escrito 00:03 en vez de 24:03
        # (T11-05): segundos absolutos para instantes y estado
        # en curso/terminada; la hora enseñada sigue siendo 00:03.
        segundos_ajustados = horarios.desenvolver_segundos_viaje(
            [paso[3] for paso in pasos])
        viaje["horas_ocurrencias"] = [
            ("%02d:%02d" % ((seg // 3600) % 24, (seg % 3600) // 60)
             if seg is not None else None)
            for seg in segundos_ajustados
        ]
        viaje["instantes_ocurrencias"] = [
            (datetime.combine(fecha, datetime.min.time(),
                              tzinfo=config.ZONA_HORARIA)
             + timedelta(seconds=seg))
            if seg is not None and fecha is not None else None
            for seg in segundos_ajustados
        ]
        viaje["segundos_ocurrencias"] = segundos_ajustados
        # Primera/última pasada por parada con segundos absolutos.
        viaje["segundos"] = {}
        viaje["segundos_ultima"] = {}
        viaje["horas"] = {}
        viaje["instantes"] = {}
        viaje["instantes_ultima"] = {}
        for sid_paso, seg, instante_paso in zip(
                orden, segundos_ajustados,
                viaje["instantes_ocurrencias"]):
            if seg is None:
                continue
            if sid_paso not in viaje["segundos"]:
                viaje["segundos"][sid_paso] = seg
                viaje["horas"][sid_paso] = "%02d:%02d" % (
                    (seg // 3600) % 24, (seg % 3600) // 60)
                viaje["instantes"][sid_paso] = instante_paso
            viaje["segundos_ultima"][sid_paso] = seg
            viaje["instantes_ultima"][sid_paso] = instante_paso
        viaje["origen_id"] = orden[0] if orden else None
        viaje["circular"] = horarios.es_viaje_circular_gtfs(
            dataset, viaje["trip_id"])
        viaje["destino_id"] = orden[-1] if orden else None
        viaje["origen"] = nombres.get(viaje["origen_id"], "")
        viaje["destino"] = nombres.get(viaje["destino_id"], "")
        viaje["destino_corto"] = (
            horarios.extraer_localidad_parada_gtfs(viaje["destino"])
            or viaje["destino"])
        con_hora = [s for s in viaje["segundos_ocurrencias"]
                    if s is not None]
        segundos_salida = con_hora[0] if con_hora else None
        segundos_llegada = con_hora[-1] if con_hora else None
        viaje["hora_salida"] = (
            "%02d:%02d" % ((segundos_salida // 3600) % 24,
                           (segundos_salida % 3600) // 60)
            if segundos_salida is not None else None)
        viaje["hora_llegada"] = (
            "%02d:%02d" % ((segundos_llegada // 3600) % 24,
                           (segundos_llegada % 3600) // 60)
            if segundos_llegada is not None else None)
        viaje["hora_salida_dia_siguiente"] = bool(
            segundos_salida is not None and segundos_salida >= 86400)
        viaje["hora_llegada_dia_siguiente"] = bool(
            segundos_llegada is not None and segundos_llegada >= 86400)
        instantes = [i for i in viaje["instantes_ocurrencias"]
                     if i is not None]
        viaje["primera_salida"] = instantes[0] if instantes else None
        viaje["ultima_llegada"] = instantes[-1] if instantes else None
    if len(_CACHE_VIAJES_LINEA) >= 1024:
        _CACHE_VIAJES_LINEA.clear()
    _CACHE_VIAJES_LINEA[clave_viajes] = (dataset, viajes)
    return viajes


def _stop_times_ruta(dataset, route_id):
    """[(índice, registro)] de una ruta, indexado una sola vez por
    dataset (antes cada llamada escaneaba todos los stop_times)."""
    clave = id(dataset)
    entrada = _CACHE_INDICE_STOP_TIMES.get(clave)
    if entrada is None or entrada[0] is not dataset:
        indice = {}
        for i, registro in enumerate(
                dataset.get("schedule", {}).get("stop_times", [])):
            indice.setdefault(str(registro.get("route_id")), []).append(
                (i, registro))
        if len(_CACHE_INDICE_STOP_TIMES) >= 64:
            _CACHE_INDICE_STOP_TIMES.clear()
        entrada = (dataset, indice)
        _CACHE_INDICE_STOP_TIMES[clave] = entrada
    return entrada[1].get(str(route_id), [])


def _demanda_expedicion(info_ruta, viaje):
    """Demanda de una expedición concreta (entera, por expedición o
    por paradas), con teléfono y nota solo si aplica a esta."""
    expedicion = None
    if info_ruta.get("a_demanda_expediciones"):
        expedicion = demanda.expedicion_a_la_demanda(
            info_ruta, viaje["direccion"], viaje["hora_salida"])
    paradas_demanda = []
    for sid in viaje["orden"]:
        if sid not in paradas_demanda and demanda.parada_a_la_demanda(
                info_ruta, sid, viaje["direccion"]):
            paradas_demanda.append(sid)
    a_demanda = bool(info_ruta.get("a_demanda")) or expedicion is not None
    if expedicion is not None:
        telefono = str(expedicion.get("telefono") or "")
    elif a_demanda or paradas_demanda:
        telefono = info_ruta.get("telefono_reserva", "") or ""
    else:
        telefono = ""
    nota = (str(info_ruta.get("nota_reserva", "") or "")
            if (a_demanda or paradas_demanda) else "")
    return {
        "a_demanda": a_demanda,
        "a_demanda_paradas": paradas_demanda,
        "telefono_reserva": telefono,
        "nota_reserva": nota,
        "_expedicion_demanda": expedicion,
    }


def _payload_expedicion(viaje, info_ruta, fecha, estado, dias,
                        es_elegida=False, es_mostrada=False):
    """Expedición tal como la consume el frontend (sin campos internos).

    ``dias_circulacion`` va sin la lista de fechas activas (se repite
    en cada expedición y pesa); la lista completa va una sola vez en
    el ``dias_circulacion`` de la línea.
    """
    demanda_exp = _demanda_expedicion(info_ruta, viaje)
    dias = {k: v for k, v in (dias or {}).items()
            if k != "fechas_activas"}
    return {
        "trip_id": viaje["trip_id"],
        "direccion": viaje["direccion"],
        "fecha": fecha.isoformat() if fecha else None,
        "hora_salida": viaje["hora_salida"],
        "hora_llegada": viaje["hora_llegada"],
        "hora_salida_dia_siguiente": bool(
            viaje.get("hora_salida_dia_siguiente")),
        "hora_llegada_dia_siguiente": bool(
            viaje.get("hora_llegada_dia_siguiente")),
        "origen": {"id": viaje["origen_id"], "name": viaje["origen"]},
        "destino": {"id": viaje["destino_id"], "name": viaje["destino"]},
        "destino_corto": viaje["destino_corto"],
        "a_demanda": demanda_exp["a_demanda"],
        "a_demanda_paradas": demanda_exp["a_demanda_paradas"],
        "telefono_reserva": demanda_exp["telefono_reserva"],
        "nota_reserva": demanda_exp["nota_reserva"],
        # terminada | en_curso | proxima | programada | no_circula
        "estado": estado,
        "es_elegida": bool(es_elegida),
        "es_mostrada": bool(es_mostrada),
        "dias_circulacion": dias,
    }


def _detalle_expediciones_linea(dataset, route_id, info_ruta, fecha,
                                ahora, expedicion_elegida_id=None):
    """Expediciones de una línea en una fecha, por sentido.

    Semántica que corrige la «próxima expedición en el pasado»:
    - ``expedicion_en_curso``: ya salió del origen pero aún no ha
      llegado al destino (solo si la fecha es hoy). Sus horas ya
      pasadas se marcan como pasadas, nunca como «próxima».
    - ``proxima_expedicion``: la primera que aún no ha salido del
      origen; si hoy ya no queda ninguna, la primera de la próxima
      fecha con servicio (su campo ``fecha`` lo dice). Nunca es
      anterior a ahora.
    - ``expedicion_mostrada``: la elegida por el usuario si la hay;
      si no, la en curso o la próxima de hoy; si la fecha es futura,
      la primera de ese día; si no queda ninguna, None.
    - ``terminado_hoy`` por sentido: hubo expediciones hoy y ya no
      queda ninguna en curso ni por salir.
    """
    horario = dataset.get("schedule", {})
    es_hoy = fecha == ahora.date()
    viajes_fecha = _viajes_linea(dataset, route_id, fecha)
    todos = _viajes_linea(dataset, route_id)

    # Días de circulación de una expedición: los de sus hermanas (misma
    # dirección, misma hora de salida y mismo destino en otras
    # fechas; cada fecha tiene su propio trip_id en estos datos).
    cache_dias = {}

    def dias_de(viaje):
        clave = (viaje["direccion"], viaje["hora_salida"],
                 viaje["destino_id"])
        if clave not in cache_dias:
            servicios = {
                v["service_id"] for v in todos.values()
                if (v["direccion"], v["hora_salida"], v["destino_id"])
                == clave
            }
            cache_dias[clave] = horarios.resumen_dias_circulacion(
                horario, servicios)
        return cache_dias[clave]

    # Expedición elegida (?expedicion=<trip_id>): puede ser de otra
    # fecha (enlace desde una parada con otra fecha elegida). Si ese
    # trip_id no circula en la fecha pero una hermana sí, se muestra
    # la hermana y se dice; si ninguna circula, se dice que no
    # circula en la fecha y cuándo es la próxima que sí.
    elegida_info = None
    viaje_elegido = None
    elegida_no_circula = False
    if expedicion_elegida_id:
        solicitado = str(expedicion_elegida_id)
        base = todos.get(solicitado)
        if base is None:
            elegida_info = {
                "trip_id_solicitado": solicitado,
                "encontrada": False,
                "circula_en_fecha": False,
            }
        elif solicitado in viajes_fecha:
            viaje_elegido = viajes_fecha[solicitado]
            elegida_info = {
                "trip_id_solicitado": solicitado,
                "trip_id": solicitado,
                "encontrada": True,
                "circula_en_fecha": True,
                "resuelta_por_hora": False,
            }
        else:
            hermanas = [
                v for v in viajes_fecha.values()
                if (v["direccion"], v["hora_salida"], v["destino_id"])
                == (base["direccion"], base["hora_salida"],
                    base["destino_id"])
            ]
            if hermanas:
                viaje_elegido = min(
                    hermanas, key=lambda v: v["primera_salida"])
                elegida_info = {
                    "trip_id_solicitado": solicitado,
                    "trip_id": viaje_elegido["trip_id"],
                    "encontrada": True,
                    "circula_en_fecha": True,
                    "resuelta_por_hora": True,
                }
            else:
                viaje_elegido = base
                elegida_no_circula = True
                servicios = {
                    v["service_id"] for v in todos.values()
                    if (v["direccion"], v["hora_salida"],
                        v["destino_id"])
                    == (base["direccion"], base["hora_salida"],
                        base["destino_id"])
                }
                vigencia = horarios.obtener_vigencia_gtfs(horario)
                proxima = None
                if vigencia and fecha < vigencia:
                    proxima = horarios.obtener_proxima_fecha_servicio_gtfs(
                        horario, servicios,
                        fecha + timedelta(days=1), vigencia)
                elegida_info = {
                    "trip_id_solicitado": solicitado,
                    "trip_id": solicitado,
                    "encontrada": True,
                    "circula_en_fecha": False,
                    "resuelta_por_hora": False,
                    "proxima_fecha_circulacion": (
                        proxima.isoformat() if proxima else None),
                    "dias_circulacion": dias_de(base),
                }

    sentidos = {}
    for direccion in (0, 1):
        if not any(v["direccion"] == direccion for v in todos.values()):
            continue
        expediciones = sorted(
            (v for v in viajes_fecha.values()
             if v["direccion"] == direccion),
            key=lambda v: (v["primera_salida"] is None,
                           v["primera_salida"]))
        en_curso = None
        futura = None
        if es_hoy:
            for viaje in expediciones:
                if (viaje["primera_salida"] is not None
                        and viaje["ultima_llegada"] is not None
                        and viaje["primera_salida"] <= ahora
                        <= viaje["ultima_llegada"]):
                    en_curso = viaje
                    break
            futuras = [v for v in expediciones
                       if v["primera_salida"] is not None
                       and v["primera_salida"] >= ahora]
            futura = futuras[0] if futuras else None
        elif expediciones:
            futura = expediciones[0]
        terminado_hoy = bool(
            es_hoy and expediciones and en_curso is None
            and futura is None)
        # Próxima fecha con servicio de este sentido y su primera
        # expedición, cuando en la fecha ya no queda ninguna por salir.
        proxima_fecha = None
        proxima_viaje = futura
        proxima_fecha_viaje = fecha if futura is not None else None
        if futura is None:
            vigencia = horarios.obtener_vigencia_gtfs(horario)
            servicios = {
                v["service_id"] for v in todos.values()
                if v["direccion"] == direccion
            }
            if vigencia and fecha < vigencia:
                proxima_fecha = (
                    horarios.obtener_proxima_fecha_servicio_gtfs(
                        horario, servicios,
                        fecha + timedelta(days=1), vigencia))
            if proxima_fecha is not None:
                viajes_proxima = _viajes_linea(
                    dataset, route_id, proxima_fecha)
                candidatas = sorted(
                    (v for v in viajes_proxima.values()
                     if v["direccion"] == direccion),
                    key=lambda v: (v["primera_salida"] is None,
                                   v["primera_salida"]))
                if candidatas:
                    proxima_viaje = candidatas[0]
                    proxima_fecha_viaje = proxima_fecha
        # Expedición mostrada en el recorrido de este sentido.
        mostrada = None
        estado_mostrada = None
        if (viaje_elegido is not None
                and viaje_elegido["direccion"] == direccion):
            mostrada = viaje_elegido
            estado_mostrada = (
                "no_circula" if elegida_no_circula else "elegida")
        elif en_curso is not None:
            mostrada, estado_mostrada = en_curso, "en_curso"
        elif futura is not None:
            mostrada = futura
            estado_mostrada = "proxima" if es_hoy else "primera_del_dia"

        def _estado(viaje):
            if viaje is en_curso:
                return "en_curso"
            if viaje is futura:
                return "proxima" if es_hoy else "programada"
            if es_hoy and viaje["ultima_llegada"] is not None \
                    and viaje["ultima_llegada"] < ahora:
                return "terminada"
            return "programada"

        sentidos[direccion] = {
            "direccion": direccion,
            "expediciones_viajes": expediciones,
            "expediciones": [
                _payload_expedicion(
                    v, info_ruta, fecha, _estado(v), dias_de(v),
                    es_elegida=(viaje_elegido is not None
                                and v["trip_id"]
                                == viaje_elegido["trip_id"]
                                and not elegida_no_circula),
                    es_mostrada=(mostrada is not None
                                 and v["trip_id"] == mostrada["trip_id"]
                                 and not elegida_no_circula),
                )
                for v in expediciones
            ],
            "en_curso_viaje": en_curso,
            "expedicion_en_curso": (
                _payload_expedicion(en_curso, info_ruta, fecha,
                                    "en_curso", dias_de(en_curso))
                if en_curso is not None else None),
            "proxima_expedicion": (
                _payload_expedicion(
                    proxima_viaje, info_ruta, proxima_fecha_viaje,
                    "proxima", dias_de(proxima_viaje))
                if proxima_viaje is not None else None),
            "mostrada_viaje": mostrada,
            "expedicion_mostrada": (
                _payload_expedicion(
                    mostrada, info_ruta,
                    # Solo la elegida que no circula va sin fecha;
                    # la mostrada del otro sentido sí es de la fecha.
                    None if (elegida_no_circula
                             and mostrada is viaje_elegido) else fecha,
                    estado_mostrada, dias_de(mostrada),
                    es_elegida=(viaje_elegido is not None
                                and mostrada["trip_id"]
                                == viaje_elegido["trip_id"]),
                    es_mostrada=True)
                if mostrada is not None else None),
            "estado_mostrada": estado_mostrada,
            "elegida_no_circula": bool(
                elegida_no_circula and mostrada is viaje_elegido),
            "servicio_en_fecha": bool(expediciones),
            "terminado_hoy": terminado_hoy,
            "proxima_fecha_servicio": (
                proxima_fecha.isoformat() if proxima_fecha else None),
        }

    servicio_en_fecha = any(
        s["servicio_en_fecha"] for s in sentidos.values())
    terminado = bool(
        es_hoy and servicio_en_fecha
        and all(s["terminado_hoy"] or not s["servicio_en_fecha"]
                for s in sentidos.values())
        and any(s["terminado_hoy"] for s in sentidos.values()))
    proximas_fechas = [
        s["proxima_fecha_servicio"] for s in sentidos.values()
        if s["proxima_fecha_servicio"]
    ]
    return {
        "sentidos": sentidos,
        "servicio_en_fecha": servicio_en_fecha,
        "terminado": terminado,
        "proxima_fecha_servicio": (
            min(proximas_fechas)
            if proximas_fechas and (terminado or not servicio_en_fecha)
            else None),
        "dias_circulacion": horarios.resumen_dias_circulacion(
            horario, {v["service_id"] for v in todos.values()}),
        "elegida_info": elegida_info,
    }


def _horas_proximas(dataset, route_id, fecha, ahora=None):
    """Horas de la expedición mostrada, por sentido, con su resumen.

    Compatibilidad: devuelve (proximas, ordenes, resumen,
    viajes_proximos) como antes. La expedición mostrada es la en
    curso si la hay (I9: no se salta el autobús en camino) o la
    próxima por salir; sus horas ya pasadas van marcadas como
    pasadas en el endpoint, nunca rotuladas como «próxima» (la
    próxima de verdad es ``proxima_expedicion`` del detalle, que
    nunca es anterior a ahora). Sin datos -> sin horas (nunca se
    inventa una hora).
    """
    if ahora is None:
        ahora = datetime.now(config.ZONA_HORARIA)
    # info_ruta vacío: aquí solo importan horas y orden, no la demanda.
    detalle = _detalle_expediciones_linea(
        dataset, route_id, {}, fecha, ahora)
    proximas = {}
    ordenes = {}
    viajes_proximos = {}
    for direccion, sentido in detalle["sentidos"].items():
        mostrada = sentido["mostrada_viaje"]
        if mostrada is None or sentido["elegida_no_circula"]:
            continue
        viajes_proximos[direccion] = {
            "trip_id": mostrada["trip_id"],
            "hora_salida": mostrada["hora_salida"],
        }
        for sid, hora in mostrada["horas"].items():
            proximas[(sid, direccion)] = hora
        ordenes[direccion] = list(mostrada["orden"])
    return proximas, ordenes, {
        "servicio_hoy": detalle["servicio_en_fecha"],
        "terminado": detalle["terminado"],
    }, viajes_proximos


def _puerta_i1_v2(concesion):
    """404 en /api/v2/* para concesiones no revisadas (I1).

    Devuelve la respuesta 404 o None. El shim de compatibilidad
    (/api/... y /api/v1/...) mantiene el comportamiento anterior: las
    pruebas de datos a nivel interno y los clientes antiguos siguen
    pudiendo consultar horarios de concesiones no revisadas por esas
    rutas. La puerta I1 solo se aplica bajo /api/v2, igual que en
    /api/v2/.../mapa, /recorrido y /salidas.
    """
    codigo = str(concesion or "").upper()
    if (request.path.startswith("/api/v2")
            and codigo not in datasets.CONCESIONES_REVISADAS):
        return _error("Concesión no revisada (en preparación)", 404)
    return None


def _error(mensaje, codigo_http, **extra):
    payload = {"error": mensaje, "codigo": "ERROR"}
    payload.update(extra)
    return jsonify(payload), codigo_http


@bp.route("/registro/estado", methods=["GET"])
def get_estado_registro():
    """Estado del registro en vivo: si el hilo registrador está vivo,
    cuándo sondeó por última vez y cuántos pasos ha guardado hoy."""
    try:
        from ..gtfsrt import registro as registro_mod
        return jsonify(registro_mod.estado_registrador())
    except Exception:
        return jsonify({"activo": False, "fecha": "", "ultimo_tick": None,
                        "ultimo_tick_nuevos": 0, "pasos_registrados": 0})


@bp.route("/registro/pasos", methods=["GET"])
def get_pasos_registro():
    """Todos los pasos registrados hoy, para copia diaria.

    El registro poda el día anterior, así que quien necesite
    conservar una semana debe copiar esta respuesta cada noche.
    Expone trip_id, stop_id, epoch y fuente de cada paso y, en la
    semana de recogida T05-01, las observaciones de ocupación.
    """
    try:
        from ..gtfsrt import registro as registro_mod
        respuesta = jsonify(registro_mod.exportar_pasos_registrados())
    except Exception:
        respuesta = jsonify({
            "fecha": "",
            "generado_en": None,
            "total_expediciones": 0,
            "total_pasos": 0,
            "pasos": {},
            "total_expediciones_con_ocupacion": 0,
            "total_observaciones_ocupacion": 0,
            "ocupaciones": {},
        })
    respuesta.headers["Cache-Control"] = "no-store"
    return respuesta


_CACHE_PUNTUALIDAD_AUTOBUS = CacheSWR(
    ttl_segundos=60, max_obsoleto_segundos=600, max_entradas=8)


@bp.route("/datos/puntualidad-autobus", methods=["GET"])
@bp.route("/datos/puntualidad-t0501", methods=["GET"])
def get_puntualidad_autobus():
    """Datos (araMobi): puntualidad del autobús T05-01.

    Semilla histórica 17-19 dic 2026 más los pasos acumulados
    desde entonces, hoy incluido, con periodo, muestra y
    observados/GPS rotulados. Se actualiza sola en cada
    guardado del registro (rollup diario silencioso antes de
    la poda de medianoche); la app ya no lleva cifras fijas.
    """
    # SWR con clave por huella del registro: antes cada petición
    # fusionaba+guardaba el registro entero (Redis+fichero+fsync)
    # y recalculaba la estadística; si no han entrado pasos nuevos
    # se sirve lo último y el refresco va en segundo plano.
    with registro_rt._BLOQUEO:
        huella = (
            registro_rt._store.get("fecha"),
            sum(len(v) for v in
                (registro_rt._store.get("pasos") or {}).values()
                if isinstance(v, dict)),
            sum(len(v) for v in
                (registro_rt._store.get("ocupaciones") or {}).values()
                if isinstance(v, list)),
        )

    def construir():
        from ..gtfsrt import puntualidad_t0501 as puntualidad_mod
        # Fusionar antes lo que otro escritor hubiera guardado
        # en Redis/fichero, igual que la copia diaria: hoy no
        # debe salir incompleto tras un reinicio.
        try:
            if registro_rt._store.get("fecha") == \
                    registro_rt._hoy_iso():
                registro_rt.guardar_registro()
            else:
                registro_rt.cargar_registro()
        except Exception:
            pass
        return _payload_bytes(puntualidad_mod.puntualidad_t0501())

    try:
        entrada = _CACHE_PUNTUALIDAD_AUTOBUS.obtener(
            huella, construir)
    except Exception:
        respuesta = jsonify({
            "modo": "autobus",
            "linea": "T05-01",
            "error": "sin datos de puntualidad ahora",
            "muestra_pasos": 0,
        })
        respuesta.headers["Cache-Control"] = "no-store"
        return respuesta
    return _servir_bytes(entrada, cache_control="no-store")


@bp.route("/calendario", methods=["GET"])
def get_calendario():
    """Calendario de servicio de un mes (araMobi 0.29.0).

    Cada día se clasifica por las expediciones reales de autobús
    que los horarios oficiales cargados ponen ese día: laborable,
    sábado, domingo, festivo (día de lunes a viernes con servicio
    de domingo, como el 25 de diciembre o el 1 de enero) o
    sin_datos cuando los horarios cargados ya no cubren esa fecha.
    No se inventa ningún festivo: sale de contar expediciones.
    """
    import calendar as _calendar
    from datetime import date as _date

    mes_txt = (request.args.get("mes") or "").strip()
    try:
        ano, mes = (int(x) for x in mes_txt.split("-"))
        primer_dia = _date(ano, mes, 1)
    except (ValueError, TypeError):
        hoy = datetime.now(config.ZONA_HORARIA).date()
        primer_dia = _date(hoy.year, hoy.month, 1)
    clave = primer_dia.strftime("%Y-%m")
    # Bytes estáticos por mes (single-flight + ETag): antes se
    # serializaba y comprimía en cada petición.
    def construir():
        from ..dominio import planificador as _planificador

        dias_mes = _calendar.monthrange(primer_dia.year, primer_dia.month)[1]
        conteos = []
        for dia in range(1, dias_mes + 1):
            fecha = _date(primer_dia.year, primer_dia.month, dia)
            # Conteo ligero: construir los viajes de cada día costaba
            # 4-10 s en vivo la primera vez que se pedía un mes.
            autobuses, trenes = _planificador.contar_expediciones(fecha)
            conteos.append((fecha, autobuses, trenes))
        # Referencia laborable: mediana de expediciones de autobús de
        # los lunes a viernes del mes con datos. Un laborable por
        # debajo del 55 % de esa referencia lleva servicio de festivo.
        laborables = sorted(c[1] for c in conteos
                            if c[0].weekday() < 5 and c[1] > 0)
        referencia = laborables[len(laborables) // 2] if laborables else 0
        domingos = sorted(c[1] for c in conteos
                          if c[0].weekday() == 6 and c[1] > 0)
        referencia_domingo = domingos[len(domingos) // 2] if domingos else 0
        dias = []
        for fecha, autobuses, trenes in conteos:
            if autobuses == 0:
                tipo = "sin_datos"
            elif fecha.weekday() == 5:
                tipo = "sabado"
            elif fecha.weekday() == 6:
                tipo = "domingo"
            elif (referencia and autobuses < referencia * 0.55) or (
                    referencia_domingo
                    and autobuses <= referencia_domingo * 1.25):
                tipo = "festivo"
            else:
                tipo = "laborable"
            dias.append({
                "fecha": fecha.isoformat(),
                "dia": fecha.day,
                "dia_semana": fecha.weekday(),
                "tipo": tipo,
                "expediciones_autobus": autobuses,
                "expediciones_tren": trenes,
            })
        respuesta = {
            "mes": clave,
            "dias": dias,
            "nota": ("Tipo de día según las expediciones reales de los "
                     "horarios oficiales cargados; sin_datos cuando ya "
                     "no cubren esa fecha."),
        }
        return respuesta
    return _respuesta_bytes(("calendario", clave), construir)

@bp.route("/estado", methods=["GET"])
def get_estado():
    """Salud global: vigencia GTFS, concesiones revisadas y feeds RT (v2).

    Nunca devuelve 500: es el endpoint que se mira para saber si la
    app está viva, así que si una parte falla (correcciones, la
    vigencia de una concesión o una entrada rara en la caché de
    feeds) responde 200 con esa parte degradada («sin datos» /
    «error» / null) y el resto como siempre. No descarga feeds:
    solo lee la caché que llenan el hilo registrador y las rutas de
    vehículos."""
    # Vigencia y versión son estáticas por despliegue: leer las
    # correcciones (2,6 MB) en cada /estado costaba ~40 ms en local
    # y segundos en el servidor gratuito (auditoría 2026-12-13).
    global _CACHE_ESTADO_DATOS
    if _CACHE_ESTADO_DATOS is None:
        try:
            # Solo la versión: parsear los 2,5 MB de correcciones
            # en la primera petición de /estado era parte de los
            # segundos medidos en frío.
            version = correcciones.version_correcciones(
                state.DATA_DIR)
        except Exception:
            version = None
        resumen = {"version": version}
        vigencias = []
        for codigo in datasets.CONCESIONES_REVISADAS:
            try:
                dataset = state.obtener_dataset_gtfs(codigo)
                vigencia = horarios.obtener_vigencia_gtfs(
                    dataset.get("schedule", {}))
            except Exception:
                vigencia = None
            if vigencia:
                vigencias.append(vigencia)
        _CACHE_ESTADO_DATOS = (
            max(vigencias).isoformat() if vigencias else None,
            resumen.get("version") or 1)
    vigencia_hasta, version_datos_num = _CACHE_ESTADO_DATOS
    # Un solo feed para las 15 concesiones: su estado va bajo
    # «GMV» (con alias «T05» por compatibilidad) y la presencia
    # observada dice qué concesiones trae ahora y cuántas
    # entidades no casan con ningún viaje conocido.
    estado_feed = {"vehiclepositions": "sin datos",
                   "tripupdates": "sin datos", "actualizado": None,
                   "ultimo_error": {}, "descargando_hace_segundos": {},
                   "backoff_restante_segundos": {}}
    for familia in ("vehiclepositions", "tripupdates"):
        urls = config.fuentes_gtfsrt().get(familia, [])
        if not urls:
            continue
        url = urls[0]
        desde = state.DESCARGA_GTFSRT_EN_CURSO.get((familia, url))
        if desde:
            estado_feed["descargando_hace_segundos"][familia] = max(
                0, int(time.time() - desde))
        fallo = state.ULTIMO_ERROR_GTFSRT.get((familia, url))
        if fallo:
            estado_feed["ultimo_error"][familia] = {
                "tipo": fallo.get("tipo"),
                "mensaje": fallo.get("mensaje"),
                "status_code": fallo.get("status_code"),
                "duracion_segundos": fallo.get("duracion_segundos"),
                "hace_segundos": max(
                    0, int(time.time() - fallo.get("epoch", 0))),
            }
        restante = cliente.backoff_restante_segundos((familia, url))
        if restante > 0:
            estado_feed["backoff_restante_segundos"][familia] = int(
                restante)
        try:
            entrada = state.CACHE_RESPUESTAS_GTFSRT.get((familia, url))
            if (not entrada
                    or entrada.get("status_code") != 200
                    or not entrada.get("content")):
                with state.FOTO_GTFSRT_COND:
                    foto = state.FOTO_GTFSRT.get((familia, url))
                if foto and foto.get("content"):
                    entrada = {
                        "timestamp": foto["timestamp"],
                        "status_code": 200,
                        "content": foto["content"],
                    }
            if entrada:
                antiguedad = (
                    time.monotonic() - entrada.get("timestamp", 0))
                if (entrada.get("status_code") == 200
                        and entrada.get("content")):
                    estado_feed[familia] = (
                        "ok" if antiguedad < 30 else "obsoleto")
                else:
                    estado_feed[familia] = "error"
                estado_feed["actualizado"] = datetime.fromtimestamp(
                    time.time() - antiguedad,
                    tz=config.ZONA_HORARIA).strftime("%H:%M:%S")
        except Exception:
            estado_feed[familia] = "error"
    try:
        presencia = identidad_rt.presencia()
    except Exception:
        presencia = {"por_familia": {}, "concesiones_en_feed": []}
    estado_feed["concesiones_en_feed"] = presencia[
        "concesiones_en_feed"]
    estado_feed["presencia"] = presencia["por_familia"]
    feeds_rt = {"GMV": estado_feed, "T05": estado_feed}
    # Diagnóstico de saturación (2026-12-30, cerca-de tardaba
    # 19 s): hilos vivos e índice de cercanía listo o no, sin
    # datos de usuario ni secretos.
    try:
        from . import paradas as _paradas_diag
        diagnostico = {
            "hilos_activos": threading.active_count(),
            "indice_cercania_listo": (
                _paradas_diag._INDICE_CERCANIA is not None),
            "lock_indice_cercania": (
                _paradas_diag._LOCK_INDICE_CERCANIA.locked()),
            "cache_busqueda_paradas": len(
                _paradas_diag._CACHE_BUSQUEDA_PARADAS),
            "etapa_carga_trenes": cercanias._ETAPA_CARGA,
            "datos_trenes_listos": cercanias._DATOS is not None,
        }
    except Exception:
        diagnostico = {}
    respuesta = jsonify({
        "app": "mapa-tpa-v2",
        "diagnostico": diagnostico,
        "vigencia_gtfs_hasta": vigencia_hasta,
        "concesiones_revisadas": sorted(datasets.CONCESIONES_REVISADAS),
        "tiempo_real_concesiones": sorted(datasets.CONCESIONES_CON_TIEMPO_REAL),
        "concesiones_en_feed": presencia["concesiones_en_feed"],
        "feeds_rt": feeds_rt,
        "version_datos": (
            "2026-12-03+correcciones v"
            f"{version_datos_num}"
        ),
    })
    respuesta.headers["Cache-Control"] = "no-store"
    return respuesta


_CACHE_AVISOS = CacheSWR(
    ttl_segundos=60, max_obsoleto_segundos=600, max_entradas=4)
# Espera máxima en frío: GMV espera como mucho 2,5 s a su foto y
# Renfe descarga con timeout (2,3); en paralelo, 6 s sobra en
# local y acota el peor caso en Render. Pasado eso se responde
# «comprobando» honesto y el cálculo sigue en segundo plano.
_ESPERA_FRIO_AVISOS_SEGUNDOS = 6


def _avisos_comprobando():
    """Respaldo en frío: aún no se ha podido comprobar, sin inventar
    «sin avisos». Misma forma que payload_avisos()."""
    ahora = datetime.now(config.ZONA_HORARIA).isoformat()
    fuente = lambda nombre, modo: {  # noqa: E731
        "fuente": nombre, "modo": modo, "disponible": False,
        "actualizado": None, "timestamp": None, "total": 0,
        "entidades_feed": 0,
        "mensaje": "Comprobando los avisos ahora mismo; "
                   "vuelve a intentarlo en unos segundos.",
        "error": "comprobando",
    }
    # Los desvíos oficiales son estáticos: se enseñan ya,
    # aunque GMV/Renfe aún se estén comprobando en frío.
    # Antes el respaldo decía total 0 tras cada despliegue.
    desvios = desvios_oficiales.avisos_desvios()
    return _payload_bytes({
        "avisos": desvios, "total": len(desvios),
        "fuentes": {"gmv": fuente("DGA/GMV", "autobus"),
                    "renfe": fuente("Renfe", "tren"),
                    "desvios": desvios_oficiales.estado_desvios(
                        len(desvios))},
        "mensaje": "Comprobando los avisos ahora mismo; "
                   "vuelve a intentarlo en unos segundos.",
        "generado": ahora,
        "atribucion": cercanias.ATRIBUCION,
        "atribucion_renfe": cercanias.ATRIBUCION,
    })


@bp.route("/avisos", methods=["GET"])
def get_avisos():
    """Avisos de servicio: autobús (GMV/DGA ServiceAlerts) + tren
    (Renfe en Aragón), vigentes primero.

    Cada fuente declara su estado honesto en ``fuentes``: si un
    feed no respondió, ``disponible`` es False y el mensaje dice
    que no se pudo comprobar, nunca «sin avisos». Atribución Renfe
    CC BY 4.0 en la respuesta. Ver app/gtfsrt/avisos.py."""
    # SWR 60 s: las fuentes ya cachean sus feeds (GMV 90 s, Renfe
    # 30 s), pero parsear+normalizar en cada petición era CPU
    # repetida; obsoleto se sirve al instante y se refresca detrás.
    # El estado honesto por fuente va dentro del payload cacheado,
    # con su hora de generación declarada.
    # En frío, espera acotada: antes el cálculo bloqueaba la
    # petición sin límite y en vivo (2026-12-29) /avisos tardó
    # >60 s encolado, el worker murió por timeout de gunicorn y el
    # registrador renació. Ahora a los 6 s se responde
    # «comprobando» (sin cachearlo) y la copia buena queda para la
    # siguiente petición.
    entrada = _CACHE_AVISOS.obtener_esperando(
        "avisos",
        lambda: _payload_bytes(avisos_rt.payload_avisos()),
        _ESPERA_FRIO_AVISOS_SEGUNDOS,
        _avisos_comprobando())
    return _servir_bytes(entrada, cache_control="no-store")


@bp.route("/tarifas", methods=["GET"])
def get_tarifas():
    """Tarifas y billetes (sección tipo OK Transporte, 2026-12-29).

    Datos en app/data/tarifas.json, solo precios de fuentes
    oficiales citadas en cada bloque con su vigencia; ninguna
    cifra inventada. Estático por despliegue: se sirve cacheado.
    """
    def construir():
        ruta = Path(__file__).resolve().parent.parent / "data" / "tarifas.json"
        try:
            return json.loads(ruta.read_text(encoding="utf-8"))
        except Exception:
            return {"actualizado": None, "bloques": [],
                    "nota": "Tarifas no disponibles ahora mismo."}
    return _respuesta_bytes(("tarifas",), construir)


@bp.route("/planos", methods=["GET"])
def get_planos():
    """Planos de la red (sección tipo OK Transporte, 2026-12-29).

    Esquema propio generado desde los datos reales cargados:
    cada línea TPA con su recorrido de paradas en orden (solo
    nombre y a_demanda, lo que la app pinta) y la C1 en orden. Sin geometría inventada: las paradas
    son las de los PDF oficiales reconstruidos.
    """
    def construir():
        concesiones = []
        for codigo in sorted(datasets.CONCESIONES_REVISADAS):
            dataset = state.obtener_dataset_gtfs(codigo)
            mapa = dataset["map"]
            lineas = []
            for route_id, info in mapa.get("routes", {}).items():
                nombre = info.get("short_name", codigo)
                sentidos = []
                for sentido in recorrido.sentidos_recorrido_linea(
                        dataset, route_id, info):
                    # Solo lo que la app pinta (nombre y a_demanda):
                    # lat/lon por parada eran ~40 B x miles de
                    # paradas duplicadas por sentido y línea, y
                    # nadie los leía (680 KB de payload).
                    paradas = []
                    for p in sentido.get("paradas", []):
                        parada = {"nombre": p.get("name", "")}
                        if p.get("a_demanda"):
                            parada["a_demanda"] = True
                        paradas.append(parada)
                    if paradas:
                        sentidos.append({
                            "destino": sentido.get("destino", ""),
                            "paradas": paradas,
                        })
                if not sentidos:
                    continue
                lineas.append({
                    "linea": nombre,
                    "nombre": info.get("long_name", ""),
                    "color": "#" + str(info.get("color", "2563EB")).lstrip("#"),
                    "a_demanda": bool(info.get("a_demanda")),
                    "sentidos": sentidos,
                })
            lineas.sort(key=lambda x: x["linea"])
            concesiones.append({
                "codigo": codigo,
                "operador": catalogo.OPERADORES.get(codigo, ""),
                "lineas": lineas,
            })
        return {
            "concesiones": concesiones,
            "trenes": {
                # La app solo pinta el nombre de cada estación C1;
                # las 83 estaciones con todos sus campos ya van en
                # /api/v2/trenes/estaciones.
                "c1": [{"nombre": e.get("nombre", "")}
                       for e in cercanias.estaciones_c1_payload()],
                "atribucion": cercanias.ATRIBUCION,
            },
        }
    return _respuesta_bytes(("planos",), construir)


# Urbanos/Bizi como bytes SWR: /urbanos son ~170 KB de JSON
# (todos los postes) y cada petición lo re-serializaba con jsonify
# y lo recomprimía en after_request, aunque el dato ya venía de la
# caché de urbanos_zaragoza. Ahora se serializa+comprime una vez
# por ventana y lo obsoleto se sirve al instante refrescando
# detrás. Una respuesta «no disponible» no se cachea: el siguiente
# intento reintenta contra la fuente.
# El tranvía NO va por SWR (2026-12-29): son ~22 KB y la doble
# caché (SWR 25 s sobre interna 30 s) hacía que la app, que
# refresca cada 30 s, enseñara siempre la foto del ciclo
# anterior (minutos de hace 30-75 s como si fueran de ahora).
# Su única caché es la interna de 20 s de urbanos_zaragoza.
_CACHE_URBANOS = CacheSWR(
    ttl_segundos=60, max_obsoleto_segundos=3600, max_entradas=4)
_CACHE_LINEA_URBANA = CacheSWR(
    ttl_segundos=3600, max_obsoleto_segundos=21600, max_entradas=64)
_CACHE_BIZI = CacheSWR(
    ttl_segundos=50, max_obsoleto_segundos=600, max_entradas=4)
_CACHE_TIEMPOS_POSTE = CacheSWR(
    ttl_segundos=25, max_obsoleto_segundos=180, max_entradas=256)


def _bytes_urbanos(construir):
    payload = construir()
    crudo, comprimido = _payload_bytes(payload)
    return crudo, comprimido, bool(payload.get("disponible"))


def _servir_urbanos(cache, clave, construir):
    entrada = cache.obtener(
        clave, lambda: _bytes_urbanos(construir),
        cachear=lambda e: e[2])
    return _servir_bytes(entrada, cache_control="no-store")


@bp.route("/urbanos", methods=["GET"])
def get_urbanos():
    """Urbanos de Zaragoza (API oficial del Ayuntamiento)."""
    return _servir_urbanos(
        _CACHE_URBANOS, "urbanos", urbanos.payload_urbanos)


@bp.route("/urbanos/linea/<linea_id>", methods=["GET"])
def get_urbanos_linea(linea_id):
    return _servir_urbanos(
        _CACHE_LINEA_URBANA, linea_id,
        lambda: urbanos.payload_linea(linea_id))


@bp.route("/urbanos/expedicion", methods=["GET"])
def get_urbanos_expedicion():
    """Hora estimada por parada, anclada a minutos en directo."""
    respuesta = jsonify(urbanos.payload_expedicion_urbana(
        request.args.get("linea", ""),
        request.args.get("destino", ""),
        request.args.get("poste", ""),
        request.args.get("minutos", "")))
    respuesta.headers["Cache-Control"] = "no-store"
    return respuesta


@bp.route("/urbanos/poste/<poste_id>/tiempos", methods=["GET"])
def get_urbanos_tiempos(poste_id):
    if request.args.get("recargar") == "1":
        respuesta = jsonify(urbanos.payload_tiempos(
            poste_id, forzar=True))
        respuesta.headers["Cache-Control"] = "no-store"
        return respuesta
    return _servir_urbanos(
        _CACHE_TIEMPOS_POSTE, poste_id,
        lambda: urbanos.payload_tiempos(poste_id))


@bp.route("/tranvia", methods=["GET"])
def get_tranvia():
    """Tranvía L1: paradas del Ayuntamiento, sin minutos
    inventados si la fuente no los da. Sin SWR: ver arriba."""
    respuesta = jsonify(urbanos.payload_tranvia())
    respuesta.headers["Cache-Control"] = "no-store"
    return respuesta


@bp.route("/bizi", methods=["GET"])
def get_bizi():
    """Estaciones Bizi en tiempo real (Ayuntamiento)."""
    return _servir_urbanos(
        _CACHE_BIZI, "bizi", urbanos.payload_bizi)


@bp.route("/bizi/estadisticas", methods=["GET"])
def get_bizi_estadisticas():
    return jsonify(urbanos.payload_bizi_estadisticas(
        request.args.get("estacion", "")))


@bp.route("/lugares", methods=["GET"])
def get_lugares():
    """Sugerencias de lugares/direcciones de Aragón (Nominatim/OSM).

    ?q= texto (hospital, instituto, calle…): hasta 6 lugares con
    nombre corto, detalle y lat/lon para elegir en la app.
    ?lat=&lon= opcionales (ubicación del usuario) sesgan el
    orden hacia lo cercano y añaden distancia_m. Si la cola
    serie de Nominatim está ocupada devuelve al momento
    {"lugares": [], "parcial": true} para que la app reintente
    en vez de esperar detrás de consultas ya superadas.
    """
    try:
        return jsonify(buscador_lugar.sugerir_lugares(
            request.args.get("q", ""),
            lat=request.args.get("lat"),
            lon=request.args.get("lon")))
    except buscador_lugar.ErrorBuscador as e:
        return _error(e.mensaje, e.codigo_http)


@bp.route("/cerca-de", methods=["GET"])
def get_cerca_de():
    """Transporte cerca de una dirección/lugar o de lat/lon.

    ?direccion=texto (geocodifica con Nominatim) o ?lat=&lon=
    (ubicación actual o sugerencia de /lugares, con ?nombre=
    opcional). ?radio_m= opcional (por defecto 1500, ampliable
    hasta 5000 si hay poco). Resultados TPA/tren/urbano/tranvía/
    Bizi ordenados por distancia. ?modos=planificador limita a
    paradas TPA y estaciones de tren con radio de 20 km: la
    resolución de un lugar a la parada planificable más cercana
    para origen/destino del planificador de araMobi.
    """
    try:
        return jsonify(buscador_lugar.payload_cerca_de(
            direccion=request.args.get("direccion"),
            lat=request.args.get("lat"),
            lon=request.args.get("lon"),
            nombre=request.args.get("nombre"),
            radio_m=request.args.get("radio_m"),
            limite=request.args.get("limite"),
            modos=request.args.get("modos")))
    except buscador_lugar.ErrorBuscador as e:
        return _error(e.mensaje, e.codigo_http)


# Ingesta de feeds GTFS-RT empujados (2027-01-02): la salida de
# red de este servicio en Render se cuelga contra GMV, Renfe y
# hasta el proxy v1, mientras fuera responden en <1 s. Un hook
# externo descarga los feeds oficiales cada minuto y los empuja
# aquí con la credencial del centro de gestión (cabecera, nunca
# en la URL ni en el repo). Claves fijas, contenido validado.
_INGESTA_GMV = {"gmv-vehiclepositions", "gmv-tripupdates",
                "gmv-servicealerts"}
_INGESTA_RENFE = {
    "renfe-vehiculos": "vehiculos",
    "renfe-trip-updates": "trip_updates",
    "renfe-alertas": "alertas",
    "renfe-vehiculos-ld": "vehiculos_ld",
    "renfe-trip-updates-ld": "trip_updates_ld",
}


@bp.route("/feed-rt/ingesta/<clave>", methods=["POST"])
def post_feed_rt_ingesta(clave):
    secreto = (os.environ.get("CENTRO_GESTION_RUTA") or "").strip()
    enviada = request.headers.get("X-MapaTPA-Ingesta") or ""
    if not secreto or not hmac.compare_digest(enviada, secreto):
        return _error("No autorizado", 401)
    contenido = request.get_data(cache=False) or b""
    if not contenido or len(contenido) > 2_000_000:
        return _error("Contenido no válido", 400)
    clave = str(clave or "").lower()
    if clave in _INGESTA_GMV:
        ok = cliente.guardar_feed_empujado(clave, contenido)
    elif clave in _INGESTA_RENFE:
        ok = cercanias.guardar_feed_empujado(
            _INGESTA_RENFE[clave], contenido)
    else:
        return _error("Clave desconocida", 404)
    if not ok:
        return _error("No es un feed válido", 400)
    return jsonify({"ok": True, "clave": clave,
                    "bytes": len(contenido)})


# /diag-red se retiró el 2026-12-29: era un diagnóstico temporal
# (2026-12-13) y quedó como ruta pública sin autenticación que
# lanzaba sondas DNS/TCP/TLS y tres descargas contra GMV en cada
# petición, ocupando hilos de la instancia gratuita. La función
# cliente.diagnostico_red_gmv sigue disponible en local/tests; el
# estado observable del feed va en /api/v2/estado.


@bp.route("/concesiones/<codigo>", methods=["GET"])
def get_concesion(codigo):
    """Detalle de una concesion: catalogo + numero de lineas y paradas."""
    codigo = str(codigo or "").upper()
    if codigo == cercanias.CONCESION:
        # RENFE no entra en el catálogo de concesiones TPA; su
        # detalle directo sí existe para enlaces de tren.
        return jsonify({
            "codigo": cercanias.CONCESION,
            "descripcion": ("Trenes en Aragón: Cercanías C1 y "
                            "Regional (solo trayectos "
                            "dentro de Aragón)"),
            "operador": cercanias.OPERADOR,
            "logo": None,
            "disponible": True,
            "modo": "tren",
            "lineas": len(cercanias.TIPOS_TREN),
            "tipos_tren": list(cercanias.TIPOS_TREN),
            "paradas": len(cercanias.estaciones_payload()),
            "funciones": {"paradas": True, "horarios": True,
                          "tiempo_real": True},
            "vigencia": cercanias.vigencia(),
            "vigencia_cercanias": cercanias.vigencia_cercanias(),
            "vigencia_ld": cercanias.vigencia_ld(),
            "atribucion": cercanias.ATRIBUCION,
        })
    catalogo_v2 = catalogo.construir_catalogo_publico_v2(state.GTFS_DATASETS)
    entrada = next((c for c in catalogo_v2 if c["codigo"] == codigo), None)
    if entrada is None:
        return _error("Concesión no reconocida", 404)
    dataset = state.obtener_dataset_gtfs(codigo)

    def _payload_concesion():
        _, paradas = _construir_mapa(dataset, codigo)
        datos = dict(entrada)
        datos["lineas"] = len(dataset["map"].get("routes", {}))
        datos["paradas"] = len(paradas)
        return datos

    return _respuesta_bytes(("concesion", codigo), _payload_concesion)


@bp.route("/concesiones/<codigo>/lineas", methods=["GET"])
def get_lineas_concesion(codigo):
    """Lista ligera de lineas de una concesion (para filtros, sin paradas)."""
    codigo = str(codigo or "").upper()
    if codigo == cercanias.CONCESION:
        return jsonify({
            "concesion": cercanias.CONCESION,
            "lineas": cercanias.lineas_payload(),
            "atribucion": cercanias.ATRIBUCION,
        })
    if codigo not in datasets.CATALOGO_CONCESIONES:
        return _error("Concesión no reconocida", 404)
    puerta = _puerta_i1_v2(codigo)
    if puerta is not None:
        return puerta
    dataset = state.obtener_dataset_gtfs(codigo)
    return _respuesta_bytes(
        ("lineas", codigo),
        lambda: _payload_lineas_concesion(codigo, dataset))


def _payload_lineas_concesion(codigo, dataset):
    mapa = dataset["map"]
    lineas = []
    for route_id, info in mapa.get("routes", {}).items():
        nombre = info.get("short_name", codigo)
        paradas = mapa.get("stops", {}).get(nombre, [])
        lineas.append({
            "route_id": route_id,
            "short_name": nombre,
            "long_name": info.get("long_name", ""),
            "color": "#" + str(info.get("color", "2563EB")).lstrip("#"),
            "concesion": codigo,
            "modo": "autobus",
            "a_demanda": bool(info.get("a_demanda")),
            "telefono_reserva": info.get("telefono_reserva", "") or "",
            "nota_reserva": info.get("nota_reserva", "") or "",
            "paradas_a_demanda": list(info.get("a_demanda_paradas") or []),
            "a_demanda_paradas_sentido": dict(
                info.get("a_demanda_paradas_sentido") or {}),
            "a_demanda_expediciones": list(
                info.get("a_demanda_expediciones") or []),
            "paradas": len(paradas),
        })
    lineas.sort(key=lambda item: item["short_name"])
    return {"concesion": codigo, "lineas": lineas}


@bp.route("/lineas/buscar", methods=["GET"])
def buscar_lineas():
    """Busqueda ligera de lineas por texto (para el buscador P1).

    ?q= texto (codigo o nombre del recorrido), ?concesion= para limitar,
    ?limite= (max. 50). Solo concesiones revisadas. La consulta se
    tokeniza (I5): «T13 01» y «T13-01» son lo mismo y las palabras
    pueden ir en cualquier orden («Zaragoza Calatayud»).
    """
    texto = (request.args.get("q") or "").strip()
    if not texto:
        return _error("Indica q=", 400)
    from .paradas import (_normalizar_texto, _tokenizar_consulta,
                          _tokens_en_texto, _validar_limite)
    tokens = _tokenizar_consulta(texto)
    # M12: una consulta de 1 carácter es ruido.
    if len("".join(tokens)) < 2:
        return _error("La búsqueda necesita al menos 2 caracteres", 400)
    limite, error_limite = _validar_limite(
        request.args.get("limite", "20"))
    if error_limite is not None:
        return _error(error_limite, 400)
    concesion_param = (request.args.get("concesion") or "").upper()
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
    lineas = []
    for codigo in codigos:
        dataset = state.obtener_dataset_gtfs(codigo)
        mapa = dataset["map"]
        for route_id, info in mapa.get("routes", {}).items():
            nombre = str(info.get("short_name", ""))
            largo = str(info.get("long_name", ""))
            # Código compacto (sin guiones ni espacios): «T13 01»,
            # «T13-01» y «T1301» casan con «T13-01».
            compacto = _normalizar_texto(nombre).replace("-", "").replace(" ", "")
            hay = all(token in compacto for token in tokens)
            hay = hay or _tokens_en_texto(tokens, largo)
            if not hay:
                continue
            paradas = mapa.get("stops", {}).get(nombre, [])
            lineas.append({
                "route_id": route_id,
                "short_name": nombre,
                "long_name": largo,
                "color": "#" + str(info.get("color", "2563EB")).lstrip("#"),
                "concesion": codigo,
                "modo": "autobus",
                "operador": catalogo.OPERADORES.get(codigo, ""),
                "a_demanda": bool(info.get("a_demanda")),
                "telefono_reserva": info.get("telefono_reserva", "") or "",
                "nota_reserva": info.get("nota_reserva", "") or "",
                "paradas_a_demanda": list(
                    info.get("a_demanda_paradas") or []),
                "a_demanda_paradas_sentido": dict(
                    info.get("a_demanda_paradas_sentido") or {}),
                "a_demanda_expediciones": list(
                    info.get("a_demanda_expediciones") or []),
                "paradas": len(paradas),
            })
    if incluir_trenes:
        # Cada tipo casa por su nombre y por sus estaciones
        # aragonesas («Huesca» -> Regional y AVE; «Calatayud» ->
        # Regional, Avant y AVE; «Teruel» -> Regional).
        for tipo in cercanias.TIPOS_TREN:
            estaciones_tipo = " ".join(
                e["nombre_corto"] + " " + e["localidad"]
                for e in cercanias.estaciones_payload()
                if tipo in (e.get("tipos_tren") or []))
            texto_tipo = (
                tipo + " tren renfe " + estaciones_tipo
                + (" cercanias Casetas Miraflores"
                   if tipo == cercanias.LINEA else ""))
            if _tokens_en_texto(tokens, texto_tipo):
                lineas.append(cercanias.linea_payload(tipo))
    # Relevancia: código exacto, código que empieza por la consulta,
    # código que la contiene y, por último, coincidencia en el nombre
    # del recorrido; por código dentro de cada grupo.
    consulta_compacta = "".join(tokens)

    def _relevancia(item):
        compacto = _normalizar_texto(item["short_name"]).replace(
            "-", "").replace(" ", "")
        if compacto == consulta_compacta:
            grupo = 0
        elif compacto.startswith(consulta_compacta):
            grupo = 1
        elif all(token in compacto for token in tokens):
            grupo = 2
        else:
            grupo = 3
        return (grupo, item["short_name"])

    lineas.sort(key=_relevancia)
    # Reparto round-robin por concesión (I4): ordenar solo por
    # short_name dejaba fuera a todas las concesiones menos la T01
    # cuando el frontend pide limite=10 («Zaragoza» devolvía solo
    # líneas T01). Se conserva el orden de relevancia dentro de cada
    # concesión.
    por_concesion = {}
    for linea in lineas:
        por_concesion.setdefault(linea["concesion"], []).append(linea)
    ordenadas = []
    while any(por_concesion.values()):
        for codigo in sorted(por_concesion):
            cola = por_concesion[codigo]
            if cola:
                ordenadas.append(cola.pop(0))
    payload_lineas = {
        "lineas": ordenadas[:limite],
        "total": len(ordenadas),
        "truncado": len(ordenadas) > limite,
        "limite": limite,
    }
    if any(linea.get("modo") == "tren" for linea in ordenadas):
        payload_lineas["atribucion_renfe"] = cercanias.ATRIBUCION
    return jsonify(payload_lineas)


@bp.route("/vehiculos", methods=["GET"])
def get_vehiculos():
    """Vehiculos en vivo: autobuses GMV y trenes en Aragón.

    Sin ?concesion= devuelve los autobuses que traiga el feed GMV
    más los trenes (C1, Regional, Avant, AVE) que traigan los
    feeds de Renfe, distinguidos por ``modo``/``tipo_tren``; con
    ?concesion=RENFE solo trenes; con ?concesion=T13 solo
    autobuses de esa concesión, sin trenes. ?linea= filtra por
    línea (T13-01, C1, Regional, Avant o AVE). 404 concesión
    desconocida, 503 si ningún
    feed de los pedidos responde, 200 [] si responde y no trae
    vehículos de esa concesión/línea.
    """
    concesion = (request.args.get("concesion") or "").upper() or None
    linea = (request.args.get("linea") or "").upper()
    if concesion and concesion != cercanias.CONCESION \
            and concesion not in datasets.CATALOGO_CONCESIONES:
        return _error("Concesión desconocida: " + concesion, 404)
    tipos_upper = {t.upper() for t in cercanias.TIPOS_TREN}
    quiere_trenes = concesion in (None, cercanias.CONCESION) \
        and linea in ("",) + tuple(tipos_upper)
    quiere_autobuses = concesion != cercanias.CONCESION \
        and linea not in tipos_upper

    # Trenes en paralelo al feed de autobús: ninguno espera al otro
    # más allá de su propio presupuesto/timeout corto.
    futuro_trenes = None
    executor_trenes = None
    if quiere_trenes:
        executor_trenes = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="renfe-vehiculos")
        futuro_trenes = executor_trenes.submit(cercanias.vehiculos)

    estado_bus, payload_bus = (200, [])
    if quiere_autobuses:
        # Presupuesto corto: con la foto del feed esto responde en
        # ms; en frío la espera ya va acotada en obtener_vehiculos
        # (4 s). 12 s solo servía para tener un hilo de gunicorn
        # ocupado y encolar /estado y el resto detrás.
        estado_bus, payload_bus = _con_presupuesto(
            lambda: vehiculos.obtener_vehiculos(concesion),
            6.0, (503, {"error": "Tiempo real no disponible"}))

    trenes = []
    estado_trenes = None
    mensaje_trenes = None
    if futuro_trenes is not None:
        try:
            trenes, estado_trenes, mensaje_trenes = \
                futuro_trenes.result(timeout=6.0)
        except Exception:
            trenes = []
            estado_trenes = {"disponible": False}
            mensaje_trenes = ("No se pudo consultar el tiempo real "
                              "de Renfe.")
        finally:
            executor_trenes.shutdown(wait=False, cancel_futures=True)

    if concesion == cercanias.CONCESION:
        if estado_trenes is not None \
                and not estado_trenes.get("disponible"):
            return jsonify({
                "error": mensaje_trenes
                or "Tiempo real de Renfe no disponible",
                "atribucion_renfe": cercanias.ATRIBUCION,
            }), 503
        payload = trenes
    elif estado_bus != 200:
        if trenes:
            # GMV caído pero Renfe trae trenes reales: se enseñan
            # esos, sin inventar autobuses.
            payload = trenes
        else:
            return jsonify(payload_bus), estado_bus
    else:
        payload = []
        for bus in payload_bus if isinstance(payload_bus, list) else []:
            bus = dict(bus)
            bus.setdefault("modo", "autobus")
            payload.append(bus)
        payload.extend(trenes)
    if linea:
        payload = [b for b in payload
                   if str(b.get("linea", "")).upper() == linea]
    respuesta = jsonify(payload)
    respuesta.headers["Cache-Control"] = "no-store"
    return respuesta


@bp.route("/viaje/<concesion>/<trip_id>", methods=["GET"])
def get_viaje(concesion, trip_id):
    """Detalle de un viaje (recorrido con programada/estimada/retraso).

    ?fecha=YYYY-MM-DD (por defecto hoy): la fecha pedida y si el
    viaje circula ese día van en el payload (M4), para que la vista
    Bus no enseñe como «pasada» una expedición que ese día no
    circula. Con concesion=RENFE, detalle de la expedición de
    tren (C1, Regional, Avant o AVE) con la misma forma y solo
    paradas aragonesas.
    """
    fecha_texto = request.args.get("fecha")
    if str(concesion or "").upper() == cercanias.CONCESION:
        estado, payload = cercanias.detalle_viaje(
            trip_id, fecha_texto)
        respuesta = jsonify(payload)
        respuesta.headers["Cache-Control"] = "no-store"
        return respuesta, estado
    estado, payload = _con_presupuesto(
        lambda: vehiculos.obtener_detalle_viaje(
            concesion, trip_id, fecha_texto),
        4.0, (503, {"error": "Tiempo real no disponible"}))
    if estado == 200 and isinstance(payload, dict):
        payload = dict(payload)
        payload.setdefault("modo", "autobus")
    return jsonify(payload), estado


# --- Recordatorios del reloj de la abuela de Daniel (2026-12-27) ---
# Daniel programa recordatorios desde su móvil en /api/v2/reloj/ y la
# tablet los descarga cuando tiene internet, los guarda y muestra los
# de cada día. Clave propia en el mismo Redis, sin tocar ninguna clave
# existente. Acceso con código (solo su hash aquí).
_RELOJ_REDIS_KEY = "reloj-abuela:recordatorios"


def _reloj_autorizado(ruta):
    # La credencial es el segmento secreto de la ruta, guardado
    # solo en la variable de entorno RELOJ_RUTA_SECRETA de Render
    # (nunca en el repositorio). Comparación en tiempo constante
    # en todos los endpoints; sin ella, 401.
    esperada = os.environ.get("RELOJ_RUTA_SECRETA", "")
    return bool(esperada) and hmac.compare_digest(
        str(ruta or ""), esperada)


def _reloj_leer():
    cliente = registro_rt._obtener_cliente_redis()
    if cliente is None:
        return None
    try:
        crudo = cliente.get(_RELOJ_REDIS_KEY)
    except Exception:
        return None
    if not crudo:
        return []
    try:
        datos = json.loads(crudo)
    except (ValueError, TypeError):
        return []
    hoy = datetime.now(config.ZONA_HORARIA).date().isoformat()
    limpios = []
    for r in datos if isinstance(datos, list) else []:
        if isinstance(r, dict) and str(r.get("fecha", "")) >= hoy \
                and str(r.get("texto", "")).strip():
            limpios.append({"fecha": str(r["fecha"]),
                            "texto": str(r["texto"]).strip()[:200]})
    limpios.sort(key=lambda r: (r["fecha"], r["texto"]))
    return limpios


def _reloj_guardar(lista):
    cliente = registro_rt._obtener_cliente_redis()
    if cliente is None:
        return False
    try:
        cliente.set(_RELOJ_REDIS_KEY,
                    json.dumps(lista[:100], ensure_ascii=False),
                    ex=90 * 24 * 3600)
        return True
    except Exception:
        return False


@bp.route("/reloj/<ruta>/recordatorios", methods=["GET", "POST"])
def reloj_recordatorios(ruta):
    if not _reloj_autorizado(ruta):
        return jsonify({"error": "Código incorrecto"}), 401
    lista = _reloj_leer()
    if lista is None:
        return jsonify({"error": "Almacén no disponible ahora"}), 503
    if request.method == "POST":
        datos = request.get_json(silent=True) or {}
        fecha = str(datos.get("fecha", "")).strip()
        texto = str(datos.get("texto", "")).strip()[:200]
        hoy = datetime.now(config.ZONA_HORARIA).date().isoformat()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", fecha) or fecha < hoy \
                or not texto:
            return jsonify({"error": "Fecha o texto no válidos"}), 400
        nuevo = {"fecha": fecha, "texto": texto}
        if nuevo not in lista:
            lista.append(nuevo)
            lista.sort(key=lambda r: (r["fecha"], r["texto"]))
        if not _reloj_guardar(lista):
            return jsonify({"error": "No se pudo guardar"}), 503
    respuesta = jsonify({"recordatorios": lista, "aviso": _reloj_aviso(),
                         "ajustes": _reloj_ajustes()})
    respuesta.headers["Cache-Control"] = "no-store"
    return respuesta


_RELOJ_AJUSTES_DEFECTO = {"pitido_segundos": 4, "aviso_segundos": 15,
                         "volumen": 100, "brillo_noche": 12,
                         "noche_desde": 0, "noche_hasta": 8}


def _reloj_ajustes():
    ajustes = dict(_RELOJ_AJUSTES_DEFECTO)
    cliente = registro_rt._obtener_cliente_redis()
    if cliente is not None:
        try:
            crudo = cliente.get("reloj-abuela:ajustes")
            if crudo:
                guardados = json.loads(crudo)
                if isinstance(guardados, dict):
                    for clave in ajustes:
                        if clave in guardados:
                            ajustes[clave] = guardados[clave]
        except Exception:
            pass
    return ajustes


@bp.route("/reloj/<ruta>/ajustes", methods=["POST"])
def reloj_ajustes(ruta):
    if not _reloj_autorizado(ruta):
        return jsonify({"error": "No autorizado"}), 401
    datos = request.get_json(silent=True) or {}
    ajustes = _reloj_ajustes()
    limites = {"pitido_segundos": (0, 30), "aviso_segundos": (3, 120),
               "volumen": (0, 100), "brillo_noche": (1, 100),
               "noche_desde": (0, 23), "noche_hasta": (0, 23)}
    for clave, (minimo, maximo) in limites.items():
        if clave in datos:
            try:
                valor = int(datos[clave])
            except (TypeError, ValueError):
                return jsonify({"error": "Valor no válido: " + clave}), 400
            ajustes[clave] = max(minimo, min(maximo, valor))
    cliente = registro_rt._obtener_cliente_redis()
    if cliente is None:
        return jsonify({"error": "Almacén no disponible ahora"}), 503
    try:
        cliente.set("reloj-abuela:ajustes",
                    json.dumps(ajustes, ensure_ascii=False))
    except Exception:
        return jsonify({"error": "No se pudo guardar"}), 503
    return jsonify({"ajustes": ajustes})


def _reloj_aviso():
    cliente = registro_rt._obtener_cliente_redis()
    if cliente is None:
        return None
    try:
        crudo = cliente.get("reloj-abuela:aviso")
    except Exception:
        return None
    if not crudo:
        return None
    try:
        aviso = json.loads(crudo)
    except (ValueError, TypeError):
        return None
    if not isinstance(aviso, dict) or not str(aviso.get("texto", "")).strip():
        return None
    return aviso


@bp.route("/reloj/<ruta>/aviso", methods=["POST"])
def reloj_aviso(ruta):
    if not _reloj_autorizado(ruta):
        return jsonify({"error": "No autorizado"}), 401
    datos = request.get_json(silent=True) or {}
    texto = str(datos.get("texto", "")).strip()[:200]
    if not texto:
        return jsonify({"error": "Escribe el aviso"}), 400
    cliente = registro_rt._obtener_cliente_redis()
    if cliente is None:
        return jsonify({"error": "Almacén no disponible ahora"}), 503
    aviso = {"id": uuid.uuid4().hex, "texto": texto,
             "creado": int(time.time())}
    try:
        # Caduca solo al minuto: si la tablet no estaba conectada,
        # no suena tarde.
        cliente.set("reloj-abuela:aviso", json.dumps(aviso, ensure_ascii=False),
                    ex=60)
    except Exception:
        return jsonify({"error": "No se pudo enviar"}), 503
    return jsonify({"ok": True})


@bp.route("/reloj/<ruta>/recordatorios/borrar", methods=["POST"])
def reloj_borrar(ruta):
    if not _reloj_autorizado(ruta):
        return jsonify({"error": "Código incorrecto"}), 401
    lista = _reloj_leer()
    if lista is None:
        return jsonify({"error": "Almacén no disponible ahora"}), 503
    datos = request.get_json(silent=True) or {}
    lista = [r for r in lista
             if not (r["fecha"] == str(datos.get("fecha", ""))
                     and r["texto"] == str(datos.get("texto", "")))]
    if not _reloj_guardar(lista):
        return jsonify({"error": "No se pudo guardar"}), 503
    return jsonify({"recordatorios": lista})


@bp.route("/reloj/<ruta>/", methods=["GET"])
def reloj_pagina(ruta):
    if not _reloj_autorizado(ruta):
        return jsonify({"error": "No autorizado"}), 401
    respuesta = Response("""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Recordatorios del reloj</title>
<style>body{font-family:sans-serif;margin:20px;background:#111;color:#fff}
input,button{font-size:20px;padding:12px;margin:6px 0;width:100%;box-sizing:border-box}
button{background:#f6b500;border:0;border-radius:10px;font-weight:bold}
li{font-size:19px;margin:12px 0}li button{width:auto;padding:6px 14px;font-size:16px}
</style></head><body>
<h1>Recordatorios del reloj</h1>
<label>Día<input id="fecha" type="date"></label>
<label>Recordatorio<input id="texto" placeholder="Ej.: Viene el médico a las 10"></label>
<button id="guardar">Guardar recordatorio</button>
<p id="aviso"></p>
<h2>Aviso sonoro ahora</h2>
<label>Mensaje<input id="texto-aviso" placeholder="Ej.: Abuela, coge el teléfono"></label>
<button id="enviar-aviso">Enviar aviso sonoro</button>
<h2>Programados</h2><ul id="lista"></ul>
<script>
const $=id=>document.getElementById(id);
$('fecha').value=new Date().toISOString().slice(0,10);
async function api(ruta,metodo,cuerpo){
  const r=await fetch(ruta,{method:metodo,headers:{'Content-Type':'application/json',
    'X-Relog-Codigo':''},
    body:cuerpo?JSON.stringify(cuerpo):undefined});
  const d=await r.json().catch(()=>({}));
  if(!r.ok) throw new Error(d.error||'Error');
  return d.recordatorios;
}
function pintar(lista){
  $('lista').innerHTML='';
  for(const r of lista){
    const li=document.createElement('li');
    li.textContent=r.fecha+' — '+r.texto+' ';
    const b=document.createElement('button');b.textContent='Borrar';
    b.onclick=async()=>{try{pintar(await api('recordatorios/borrar','POST',r));}
      catch(e){$('aviso').textContent=e.message;}};
    li.appendChild(b);$('lista').appendChild(li);
  }
  if(!lista.length)$('lista').innerHTML='<li>Ninguno programado</li>';
}
async function cargar(){
  try{pintar(await api('recordatorios','GET'));$('aviso').textContent='';}
  catch(e){$('aviso').textContent=e.message;}
}
$('guardar').onclick=async()=>{
  try{pintar(await api('recordatorios','POST',
    {fecha:$('fecha').value,texto:$('texto').value}));
    $('texto').value='';$('aviso').textContent='Guardado. Saldrá en la tablet ese día.';}
  catch(e){$('aviso').textContent=e.message;}
};
$('enviar-aviso').onclick=async()=>{
  try{await api('aviso','POST',{texto:$('texto-aviso').value});
    $('texto-aviso').value='';$('aviso').textContent='Aviso enviado. Sonará en la tablet en unos segundos.';}
  catch(e){$('aviso').textContent=e.message;}
};
cargar();
</script></body></html>""", mimetype="text/html")
    respuesta.headers["Cache-Control"] = "no-store"
    return respuesta
