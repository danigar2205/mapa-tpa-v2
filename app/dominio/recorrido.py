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


# Índice por dataset (nombres + viajes agrupados por ruta),
# construido una sola vez: sentidos_recorrido_linea escaneaba TODOS
# los stop_times de la concesión y reconstruía el diccionario de
# nombres en cada llamada, y /api/v2/planos lo llama para las 352
# líneas (1,6 s en local la primera vez, mucho más en Render).
# La referencia viva al dataset evita que un id reutilizado devuelva
# el índice de otro dataset (patrón de horarios._datos_horario).
_CACHE_INDICE_RECORRIDO = {}
_BLOQUEO_INDICE_RECORRIDO = threading.Lock()


def _indice_recorrido(dataset):
    clave = id(dataset)
    with _BLOQUEO_INDICE_RECORRIDO:
        entrada = _CACHE_INDICE_RECORRIDO.get(clave)
        if entrada is not None and entrada[0] is dataset:
            return entrada[1], entrada[2]
    mapa = dataset.get("map") or {}
    horario = dataset.get("schedule") or {}
    nombres = dict((dataset.get("lookup") or {}).get("stops", {}) or {})
    for paradas in mapa.get("stops", {}).values():
        for parada in paradas:
            sid = str(parada.get("id") or parada.get("stop_id") or "")
            if sid and sid not in nombres:
                nombres[sid] = parada.get("name", sid)
    viajes_por_ruta = {}
    for indice, registro in enumerate(horario.get("stop_times", [])):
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
        viajes = viajes_por_ruta.setdefault(
            str(registro.get("route_id") or ""), {})
        viajes.setdefault(trip_id, (direccion, []))[1].append(
            (indice, secuencia, stop_id))
    with _BLOQUEO_INDICE_RECORRIDO:
        if len(_CACHE_INDICE_RECORRIDO) >= 32:
            _CACHE_INDICE_RECORRIDO.clear()
        _CACHE_INDICE_RECORRIDO[clave] = (
            dataset, nombres, viajes_por_ruta)
    return nombres, viajes_por_ruta


def sentidos_recorrido_linea(dataset, route_id, info_ruta):
    """Recorrido ordenado de una línea, por sentido, con su demanda.

    Devuelve [{"direccion", "destino", "paradas": [{"id", "name",
    "a_demanda"}], "tramos_a_demanda": [...]}]. El orden se obtiene de
    los viajes del horario: se parte del viaje más largo de cada sentido
    y se insertan las paradas que solo aparecen en otros viajes (desvíos
    por variante, p. ej. Moneva/Plenas en la T12-20) entre sus vecinas de
    ese viaje.
    """
    # Viajes agrupados por trip_id, con sus pasos en orden de recorrido.
    # La secuencia real esta en el lookup; los stop_times no siempre la
    # traen (la T05 no: todos valen 0). Se guarda tambien el indice de
    # fichero para conservar ese orden cuando no hay lookup. El índice
    # por ruta se construye una vez por dataset (ver arriba).
    nombres, viajes_por_ruta = _indice_recorrido(dataset)
    viajes = viajes_por_ruta.get(str(route_id), {})

    def _posicion_ocurrencia(orden, sid, ocurrencia):
        """Índice de la n-ésima aparición de sid en orden, o None."""
        vistas = 0
        for posicion, valor in enumerate(orden):
            if valor == sid:
                vistas += 1
                if vistas == ocurrencia:
                    return posicion
        return None

    sentidos = []
    for direccion in (0, 1):
        listas = []
        for trip_id, (dir_viaje, pasos) in viajes.items():
            if dir_viaje != direccion:
                continue
            # Orden por ocurrencia: una parada repetida en el viaje
            # (circular T15-50/T11-58, Mora en la T09-02) queda en
            # cada uno de sus sitios, no duplicada al principio.
            pasos_ordenados = [
                sid for _, _, sid in horarios.ordenar_pasos_viaje(
                    dataset, trip_id, pasos)
            ]
            # Dos pasos seguidos con el mismo stop_id son dos paradas
            # del PDF mapeadas al mismo id (p. ej. Almonacid de la
            # Cuba y su cruce): en el recorrido es una sola parada.
            sin_consecutivas = []
            for sid in pasos_ordenados:
                if not sin_consecutivas or sin_consecutivas[-1] != sid:
                    sin_consecutivas.append(sid)
            if sin_consecutivas:
                listas.append(sin_consecutivas)
        if not listas:
            continue
        listas.sort(key=len, reverse=True)
        # Listas idénticas (la mayoría de expediciones comparten
        # recorrido) no aportan nada tras la primera: fuera, y los
        # conteos de ocurrencias se llevan con contadores en vez de
        # count() sobre rebanadas (cuadrático; /planos llama a esto
        # para las 352 líneas). Misma semántica de inserción.
        vistas_listas = set()
        listas_unicas = []
        for lista in listas:
            clave_lista = tuple(lista)
            if clave_lista not in vistas_listas:
                vistas_listas.add(clave_lista)
                listas_unicas.append(lista)
        orden = list(listas_unicas[0])
        conteo_orden = {}
        for sid in orden:
            conteo_orden[sid] = conteo_orden.get(sid, 0) + 1
        for lista in listas_unicas[1:]:
            # ocurrencias[i] = apariciones de lista[i] hasta i.
            ocurrencias = []
            conteo_lista = {}
            for sid in lista:
                conteo_lista[sid] = conteo_lista.get(sid, 0) + 1
                ocurrencias.append(conteo_lista[sid])
            for indice, sid in enumerate(lista):
                if conteo_orden.get(sid, 0) >= ocurrencias[indice]:
                    continue
                # Insertar esta ocurrencia entre sus vecinas de este
                # viaje (anclando en la ocurrencia vecina, no en la
                # primera aparición de la vecina).
                insertado = False
                for siguiente_indice in range(indice + 1, len(lista)):
                    siguiente = lista[siguiente_indice]
                    if conteo_orden.get(siguiente, 0) \
                            < ocurrencias[siguiente_indice]:
                        continue
                    posicion = _posicion_ocurrencia(
                        orden, siguiente,
                        ocurrencias[siguiente_indice])
                    if posicion is not None:
                        orden.insert(posicion, sid)
                        insertado = True
                        break
                if not insertado:
                    for anterior_indice in range(indice - 1, -1, -1):
                        anterior = lista[anterior_indice]
                        if conteo_orden.get(anterior, 0) \
                                < ocurrencias[anterior_indice]:
                            continue
                        posicion = _posicion_ocurrencia(
                            orden, anterior,
                            ocurrencias[anterior_indice])
                        if posicion is not None:
                            orden.insert(posicion + 1, sid)
                            insertado = True
                            break
                if not insertado:
                    orden.append(sid)
                conteo_orden[sid] = conteo_orden.get(sid, 0) + 1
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
