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
from zoneinfo import ZoneInfo

import requests
from flask import Blueprint, current_app, jsonify, request, session as flask_session

try:
    import redis
except ImportError:  # pragma: no cover - Redis es opcional en local
    redis = None

from .. import config as config
from .. import state as state
from ..data import datasets as datasets
from ..dominio import horarios as horarios


# Parseo protobuf cacheado por hash del contenido: el feed es uno
# solo para las 15 concesiones y una parada de grupo pedía las
# llegadas de cada concesión parseando el mismo feed N veces.
_CACHE_FEED_PARSEADO = {}
_BLOQUEO_CACHE_FEED_PARSEADO = threading.Lock()


def parsear_feed(contenido):
    """FeedMessage parseado, cacheado por contenido (solo lectura)."""
    import hashlib

    huella = hashlib.sha1(contenido or b"").hexdigest()
    with _BLOQUEO_CACHE_FEED_PARSEADO:
        feed = _CACHE_FEED_PARSEADO.get(huella)
        if feed is not None:
            return feed
    from google.transit import gtfs_realtime_pb2

    feed = gtfs_realtime_pb2.FeedMessage()
    feed.ParseFromString(contenido)
    with _BLOQUEO_CACHE_FEED_PARSEADO:
        if len(_CACHE_FEED_PARSEADO) >= 4:
            _CACHE_FEED_PARSEADO.clear()
        _CACHE_FEED_PARSEADO[huella] = feed
    return feed


def urls_sin_duplicadas(urls):
    """URLs sin duplicadas equivalentes (con/sin barra final).

    TripUpdates publica la misma URL de GMV con y sin barra final:
    descargar y parsear el mismo feed dos veces por tick y por
    petición era trabajo puro repetido en la CPU gratuita.
    """
    vistas = set()
    resultado = []
    for url in urls or []:
        clave = str(url).rstrip("/")
        if clave in vistas:
            continue
        vistas.add(clave)
        resultado.append(url)
    return resultado


# Respaldo propio por la v1 (2027-01-02): la salida de red del
# servicio v2 en Render se cuelga contra GMV aunque fuera responde
# en <1 s y la v1 (misma región, otro servicio) descarga el mismo
# feed y ve el autobús. Solo se usa si la descarga directa falla
# o está en backoff; la foto/caché se guardan bajo la clave del
# feed directo, así registro, vehículos y llegadas no cambian.
_PROXY_RT_CLAVES = {
    "https://tpaits.gmv.com/gtfsrtapi/api/vehiclepositions":
        "gmv-vehiclepositions",
    "https://tpaits.gmv.com/gtfsrtapi/api/tripupdates":
        "gmv-tripupdates",
    "https://tpaits.gmv.com/gtfsrtapi/api/servicealerts":
        "gmv-servicealerts",
}


def url_proxy_respaldo(url):
    """URL del proxy restringido de la v1 para este feed, o None."""
    clave = _PROXY_RT_CLAVES.get(str(url or "").rstrip("/"))
    if not clave:
        return None
    base = os.environ.get(
        "MAPA_TPA_PROXY_RT_BASE",
        "https://mapa-tpa.onrender.com/api/proxy-rt").rstrip("/")
    return base + "/" + clave if base else None


def _es_html(contenido):
    """True si el cuerpo es una página HTML, no un feed protobuf.

    Sintram devuelve su web (313 KB de HTML) en las URLs GTFS-RT:
    descargarla y tratar de parsearla cada 5 s saturaba el servicio
    gratuito. Se trata como error con caché negativa larga.
    """
    if not contenido:
        return False
    inicio = contenido[:256].lstrip().lower()
    return inicio.startswith((b"<!doctype", b"<html"))


def _guardar_foto(clave, contenido, origen="descarga"):
    """Deja la última foto buena del feed y despierta a quien espera
    en frío su primera descarga."""
    with state.FOTO_GTFSRT_COND:
        state.FOTO_GTFSRT[clave] = {
            "timestamp": time.monotonic(),
            "epoch": time.time(),
            "content": contenido,
            "origen": origen,
        }
        state.FOTO_GTFSRT_COND.notify_all()


def guardar_feed_empujado(clave_feed, contenido):
    """Foto GTFS-RT empujada desde fuera (hook de Muse).

    La salida de red de este servicio en Render se cuelga contra
    GMV/Renfe y hasta contra el proxy v1 (2027-01-02), mientras
    fuera el feed responde en <1 s. El hook descarga el feed
    oficial y lo empuja aquí autenticado; se valida parseando y
    se guarda como foto/caché del feed directo. Devuelve True si
    era un feed válido de una clave conocida.
    """
    destino = {
        "gmv-vehiclepositions": (
            "vehiclepositions", config.VEHICLES_ENDPOINTS[0]),
        "gmv-tripupdates": (
            "tripupdates", config.TRIPUPDATES_ENDPOINTS[0]),
        "gmv-servicealerts": (
            "servicealerts", config.SERVICEALERTS_ENDPOINTS[0]),
    }.get(str(clave_feed or "").lower())
    if destino is None or not contenido or _es_html(contenido):
        return False
    try:
        parsear_feed(contenido)
    except Exception:
        return False
    familia, url = destino
    clave = (familia, url)
    with state.CACHE_GTFSRT_LOCK:
        state.CACHE_RESPUESTAS_GTFSRT[clave] = {
            "timestamp": time.monotonic(),
            "ttl": 90,
            "status_code": 200,
            "content": contenido,
        }
        state.ULTIMO_ERROR_GTFSRT.pop(clave, None)
    _guardar_foto(clave, contenido, origen="empuje")
    return True


def _registrar_error_feed(clave, tipo, mensaje, status_code, duracion):
    """Deja el último error de descarga observable en /api/v2/estado
    (tipo y mensaje corto, sin secretos)."""
    with state.CACHE_GTFSRT_LOCK:
        state.ULTIMO_ERROR_GTFSRT[clave] = {
            "epoch": time.time(),
            "tipo": str(tipo)[:60],
            "mensaje": str(mensaje)[:200],
            "status_code": int(status_code or 0),
            "duracion_segundos": round(float(duracion), 2),
        }


# Backoff creciente tras una descarga fallida o colgada: 1, 2, 5 y
# 10 min. Modelo de la v1, que funciona en el mismo Render: nada de
# sondeo continuo cada 5 s; se descarga bajo demanda con caché
# corta y, si la fuente se cuelga (en vivo 2026-12-13 tras
# ff4e56f: descargas GMV de 34-52 s y ticks sin completar, con la
# v1 descargando en 1,6 s), se deja de martillear para que GMV
# pueda desbloquear la IP de salida.
BACKOFF_GTFSRT_SEGUNDOS = (60, 120, 300, 600)


def backoff_restante_segundos(clave):
    """Segundos que faltan para poder reintentar este feed (0 si ya
    se puede). Observable en /api/v2/estado."""
    with state.CACHE_GTFSRT_LOCK:
        entrada = state.BACKOFF_GTFSRT.get(clave)
        if not entrada:
            return 0.0
        return max(0.0, entrada["hasta_monotonic"] - time.monotonic())


def _registrar_fallo_backoff(clave):
    with state.CACHE_GTFSRT_LOCK:
        fallos = state.BACKOFF_GTFSRT.get(clave, {}).get("fallos", 0) + 1
        espera = BACKOFF_GTFSRT_SEGUNDOS[
            min(fallos - 1, len(BACKOFF_GTFSRT_SEGUNDOS) - 1)]
        state.BACKOFF_GTFSRT[clave] = {
            "fallos": fallos,
            "hasta_monotonic": time.monotonic() + espera,
            "hasta_epoch": time.time() + espera,
            "espera_segundos": espera,
        }
        return espera


def _limpiar_backoff(clave):
    with state.CACHE_GTFSRT_LOCK:
        state.BACKOFF_GTFSRT.pop(clave, None)


class _TimeoutTotalFeed(Exception):
    """La descarga superó su límite duro total (ver
    _descargar_con_limite_total)."""


def _descargar_con_limite_total(url, cabeceras, timeout):
    """GET del feed con límite duro TOTAL de ``timeout + 4`` s.

    El ``timeout`` escalar de requests NO acota la descarga entera:
    es timeout de conexión y de hueco entre bytes; la resolución
    DNS queda fuera y un servidor que gotea bytes puede colgar la
    descarga indefinidamente. En vivo (2026-12-13 16:20, Render)
    el hilo registrador estaba vivo pero el primer tick nunca
    completaba ni registraba error: la descarga no volvía nunca,
    el lock del feed quedaba tomado y /api/v2/vehiculos daba 503
    tras su espera en frío, mientras la v1 en el mismo Render
    descargaba GMV en 1,6 s. Por eso el GET va en un hilo demonio
    con join acotado: pase lo
    que pase (DNS, TLS, goteo), a los ``timeout + 4`` s se da por
    fallida, se registra el error y los locks se liberan. El hilo
    abandonado es demonio y la caché negativa de este error es
    larga (ver _descargar_y_cachear) para no acumularlos.
    """
    limite_total = float(timeout or 8) + 4.0
    resultado = {}

    def _get():
        try:
            respuesta = state.session.get(
                url, headers=cabeceras,
                timeout=(min(3.05, float(timeout or 8)),
                         float(timeout or 8)))
            resultado["respuesta"] = SimpleNamespace(
                status_code=respuesta.status_code,
                content=respuesta.content)
        except BaseException as exc:  # se relanza en el hilo llamante
            resultado["error"] = exc

    hilo = threading.Thread(target=_get, name="gtfsrt-descarga",
                            daemon=True)
    hilo.start()
    hilo.join(timeout=limite_total)
    if hilo.is_alive():
        # Rotar la sesión compartida (2027-01-02): su pool tiene
        # pool_maxsize=2 y cada descarga abandonada por timeout
        # duro (DNS/TLS colgados) dejaba una conexión ocupada;
        # con dos, todas las descargas siguientes esperaban en la
        # cola del pool hasta agotar el timeout duro aunque GMV
        # respondiera en <1 s. Sesión nueva = pool nuevo; la
        # vieja se cierra y su hilo abandonado muere con ella.
        # Las descargas van serializadas por el lock global, así
        # que nadie más está usando la sesión en este momento.
        try:
            vieja = state.session
            nueva = requests.Session()
            try:
                from requests.adapters import HTTPAdapter
                adaptador = HTTPAdapter(pool_connections=1,
                                        pool_maxsize=2,
                                        max_retries=0)
                nueva.mount("https://", adaptador)
                nueva.mount("http://", adaptador)
            except Exception:
                pass
            state.session = nueva
            vieja.close()
        except Exception:
            pass
        raise _TimeoutTotalFeed(
            f"descarga sin terminar en {limite_total:.0f} s "
            "(DNS/conexión/TLS/lectura colgados)")
    if "error" in resultado:
        raise resultado["error"]
    return resultado["respuesta"]


def diagnostico_red_gmv(url=None, timeout=5.0):
    """Diagnóstico temporal de red hacia GMV, por fases.

    En vivo (2026-12-13 ~16:50) las descargas GMV desde el proceso
    v2 en Render se colgaban 50-170 s sin error observable, con la
    v1 descargando en 1,6 s en el mismo Render y la v2 en ~1 s en
    local. Esto mide desde el propio proceso dónde se cuelga:
    DNS, TCP, TLS y primer byte con socket crudo, y descarga
    completa con urllib, con requests sesión nueva y con la sesión
    compartida. Cada prueba acotada a ``timeout`` s; nunca lanza.
    Sin secretos: solo tiempos, tamaños y tipos de error.
    """
    import socket
    import urllib.request
    from urllib.parse import urlparse

    if not url:
        fuentes = config.fuentes_gtfsrt()
        urls = fuentes.get("vehiclepositions") or []
        url = urls[0] if urls else (
            "https://tpaits.gmv.com/gtfsrtapi/api/vehiclepositions")
    partes = urlparse(url)
    host = partes.hostname or ""
    puerto = partes.port or 443
    ruta = partes.path or "/"
    if partes.query:
        ruta += "?" + partes.query
    resultado = {"url": url, "host": host, "fases": {}, "descargas": {}}

    def _fase(nombre, funcion):
        inicio = time.monotonic()
        try:
            detalle = funcion()
            resultado["fases"][nombre] = {
                "ok": True,
                "segundos": round(time.monotonic() - inicio, 3),
                "detalle": str(detalle)[:120],
            }
            return detalle
        except Exception as exc:
            resultado["fases"][nombre] = {
                "ok": False,
                "segundos": round(time.monotonic() - inicio, 3),
                "error_tipo": type(exc).__name__,
                "error": str(exc)[:200],
            }
            return None

    infos = _fase("dns", lambda: socket.getaddrinfo(
        host, puerto, proto=socket.IPPROTO_TCP))
    ip = None
    if infos:
        ip = infos[0][4][0]
        resultado["fases"]["dns"]["detalle"] = (
            f"{len(infos)} direcciones, primera {ip}")

    def _tcp_tls_primer_byte():
        # TCP + TLS + primer byte en una sola conexión cruda, con
        # el tiempo de cada tramo anotado en el detalle.
        tiempos = {}
        t0 = time.monotonic()
        sock = socket.create_connection((ip or host, puerto),
                                        timeout=timeout)
        tiempos["tcp"] = round(time.monotonic() - t0, 3)
        try:
            sock.settimeout(timeout)
            t1 = time.monotonic()
            contexto = ssl.create_default_context()
            seguro = contexto.wrap_socket(sock, server_hostname=host)
            tiempos["tls"] = round(time.monotonic() - t1, 3)
            try:
                peticion = (
                    f"GET {ruta} HTTP/1.1\r\nHost: {host}\r\n"
                    "User-Agent: mapa-tpa-diag\r\n"
                    "Accept: */*\r\nConnection: close\r\n\r\n")
                t2 = time.monotonic()
                seguro.sendall(peticion.encode("ascii"))
                primer = seguro.recv(4096)
                tiempos["primer_byte"] = round(
                    time.monotonic() - t2, 3)
                linea = primer.split(b"\r\n", 1)[0].decode(
                    "latin-1", "replace")
                return f"{tiempos} {linea} ({len(primer)} B)"
            finally:
                seguro.close()
        except Exception:
            try:
                sock.close()
            except Exception:
                pass
            raise

    _fase("tcp_tls_primer_byte", _tcp_tls_primer_byte)

    cabeceras = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; "
                               "Win64; x64) mapa-tpa-diag",
                 "Accept": "*/*", "Connection": "close"}

    def _descarga(nombre, funcion):
        inicio = time.monotonic()
        try:
            status, nbytes = funcion()
            resultado["descargas"][nombre] = {
                "ok": status == 200 and nbytes > 0,
                "segundos": round(time.monotonic() - inicio, 3),
                "status_code": status, "bytes": nbytes,
            }
        except Exception as exc:
            resultado["descargas"][nombre] = {
                "ok": False,
                "segundos": round(time.monotonic() - inicio, 3),
                "error_tipo": type(exc).__name__,
                "error": str(exc)[:200],
            }

    def _con_urllib():
        peticion = urllib.request.Request(url, headers=cabeceras)
        with urllib.request.urlopen(peticion, timeout=timeout) as r:
            return r.status, len(r.read())

    def _con_requests_nueva():
        with requests.Session() as sesion:
            r = sesion.get(url, headers=cabeceras,
                           timeout=(3.05, timeout))
            return r.status_code, len(r.content)

    def _con_sesion_compartida():
        r = state.session.get(url, headers=cabeceras,
                              timeout=(3.05, timeout))
        return r.status_code, len(r.content)

    _descarga("urllib", _con_urllib)
    _descarga("requests_nueva", _con_requests_nueva)
    _descarga("requests_compartida", _con_sesion_compartida)

    # Foto del proceso: hilos (incluidos abandonados de descargas
    # colgadas), carga y memoria, para ver saturación de CPU/hilos
    # en el worker sync único de Render.
    hilos = {}
    for hilo in threading.enumerate():
        hilos[hilo.name] = hilos.get(hilo.name, 0) + 1
    proceso = {"hilos_total": threading.active_count(),
               "hilos_por_nombre": hilos}
    try:
        proceso["loadavg"] = [round(x, 2) for x in os.getloadavg()]
    except Exception:
        pass
    try:
        with open("/proc/self/status", encoding="utf-8") as f:
            for linea in f:
                if linea.startswith("VmRSS:"):
                    proceso["rss_kb"] = int(linea.split()[1])
                    break
    except Exception:
        pass
    resultado["proceso"] = proceso
    return resultado


def _descargar_y_cachear(clave, url, familia, ttl_segundos, headers,
                         timeout, origen_usuario=False,
                         es_respaldo=False):
    """Una sola descarga del feed a la vez en todo el proceso.

    Registrador, refrescos en segundo plano y peticiones de usuario
    se serializan en el lock global, como la v1 que descarga poco
    y en serie; nada de descargas paralelas contra GMV.
    """
    with state.DESCARGA_GTFSRT_GLOBAL_LOCK:
        return _descargar_y_cachear_serial(
            clave, url, familia, ttl_segundos, headers, timeout,
            origen_usuario=origen_usuario, es_respaldo=es_respaldo)


def _descargar_y_cachear_serial(clave, url, familia, ttl_segundos,
                                headers, timeout,
                                origen_usuario=False,
                                es_respaldo=False):
    """Descarga un feed y lo deja en caché. Llamar con el lock del
    feed tomado (o desde el hilo de refresco, que lo toma).

    Descarga equivalente a la de la v1 que funciona en el mismo
    Render (mismas URLs GMV, cabeceras, sesión con trust_env por
    defecto y timeout), eliminando la diferencia de proceso tras
    el fallo en vivo del 2026-12-13 16:16 (v2 503 tras ~9,5 s,
    v1 1,6 s con el coche 13443): cada descarga pide conexión
    nueva (``Connection: close``) en vez de reutilizar la
    conexión keep-alive del pool compartido entre registrador,
    refrescos y peticiones, que en el servidor Kestrel de GMV
    puede quedar colgada hasta agotar el timeout. La v1 descarga
    poco, bajo demanda y casi siempre con conexión fresca; la v2
    hace ahora lo mismo (registrador cada 60 s como mucho). (Descartado trust_env=False: reproducido en local que
    sin el proxy del entorno GMV muere con SSLError
    WRONG_VERSION_NUMBER.) El último error queda observable en
    /api/v2/estado por si en Render persiste otra causa.
    """
    respaldo = None if es_respaldo else url_proxy_respaldo(url)
    if respaldo and backoff_restante_segundos(clave) > 0:
        # Directa en backoff tras colgarse: no volver a colgar el
        # tick; se va al proxy propio de la v1.
        return _descargar_y_cachear_serial(
            clave, respaldo, familia, ttl_segundos, headers,
            timeout, origen_usuario=origen_usuario, es_respaldo=True)
    cabeceras = dict(headers or {})
    cabeceras["Connection"] = "close"
    inicio = time.monotonic()
    error = None
    timeout_total = False
    # Descarga en curso observable: si algo se cuelga, /estado dice
    # desde cuándo en vez de un «sin datos» sin error.
    with state.CACHE_GTFSRT_LOCK:
        state.DESCARGA_GTFSRT_EN_CURSO[clave] = time.time()
    try:
        resultado = _descargar_con_limite_total(url, cabeceras, timeout)
    except _TimeoutTotalFeed as exc:
        print(f"[GTFS-RT {familia.upper()} ERROR {url}]: {exc}")
        resultado = SimpleNamespace(status_code=0, content=b"")
        error = ("TimeoutTotal", str(exc))
        timeout_total = True
    except requests.RequestException as exc:
        print(f"[GTFS-RT {familia.upper()} ERROR {url}]: {exc}")
        resultado = SimpleNamespace(status_code=0, content=b"")
        error = (type(exc).__name__, str(exc))
    except Exception as exc:  # nunca dejar el tick sin error visible
        print(f"[GTFS-RT {familia.upper()} ERROR {url}]: {exc}")
        resultado = SimpleNamespace(status_code=0, content=b"")
        error = (type(exc).__name__, str(exc))
    finally:
        with state.CACHE_GTFSRT_LOCK:
            state.DESCARGA_GTFSRT_EN_CURSO.pop(clave, None)
    duracion = time.monotonic() - inicio

    if resultado.status_code == 200 and _es_html(resultado.content):
        _registrar_error_feed(clave, "html_no_feed",
                              "la fuente devolvió HTML, no protobuf",
                              200, duracion)
        # No es un feed: error con caché negativa corta para no
        # volver a descargar HTML en bucle, pero sin dejar el feed
        # muerto 10 minutos si la fuente se recupera o fue un
        # error transitorio de la fuente buena.
        resultado = SimpleNamespace(status_code=0, content=b"")
        ttl_cache = 60
    elif resultado.status_code == 200 and resultado.content:
        ttl_cache = ttl_segundos
        with state.CACHE_GTFSRT_LOCK:
            state.ULTIMO_ERROR_GTFSRT.pop(clave, None)
    else:
        if error is not None:
            _registrar_error_feed(clave, error[0], error[1], 0, duracion)
        else:
            _registrar_error_feed(
                clave, "http",
                f"HTTP {resultado.status_code} sin contenido útil",
                resultado.status_code, duracion)
        # Los errores se conservan unos segundos para que muchas
        # consultas simultáneas no repitan el mismo timeout. El
        # timeout duro total se cachea más: cada reintento puede
        # dejar un hilo de descarga abandonado y no hay que
        # acumularlos cada tick si la fuente sigue colgada.
        ttl_cache = 45 if timeout_total else min(
            max(int(ttl_segundos), 1), 3)
    if respaldo and not (resultado.status_code == 200
                         and resultado.content
                         and not _es_html(resultado.content)):
        # Directa fallida/colgada: respaldo por la v1 antes de
        # dar el feed por caído. Su resultado (bueno o malo) es
        # el que se cachea bajo la clave directa. La directa
        # queda en backoff para que el siguiente tick vaya al
        # proxy sin volver a colgarse 12 s.
        _registrar_fallo_backoff(clave)
        return _descargar_y_cachear_serial(
            clave, respaldo, familia, ttl_segundos, headers,
            timeout, origen_usuario=origen_usuario, es_respaldo=True)
    with state.CACHE_GTFSRT_LOCK:
        state.CACHE_RESPUESTAS_GTFSRT[clave] = {
            "timestamp": time.monotonic(),
            "ttl": ttl_cache,
            "status_code": resultado.status_code,
            "content": resultado.content
        }
    if resultado.status_code == 200 and resultado.content:
        # Éxito: fuera backoff, el feed responde con normalidad.
        # Solo se limpia el backoff de la URL que respondió: si
        # fue el proxy, la directa sigue en backoff hasta que
        # toque reintentarla.
        _limpiar_backoff((familia, url))
        # Foto buena compartida: la sirven las rutas de usuario. Un
        # error posterior no la borra (solo se sustituye por otra
        # foto buena), así un fallo transitorio no deja la v2 sin
        # autobuses teniendo datos de hace segundos.
        _guardar_foto(clave, resultado.content)
        if origen_usuario:
            # Primera descarga buena pedida por un usuario: el
            # registrador puede empezar con calma (arranque como
            # la v1, sin tormenta al arrancar el proceso).
            try:
                from . import registro as _registro

                _registro.notificar_descarga_usuario_ok()
            except Exception:
                pass
    else:
        # Fallo o cuelgue: backoff creciente (1, 2, 5, 10 min)
        # antes del siguiente intento contra esta fuente, venga
        # del registrador o de una petición de usuario.
        _registrar_fallo_backoff((familia, url))
        # Despierta a quien espera en frío para que decida si
        # reintenta dentro de su espera o devuelve error.
        with state.FOTO_GTFSRT_COND:
            state.FOTO_GTFSRT_COND.notify_all()
    return resultado


def _refrescar_en_segundo_plano(clave, url, familia, ttl_segundos,
                                headers, timeout, lock_feed,
                                origen_usuario=False):
    try:
        with lock_feed:
            # Si mientras esperábamos el lock el registrador ya dejó
            # una foto fresca, no descargar otra vez lo mismo.
            with state.FOTO_GTFSRT_COND:
                foto = state.FOTO_GTFSRT.get(clave)
                fresca = (
                    foto is not None
                    and time.monotonic() - foto["timestamp"] < ttl_segundos)
            if fresca:
                return
            with state.CACHE_GTFSRT_LOCK:
                state.CACHE_GTFSRT_DESCARGANDO.add(clave)
            try:
                _descargar_y_cachear(clave, url, familia, ttl_segundos,
                                     headers, timeout,
                                     origen_usuario=origen_usuario)
            finally:
                with state.CACHE_GTFSRT_LOCK:
                    state.CACHE_GTFSRT_DESCARGANDO.discard(clave)
    except Exception:
        pass
    finally:
        with state.CACHE_GTFSRT_LOCK:
            state.CACHE_GTFSRT_REFRESCANDO.discard(clave)
        with state.FOTO_GTFSRT_COND:
            state.FOTO_GTFSRT_COND.notify_all()


def _lanzar_refresco(clave, url, familia, ttl_segundos, headers, timeout,
                     origen_usuario=False):
    """Refresco en segundo plano single-flight. True si se lanzó.

    No se lanza si ya hay una descarga/refresco en curso, si el
    último lanzamiento fue hace <2 s (fuente que da error al
    instante: no martillearla mientras una petición espera en frío)
    o si el feed está en backoff tras un fallo/cuelgue.
    """
    with state.FOTO_GTFSRT_COND:
        foto = state.FOTO_GTFSRT.get(clave)
        if foto and foto.get("origen") == "empuje" \
                and time.monotonic() - foto["timestamp"] < 180:
            return False
    if backoff_restante_segundos(clave) > 0:
        respaldo = url_proxy_respaldo(url)
        if not respaldo or backoff_restante_segundos(
                (familia, respaldo)) > 0:
            return False
    ahora = time.monotonic()
    with state.CACHE_GTFSRT_LOCK:
        if (clave in state.CACHE_GTFSRT_REFRESCANDO
                or clave in state.CACHE_GTFSRT_DESCARGANDO):
            return False
        if ahora - state.FOTO_GTFSRT_ULTIMO_INTENTO.get(clave, 0) < 2:
            return False
        state.FOTO_GTFSRT_ULTIMO_INTENTO[clave] = ahora
        state.CACHE_GTFSRT_REFRESCANDO.add(clave)
        lock_feed = state.CACHE_GTFSRT_LOCKS.setdefault(
            clave, threading.Lock())
    threading.Thread(
        target=_refrescar_en_segundo_plano,
        args=(clave, url, familia, ttl_segundos, headers, timeout,
              lock_feed, origen_usuario),
        name="gtfsrt-refresco",
        daemon=True,
    ).start()
    return True


# Antigüedad máxima de la foto que se sirve a un usuario: el
# registrador la refresca cada 60 s, así que una foto más vieja que
# esto significa feed caído de verdad y enseñar posiciones de hace
# minutos como actuales sería inventar. Solo datos reales.
ANTIGUEDAD_MAX_FOTO_SEGUNDOS = 180


def _obtener_foto_feed(clave, url, familia, ttl_segundos, headers,
                       timeout, espera_frio):
    """Última foto buena del feed, sin descargar en esta petición.

    La foto la alimenta el hilo registrador (tick cada 60 s como
    mucho, con backoff si el feed falla) y los refrescos bajo
    demanda de las rutas de usuario. Si está caducada se devuelve igual
    (hasta ANTIGUEDAD_MAX_FOTO_SEGUNDOS) y se refresca detrás. Si
    aún no hay foto (arranque en frío) se lanza el refresco y se
    espera a la primera descarga hasta ``espera_frio`` segundos
    antes de dar error: en vivo (2026-12-13 16:07) devolver 503 en
    frío dejaba la v2 sin el autobús 13443 que la v1 sí veía,
    aunque el registrador ya estaba descargando el feed.
    """
    limite = time.monotonic() + max(0.0, float(espera_frio or 0))
    while True:
        # Una entrada buena de la caché clásica también es foto
        # (p. ej. sembrada por el registrador antes de este código
        # o por tests): se adopta sin descargar nada.
        with state.CACHE_GTFSRT_LOCK:
            cacheada = state.CACHE_RESPUESTAS_GTFSRT.get(clave)
        if (cacheada and cacheada.get("status_code") == 200
                and cacheada.get("content")):
            with state.FOTO_GTFSRT_COND:
                foto = state.FOTO_GTFSRT.get(clave)
                if (foto is None
                        or cacheada["timestamp"] > foto["timestamp"]):
                    state.FOTO_GTFSRT[clave] = {
                        "timestamp": cacheada["timestamp"],
                        "epoch": time.time() - max(
                            0.0, time.monotonic() - cacheada["timestamp"]),
                        "content": cacheada["content"],
                        # No perder el origen: si la caché vino de
                        # un empuje, adoptar sin origen relanzaba
                        # la descarga directa que se cuelga.
                        "origen": (foto or {}).get("origen")
                        or cacheada.get("origen") or "descarga",
                    }
        with state.FOTO_GTFSRT_COND:
            foto = state.FOTO_GTFSRT.get(clave)
            antiguedad = (
                time.monotonic() - foto["timestamp"]
                if foto is not None else None)
            if foto is not None and antiguedad <= ANTIGUEDAD_MAX_FOTO_SEGUNDOS:
                contenido = foto["content"]
            else:
                contenido = None
        if contenido is not None:
            if antiguedad > ttl_segundos and not (
                    foto.get("origen") == "empuje"
                    and antiguedad < 180):
                _lanzar_refresco(clave, url, familia, ttl_segundos,
                                 headers, timeout, origen_usuario=True)
            return SimpleNamespace(
                status_code=200, content=contenido,
                antiguedad_segundos=antiguedad)
        _lanzar_refresco(clave, url, familia, ttl_segundos, headers,
                         timeout, origen_usuario=True)
        restante = limite - time.monotonic()
        if restante <= 0:
            return SimpleNamespace(
                status_code=0, content=b"",
                antiguedad_segundos=antiguedad)
        # En backoff sin foto: no tiene sentido esperar en frío
        # más que el propio backoff; error ya y que el frontend
        # reintente cuando toque, sin martillear la fuente.
        en_backoff = backoff_restante_segundos(clave)
        respaldo = url_proxy_respaldo(url)
        if respaldo and backoff_restante_segundos(
                (familia, respaldo)) <= 0:
            en_backoff = 0
        if en_backoff > restante:
            return SimpleNamespace(
                status_code=0, content=b"",
                antiguedad_segundos=antiguedad,
                backoff_segundos=en_backoff)
        with state.FOTO_GTFSRT_COND:
            state.FOTO_GTFSRT_COND.wait(timeout=min(restante, 0.5))


def obtener_respuesta_cacheada(url, familia, ttl_segundos, headers,
                               timeout, permitir_obsoleta=False,
                               espera_frio=2.5):
    """
    Reutiliza el feed durante su TTL sin bloquear las descargas de otras URLs.

    La sección global protege solo el diccionario; cada feed tiene su propio
    lock para evitar descargas duplicadas concurrentes del mismo proveedor.

    Con ``permitir_obsoleta`` (rutas de usuario: vehículos, llegadas,
    recorrido T05 hoy) se descarga BAJO DEMANDA como en la v1: se
    sirve la última foto buena con caché corta (TTL de 15 s en los
    llamantes) y solo si caducó se refresca en segundo plano, una
    sola descarga a la vez en todo el proceso, esperando en frío
    hasta ``espera_frio`` a la primera descarga. Sin
    ``permitir_obsoleta`` (registrador, cada 60 s como mucho) se
    descarga fresco con el lock del feed. Si la fuente falló o se
    colgó, hay backoff creciente (1, 2, 5, 10 min) en ambos
    caminos: no se martillea GMV.
    """
    clave = (familia, url)
    if permitir_obsoleta:
        return _obtener_foto_feed(clave, url, familia, ttl_segundos,
                                  headers, timeout, espera_frio)
    # Foto empujada reciente: no descargar directo (se cuelga
    # desde Render) mientras el empuje externo siga llegando.
    with state.FOTO_GTFSRT_COND:
        foto = state.FOTO_GTFSRT.get(clave)
        if foto and foto.get("origen") == "empuje" \
                and foto.get("content") \
                and time.monotonic() - foto["timestamp"] < 180:
            return SimpleNamespace(
                status_code=200, content=foto["content"],
                antiguedad_segundos=time.monotonic()
                - foto["timestamp"])

    # En backoff no se descarga: se devuelve el error cacheado (o
    # error vacío) hasta que toque reintentar.
    en_backoff = backoff_restante_segundos(clave)
    if en_backoff > 0:
        with state.CACHE_GTFSRT_LOCK:
            cacheada = state.CACHE_RESPUESTAS_GTFSRT.get(clave)
        if cacheada and cacheada.get("status_code") == 200 \
                and cacheada.get("content") \
                and time.monotonic() - cacheada["timestamp"] \
                < cacheada.get("ttl", ttl_segundos):
            return SimpleNamespace(
                status_code=200, content=cacheada["content"],
                backoff_segundos=en_backoff)
        respaldo = url_proxy_respaldo(url)
        if respaldo and backoff_restante_segundos(
                (familia, respaldo)) <= 0:
            return _descargar_y_cachear(
                clave, respaldo, familia, ttl_segundos, headers,
                timeout, es_respaldo=True)
        return SimpleNamespace(
            status_code=0, content=b"", backoff_segundos=en_backoff)

    with state.CACHE_GTFSRT_LOCK:
        ahora_monotonic = time.monotonic()
        cacheada = state.CACHE_RESPUESTAS_GTFSRT.get(clave)
        if cacheada and ahora_monotonic - cacheada["timestamp"] < cacheada.get("ttl", ttl_segundos):
            return SimpleNamespace(
                status_code=cacheada["status_code"],
                content=cacheada["content"]
            )
        lock_feed = state.CACHE_GTFSRT_LOCKS.setdefault(clave, threading.Lock())

    with lock_feed:
        with state.CACHE_GTFSRT_LOCK:
            ahora_monotonic = time.monotonic()
            cacheada = state.CACHE_RESPUESTAS_GTFSRT.get(clave)
            if cacheada and ahora_monotonic - cacheada["timestamp"] < cacheada.get("ttl", ttl_segundos):
                return SimpleNamespace(
                    status_code=cacheada["status_code"],
                    content=cacheada["content"]
                )
            state.CACHE_GTFSRT_DESCARGANDO.add(clave)
        try:
            return _descargar_y_cachear(clave, url, familia,
                                        ttl_segundos, headers, timeout)
        finally:
            with state.CACHE_GTFSRT_LOCK:
                state.CACHE_GTFSRT_DESCARGANDO.discard(clave)
            with state.FOTO_GTFSRT_COND:
                state.FOTO_GTFSRT_COND.notify_all()


def validar_coordenadas(lat, lon):
    """Devuelve (lat, lon) si son coordenadas geográficas válidas; si no, None."""
    if lat is None or lon is None:
        return None
    try:
        lat = float(lat)
        lon = float(lon)
    except (TypeError, ValueError, OverflowError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return lat, lon


def resolver_destino_y_parada(concesion_key, route_id, direction_id, stop_sequence, stop_id=None, trip_id=None):
    """Destino y nombre de parada de cualquier concesión.

    Antes solo la T05 tenía destinos escritos a mano
    (config.CONCESIONES); ahora salen del dataset de cada
    concesión vía identidad.destino_y_parada, así una concesión
    nueva en el feed trae su destino real sin tocar código.
    ``trip_id`` es el interno (ya identificado); si es el del feed
    y casa con un viaje conocido, también vale.
    """
    from . import identidad as _identidad

    trip_interno = trip_id
    if trip_id:
        identidad = _identidad.identificar(
            route_id, trip_id, direction_id)
        if identidad is not None:
            trip_interno = identidad.get("trip_id_interno") or trip_id
            concesion_key = identidad.get("concesion") or concesion_key
            route_id = identidad.get("route_id") or route_id
    return _identidad.destino_y_parada(
        concesion_key, route_id, direction_id, stop_sequence,
        stop_id, trip_interno)


def leer_campo_protobuf_opcional(mensaje, nombre):
    """Lee un campo opcional sin confundir su valor predeterminado con un dato publicado."""
    if mensaje is None or not hasattr(mensaje, nombre):
        return None

    comprobar_presencia = getattr(mensaje, "HasField", None)
    if callable(comprobar_presencia):
        try:
            if not comprobar_presencia(nombre):
                return None
        except (TypeError, ValueError):
            # Algunos mensajes/esquemas no permiten consultar presencia escalar.
            pass

    return getattr(mensaje, nombre, None)


def convertir_velocidad_kmh(velocidad_mps):
    """Convierte m/s de GTFS-RT a km/h; mantiene 0 como velocidad válida."""
    try:
        velocidad = float(velocidad_mps)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(velocidad) or velocidad < 0:
        return None
    return round(velocidad * 3.6, 1)


def procesar_ocupacion(raw_status, raw_percentage=None):
    """Traduce OccupancyStatus y, si existe, añade el porcentaje publicado."""
    status_str = str(raw_status).strip().upper() if raw_status is not None else ""
    enum_map = {
        '0': 'EMPTY',
        '1': 'MANY_SEATS_AVAILABLE',
        '2': 'FEW_SEATS_AVAILABLE',
        '3': 'STANDING_ROOM_ONLY',
        '4': 'CRUSHED_STANDING_ROOM_ONLY',
        '5': 'FULL',
        '6': 'NOT_ACCEPTING_PASSENGERS',
        '7': 'NO_DATA_AVAILABLE',
        '8': 'NOT_BOARDABLE'
    }
    clave = enum_map.get(status_str, status_str)
    texto, color = config.TRADUCCION_OCUPACION.get(clave, ('Sin datos', 'gray'))

    porcentaje = None
    if raw_percentage is not None:
        try:
            valor = float(raw_percentage)
            if math.isfinite(valor) and 0 <= valor <= 100:
                porcentaje = valor
        except (TypeError, ValueError, OverflowError):
            pass

    if porcentaje is not None:
        porcentaje_texto = f"{porcentaje:g}%"
        if clave == 'NO_DATA_AVAILABLE' or clave not in config.TRADUCCION_OCUPACION:
            texto = f"{porcentaje_texto} de ocupación"
        else:
            texto = f"{texto} ({porcentaje_texto})"

    return texto, color


def obtener_fecha_servicio_trip_descriptor(viaje):
    """Lee TripDescriptor.start_date, si el feed la proporciona."""
    if not viaje or not viaje.HasField("start_date") or not viaje.start_date:
        return None
    try:
        return datetime.strptime(str(viaje.start_date), "%Y%m%d").date()
    except (TypeError, ValueError):
        return None


def obtener_instante_programado_trip_gtfs(
    horario,
    trip_id,
    stop_id,
    tipo_evento="arrival",
    timestamp_referencia=None,
    fecha_servicio=None,
    ahora=None,
    delay_referencia=0,
):
    """
    Busca la hora oficial de una parada del viaje y la devuelve como timestamp POSIX.

    Usa start_date cuando existe; si falta, contrasta los días de servicio próximos.
    También contempla horas GTFS superiores a 24:00 y excepciones de calendario.
    """
    trip_id = str(trip_id or "")
    stop_id = str(stop_id or "")
    if not trip_id or not stop_id:
        return None

    registros = [
        registro for registro in horario.get("stop_times", [])
        if str(registro.get("trip_id") or "") == trip_id
        and str(registro.get("stop_id") or "") == stop_id
    ]
    if not registros:
        return None

    if fecha_servicio is not None:
        fechas_candidatas = [fecha_servicio]
    else:
        referencia = timestamp_referencia
        if referencia is None:
            referencia = ahora if ahora is not None else time.time()
        fecha_referencia = datetime.fromtimestamp(
            float(referencia), config.ZONA_HORARIA
        ).date()
        fechas_candidatas = [
            fecha_referencia + timedelta(days=desplazamiento)
            for desplazamiento in (-2, -1, 0, 1)
        ]

    ahora_timestamp = float(ahora if ahora is not None else time.time())
    mejor_instante = None
    mejor_puntuacion = None

    for registro in registros:
        clave_hora = (
            "departure_time" if tipo_evento == "departure" else "arrival_time"
        )
        hora_gtfs = registro.get(clave_hora) or registro.get(
            "arrival_time" if clave_hora == "departure_time" else "departure_time"
        )
        segundos = horarios.segundos_horario_gtfs(hora_gtfs)
        if segundos is None:
            continue

        service_id = str(registro.get("service_id") or "")
        for fecha in fechas_candidatas:
            if service_id and not horarios.servicio_activo_gtfs(
                service_id, fecha, horario
            ):
                continue

            instante_programado = datetime.combine(
                fecha, datetime.min.time(), tzinfo=config.ZONA_HORARIA
            ) + timedelta(seconds=segundos)
            timestamp_programado = instante_programado.timestamp()

            if timestamp_referencia is not None:
                puntuacion = abs(timestamp_programado - float(timestamp_referencia))
            else:
                timestamp_estimado = timestamp_programado + float(
                    delay_referencia or 0
                )
                if ahora_timestamp - 120 <= timestamp_estimado <= ahora_timestamp + 12 * 3600:
                    puntuacion = max(0, timestamp_estimado - ahora_timestamp)
                else:
                    puntuacion = abs(timestamp_estimado - ahora_timestamp) + 1_000_000_000

            if mejor_puntuacion is None or puntuacion < mejor_puntuacion:
                mejor_puntuacion = puntuacion
                mejor_instante = timestamp_programado

    return mejor_instante


def resolver_evento_horario_gtfs(
    horario,
    trip_id,
    stop_id,
    tipo_evento="arrival",
    timestamp_evento=None,
    delay_evento=None,
    fecha_servicio=None,
    ahora=None,
):
    """
    Resuelve la predicción GTFS-RT como (timestamp estimado, desviación en segundos).

    Cuando el feed publica una hora absoluta, la compara con el GTFS estático.
    Cuando solo publica delay, reconstruye la hora estimada desde el horario oficial.
    """
    timestamp_evento = (
        int(timestamp_evento) if timestamp_evento is not None else None
    )
    delay_evento = int(delay_evento) if delay_evento is not None else None

    instante_programado = obtener_instante_programado_trip_gtfs(
        horario,
        trip_id,
        stop_id,
        tipo_evento=tipo_evento,
        timestamp_referencia=timestamp_evento,
        fecha_servicio=fecha_servicio,
        ahora=ahora,
        delay_referencia=delay_evento or 0,
    )

    if timestamp_evento is not None:
        if instante_programado is not None:
            retraso = int(round(timestamp_evento - instante_programado))
        else:
            # Si no se puede emparejar el horario, solo se conserva un delay
            # explícito del mismo StopTimeEvent; nunca se inventa puntualidad.
            retraso = delay_evento
        return timestamp_evento, retraso

    if delay_evento is not None and instante_programado is not None:
        return int(round(instante_programado + delay_evento)), delay_evento

    return None, delay_evento


def formatear_retraso_gtfs(delay_segundos):
    """Expresa una desviación GTFS-RT firmada; None significa que no hay datos."""
    if delay_segundos is None:
        return "Sin datos"

    try:
        delay = float(delay_segundos)
    except (TypeError, ValueError, OverflowError):
        return "Sin datos"
    if not math.isfinite(delay):
        return "Sin datos"
    # Criterio de Daniel (2026-12-19): en hora hasta 2 min antes/después.
    if abs(delay) <= 120:
        return "En hora"

    minutos = round(abs(delay) / 60.0, 1)
    minutos_texto = str(int(minutos)) if minutos.is_integer() else str(minutos)
    if delay > 0:
        return f"+{minutos_texto} min retraso"
    return f"-{minutos_texto} min adelanto"
