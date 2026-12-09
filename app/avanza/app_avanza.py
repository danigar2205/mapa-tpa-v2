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
from . import orquestador as orquestador

bp_avanza = Blueprint("avanza", __name__, url_prefix="/api/avanza")

def _credenciales_avanza():
    """Credenciales configuradas de Avanza.

    Las del paquete `app` si se han reasignado (como hacia la v1 con
    ``app.AVANZA_LOGIN_USER``), si no las de config (variables de entorno).
    """
    import sys
    paquete = sys.modules.get("app")
    usuario = getattr(paquete, "AVANZA_LOGIN_USER", None) or config.AVANZA_LOGIN_USER
    password = getattr(paquete, "AVANZA_LOGIN_PASSWORD", None) or config.AVANZA_LOGIN_PASSWORD
    return usuario, password

@bp_avanza.route("/login", methods=["POST"])
def login_avanza():
    """Valida las credenciales sin exponerlas al navegador ni a las respuestas."""
    datos = request.get_json(silent=True) or request.form
    usuario = str(datos.get("usuario") or "")
    password = str(datos.get("password") or "")
    usuario_configurado, password_configurada = _credenciales_avanza()
    usuario_configurado_correcto = hmac.compare_digest(usuario, usuario_configurado)
    password_configurada_correcta = hmac.compare_digest(password, password_configurada)
    usuario_inicial_correcto = hmac.compare_digest(usuario, config.AVANZA_LOGIN_CREDENCIALES_INICIALES[0])
    password_inicial_correcta = hmac.compare_digest(password, config.AVANZA_LOGIN_CREDENCIALES_INICIALES[1])
    acceso_configurado = usuario_configurado_correcto and password_configurada_correcta
    acceso_inicial = usuario_inicial_correcto and password_inicial_correcta
    if not (acceso_configurado or acceso_inicial):
        return jsonify({"ok": False, "error": "Usuario o contraseña incorrectos."}), 401

    flask_session.clear()
    flask_session["avanza_autorizado"] = True
    flask_session.permanent = True
    return jsonify({"ok": True})


@bp_avanza.route("/logout", methods=["POST"])
def logout_avanza():
    """Cierra la sesión de acceso al panel urbano."""
    flask_session.pop("avanza_autorizado", None)
    return jsonify({"ok": True})


@bp_avanza.route("/urbanos", methods=["GET"])
def get_avanza_urbanos():
    """Devuelve el último barrido único y su progreso, sin bloquear la petición."""
    if not flask_session.get("avanza_autorizado"):
        return jsonify({"error": "Inicia sesión para consultar los autobuses urbanos."}), 401

    orquestador.iniciar_barrido_avanza_si_necesario(
        forzar=request.args.get("forzar") == "1"
    )
    datos, estado, timestamp_cache = avanza_estado._sincronizar_avanza_estado_compartido()

    if not datos:
        datos = {
            "buses": [],
            "paradas_consultadas": [],
            "total_paradas": 0,
            "paradas_descubiertas": estado.get("paradas_descubiertas", 0),
            "lineas_descubiertas": estado.get("lineas_descubiertas", 0),
            "actualizado": None,
            "errores": [],
        }
    actualizado_cache = datos.get("actualizado")
    epoch_cache = datos.get("actualizado_epoch")
    datos.update(estado)
    reinicio_pendiente = bool(estado.get("nuevo_barrido_solicitado"))
    if reinicio_pendiente:
        solicitud_epoch = float(estado.get("nuevo_barrido_solicitado_epoch") or time.time())
        datos.update({
            "reinicio_pendiente": True,
            "reinicio_espera_segundos": max(0, int(time.time() - solicitud_epoch)),
            "escaneo_en_curso": True,
            "seguimiento_en_curso": False,
            "fase": "iniciando",
            "inicio_escaneo": datetime.fromtimestamp(
                float(estado.get("nuevo_barrido_solicitado_epoch") or time.time()),
                config.ZONA_HORARIA,
            ).isoformat(),
            "fin_escaneo": None,
            "buses": [],
            "coches_unicos_detectados": 0,
            "actualizado": None,
            "actualizado_epoch": None,
            "progreso": 0,
            "total_progreso": 0,
            "progreso_general": 0,
            "total_progreso_general": 0,
            "sentidos_consultados": 0,
            "total_sentidos": 0,
            "paradas_gps_completadas": 0,
            "paradas_gps_intentadas": 0,
            "paradas_gps_con_error": 0,
            "lineas_descubiertas": 0,
            "paradas_descubiertas": 0,
            "total_paradas": 0,
            "paradas_consultadas": [],
            "paradas_gps_consultadas": [],
            "paradas_consultadas_count": 0,
            "paradas_sin_respuesta_count": 0,
            "ultimo_error": None,
            "ultimo_error_gps": None,
        })
    else:
        datos["reinicio_pendiente"] = False
    if not reinicio_pendiente and not datos.get("actualizado"):
        datos["actualizado"] = actualizado_cache or datos.get("fin_escaneo") or datos.get("inicio_escaneo")
    if not reinicio_pendiente and not datos.get("actualizado_epoch"):
        datos["actualizado_epoch"] = epoch_cache
    if not reinicio_pendiente and (estado.get("escaneo_en_curso") or estado.get("fase") == "error"):
        # Durante un barrido nuevo o fallido solo se exponen los coches de ese
        # mismo scan_id. No se recupera como fallback la última flota completada.
        datos["buses"] = list(estado.get("buses_parciales") or [])
        datos["coches_unicos_detectados"] = len(datos["buses"])
        if estado.get("escaneo_en_curso"):
            # No mostrar como última actualización la hora heredada de ayer.
            datos["actualizado"] = estado.get("actualizado") or estado.get("inicio_escaneo")
            datos["actualizado_epoch"] = estado.get("actualizado_epoch") or None

    # Una carga antigua nunca se presenta como flota actual, aunque el inicio
    # de un nuevo barrido no haya podido adquirir todavía el bloqueo compartido.
    try:
        edad_cache = time.time() - float(timestamp_cache or 0)
    except (TypeError, ValueError):
        edad_cache = float("inf")
    max_antiguedad_visible = min(90.0, float(config.AVANZA_URBANOS_TTL))
    if (
        not datos.get("escaneo_en_curso")
        and timestamp_cache
        and edad_cache > max_antiguedad_visible
    ):
        datos["buses"] = []
        datos["coches_unicos_detectados"] = 0
        datos["actualizado"] = None
        datos["actualizado_epoch"] = None
        datos["error"] = "La carga GPS anterior ha caducado. Esperando un barrido nuevo."

    if not reinicio_pendiente and estado.get("ultimo_error") and not datos.get("buses"):
        datos["error"] = estado["ultimo_error"]

    fase_actual = str(datos.get("fase") if reinicio_pendiente else (estado.get("fase") or datos.get("fase") or ""))
    if fase_actual == "consultando_gps":
        paradas_con_respuesta = len(estado.get("paradas_gps_consultadas") or [])
        datos["total_paradas"] = int(
            estado.get("paradas_descubiertas") or datos.get("total_paradas") or 0
        )
    elif fase_actual == "descubriendo_paradas":
        paradas_con_respuesta = 0
    else:
        paradas_con_respuesta = int(
            datos.get("paradas_consultadas_count")
            or len(datos.get("paradas_consultadas") or [])
        )
    datos["paradas_consultadas_count"] = paradas_con_respuesta
    datos["paradas_sin_respuesta_count"] = max(
        0, int(datos.get("total_paradas") or 0) - paradas_con_respuesta
    ) if fase_actual == "completado" else 0
    datos["lineas_detectadas"] = sorted({
        barrido.normalizar_linea_avanza(bus.get("linea"))
        for bus in (datos.get("buses") or [])
        if isinstance(bus, dict) and bus.get("linea")
    }, key=lambda linea: (not linea.isdigit(), int(linea) if linea.isdigit() else linea))

    # Son estructuras internas para reanudar el escaneo, no datos que necesite el mapa.
    for clave_interna in (
        "_postes_red",
        "paradas_consultadas",
        "paradas_gps_consultadas",
        "postes_gps_completados",
        "buses_parciales",
        "buses_gps_parciales",
        "recorridos_completados",
        "postes_catalogo_parcial",
        "errores_recorridos_parcial",
        "errores_gps_parciales",
    ):
        datos.pop(clave_interna, None)
    respuesta = jsonify(datos)
    respuesta.headers["Cache-Control"] = "no-store"
    return respuesta
