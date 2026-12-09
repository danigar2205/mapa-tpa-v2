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

bp_buzon = Blueprint("buzon_v2", __name__, url_prefix="/api/v2/buzon")

def comprobar_cuota_buzon(dispositivo, ip, ahora=None):
    """Comprueba y reserva un envío dentro de las cuotas por navegador e IP."""
    ahora = time.time() if ahora is None else ahora
    claves = (("dispositivo", dispositivo, config.BUZON_MAX_DISPOSITIVO),
              ("ip", ip, config.BUZON_MAX_IP))
    with state.BUZON_CUOTAS_LOCK:
        for categoria, identificador, limite in claves:
            envios = state.BUZON_CUOTAS[categoria].get(identificador, [])
            recientes = [instante for instante in envios
                         if ahora - instante < config.BUZON_VENTANA_SEGUNDOS]
            state.BUZON_CUOTAS[categoria][identificador] = recientes
            if len(recientes) >= limite:
                restante = config.BUZON_VENTANA_SEGUNDOS - (ahora - recientes[0])
                return False, max(1, int((restante + 59) // 60))
        for categoria, identificador, _ in claves:
            state.BUZON_CUOTAS[categoria][identificador].append(ahora)
        # Limpieza periódica para que el diccionario no crezca indefinidamente.
        for categoria in ("dispositivo", "ip"):
            caducadas = [
                clave for clave, envios in state.BUZON_CUOTAS[categoria].items()
                if not envios or ahora - envios[-1] >= config.BUZON_VENTANA_SEGUNDOS
            ]
            for clave in caducadas:
                state.BUZON_CUOTAS[categoria].pop(clave, None)
        return True, 0


def retirar_reserva_cuota_buzon(dispositivo, ip):
    """Libera la reserva si el proveedor de correo no pudo aceptar el envío."""
    with state.BUZON_CUOTAS_LOCK:
        for categoria, identificador in (("dispositivo", dispositivo), ("ip", ip)):
            envios = state.BUZON_CUOTAS[categoria].get(identificador, [])
            if envios:
                envios.pop()
            if not envios:
                state.BUZON_CUOTAS[categoria].pop(identificador, None)


def obtener_configuracion_buzon():
    """Devuelve la configuración SMTP solo cuando están todos los secretos."""
    host = os.environ.get("BUZON_SMTP_HOST", "smtp.gmail.com").strip()
    usuario = os.environ.get("BUZON_SMTP_USER", "ribota2010@gmail.com").strip()
    password = re.sub(r"\s+", "", os.environ.get("BUZON_SMTP_PASSWORD", ""))
    destino = os.environ.get("BUZON_EMAIL_DESTINO", "ribota2010@gmail.com").strip()
    remitente = os.environ.get("BUZON_EMAIL_REMITENTE", "").strip() or usuario
    try:
        puerto = int(os.environ.get("BUZON_SMTP_PORT", "587"))
    except (TypeError, ValueError):
        return None
    if (
        not host or not usuario or not password or not destino or not remitente
        or not 1 <= puerto <= 65535
    ):
        return None
    return {
        "host": host,
        "puerto": puerto,
        "usuario": usuario,
        "password": password,
        "destino": destino,
        "remitente": remitente,
        "ssl": os.environ.get("BUZON_SMTP_SSL", "").strip().lower()
            in {"1", "true", "yes", "si"},
    }


def limitar_envios_buzon(ip):
    """Evita envíos repetidos desde una misma IP durante un minuto."""
    ahora = time.monotonic()
    with state.BUZON_ULTIMO_ENVIO_LOCK:
        caducadas = [
            direccion for direccion, instante in state.BUZON_ULTIMO_ENVIO.items()
            if ahora - instante > 3600
        ]
        for direccion in caducadas:
            state.BUZON_ULTIMO_ENVIO.pop(direccion, None)
        ultimo = state.BUZON_ULTIMO_ENVIO.get(ip)
        if ultimo is not None and ahora - ultimo < 60:
            return False
        state.BUZON_ULTIMO_ENVIO[ip] = ahora
        return True


def normalizar_texto_buzon(texto):
    """Normaliza acentos, mayúsculas y algunas sustituciones habituales."""
    texto = unicodedata.normalize("NFKD", str(texto or "").casefold())
    texto = "".join(
        caracter for caracter in texto
        if not unicodedata.combining(caracter)
    )
    texto = texto.translate(str.maketrans({
        "0": "o", "1": "i", "3": "e", "4": "a",
        "5": "s", "7": "t", "@": "a", "$": "s",
    }))
    # Reduce repeticiones para detectar variantes como "putaaaa" o "idiiooota".
    texto = re.sub(r"(.)\1{2,}", r"\1", texto)
    return re.sub(r"[^a-z0-9]+", " ", texto).strip()


def contenido_inadecuado_buzon(*partes):
    """Detecta insultos, tacos y amenazas claras en los campos de texto."""
    texto = " ".join(
        normalizar_texto_buzon(parte)
        for parte in partes if parte
    )
    if not texto:
        return False

    palabras = set(texto.split())
    if palabras.intersection(config.PALABRAS_OFENSIVAS_BUZON):
        return True

    texto_delimitado = f" {texto} "
    if any(f" {frase} " in texto_delimitado for frase in config.FRASES_OFENSIVAS_BUZON):
        return True

    # También detecta palabras separadas por puntos o espacios, por ejemplo
    # "g.i.l.i.p.o.l.l.a.s", sin buscar coincidencias dentro de otras palabras.
    for palabra in config.PALABRAS_OFENSIVAS_BUZON:
        patron = r"(?<![a-z0-9])" + r"\s*".join(
            re.escape(letra) for letra in palabra
        ) + r"(?![a-z0-9])"
        if re.search(patron, texto):
            return True

    return False


def obtener_configuracion_resend():
    """Devuelve la configuración de Resend cuando hay una API key disponible."""
    api_key = os.environ.get("BUZON_RESEND_API_KEY", "").strip()
    remitente = os.environ.get(
        "BUZON_RESEND_FROM", "Mapa TPA <onboarding@resend.dev>"
    ).strip()
    destino = os.environ.get("BUZON_EMAIL_DESTINO", "ribota2010@gmail.com").strip()
    if not api_key or not remitente or not destino:
        return None
    return {"api_key": api_key, "remitente": remitente, "destino": destino}


@bp_buzon.route("/estado", methods=["GET"])
def get_estado_buzon():
    """Informa únicamente de si hay un proveedor de correo configurado."""
    disponible = (
        obtener_configuracion_resend() is not None
        or obtener_configuracion_buzon() is not None
    )
    return jsonify({"disponible": disponible})


@bp_buzon.route("", methods=["POST"])
def post_buzon():
    """Envía de forma privada una sugerencia o queja al correo configurado."""
    if request.content_length and request.content_length > 12000:
        return jsonify({"error": "El mensaje es demasiado grande."}), 413

    datos = request.get_json(silent=True)
    if not isinstance(datos, dict):
        return jsonify({"error": "El formulario no contiene datos válidos."}), 400

    # Campo trampa para bots: se responde como aceptado, pero no se envía nada.
    if str(datos.get("website", "")).strip():
        return jsonify({"ok": True})

    configuracion_resend = obtener_configuracion_resend()
    configuracion = obtener_configuracion_buzon()
    if configuracion_resend is None and configuracion is None:
        return jsonify({
            "error": "El buzón no está disponible temporalmente. Inténtalo más tarde."
        }), 503

    tipo = str(datos.get("tipo", "")).strip().lower()
    asunto = re.sub(r"[\r\n]+", " ", str(datos.get("asunto", "")).strip())
    mensaje = str(datos.get("mensaje", "")).strip()
    nombre = re.sub(r"[\r\n]+", " ", str(datos.get("nombre", "")).strip())
    correo = str(datos.get("correo", "")).strip()

    if tipo not in {"sugerencia", "queja"}:
        return jsonify({"error": "Selecciona si quieres enviar una sugerencia o una queja."}), 400
    if len(asunto) < 4 or len(asunto) > 120:
        return jsonify({"error": "El asunto debe tener entre 4 y 120 caracteres."}), 400
    if len(mensaje) < 20 or len(mensaje) > 5000:
        return jsonify({"error": "El mensaje debe tener entre 20 y 5.000 caracteres."}), 400
    if len(nombre) > 80:
        return jsonify({"error": "El nombre no puede superar los 80 caracteres."}), 400
    if contenido_inadecuado_buzon(asunto, mensaje, nombre):
        return jsonify({
            "error": (
                "No se puede enviar el mensaje porque contiene insultos, "
                "lenguaje ofensivo o amenazas. Mantén un tono respetuoso; "
                "las quejas y críticas sobre el servicio sí están permitidas."
            )
        }), 400
    if correo and (
        len(correo) > 254
        or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", correo)
        or "\r" in correo or "\n" in correo
    ):
        return jsonify({"error": "Introduce un correo electrónico válido o deja el campo vacío."}), 400

    ip = request.remote_addr or "desconocida"
    dispositivo = request.cookies.get(config.BUZON_COOKIE_DISPOSITIVO, "")
    if not re.fullmatch(r"[a-f0-9]{32}", dispositivo):
        dispositivo = uuid.uuid4().hex

    # Conserva una pausa breve anti-reintentos y aplica además cuotas diarias.
    if not limitar_envios_buzon(ip):
        respuesta = jsonify({
            "error": "Has enviado un mensaje hace muy poco. Espera un minuto antes de volver a intentarlo."
        })
        return respuesta, 429

    permitido, minutos = comprobar_cuota_buzon(dispositivo, ip)
    if not permitido:
        respuesta = jsonify({
            "error": (
                f"Has alcanzado el límite de mensajes: máximo {config.BUZON_MAX_DISPOSITIVO} "
                f"por navegador y {config.BUZON_MAX_IP} por IP cada 24 horas. "
                f"Podrás volver a enviar mensajes dentro de aproximadamente {minutos} minutos."
            )
        })
        respuesta.status_code = 429
        respuesta.set_cookie(
            config.BUZON_COOKIE_DISPOSITIVO, dispositivo, max_age=30 * 24 * 60 * 60,
            httponly=True, secure=request.is_secure, samesite="Lax", path="/"
        )
        return respuesta

    tipo_texto = "Sugerencia" if tipo == "sugerencia" else "Queja"
    asunto_completo = f"[Mapa TPA] {tipo_texto}: {asunto}"
    cuerpo_texto = (
        f"Nuevo mensaje recibido desde el buzón de Mapa TPA.\n\n"
        f"Tipo: {tipo_texto}\n"
        f"Asunto: {asunto}\n"
        f"Nombre: {nombre or 'No indicado'}\n"
        f"Correo para responder: {correo or 'No indicado'}\n\n"
        f"Mensaje:\n{mensaje}\n"
    )

    try:
        # Resend usa HTTPS (443), por lo que también funciona en los servicios
        # gratuitos de Render, que bloquean los puertos SMTP salientes.
        # Tiene prioridad si se ha configurado una API key.
        if configuracion_resend is not None:
            payload = {
                "from": configuracion_resend["remitente"],
                # En modo de prueba de Resend se debe enviar a la dirección
                # propietaria de la cuenta; mantenerla como dirección simple.
                "to": [configuracion_resend["destino"]],
                "subject": asunto_completo,
                "text": cuerpo_texto,
            }
            if correo:
                payload["headers"] = {"Reply-To": correo}

            respuesta_api = requests.post(
                "https://api.resend.com/emails",
                headers={
                    "Authorization": f"Bearer {configuracion_resend['api_key']}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=15,
            )
            if not respuesta_api.ok:
                current_app.logger.error(
                    "Resend rechazó el envío (HTTP %s): %s",
                    respuesta_api.status_code,
                    respuesta_api.text[:1000],
                )
                respuesta_api.raise_for_status()
        else:
            correo_mensaje = EmailMessage()
            correo_mensaje["Subject"] = asunto_completo
            correo_mensaje["From"] = configuracion["remitente"]
            correo_mensaje["To"] = configuracion["destino"]
            if correo:
                correo_mensaje["Reply-To"] = correo
            correo_mensaje.set_content(cuerpo_texto)

            contexto_ssl = ssl.create_default_context()
            if configuracion["ssl"]:
                conexion = smtplib.SMTP_SSL(
                    configuracion["host"],
                    configuracion["puerto"],
                    timeout=12,
                    context=contexto_ssl,
                )
            else:
                conexion = smtplib.SMTP(
                    configuracion["host"],
                    configuracion["puerto"],
                    timeout=12,
                )
            with conexion as servidor:
                if not configuracion["ssl"]:
                    servidor.ehlo()
                    servidor.starttls(context=contexto_ssl)
                    servidor.ehlo()
                servidor.login(configuracion["usuario"], configuracion["password"])
                servidor.send_message(correo_mensaje)
    except (requests.RequestException, smtplib.SMTPException, OSError, ssl.SSLError):
        current_app.logger.exception("No se pudo enviar un mensaje del buzón de Mapa TPA.")
        with state.BUZON_ULTIMO_ENVIO_LOCK:
            state.BUZON_ULTIMO_ENVIO.pop(ip, None)
        retirar_reserva_cuota_buzon(dispositivo, ip)
        return jsonify({
            "error": "No se ha podido enviar el mensaje. Inténtalo más tarde."
        }), 502

    respuesta = jsonify({"ok": True, "mensaje": "Tu mensaje se ha enviado correctamente."})
    respuesta.set_cookie(
        config.BUZON_COOKIE_DISPOSITIVO, dispositivo, max_age=30 * 24 * 60 * 60,
        httponly=True, secure=request.is_secure, samesite="Lax", path="/"
    )
    return respuesta
