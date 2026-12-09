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
from . import barrido as barrido
from . import estado as avanza_estado
from . import flota as flota
from . import gps as gps


def _trabajador_barrido_avanza(descriptor_bloqueo=None):
    try:
        resultado = flota.consultar_flota_avanza_urbana()
        timestamp_cache = time.time()
        with state.AVANZA_URBANOS_LOCK:
            state.AVANZA_URBANOS_CACHE.update({
                "timestamp": timestamp_cache,
                "data": resultado,
            })
            state.AVANZA_URBANOS_STATE.update({
                "escaneo_en_curso": False,
                "fase": "completado",
                "seguimiento_en_curso": True,
                "actualizado": resultado.get("actualizado"),
                "actualizado_epoch": resultado.get("actualizado_epoch"),
                "heartbeat_epoch": time.time(),
                "progreso": len(resultado["paradas_consultadas"]),
                "total_progreso": resultado["total_paradas"],
                "progreso_general": resultado["sentidos_consultados"] + len(resultado["paradas_consultadas"]),
                "total_progreso_general": resultado["sentidos_consultados"] + resultado["total_paradas"],
                "sentidos_consultados": resultado["sentidos_consultados"],
                "total_sentidos": resultado["sentidos_consultados"],
                "paradas_gps_completadas": len(resultado["paradas_consultadas"]),
                "coches_unicos_detectados": len(resultado["buses"]),
                "buses_parciales": [],
                "buses_gps_parciales": [],
                "postes_gps_completados": [],
                "paradas_gps_consultadas": [],
                "errores_gps_parciales": [],
                "recorridos_completados": [],
                "postes_catalogo_parcial": {},
                "errores_recorridos_parcial": [],
                "ultimo_error": None,
                "fin_escaneo": datetime.now(config.ZONA_HORARIA).isoformat(),
            })
            estado_final = dict(state.AVANZA_URBANOS_STATE)
        avanza_estado._guardar_avanza_estado_compartido(
            estado=estado_final,
            cache={"timestamp": timestamp_cache, "data": resultado},
            actualizar_cache=True,
        )
        flota._seguir_actualizando_flota_avanza(resultado, timestamp_cache)
        with state.AVANZA_URBANOS_LOCK:
            state.AVANZA_URBANOS_STATE.update({
                "seguimiento_en_curso": False,
                "actualizado": state.AVANZA_URBANOS_CACHE.get("data", {}).get("actualizado", resultado.get("actualizado")),
                "actualizado_epoch": state.AVANZA_URBANOS_CACHE.get("data", {}).get("actualizado_epoch", resultado.get("actualizado_epoch")),
                "heartbeat_epoch": time.time(),
            })
            estado_seguimiento_final = dict(state.AVANZA_URBANOS_STATE)
        avanza_estado._guardar_avanza_estado_compartido(estado=estado_seguimiento_final)
    except barrido.AvanzaBarridoInterrumpido as exc:
        print(f"[AVANZA URBANOS] {exc}")
        estado_compartido = avanza_estado._leer_avanza_estado_compartido(incluir_catalogo=False).get("state") or {}
        with state.AVANZA_URBANOS_LOCK:
            state.AVANZA_URBANOS_STATE.update({
                "escaneo_en_curso": False,
                "seguimiento_en_curso": False,
                "fase": "iniciando",
                "nuevo_barrido_solicitado": True,
                "nuevo_barrido_solicitado_epoch": (
                    estado_compartido.get("nuevo_barrido_solicitado_epoch") or time.time()
                ),
                "heartbeat_epoch": time.time(),
                "buses_parciales": [],
                "coches_unicos_detectados": 0,
            })
            estado_interrumpido = dict(state.AVANZA_URBANOS_STATE)
        avanza_estado._guardar_avanza_estado_compartido(estado=estado_interrumpido)
    except Exception as exc:
        print(f"[AVANZA URBANOS] Error en el barrido de flota: {exc}")
        avanza_estado._actualizar_estado_avanza(
            escaneo_en_curso=False,
            fase="error",
            seguimiento_en_curso=False,
            ultimo_error=str(exc)[:300],
            fin_escaneo=datetime.now(config.ZONA_HORARIA).isoformat(),
        )
    finally:
        avanza_estado._liberar_bloqueo_avanza_compartido(descriptor_bloqueo)
        try:
            state.AVANZA_URBAN_SCAN_LOCK.release()
        except RuntimeError:
            pass


def _solicitar_nuevo_barrido_avanza_si_ocupado(forzar=False):
    """
    En una recarga, solicita un barrido limpio incluso si otro sigue activo.
    El listado anterior se oculta inmediatamente y el siguiente barrido arranca
    en cuanto el proceso que mantiene el bloqueo haya terminado.
    """
    if not forzar:
        return

    contenido = avanza_estado._leer_avanza_estado_compartido(incluir_catalogo=False)
    estado = contenido.get("state") or {}
    if not isinstance(estado, dict):
        return

    solicitud_epoch = time.time()
    estado["nuevo_barrido_solicitado"] = True
    estado["nuevo_barrido_solicitado_epoch"] = solicitud_epoch
    with state.AVANZA_URBANOS_LOCK:
        state.AVANZA_URBANOS_STATE.update({
            "nuevo_barrido_solicitado": True,
            "nuevo_barrido_solicitado_epoch": solicitud_epoch,
        })
    avanza_estado._guardar_avanza_estado_compartido(estado=estado)


def iniciar_barrido_avanza_si_necesario(forzar=False):
    """
    Inicia un único barrido global. Redis coordina todas las instancias cuando
    AVANZA_REDIS_URL/REDIS_URL está configurada; sin ella se usa flock local.
    """

    # Primero evita dos inicios simultáneos dentro del mismo worker.
    if not state.AVANZA_URBAN_SCAN_LOCK.acquire(blocking=False):
        _solicitar_nuevo_barrido_avanza_si_ocupado(forzar)
        return
    descriptor = avanza_estado._adquirir_bloqueo_avanza_compartido()
    if descriptor is None:
        state.AVANZA_URBAN_SCAN_LOCK.release()
        _solicitar_nuevo_barrido_avanza_si_ocupado(forzar)
        return
    if isinstance(descriptor, dict) and descriptor.get("tipo") == "redis":
        state.AVANZA_REDIS_ACTIVE_LOCK_TOKEN = descriptor.get("token")

    try:
        datos_compartidos = avanza_estado._leer_avanza_estado_compartido()
        cache_compartida = datos_compartidos.get("cache") or {}
        cacheada = cache_compartida.get("data")
        estado_previo = datos_compartidos.get("state") or {}
        if isinstance(cacheada, dict) and not cacheada.get("_postes_red"):
            catalogo_red = datos_compartidos.get("catalogo") or {}
            postes_red = catalogo_red.get("postes") or []
            if postes_red:
                cacheada = dict(cacheada)
                cacheada["_postes_red"] = list(postes_red)
        solicitud_nuevo_barrido = bool(estado_previo.get("nuevo_barrido_solicitado"))
        reanudar_escaneo = bool(
            not forzar
            and not solicitud_nuevo_barrido
            and estado_previo.get("escaneo_en_curso")
            and estado_previo.get("scan_id")
            and str(estado_previo.get("scan_version") or "") == str(config.AVANZA_SCAN_VERSION)
        )
        # Nunca se usa la flota completada anterior como base de un barrido nuevo.
        # Solo se conservan parciales si se reanuda exactamente el mismo scan_id.
        buses_previos = avanza_estado._buses_parciales_del_mismo_escaneo(
            estado_previo, reanudar_escaneo
        )
        timestamp_cache = cache_compartida.get("timestamp") or 0.0
        edad = (
            time.time() - float(timestamp_cache)
            if isinstance(timestamp_cache, (int, float)) and timestamp_cache > 0
            else float("inf")
        )

        if (
            not forzar
            and not solicitud_nuevo_barrido
            and not reanudar_escaneo
            and avanza_estado._cache_avanza_es_compatible(cacheada)
            and edad < config.AVANZA_URBANOS_TTL
        ):
            heartbeat_previo = estado_previo.get("heartbeat_epoch")
            try:
                edad_heartbeat = time.time() - float(heartbeat_previo)
            except (TypeError, ValueError):
                edad_heartbeat = float("inf")
            heartbeat_vivo = (
                bool(estado_previo.get("seguimiento_en_curso"))
                and edad_heartbeat < max(30.0, config.AVANZA_GPS_SEGUIMIENTO_INTERVALO * 4)
            )

            with state.AVANZA_URBANOS_LOCK:
                state.AVANZA_URBANOS_CACHE.update({
                    "timestamp": float(timestamp_cache),
                    "data": cacheada,
                })
                if isinstance(datos_compartidos.get("state"), dict):
                    state.AVANZA_URBANOS_STATE.update(datos_compartidos["state"])

            if heartbeat_vivo or not cacheada.get("_postes_red"):
                avanza_estado._liberar_bloqueo_avanza_compartido(descriptor)
                state.AVANZA_URBAN_SCAN_LOCK.release()
                return

            # Caché todavía válida, pero no hay un proceso vivo refrescando.
            # Reinicia solo el seguimiento; no vuelve a descargar las 927 paradas.
            ahora_heartbeat = time.time()
            with state.AVANZA_URBANOS_LOCK:
                state.AVANZA_URBANOS_STATE.update({
                    "escaneo_en_curso": False,
                    "fase": "completado",
                    "seguimiento_en_curso": True,
                    "heartbeat_epoch": ahora_heartbeat,
                    "buses_parciales": [],
                    "coches_unicos_detectados": len(cacheada.get("buses") or []),
                })
                estado_reanudado = dict(state.AVANZA_URBANOS_STATE)
            avanza_estado._guardar_avanza_estado_compartido(estado=estado_reanudado)

            hilo_seguimiento = threading.Thread(
                target=flota._trabajador_seguimiento_avanza,
                args=(cacheada, float(timestamp_cache), descriptor),
                name="avanza-urbanos-seguimiento-recuperado",
                daemon=True,
            )
            hilo_seguimiento.start()
            return

        with state.AVANZA_URBANOS_LOCK:
            state.AVANZA_URBANOS_STATE.update({
                "escaneo_en_curso": True,
                "seguimiento_en_curso": False,
                "fase": estado_previo.get("fase", "iniciando") if reanudar_escaneo else "iniciando",
                "progreso": int(estado_previo.get("progreso") or 0) if reanudar_escaneo else 0,
                "total_progreso": int(estado_previo.get("total_progreso") or 0) if reanudar_escaneo else 0,
                "progreso_general": int(estado_previo.get("progreso_general") or 0) if reanudar_escaneo else 0,
                "total_progreso_general": int(estado_previo.get("total_progreso_general") or 0) if reanudar_escaneo else 0,
                "sentidos_consultados": int(estado_previo.get("sentidos_consultados") or 0) if reanudar_escaneo else 0,
                "total_sentidos": int(estado_previo.get("total_sentidos") or 0) if reanudar_escaneo else 0,
                "paradas_gps_completadas": int(estado_previo.get("paradas_gps_completadas") or 0) if reanudar_escaneo else 0,
                "paradas_gps_intentadas": int(estado_previo.get("paradas_gps_intentadas") or 0) if reanudar_escaneo else 0,
                "paradas_gps_con_error": int(estado_previo.get("paradas_gps_con_error") or 0) if reanudar_escaneo else 0,
                "ultimo_error_gps": estado_previo.get("ultimo_error_gps") if reanudar_escaneo else None,
                "coches_unicos_detectados": len(buses_previos),
                "buses_parciales": buses_previos,
                "scan_version": config.AVANZA_SCAN_VERSION,
                "lineas_descubiertas": int(estado_previo.get("lineas_descubiertas") or 0) if reanudar_escaneo else 0,
                "paradas_descubiertas": int(estado_previo.get("paradas_descubiertas") or 0) if reanudar_escaneo else 0,
                "recorridos_completados": list(estado_previo.get("recorridos_completados") or []) if reanudar_escaneo else [],
                "postes_catalogo_parcial": dict(estado_previo.get("postes_catalogo_parcial") or {}) if reanudar_escaneo else {},
                "errores_recorridos_parcial": list(estado_previo.get("errores_recorridos_parcial") or []) if reanudar_escaneo else [],
                "postes_gps_completados": list(estado_previo.get("postes_gps_completados") or []) if reanudar_escaneo else [],
                "buses_gps_parciales": list(estado_previo.get("buses_gps_parciales") or []) if reanudar_escaneo else [],
                "paradas_gps_consultadas": list(estado_previo.get("paradas_gps_consultadas") or []) if reanudar_escaneo else [],
                "errores_gps_parciales": list(estado_previo.get("errores_gps_parciales") or []) if reanudar_escaneo else [],
                "ultimo_error": None,
                "nuevo_barrido_solicitado": False,
                "nuevo_barrido_solicitado_epoch": None,
                # Una entrada nueva no debe heredar ninguna hora del barrido anterior.
                "actualizado": estado_previo.get("actualizado") if reanudar_escaneo else None,
                "actualizado_epoch": estado_previo.get("actualizado_epoch") if reanudar_escaneo else None,
                "fin_escaneo": estado_previo.get("fin_escaneo") if reanudar_escaneo else None,
                "heartbeat_epoch": time.time(),
                "scan_id": estado_previo.get("scan_id") if reanudar_escaneo else str(uuid.uuid4()),
                "inicio_escaneo": estado_previo.get("inicio_escaneo") if reanudar_escaneo else datetime.now(config.ZONA_HORARIA).isoformat(),
            })
            estado_inicial = dict(state.AVANZA_URBANOS_STATE)
        if reanudar_escaneo:
            avanza_estado._guardar_avanza_estado_compartido(estado=estado_inicial)
        else:
            # Borra también la flota compartida anterior, no solo el estado visual.
            # Así ninguna instancia puede devolver autobuses de la sesión previa.
            cache_vacia = {
                "buses": [],
                "total_paradas": 0,
                "paradas_descubiertas": 0,
                "lineas_descubiertas": 0,
                "actualizado": None,
                "actualizado_epoch": None,
                "scan_version": 0,
            }
            with state.AVANZA_URBANOS_LOCK:
                state.AVANZA_URBANOS_CACHE.update({
                    "timestamp": 0.0,
                    "data": cache_vacia,
                })
            avanza_estado._guardar_avanza_estado_compartido(
                estado=estado_inicial,
                cache={"timestamp": 0.0, "data": cache_vacia},
                actualizar_cache=True,
            )

        hilo = threading.Thread(
            target=_trabajador_barrido_avanza,
            args=(descriptor,),
            name="avanza-urbanos-barrido",
            daemon=True,
        )
        hilo.start()
    except Exception:
        avanza_estado._liberar_bloqueo_avanza_compartido(descriptor)
        try:
            state.AVANZA_URBAN_SCAN_LOCK.release()
        except RuntimeError:
            pass
        raise
