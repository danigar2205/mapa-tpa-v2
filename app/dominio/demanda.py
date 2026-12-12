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


def parada_a_la_demanda(info_ruta: dict, stop_id, direccion=None) -> bool:
    """Indica si una parada es a la demanda para una línea.

    La demanda puede ser de línea entera (T01: ``a_demanda``) o solo de
    algunas paradas (T13: ``a_demanda_paradas`` con los stop_id que tienen
    el punto rojo en el esquema del PDF oficial). Si el PDF marca una
    parada a la demanda solo en un sentido (T02-22 Parzán: roja en la
    ida, amarilla en la vuelta), ``a_demanda_paradas_sentido`` guarda
    los sentidos por stop_id y, cuando el llamador conoce el sentido,
    manda ese detalle; sin sentido se usa la unión (conservador).
    """
    if bool(info_ruta.get("a_demanda")):
        return True
    paradas = info_ruta.get("a_demanda_paradas") or []
    if str(stop_id) not in {str(valor) for valor in paradas}:
        return False
    por_sentido = info_ruta.get("a_demanda_paradas_sentido") or {}
    sentidos = por_sentido.get(str(stop_id))
    if sentidos is None or direccion is None:
        return True
    try:
        return int(direccion) in {int(valor) for valor in sentidos}
    except (TypeError, ValueError):
        return True


def expedicion_a_la_demanda(info_ruta: dict, direccion, hora_salida):
    """Expedición concreta a la demanda (p. ej. T14-53 06:23).

    ``info_ruta`` lleva ``a_demanda_expediciones`` (desde
    correcciones_runtime.json): entradas {direccion, hora_salida,
    telefono}. ``direccion`` es el direction_id del viaje y
    ``hora_salida`` la hora de salida de su primera parada ("HH:MM").
    Devuelve la entrada que casa o None: solo esa expedición es a la
    demanda, no toda la línea (las de las 07:45 y 09:00 de la T14-53
    por las mismas paradas no lo son).
    """
    expediciones = info_ruta.get("a_demanda_expediciones") or []
    try:
        direccion = int(direccion)
    except (TypeError, ValueError):
        return None
    hora = str(hora_salida or "")[:5]
    for expedicion in expediciones:
        if not isinstance(expedicion, dict):
            continue
        try:
            direccion_expedicion = int(expedicion.get("direccion"))
        except (TypeError, ValueError):
            continue
        if (direccion_expedicion == direccion
                and str(expedicion.get("hora_salida") or "") == hora):
            return expedicion
    return None


def origenes_viaje(horario: dict) -> dict:
    """Origen de cada viaje: trip_id -> (secuencia, direccion, hora).

    La hora es la salida ("HH:MM") de la primera parada (menor
    stop_sequence; sin secuencia, la primera del fichero). Un solo
    paseo por stop_times: lo usan las salidas para decidir la demanda
    por expedición sin releer el horario por registro.
    """
    origenes: dict[str, tuple] = {}
    for registro in horario.get("stop_times", []):
        trip_id = str(registro.get("trip_id") or "")
        if not trip_id:
            continue
        try:
            secuencia = int(registro.get("stop_sequence") or 0)
        except (TypeError, ValueError):
            secuencia = 0
        anterior = origenes.get(trip_id)
        if anterior is not None and secuencia >= anterior[0]:
            continue
        try:
            direccion = int(registro.get("direction_id"))
        except (TypeError, ValueError):
            direccion = None
        hora = str(registro.get("departure_time")
                   or registro.get("arrival_time") or "")[:5]
        origenes[trip_id] = (secuencia, direccion, hora)
    return origenes


def nombre_corto_localidad(nombre):
    """Nombre corto de una parada: solo la localidad, sin el detalle.

    Los nombres GTFS tienen forma «Localidad. Detalle» («Oseja.
    Marquesina A-2302», «Tierga. A-2302 P.K. 47+500», «Calatayud.
    Estación de autobuses»), «Localidad - detalle» («Santa Cruz de
    la Seros - Rotonda») o «Localidad, detalle». En los textos resumen
    de la demanda basta el pueblo; el nombre completo sigue usándose
    en el listado del recorrido, los horarios y el mapa. Si del nombre
    no se puede deducir ninguna localidad (p. ej. «Avda. Pirineos,
    13», que es una calle sin pueblo), se devuelve el nombre completo
    en vez de inventar una localidad.
    """
    texto = (nombre or "").strip().rstrip(".").strip()
    if not texto:
        return ""
    # «Localidad. Detalle»: el primer punto separa la localidad. Una
    # abreviatura de vía («Avda. Pirineos») no es una localidad.
    if "." in texto:
        localidad = texto.split(".", 1)[0].strip()
        primera = localidad.split(" ", 1)[0].casefold().rstrip(".")
        if len(localidad) >= 3 and primera not in config._ABREVIATURAS_VIA:
            return localidad
    # «Localidad - detalle» o «Localidad (detalle)».
    for separador in (" - ", " ("):
        if separador in texto:
            localidad = texto.split(separador, 1)[0].strip().rstrip(".")
            if " (" in localidad:
                localidad = localidad.split(" (", 1)[0].strip()
            if localidad:
                return localidad
    # «Localidad, detalle» (solo si lo anterior no es una vía).
    if ", " in texto:
        localidad = texto.split(", ", 1)[0].strip().rstrip(".")
        if "." not in localidad and len(localidad) >= 3:
            return localidad
    return texto


def _detalle_parada(nombre):
    """Detalle de una parada («Marquesina A-2302», «Plaza Fueros»)."""
    texto = (nombre or "").strip().rstrip(".").strip()
    if ". " in texto:
        return texto.split(". ", 1)[1].strip()
    if "." in texto:
        resto = texto.split(".", 1)[1].strip()
        if resto:
            return resto
    if " - " in texto:
        return texto.split(" - ", 1)[1].strip()
    return ""


def _acortar_lista_paradas(nombres):
    """Nombres cortos (solo el pueblo) de las paradas de un tramo, en orden.

    Como `_acortar_extremos_tramo`, pero para toda la lista: si dos
    paradas distintas acortan al mismo pueblo, se añade a cada una el
    mínimo detalle necesario para distinguirlas («Alagón (Plaza
    Fueros)» / «Alagón (Marquesina)»). Si ni con el detalle se
    distinguen, el pueblo se lista una sola vez.
    """
    cortos = [nombre_corto_localidad(nombre) for nombre in nombres]
    grupos = {}
    for indice, (corto, nombre) in enumerate(zip(cortos, nombres)):
        grupos.setdefault(corto, []).append(indice)
    for corto, indices in grupos.items():
        if len({nombres[i] for i in indices}) < 2:
            continue
        detalles = {i: _detalle_parada(nombres[i]).split() for i in indices}
        cantidad = max((len(palabras) for palabras in detalles.values()), default=0)
        for numero in range(1, cantidad + 1):
            textos = {i: " ".join(detalles[i][:numero]) for i in indices}
            if len(set(textos.values())) == len(indices):
                cantidad = numero
                break
        for i in indices:
            texto = " ".join(detalles[i][:cantidad])
            if texto:
                cortos[i] = corto + " (" + texto + ")"
    resultado = []
    for corto in cortos:
        if corto not in resultado:
            resultado.append(corto)
    return resultado


def _acortar_extremos_tramo(desde, hasta):
    """Nombres cortos de los extremos de un tramo a la demanda.

    Si los dos extremos acortan al mismo pueblo y son paradas
    distintas, se añade a cada uno el mínimo detalle necesario para
    distinguirlas («Alagón (Plaza Fueros)» / «Alagón (Marquesina)»);
    si una no tiene detalle, la otra lleva el suyo y la primera queda
    con el pueblo solo. Los nombres completos se conservan en
    «desde»/«hasta».
    """
    corto_desde = nombre_corto_localidad(desde)
    corto_hasta = nombre_corto_localidad(hasta)
    if corto_desde == corto_hasta and desde != hasta:
        detalle_desde = _detalle_parada(desde)
        detalle_hasta = _detalle_parada(hasta)
        if detalle_desde or detalle_hasta:
            palabras_desde = detalle_desde.split()
            palabras_hasta = detalle_hasta.split()
            cantidad = max(len(palabras_desde), len(palabras_hasta))
            for numero in range(1, cantidad + 1):
                texto_desde = " ".join(palabras_desde[:numero])
                texto_hasta = " ".join(palabras_hasta[:numero])
                if texto_desde != texto_hasta:
                    cantidad = numero
                    break
            texto_desde = " ".join(palabras_desde[:cantidad])
            texto_hasta = " ".join(palabras_hasta[:cantidad])
            if texto_desde:
                corto_desde = corto_desde + " (" + texto_desde + ")"
            if texto_hasta:
                corto_hasta = corto_hasta + " (" + texto_hasta + ")"
    return corto_desde, corto_hasta


def tramos_a_demanda_recorrido(paradas):
    """Tramos contiguos a la demanda de un recorrido ordenado.

    ``paradas`` es una lista de dicts con ``name`` y ``a_demanda``.
    Devuelve [{"desde", "hasta", "paradas": [nombres...]}] solo cuando el
    tramo es parcial: si todo el recorrido es a la demanda (o nada de
    él), devuelve []. Un tramo puede no ser el mismo en cada sentido
    (p. ej. T13-08: en la ida es Purujosa–Tierga al principio y en la
    vuelta Tierga–Purujosa al final), por eso se calcula por sentido.
    """
    if not paradas or all(parada.get("a_demanda") for parada in paradas):
        return []
    tramos = []
    inicio = None
    for indice, parada in enumerate(paradas):
        if parada.get("a_demanda") and inicio is None:
            inicio = indice
        if inicio is not None and (
            not parada.get("a_demanda") or indice == len(paradas) - 1
        ):
            fin = indice if parada.get("a_demanda") else indice - 1
            if fin >= inicio:
                desde = paradas[inicio].get("name", "")
                hasta = paradas[fin].get("name", "")
                # En los textos resumen basta el pueblo («Oseja»,
                # «Tierga»); el nombre completo queda en «desde»,
                # «hasta» y «paradas» para el resto de la interfaz.
                desde_corto, hasta_corto = _acortar_extremos_tramo(
                    desde, hasta
                )
                nombres_tramo = [
                    p.get("name", "") for p in paradas[inicio:fin + 1]
                ]
                tramos.append({
                    "desde": desde,
                    "hasta": hasta,
                    "desde_corto": desde_corto,
                    "hasta_corto": hasta_corto,
                    # Todas las paradas a la demanda del tramo, en orden
                    # y solo con el pueblo (no solo los extremos: en la
                    # T13-08 a Purujosa son Tierga, Trasobares, Calcena
                    # y Purujosa, no solo «Tierga – Purujosa»).
                    "paradas": nombres_tramo,
                    "paradas_cortas": _acortar_lista_paradas(nombres_tramo),
                })
            inicio = None
    return tramos
