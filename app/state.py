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

from . import config as config
from .data import datasets as datasets


DATA_DIR = str(Path(__file__).resolve().parent.parent / "data")


GTFS_DATASETS = datasets.cargar_datasets_gtfs(DATA_DIR)


GTFS_T05_MAP = GTFS_DATASETS["T05"]["map"]       # Compatibilidad con herramientas existentes.


GTFS_T05_LOOKUP = GTFS_DATASETS["T05"]["lookup"]


GTFS_T05_SCHEDULE = GTFS_DATASETS["T05"]["schedule"]


T05_ROUTE_NAMES = {
    route_id: info.get("short_name", "T05")
    for route_id, info in GTFS_T05_MAP.get("routes", {}).items()
}


def obtener_dataset_gtfs(concesion):
    """Devuelve los datos GTFS de una concesión o estructuras vacías seguras."""
    codigo = str(concesion or "").upper()
    return GTFS_DATASETS.get(codigo, {
        "map": {"routes": {}, "shapes": {}, "stops": {}},
        "lookup": {"stops": {}, "trips": {}},
        "schedule": {"routes": {}, "services": {}, "exceptions": [], "stop_times": []},
        "has_map": False,
        "has_schedules": False,
        "has_realtime": False,
    })


# Sesión GTFS-RT con verificación TLS normal (verify=True por defecto).
# Se comprobó el 2026-12-09 con peticiones reales que ambos feeds
# (tpaits.gmv.com y sintram.consorciozaragoza.es) aceptan certificados
# válidos: GMV devuelve 200 y Sintram 200 con el User-Agent de la app.
# No hay adaptador permisivo ni verify=False en ningún sitio.
session = requests.Session()
# Pool pequeño y sin reintentos: una sola descarga a la vez en todo
# el proceso (lock global en cliente.py), así que un pool grande
# solo acumula conexiones/hilos abandonados de descargas colgadas.
try:
    from requests.adapters import HTTPAdapter

    _adaptador = HTTPAdapter(pool_connections=1, pool_maxsize=2,
                             max_retries=0)
    session.mount("https://", _adaptador)
    session.mount("http://", _adaptador)
except Exception:
    pass
# OJO: no poner trust_env=False. Reproducido en local el
# 2026-12-13: sin el proxy del entorno la conexión directa a
# GMV muere con SSLError WRONG_VERSION_NUMBER; la v1 descarga
# con trust_env por defecto y funciona en Render.

# Último error de descarga de cada feed (familia, url) ->
# {epoch, tipo, mensaje, status_code, duracion_segundos}. Lo
# expone /api/v2/estado para no diagnosticar a ciegas en Render:
# sin esto, un feed caído solo se veía como «sin datos».
ULTIMO_ERROR_GTFSRT = {}

# Descargas GTFS-RT en curso (familia, url) -> epoch de inicio. Si
# una descarga se cuelga en Render, /api/v2/estado enseña desde
# cuándo en vez de «sin datos» sin error (visto el 2026-12-13
# 16:20: hilo vivo, ultimo_tick null y ultimo_error vacío).
DESCARGA_GTFSRT_EN_CURSO = {}


# Caché compartida por las rutas Flask dentro de cada proceso Gunicorn.
# Evita descargar los mismos feeds por cada navegador y cada parada abierta.
CACHE_RESPUESTAS_GTFSRT = {}


CACHE_GTFSRT_LOCK = threading.Lock()


CACHE_GTFSRT_LOCKS = {}

# Feeds con un refresco en segundo plano en curso (stale-while-
# revalidate en cliente.obtener_respuesta_cacheada).
CACHE_GTFSRT_REFRESCANDO = set()
CACHE_GTFSRT_DESCARGANDO = set()

# Última foto BUENA de cada feed (familia, url) -> {timestamp
# (monotonic), epoch, content}. La alimenta quien descarga en
# segundo plano (el hilo registrador cada 60 s y los refrescos
# bajo demanda) y la
# sirven las rutas de usuario sin descargar en el camino de la
# petición. Un error de descarga nunca la borra: en vivo
# (2026-12-13 16:07) /api/v2/vehiculos devolvía 503 en ~4,5 s
# aunque el registrador sí descargaba el feed, porque en frío la
# petición descargaba TripUpdates en serie dentro de su presupuesto
# de 4 s y nunca llegaba a VehiclePositions.
FOTO_GTFSRT = {}
FOTO_GTFSRT_COND = threading.Condition()
# Último lanzamiento de refresco en segundo plano por feed, para no
# martillear la fuente si responde error al instante.
FOTO_GTFSRT_ULTIMO_INTENTO = {}


# Backoff por feed tras descargas fallidas/colgadas (familia, url) ->
# {fallos, hasta_monotonic, hasta_epoch}. En vivo 2026-12-13 tras
# ff4e56f: las descargas GMV se colgaban 34-52 s en Render mientras
# la v1 (descarga solo bajo demanda) tardaba 1,6 s en el mismo
# servicio: sondear cada 5 s sin parar probablemente hizo que GMV
# limitara/colgara la IP de salida de la v2. Con backoff creciente
# se deja de martillear y la fuente puede desbloquear.
BACKOFF_GTFSRT = {}

# Una sola descarga del feed a la vez en todo el proceso (como la
# v1, que descarga poco y en serie): registrador, refrescos en
# segundo plano y peticiones de usuario se serializan aquí.
DESCARGA_GTFSRT_GLOBAL_LOCK = threading.Lock()

# Presencia observada en el feed único de GMV, por familia:
# {familia: {epoch, concesiones: {codigo: entidades},
# sin_identificar: n, ejemplos_sin_identificar: [...]}}.
# La rellena quien parsea el feed completo (vehículos, llegadas,
# registro) identificando cada entidad contra las 15 concesiones;
# /api/v2/estado la expone para saber qué concesiones trae el feed
# ahora y cuántas entidades no casan con ningún viaje conocido
# (esas no se muestran con línea inventada). Sin descargar nada.
PRESENCIA_GTFSRT = {}
PRESENCIA_GTFSRT_LOCK = threading.Lock()

# Buzón privado de sugerencias y quejas. Las credenciales SMTP viven solo
# en variables de entorno del servidor (nunca se envían al navegador).
BUZON_ULTIMO_ENVIO = {}


BUZON_ULTIMO_ENVIO_LOCK = threading.Lock()


# Cuotas antispam por navegador (cookie aleatoria HttpOnly) y por IP.
# Ventana móvil de 24 horas: 2 envíos por navegador y 5 por IP.
BUZON_CUOTAS = {"dispositivo": {}, "ip": {}}


BUZON_CUOTAS_LOCK = threading.Lock()


AVANZA_URBANOS_CACHE = {"timestamp": 0.0, "data": None}


AVANZA_URBANOS_LOCK = threading.Lock()


AVANZA_URBAN_SCAN_LOCK = threading.Lock()


AVANZA_CATALOGO_POSTES_CACHE = {
    "version": 0,
    "timestamp": 0.0,
    "postes": [],
    "lineas": 0,
    "sentidos": 0,
    "errores": [],
}


AVANZA_URBANOS_STATE = {
    "escaneo_en_curso": False,
    "fase": "pendiente",
    "progreso": 0,
    "total_progreso": 0,
    "progreso_general": 0,
    "total_progreso_general": 0,
    "sentidos_consultados": 0,
    "total_sentidos": 0,
    "paradas_gps_completadas": 0,
    "paradas_gps_intentadas": 0,
    "paradas_gps_con_error": 0,
    "ultimo_error_gps": None,
    "coches_unicos_detectados": 0,
    "buses_parciales": [],
    "lineas_descubiertas": 0,
    "paradas_descubiertas": 0,
    "seguimiento_en_curso": False,
    "actualizado": None,
    "actualizado_epoch": None,
    "heartbeat_epoch": None,
    "ultimo_error": None,
    "inicio_escaneo": None,
    "fin_escaneo": None,
}


AVANZA_SHARED_FILES_MIGRATED = False


AVANZA_SHARED_WRITE_LOCK = threading.Lock()


AVANZA_REDIS_MIGRATED = False


AVANZA_REDIS_CLIENT = None


AVANZA_REDIS_ACTIVE_LOCK_TOKEN = None


if redis is not None and config.AVANZA_REDIS_URL:
    AVANZA_REDIS_CLIENT = redis.Redis.from_url(
        config.AVANZA_REDIS_URL,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
        health_check_interval=30,
    )


AVANZA_DESCUBRIMIENTO_LOCAL = threading.local()


AVANZA_GPS_THREAD_LOCAL = threading.local()


AVANZA_GPS_RATE_LOCK = threading.Lock()


AVANZA_GPS_NEXT_REQUEST_AT = 0.0
