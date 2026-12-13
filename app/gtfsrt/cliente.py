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


def _descargar_y_cachear(clave, url, familia, ttl_segundos, headers,
                         timeout):
    """Descarga un feed y lo deja en caché. Llamar con el lock del
    feed tomado (o desde el hilo de refresco, que lo toma)."""
    try:
        respuesta = state.session.get(url, headers=headers, timeout=timeout)
        resultado = SimpleNamespace(
            status_code=respuesta.status_code,
            content=respuesta.content
        )
    except requests.RequestException as exc:
        print(f"[GTFS-RT {familia.upper()} ERROR {url}]: {exc}")
        resultado = SimpleNamespace(status_code=0, content=b"")

    if resultado.status_code == 200 and _es_html(resultado.content):
        # No es un feed: error con caché negativa corta para no
        # volver a descargar HTML en bucle, pero sin dejar el feed
        # muerto 10 minutos si la fuente se recupera o fue un
        # error transitorio de la fuente buena.
        resultado = SimpleNamespace(status_code=0, content=b"")
        ttl_cache = 60
    elif resultado.status_code == 200 and resultado.content:
        ttl_cache = ttl_segundos
    else:
        # Los errores se conservan unos segundos para que muchas
        # consultas simultáneas no repitan el mismo timeout.
        ttl_cache = min(max(int(ttl_segundos), 1), 3)
    with state.CACHE_GTFSRT_LOCK:
        state.CACHE_RESPUESTAS_GTFSRT[clave] = {
            "timestamp": time.monotonic(),
            "ttl": ttl_cache,
            "status_code": resultado.status_code,
            "content": resultado.content
        }
    return resultado


def _refrescar_en_segundo_plano(clave, url, familia, ttl_segundos,
                                headers, timeout, lock_feed):
    try:
        with lock_feed:
            with state.CACHE_GTFSRT_LOCK:
                state.CACHE_GTFSRT_DESCARGANDO.add(clave)
            try:
                _descargar_y_cachear(clave, url, familia, ttl_segundos,
                                     headers, timeout)
            finally:
                with state.CACHE_GTFSRT_LOCK:
                    state.CACHE_GTFSRT_DESCARGANDO.discard(clave)
    except Exception:
        pass
    finally:
        with state.CACHE_GTFSRT_LOCK:
            state.CACHE_GTFSRT_REFRESCANDO.discard(clave)


def obtener_respuesta_cacheada(url, familia, ttl_segundos, headers,
                               timeout, permitir_obsoleta=False):
    """
    Reutiliza el feed durante su TTL sin bloquear las descargas de otras URLs.

    La sección global protege solo el diccionario; cada feed tiene su propio
    lock para evitar descargas duplicadas concurrentes del mismo proveedor.

    Con ``permitir_obsoleta`` (rutas de usuario: vehículos, llegadas,
    recorrido T05 hoy) una respuesta caducada se devuelve al instante
    y se refresca en segundo plano: antes la petición esperaba el
    lock del feed mientras el hilo registrador descargaba (hasta
    8 s por URL, en serie), y en Render eso era el «no se pudo
    cargar» por timeout. El registrador sigue pidiendo fresco.
    """
    clave = (familia, url)
    esperar_descarga = False

    with state.CACHE_GTFSRT_LOCK:
        ahora_monotonic = time.monotonic()
        cacheada = state.CACHE_RESPUESTAS_GTFSRT.get(clave)
        if cacheada and ahora_monotonic - cacheada["timestamp"] < cacheada.get("ttl", ttl_segundos):
            return SimpleNamespace(
                status_code=cacheada["status_code"],
                content=cacheada["content"]
            )
        lock_feed = state.CACHE_GTFSRT_LOCKS.setdefault(clave, threading.Lock())
        if permitir_obsoleta and clave in state.CACHE_GTFSRT_DESCARGANDO:
            # Otro hilo (registrador o una petición anterior) ya
            # está descargando este feed: no esperar su lock.
            if cacheada is not None:
                return SimpleNamespace(
                    status_code=cacheada["status_code"],
                    content=cacheada["content"])
            # Sin nada cacheado todavía (arranque en frío): devolver
            # error al instante dejaba la v2 sin autobuses aunque el
            # feed respondiera (2026-12-13, coche 13443 visible en
            # v1 y no en v2). Esperar fuera del lock global a que la
            # descarga en curso deje la respuesta en caché.
            esperar_descarga = True
        if permitir_obsoleta and cacheada is not None:
            if clave not in state.CACHE_GTFSRT_REFRESCANDO:
                state.CACHE_GTFSRT_REFRESCANDO.add(clave)
                threading.Thread(
                    target=_refrescar_en_segundo_plano,
                    args=(clave, url, familia, ttl_segundos, headers,
                          timeout, lock_feed),
                    name="gtfsrt-refresco",
                    daemon=True,
                ).start()
            return SimpleNamespace(
                status_code=cacheada["status_code"],
                content=cacheada["content"]
            )

    if esperar_descarga:
        limite = time.monotonic() + 2.5
        while time.monotonic() < limite:
            time.sleep(0.1)
            with state.CACHE_GTFSRT_LOCK:
                cacheada = state.CACHE_RESPUESTAS_GTFSRT.get(clave)
                if cacheada is not None:
                    return SimpleNamespace(
                        status_code=cacheada["status_code"],
                        content=cacheada["content"])
                if clave not in state.CACHE_GTFSRT_DESCARGANDO:
                    break
        return SimpleNamespace(status_code=0, content=b"")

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
    """
    Busca de forma dinámica la línea dentro de la concesión activa.
    """
    r_id = str(route_id).lower() if route_id else ""
    # Sin direction_id fiable no se asume un sentido: antes caía por
    # defecto a dir_1, que podía ser el sentido contrario sin que nada
    # lo detectara. El destino queda como "En trayecto" y el llamador
    # decide el fallback.
    dir_key = (
        f"dir_{direction_id}"
        if direction_id in [0, 1, "0", "1"]
        else None
    )

    destino = "En trayecto"
    paradas = []

    concesion_data = config.CONCESIONES.get(concesion_key, {})

    # Buscar coincidencia exacta o por subcadena del ID de ruta
    for rid, info in concesion_data.items():
        if rid.lower() in r_id or r_id in rid.lower():
            if dir_key and dir_key in info:
                destino = info[dir_key]["destino"]
                paradas = info[dir_key]["paradas"]
            break

    # Resolver con el índice estático de la concesión correspondiente.
    lookup = state.obtener_dataset_gtfs(concesion_key)["lookup"]
    nombre_parada = None
    if stop_id:
        nombre_parada = lookup.get("stops", {}).get(str(stop_id))
    if not nombre_parada and trip_id and stop_sequence is not None:
        stop_id_estatico = lookup.get("trips", {}).get(str(trip_id), {}).get(str(int(stop_sequence)))
        if stop_id_estatico:
            nombre_parada = lookup.get("stops", {}).get(str(stop_id_estatico))
    if not nombre_parada:
        nombre_parada = "Parada sin identificar"

    return destino, nombre_parada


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
    if abs(delay) < 30:
        return "En hora"

    minutos = round(abs(delay) / 60.0, 1)
    minutos_texto = str(int(minutos)) if minutos.is_integer() else str(minutos)
    if delay > 0:
        return f"+{minutos_texto} min retraso"
    return f"-{minutos_texto} min adelanto"
