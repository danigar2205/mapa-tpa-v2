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
from . import demanda as demanda
from . import horarios as horarios


def sentidos_recorrido_linea(dataset, route_id, info_ruta):
    """Recorrido ordenado de una línea, por sentido, con su demanda.

    Devuelve [{"direccion", "destino", "paradas": [{"id", "name",
    "a_demanda"}], "tramos_a_demanda": [...]}]. El orden se obtiene de
    los viajes del horario: se parte del viaje más largo de cada sentido
    y se insertan las paradas que solo aparecen en otros viajes (desvíos
    por variante, p. ej. Moneva/Plenas en la T12-20) entre sus vecinas de
    ese viaje.
    """
    mapa = dataset.get("map") or {}
    horario = dataset.get("schedule") or {}
    nombres = dict((dataset.get("lookup") or {}).get("stops", {}) or {})
    for paradas in mapa.get("stops", {}).values():
        for parada in paradas:
            sid = str(parada.get("id") or parada.get("stop_id") or "")
            if sid and sid not in nombres:
                nombres[sid] = parada.get("name", sid)

    # Viajes agrupados por trip_id, con sus pasos en orden de recorrido.
    # La secuencia real esta en el lookup; los stop_times no siempre la
    # traen (la T05 no: todos valen 0). Se guarda tambien el indice de
    # fichero para conservar ese orden cuando no hay lookup.
    viajes = {}
    for indice, registro in enumerate(horario.get("stop_times", [])):
        if registro.get("route_id") != route_id:
            continue
        try:
            direccion = int(registro.get("direction_id"))
            secuencia = int(registro.get("stop_sequence") or 0)
        except (TypeError, ValueError):
            continue
        if direccion not in (0, 1):
            continue
        trip_id = str(registro.get("trip_id") or "")
        stop_id = str(registro.get("stop_id") or "")
        if not trip_id or not stop_id:
            continue
        viajes.setdefault(trip_id, (direccion, []))[1].append(
            (indice, secuencia, stop_id))

    sentidos = []
    for direccion in (0, 1):
        listas = []
        for trip_id, (dir_viaje, pasos) in viajes.items():
            if dir_viaje != direccion:
                continue
            seq_por_parada = horarios.secuencia_lookup_viaje(
                dataset, trip_id)
            if seq_por_parada:
                # La secuencia del lookup manda; lo que no este en el
                # lookup queda al final, en orden de fichero.
                pasos_ordenados = [
                    sid for _, _, sid in sorted(
                        pasos,
                        key=lambda p: (
                            seq_por_parada.get(p[2], 10 ** 9 + p[0]), p[0]),
                    )
                ]
            else:
                # Sin lookup: orden estable solo por secuencia (nunca por
                # stop_id) = orden de fichero de stop_times.
                pasos_ordenados = [
                    sid for _, _, sid in sorted(
                        pasos, key=lambda p: (p[1], p[0]))
                ]
            if pasos_ordenados:
                listas.append(pasos_ordenados)
        if not listas:
            continue
        listas.sort(key=len, reverse=True)
        orden = list(listas[0])
        for lista in listas[1:]:
            for sid in lista:
                if sid in orden:
                    continue
                # Insertar entre sus vecinas de este viaje.
                indice = lista.index(sid)
                insertado = False
                for siguiente in lista[indice + 1:]:
                    if siguiente in orden:
                        orden.insert(orden.index(siguiente), sid)
                        insertado = True
                        break
                if insertado:
                    continue
                for anterior in reversed(lista[:indice]):
                    if anterior in orden:
                        orden.insert(orden.index(anterior) + 1, sid)
                        insertado = True
                        break
                if not insertado:
                    orden.append(sid)
        paradas = [
            {
                "id": sid,
                "name": nombres.get(sid, sid),
                "a_demanda": demanda.parada_a_la_demanda(
                    info_ruta, sid, direccion),
            }
            for sid in orden
        ]
        sentidos.append({
            "direccion": direccion,
            "destino": nombres.get(orden[-1], orden[-1]) if orden else "",
            "paradas": paradas,
            "tramos_a_demanda": demanda.tramos_a_demanda_recorrido(paradas),
        })
    return sentidos
