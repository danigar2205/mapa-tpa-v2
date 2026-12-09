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


def _renovar_bloqueo_avanza_redis():
    """Renueva el alquiler del bloqueo solo si esta exploración sigue siendo dueña."""
    token = state.AVANZA_REDIS_ACTIVE_LOCK_TOKEN
    if state.AVANZA_REDIS_CLIENT is None or not token:
        return
    script = (
        "if redis.call('get', KEYS[1]) == ARGV[1] "
        "then return redis.call('expire', KEYS[1], ARGV[2]) "
        "else return 0 end"
    )
    try:
        state.AVANZA_REDIS_CLIENT.eval(
            script, 1, config.AVANZA_REDIS_LOCK_KEY, token, config.AVANZA_REDIS_LOCK_TTL
        )
    except Exception as exc:
        print(f"[AVANZA URBANOS] No se pudo renovar el bloqueo Redis: {exc}")


def _leer_json_avanza(path):
    try:
        with open(path, "r", encoding="utf-8") as fichero:
            valor = json.load(fichero)
        return valor
    except (OSError, ValueError, TypeError):
        return None


def _escribir_json_avanza_atomico(path, valor):
    directorio = os.path.dirname(path) or "."
    os.makedirs(directorio, exist_ok=True)
    temporal = path + f".{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(temporal, "w", encoding="utf-8") as fichero:
            json.dump(valor, fichero, ensure_ascii=False, separators=(",", ":"))
        os.replace(temporal, path)
    finally:
        try:
            if os.path.exists(temporal):
                os.remove(temporal)
        except OSError:
            pass


def _leer_avanza_estado_compartido(incluir_catalogo=True):
    """Lee estado/caché pequeños; carga el catálogo solo cuando es necesario."""
    if state.AVANZA_REDIS_CLIENT is not None:
        try:
            pipeline = state.AVANZA_REDIS_CLIENT.pipeline(transaction=False)
            pipeline.get(config.AVANZA_REDIS_STATE_DATA_KEY)
            pipeline.get(config.AVANZA_REDIS_CACHE_DATA_KEY)
            if incluir_catalogo:
                pipeline.get(config.AVANZA_REDIS_CATALOG_DATA_KEY)
            if not state.AVANZA_REDIS_MIGRATED:
                pipeline.get(config.AVANZA_REDIS_STATE_KEY)
            raws = pipeline.execute()
            cursor = 0

            def decodificar(raw):
                if not raw:
                    return None
                try:
                    return json.loads(raw)
                except (TypeError, ValueError):
                    return None

            estado_nuevo = decodificar(raws[cursor]); cursor += 1
            cache_nueva = decodificar(raws[cursor]); cursor += 1
            catalogo_nuevo = None
            if incluir_catalogo:
                catalogo_nuevo = decodificar(raws[cursor]); cursor += 1
            legacy = {}
            if not state.AVANZA_REDIS_MIGRATED:
                legacy = decodificar(raws[cursor]) or {}
            legacy = legacy if isinstance(legacy, dict) else {}
            resultado = {
                "state": estado_nuevo if isinstance(estado_nuevo, dict) else legacy.get("state", {}),
                "cache": cache_nueva if isinstance(cache_nueva, dict) else legacy.get("cache", {}),
            }
            if incluir_catalogo:
                resultado["catalogo"] = (
                    catalogo_nuevo if isinstance(catalogo_nuevo, dict)
                    else legacy.get("catalogo", {})
                )
            return resultado
        except Exception as exc:
            print(f"[AVANZA URBANOS] No se pudo leer el estado Redis: {exc}")
            return {}

    legacy = _leer_json_avanza(config.AVANZA_SHARED_STATE_PATH)
    legacy = legacy if isinstance(legacy, dict) else {}
    hay_ficheros_separados = any(os.path.exists(path) for path in (
        config.AVANZA_SHARED_STATE_DATA_PATH,
        config.AVANZA_SHARED_CACHE_DATA_PATH,
        config.AVANZA_SHARED_CATALOG_DATA_PATH,
    ))
    if not hay_ficheros_separados:
        if not incluir_catalogo:
            legacy.pop("catalogo", None)
        return legacy

    estado = _leer_json_avanza(config.AVANZA_SHARED_STATE_DATA_PATH)
    cache = _leer_json_avanza(config.AVANZA_SHARED_CACHE_DATA_PATH)
    resultado = {
        "state": estado if isinstance(estado, dict) else legacy.get("state", {}),
        "cache": cache if isinstance(cache, dict) else legacy.get("cache", {}),
    }
    if incluir_catalogo:
        catalogo = _leer_json_avanza(config.AVANZA_SHARED_CATALOG_DATA_PATH)
        resultado["catalogo"] = (
            catalogo if isinstance(catalogo, dict) else legacy.get("catalogo", {})
        )
    return resultado


def _cache_avanza_sin_catalogo(cache):
    """Guarda solo flota y contadores; catálogos y listas largas viven aparte."""
    if not isinstance(cache, dict):
        return cache
    resultado = dict(cache)
    datos = resultado.get("data")
    if isinstance(datos, dict):
        datos_limpios = dict(datos)
        datos_limpios.pop("_postes_red", None)
        paradas_consultadas = datos_limpios.pop("paradas_consultadas", None)
        if isinstance(paradas_consultadas, list):
            datos_limpios["paradas_consultadas_count"] = len(paradas_consultadas)
        resultado["data"] = datos_limpios
    return resultado


def _preservar_solicitud_nuevo_barrido(estado, estado_compartido):
    """
    Evita que un worker antiguo borre una solicitud de reinicio publicada
    mientras ese mismo scan_id sigue escribiendo checkpoints.
    """
    resultado = dict(estado) if isinstance(estado, dict) else {}
    if not isinstance(estado_compartido, dict):
        return resultado
    if not estado_compartido.get("nuevo_barrido_solicitado"):
        return resultado

    scan_id_actual = str(resultado.get("scan_id") or "")
    scan_id_compartido = str(estado_compartido.get("scan_id") or "")
    if not scan_id_actual or scan_id_actual != scan_id_compartido:
        return resultado

    resultado["nuevo_barrido_solicitado"] = True
    try:
        resultado["nuevo_barrido_solicitado_epoch"] = max(
            float(resultado.get("nuevo_barrido_solicitado_epoch") or 0),
            float(estado_compartido.get("nuevo_barrido_solicitado_epoch") or 0),
        )
    except (TypeError, ValueError):
        resultado["nuevo_barrido_solicitado_epoch"] = (
            estado_compartido.get("nuevo_barrido_solicitado_epoch")
        )
    return resultado


def _guardar_avanza_estado_compartido(estado=None, cache=None, actualizar_cache=False, catalogo=None):
    """
    Actualiza solo el fichero o clave que ha cambiado. La flota y el catálogo
    ya no se vuelven a serializar en cada latido del seguimiento.
    """

    with state.AVANZA_SHARED_WRITE_LOCK:
        cache_guardada = (
            _cache_avanza_sin_catalogo(cache) if actualizar_cache else None
        )
        if estado is not None:
            estado = dict(estado)
            try:
                estado_compartido_actual = (
                    _leer_avanza_estado_compartido(incluir_catalogo=False).get("state") or {}
                )
                estado = _preservar_solicitud_nuevo_barrido(
                    estado, estado_compartido_actual
                )
            except Exception as exc:
                print(f"[AVANZA URBANOS] No se pudo comprobar el reinicio pendiente: {exc}")

        if state.AVANZA_REDIS_CLIENT is not None:
            try:
                pipeline = state.AVANZA_REDIS_CLIENT.pipeline(transaction=False)
                if not state.AVANZA_REDIS_MIGRATED:
                    contenido = _leer_avanza_estado_compartido()
                    if estado is not None:
                        contenido["state"] = estado
                    if actualizar_cache:
                        contenido["cache"] = cache_guardada
                    if catalogo is not None:
                        contenido["catalogo"] = catalogo
                    contenido["cache"] = _cache_avanza_sin_catalogo(
                        contenido.get("cache")
                    )

                    valores = (
                        (config.AVANZA_REDIS_STATE_DATA_KEY, contenido.get("state")),
                        (config.AVANZA_REDIS_CACHE_DATA_KEY, contenido.get("cache")),
                        (config.AVANZA_REDIS_CATALOG_DATA_KEY, contenido.get("catalogo")),
                    )
                    for clave, valor in valores:
                        if valor is None:
                            pipeline.delete(clave)
                        else:
                            pipeline.set(
                                clave,
                                json.dumps(valor, ensure_ascii=False, separators=(",", ":")),
                                ex=172800,
                            )
                    pipeline.delete(config.AVANZA_REDIS_STATE_KEY)
                    pipeline.execute()
                    state.AVANZA_REDIS_MIGRATED = True
                else:
                    if estado is not None:
                        pipeline.set(
                            config.AVANZA_REDIS_STATE_DATA_KEY,
                            json.dumps(estado, ensure_ascii=False, separators=(",", ":")),
                            ex=172800,
                        )
                    if actualizar_cache:
                        pipeline.set(
                            config.AVANZA_REDIS_CACHE_DATA_KEY,
                            json.dumps(cache_guardada, ensure_ascii=False, separators=(",", ":")),
                            ex=172800,
                        )
                    if catalogo is not None:
                        pipeline.set(
                            config.AVANZA_REDIS_CATALOG_DATA_KEY,
                            json.dumps(catalogo, ensure_ascii=False, separators=(",", ":")),
                            ex=172800,
                        )
                    pipeline.execute()
                _renovar_bloqueo_avanza_redis()
                return
            except Exception as exc:
                print(f"[AVANZA URBANOS] No se pudo guardar el estado Redis: {exc}")
                return

        if not state.AVANZA_SHARED_FILES_MIGRATED:
            contenido = _leer_avanza_estado_compartido()
            if estado is not None:
                contenido["state"] = estado
            if actualizar_cache:
                contenido["cache"] = cache_guardada
            if catalogo is not None:
                contenido["catalogo"] = catalogo
            contenido["cache"] = _cache_avanza_sin_catalogo(
                contenido.get("cache")
            )
            valores = (
                ("state", config.AVANZA_SHARED_STATE_DATA_PATH),
                ("cache", config.AVANZA_SHARED_CACHE_DATA_PATH),
                ("catalogo", config.AVANZA_SHARED_CATALOG_DATA_PATH),
            )
            for clave, ruta in valores:
                valor = contenido.get(clave)
                if valor is not None:
                    _escribir_json_avanza_atomico(ruta, valor)
            try:
                os.remove(config.AVANZA_SHARED_STATE_PATH)
            except OSError:
                pass
            state.AVANZA_SHARED_FILES_MIGRATED = True
        else:
            if estado is not None:
                _escribir_json_avanza_atomico(config.AVANZA_SHARED_STATE_DATA_PATH, estado)
            if actualizar_cache:
                _escribir_json_avanza_atomico(
                    config.AVANZA_SHARED_CACHE_DATA_PATH, cache_guardada
                )
            if catalogo is not None:
                _escribir_json_avanza_atomico(
                    config.AVANZA_SHARED_CATALOG_DATA_PATH, catalogo
                )


def _sincronizar_avanza_estado_compartido():
    """Actualiza las copias locales desde el estado publicado por el worker activo."""
    contenido = _leer_avanza_estado_compartido(incluir_catalogo=False)
    estado = contenido.get("state")
    cache = contenido.get("cache")
    with state.AVANZA_URBANOS_LOCK:
        if isinstance(estado, dict):
            state.AVANZA_URBANOS_STATE.update(estado)
        if isinstance(cache, dict):
            datos_cache = cache.get("data")
            timestamp_cache = cache.get("timestamp")
            if isinstance(datos_cache, dict) and isinstance(timestamp_cache, (int, float)):
                state.AVANZA_URBANOS_CACHE.update({
                    "data": datos_cache,
                    "timestamp": float(timestamp_cache),
                })
        return (
            dict(state.AVANZA_URBANOS_CACHE.get("data") or {}),
            dict(state.AVANZA_URBANOS_STATE),
            float(state.AVANZA_URBANOS_CACHE.get("timestamp") or 0.0),
        )


def _adquirir_bloqueo_avanza_compartido():
    """
    Bloqueo distribuido en Redis si está configurado; en caso contrario, usa
    flock para coordinar los procesos de una misma instancia Render.
    """
    if state.AVANZA_REDIS_CLIENT is not None:
        token = str(uuid.uuid4())
        try:
            adquirido = state.AVANZA_REDIS_CLIENT.set(
                config.AVANZA_REDIS_LOCK_KEY,
                token,
                nx=True,
                ex=config.AVANZA_REDIS_LOCK_TTL,
            )
            return {"tipo": "redis", "token": token} if adquirido else None
        except Exception as exc:
            print(f"[AVANZA URBANOS] No se pudo adquirir el bloqueo Redis: {exc}")
            return None

    directorio = os.path.dirname(config.AVANZA_SHARED_LOCK_PATH) or "."
    os.makedirs(directorio, exist_ok=True)
    descriptor = os.open(config.AVANZA_SHARED_LOCK_PATH, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return descriptor
    except BlockingIOError:
        os.close(descriptor)
        return None
    except Exception:
        os.close(descriptor)
        raise


def _liberar_bloqueo_avanza_compartido(descriptor):

    if descriptor is None:
        return
    if isinstance(descriptor, dict) and descriptor.get("tipo") == "redis":
        token = descriptor.get("token")
        script = (
            "if redis.call('get', KEYS[1]) == ARGV[1] "
            "then return redis.call('del', KEYS[1]) "
            "else return 0 end"
        )
        try:
            if state.AVANZA_REDIS_CLIENT is not None and token:
                state.AVANZA_REDIS_CLIENT.eval(script, 1, config.AVANZA_REDIS_LOCK_KEY, token)
        except Exception as exc:
            print(f"[AVANZA URBANOS] No se pudo liberar el bloqueo Redis: {exc}")
        if state.AVANZA_REDIS_ACTIVE_LOCK_TOKEN == token:
            state.AVANZA_REDIS_ACTIVE_LOCK_TOKEN = None
        return
    try:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        os.close(descriptor)
    except OSError:
        pass


def _actualizar_estado_avanza(**cambios):
    with state.AVANZA_URBANOS_LOCK:
        state.AVANZA_URBANOS_STATE.update(cambios)
        estado = dict(state.AVANZA_URBANOS_STATE)
    try:
        _guardar_avanza_estado_compartido(estado=estado)
    except OSError as exc:
        print(f"[AVANZA URBANOS] No se pudo guardar el progreso compartido: {exc}")


def _catalogo_avanza_es_compatible(catalogo):
    """Evita reutilizar listas de paradas descubiertas con un parser anterior."""
    return (
        isinstance(catalogo, dict)
        and catalogo.get("version") == config.AVANZA_CATALOGO_VERSION
    )


def _cache_avanza_es_compatible(cache):
    """Solo reutiliza flotas guardadas por la versión actual del barrido."""
    return (
        isinstance(cache, dict)
        and str(cache.get("scan_version") or "") == str(config.AVANZA_SCAN_VERSION)
    )


def _buses_parciales_del_mismo_escaneo(estado_previo, reanudar_escaneo):
    """
    Recupera autobuses parciales únicamente al reanudar el mismo scan_id.
    Un barrido nuevo empieza siempre con un recuento vacío.
    """
    if not reanudar_escaneo or not isinstance(estado_previo, dict):
        return []
    buses = estado_previo.get("buses_parciales") or []
    return [
        dict(bus) for bus in buses
        if isinstance(bus, dict) and (bus.get("coche") or bus.get("id"))
    ]
