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
from ..gtfsrt import cliente as cliente


def buses_de_respuesta_gps_avanza(datos, poste, nombre_parada=None):
    """Combina llegadas oficiales del poste con coordenadas opcionales del mapa."""
    maquinas = datos.get("maquinas") or {}
    entradas = (
        list(maquinas.values()) if isinstance(maquinas, dict)
        else (maquinas if isinstance(maquinas, list) else [])
    )
    nombre_feed = None
    maquinas_por_coche = {}
    for maquina in entradas:
        if not isinstance(maquina, dict):
            continue
        icono = str(maquina.get("icon") or "").split("?")[0].rsplit("/", 1)[-1].lower()
        if icono == "bus_rojo.png":
            nombre_feed = barrido.limpiar_texto_html_avanza(
                maquina.get("info") or maquina.get("title")
            ) or nombre_feed
            continue
        bus = extraer_bus_avanza(maquina, poste, nombre_feed or nombre_parada)
        if bus:
            maquinas_por_coche[str(bus["coche"])] = bus

    nombre_parada = nombre_feed or nombre_parada or f"Parada {poste}"
    llegadas = barrido.extraer_llegadas_tablatiempos_avanza(datos.get("tablatiempos"))
    if not llegadas:
        # Compatibilidad defensiva si Avanza retira temporalmente tablatiempos:
        # conservamos lo que sí venga en máquinas, sin inventar datos.
        return [
            {**bus, "parada": nombre_parada}
            for bus in maquinas_por_coche.values()
        ]

    buses_por_coche = {}
    for llegada in llegadas:
        coche = str(llegada["coche"])
        bus = dict(maquinas_por_coche.get(coche) or {
            "id": coche,
            "coche": coche,
            "lat": None,
            "lon": None,
            "distancia_km": None,
            "poste": int(poste),
            "parada": nombre_parada,
            "capturado_epoch": time.time(),
        })
        bus.update({
            "id": coche,
            "coche": coche,
            "linea": barrido.normalizar_linea_avanza(llegada.get("linea")),
            "destino": str(llegada.get("destino") or "Destino no indicado"),
            "sentido": str(llegada.get("destino") or "Sentido no indicado"),
            "eta_minutos": llegada.get("eta_minutos"),
            "poste": int(poste),
            "parada": nombre_parada,
        })
        buses_por_coche[coche] = bus

    # Si la tabla omite una fila pero el mapa sigue publicando un bus con
    # identificador y línea válidos, lo conservamos como observación secundaria.
    for coche, bus in maquinas_por_coche.items():
        buses_por_coche.setdefault(coche, bus)
    return list(buses_por_coche.values())


def extraer_bus_avanza(maquina, poste, nombre_parada=None):
    """Interpreta una entrada bus.png de maquinas; ignora marcadores de parada."""
    if not isinstance(maquina, dict):
        return None

    icono = str(maquina.get("icon") or "").split("?")[0].rsplit("/", 1)[-1].lower()
    if icono != "bus.png":
        return None

    coordenadas = maquina.get("coordenadas") or {}
    punto = None
    if isinstance(coordenadas, dict):
        punto = coordenadas.get("0")
        if punto is None and coordenadas:
            punto = next(iter(coordenadas.values()))
    elif isinstance(coordenadas, list) and coordenadas:
        punto = coordenadas[0]
    if not isinstance(punto, dict):
        return None

    # La lista de llegadas es válida aunque Avanza no publique posición para
    # ese coche. En el panel de flota se debe conservar el vehículo y dejar sus
    # coordenadas vacías, nunca descartarlo por completo.
    validas = cliente.validar_coordenadas(punto.get("LAT"), punto.get("LON"))
    if validas is not None and validas[0] == 0 and validas[1] == 0:
        validas = None
    lat, lon = validas if validas is not None else (None, None)

    titulo = str(maquina.get("title") or "").strip()
    titulo_match = re.match(r"^([^\s]+)\s+(\d+)\s*$", titulo)
    linea = titulo_match.group(1) if titulo_match else ""
    coche = titulo_match.group(2) if titulo_match else ""

    celdas = [
        barrido.limpiar_texto_html_avanza(celda)
        for celda in re.findall(
            r"<td\b[^>]*>(.*?)</td>",
            str(maquina.get("info") or ""),
            flags=re.I | re.S,
        )
    ]
    destino = ""
    eta_minutos = None
    distancia_km = None

    if len(celdas) >= 8:
        coche = re.sub(r"^\D+", "", celdas[4]) or coche
        linea_destino = celdas[5]
        coincidencia = re.match(r"^\s*([^\s]+)\s*->\s*(.*?)\s*$", linea_destino)
        if coincidencia:
            linea = coincidencia.group(1) or linea
            destino = coincidencia.group(2).strip()
        eta_match = re.search(r"(-?\d+)\s*min", celdas[6], flags=re.I)
        if eta_match:
            eta_minutos = int(eta_match.group(1))
        distancia_match = re.search(r"([\d.,]+)\s*km", celdas[7], flags=re.I)
        if distancia_match:
            try:
                distancia_km = float(distancia_match.group(1).replace(",", "."))
            except ValueError:
                distancia_km = None

    if not coche:
        return None
    if not linea:
        linea = "?"
    return {
        "id": coche,
        "coche": coche,
        "linea": linea,
        "destino": destino or "Destino no indicado",
        "sentido": destino or "Sentido no indicado",
        "lat": float(lat) if lat is not None else None,
        "lon": float(lon) if lon is not None else None,
        "eta_minutos": eta_minutos,
        "distancia_km": distancia_km,
        "poste": int(poste),
        "parada": nombre_parada or f"Parada {poste}",
        "capturado_epoch": time.time(),
    }


def _esperar_turno_peticion_gps_avanza():
    """Espacia globalmente las peticiones GPS para evitar ráfagas al operador."""

    intervalo = 1.0 / max(1.0, config.AVANZA_GPS_PETICIONES_POR_SEGUNDO)
    with state.AVANZA_GPS_RATE_LOCK:
        ahora = time.monotonic()
        turno = max(ahora, state.AVANZA_GPS_NEXT_REQUEST_AT)
        state.AVANZA_GPS_NEXT_REQUEST_AT = turno + intervalo
    espera = turno - time.monotonic()
    if espera > 0:
        time.sleep(espera)


def _sesion_gps_avanza():
    """Una sesión HTTP persistente por trabajador, sin compartirla entre hilos."""
    sesion = getattr(state.AVANZA_GPS_THREAD_LOCAL, "sesion", None)
    if sesion is None:
        sesion = requests.Session()
        sesion.headers.update({
            "User-Agent": config.AVANZA_HTTP_USER_AGENT,
            "Accept": "*/*",
            "Content-Type": "application/x-www-form-urlencoded",
        })
        state.AVANZA_GPS_THREAD_LOCAL.sesion = sesion
    return sesion


def _consultar_poste_gps_avanza(parada_info, cancelar=None):
    """Consulta un poste GPS; permite cancelar tareas aún no enviadas al operador."""
    poste = parada_info["poste"]
    nombre_parada = parada_info.get("nombre") or f"Parada {poste}"
    sesion = _sesion_gps_avanza()
    headers = {}

    # Un único reintento para fallos transitorios. Si vence la primera lectura,
    # se reintenta una sola vez con un límite menor para no eternizar el barrido.
    for intento in range(2):
        if cancelar is not None and cancelar.is_set():
            return {
                "poste": poste, "nombre": nombre_parada, "buses": [],
                "error": None, "cancelada": True,
            }
        try:
            _esperar_turno_peticion_gps_avanza()
            # La espera del limitador puede durar varios segundos. Comprobar de
            # nuevo evita enviar una petición que ya no hace falta.
            if cancelar is not None and cancelar.is_set():
                return {
                    "poste": poste, "nombre": nombre_parada, "buses": [],
                    "error": None, "cancelada": True,
                }
            respuesta = sesion.post(
                config.AVANZA_URBANOS_ENDPOINT,
                data={"poste": str(poste), "coche": "0"},
                headers=headers,
                timeout=(
                    config.AVANZA_GPS_TIMEOUT_CONNECT,
                    config.AVANZA_GPS_TIMEOUT_READ if intento == 0
                    else min(4.0, config.AVANZA_GPS_TIMEOUT_READ),
                ),
            )
        except requests.exceptions.ReadTimeout as exc:
            if intento == 0:
                time.sleep(0.4)
                continue
            return {
                "poste": poste,
                "nombre": nombre_parada,
                "buses": [],
                "error": f"poste {poste}: {str(exc)[:160]}",
            }
        except requests.exceptions.Timeout as exc:
            return {
                "poste": poste,
                "nombre": nombre_parada,
                "buses": [],
                "error": f"poste {poste}: {str(exc)[:160]}",
            }
        except requests.exceptions.ConnectionError as exc:
            if intento == 0:
                time.sleep(0.35)
                continue
            return {
                "poste": poste,
                "nombre": nombre_parada,
                "buses": [],
                "error": f"poste {poste}: {str(exc)[:160]}",
            }
        except (requests.RequestException, ValueError, TypeError) as exc:
            return {
                "poste": poste,
                "nombre": nombre_parada,
                "buses": [],
                "error": f"poste {poste}: {str(exc)[:160]}",
            }

        if respuesta.status_code != 200:
            if intento == 0 and respuesta.status_code in {429, 500, 502, 503, 504}:
                try:
                    espera = min(1.5, max(0.25, float(respuesta.headers.get("Retry-After", 0.5))))
                except (TypeError, ValueError):
                    espera = 0.5
                time.sleep(espera)
                continue
            return {
                "poste": poste,
                "nombre": nombre_parada,
                "buses": [],
                "error": f"poste {poste}: HTTP {respuesta.status_code}",
            }

        try:
            datos = respuesta.json()
        except ValueError:
            return {
                "poste": poste,
                "nombre": nombre_parada,
                "buses": [],
                "error": f"poste {poste}: respuesta GPS no válida",
            }

        if not isinstance(datos, dict) or not (
            "maquinas" in datos or "tablatiempos" in datos
        ):
            return {
                "poste": poste,
                "nombre": nombre_parada,
                "buses": [],
                "error": f"poste {poste}: respuesta sin llegadas ni máquinas GPS",
            }

        buses = buses_de_respuesta_gps_avanza(datos, poste, nombre_parada)
        nombre_feed = next(
            (bus.get("parada") for bus in buses if bus.get("parada")),
            nombre_parada,
        )
        return {
            "poste": poste,
            "nombre": nombre_feed or nombre_parada,
            "buses": buses,
            "error": None,
        }

    return {
        "poste": poste,
        "nombre": nombre_parada,
        "buses": [],
        "error": f"poste {poste}: no se pudo completar la consulta GPS",
    }


def _fusionar_buses_avanza(buses_por_coche, buses_nuevos):
    """Conserva para cada coche la posición procedente de la consulta más reciente."""
    for bus in buses_nuevos or []:
        if not isinstance(bus, dict):
            continue
        coche = str(bus.get("coche") or bus.get("id") or "").strip()
        if not coche:
            continue
        actual = dict(bus)
        try:
            capturado = float(actual.get("capturado_epoch") or time.time())
        except (TypeError, ValueError):
            capturado = time.time()
        actual["capturado_epoch"] = capturado
        anterior = buses_por_coche.get(coche)
        try:
            captura_anterior = float(anterior.get("capturado_epoch") or 0) if anterior else 0
        except (TypeError, ValueError):
            captura_anterior = 0
        if anterior is None or capturado >= captura_anterior:
            buses_por_coche[coche] = actual


def _registrar_resultado_parada_avanza(
    resultado_parada,
    postes_gps_completados,
    paradas_por_id,
    fallos_por_poste,
    errores_por_poste,
):
    """
    Solo marca como completado un poste cuando recibe JSON GPS válido.
    Las respuestas fallidas permanecen pendientes para las rondas de reintento.
    """
    poste_key = str(resultado_parada.get("poste"))
    error = resultado_parada.get("error")
    if error:
        fallos_por_poste[poste_key] = dict(resultado_parada)
        errores_por_poste[poste_key] = str(error)
        return False

    fallos_por_poste.pop(poste_key, None)
    errores_por_poste.pop(poste_key, None)
    postes_gps_completados.add(poste_key)
    paradas_por_id[poste_key] = {
        "poste": resultado_parada["poste"],
        "nombre": resultado_parada["nombre"],
    }
    return True


def _avanza_resultado_permite_reintento(resultado):
    """Solo reintenta fallos transitorios; un 403/404 o un JSON incompatible no cambia por repetir."""
    if not isinstance(resultado, dict) or not resultado.get("error"):
        return False
    error = str(resultado.get("error") or "").lower()
    coincidencia = re.search(r"\bhttp\s+(\d{3})\b", error)
    if coincidencia:
        return int(coincidencia.group(1)) in {408, 425, 429, 500, 502, 503, 504}
    if "respuesta gps no válida" in error or "respuesta sin máquinas gps" in error:
        return False
    return True
