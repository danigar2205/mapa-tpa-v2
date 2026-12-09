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
from ..data import indice as indice
from . import recorrido as recorrido


# Prefijos de tipo de vía: si el nombre de una parada empieza por uno,
# la localidad no está en el nombre («Av. Zaragoza, 20» no es de
# Zaragoza capital ni de ningún pueblo deducible del nombre).
_PREFIJOS_TIPO_VIA = {
    "av", "avda", "avenida",
    "c/", "cl", "calle",
    "ctra", "carretera",
    "pso", "paseo",
    "pl", "plaza",
    "rda", "ronda",
    "cno", "camino",
    "trva", "travesia", "travesía",
    "psj", "pasaje",
    "pol", "poligono", "polígono",
    "gta", "glorieta",
}


def extraer_localidad_parada_gtfs(nombre_parada):
    """Devuelve la localidad de un nombre de parada GTFS.

    Los nombres siguen el patrón «Localidad. Descripción» (p. ej.
    «Zaragoza. Estación Intermodal» -> «Zaragoza»); sin punto se devuelve
    el nombre tal cual (la parada es la localidad). No inventa nada: es
    un recorte del dato real. Si el nombre empieza por un tipo de vía
    («Av.», «C/», «Pso.», ...) la localidad no está en el nombre y se
    devuelve None, nunca el prefijo («Av», «Pso», ...).
    """
    texto = str(nombre_parada or "").strip()
    if not texto:
        return None
    if texto.casefold().startswith("c/"):
        return None
    primer_token = texto.split(None, 1)[0].casefold().rstrip(".")
    if primer_token in _PREFIJOS_TIPO_VIA:
        return None
    localidad = texto.split(".", 1)[0].strip()
    return localidad or None


def resolver_sentido_llegada_gtfs(dataset, trip_id, direction_id_rt, destino_actual, indice_viajes=None):
    """Devuelve (sentido, headsign, direction_id) para una llegada.

    El trip_headsign GTFS es el nombre del corredor («Fraga - Zaragoza por
    Pueblos») y es idéntico en ambos sentidos, así que no distingue el
    sentido: el sentido legible es la localidad de la última parada del
    viaje (el término real). Si el viaje no está en los datos estáticos,
    el sentido NO cae al headsign genérico: se usa el destino ya calculado
    solo si es distinto del headsign genérico, y si tampoco hay direction_id
    fiable, el sentido es "Sentido no disponible" (con la dirección cuando
    se conoce, para no mezclar los dos sentidos en el mismo grupo).
    No se inventa ningún destino.
    """
    headsign = None
    direction_id_estatico = None
    if indice_viajes is None:
        indice_viajes = indice.construir_indice_viajes_gtfs(dataset)
    if trip_id:
        headsign, direction_id_estatico = indice_viajes.get(str(trip_id), (None, None))

    direction_id = None
    try:
        if direction_id_rt is not None:
            direction_id = int(direction_id_rt)
    except (TypeError, ValueError):
        direction_id = None
    if direction_id not in (0, 1):
        direction_id = direction_id_estatico

    destino_final = obtener_destino_final_viaje_gtfs(dataset, trip_id) if trip_id else None
    sentido = extraer_localidad_parada_gtfs(destino_final)
    if not sentido:
        destino_limpio = str(destino_actual or "").strip()
        # Genérico es el nombre del corredor ("A - B ..."), idéntico en
        # ambos sentidos. Un destino de una sola localidad ("Fraga") sí
        # distingue el sentido y se puede usar.
        headsign_generico = (
            " - " in str(headsign or "")
            or " - " in destino_limpio
            or not destino_limpio
        )
        if destino_limpio and not headsign_generico:
            sentido = destino_limpio
        elif direction_id in (0, 1):
            sentido = "Sentido no disponible (dirección " + str(direction_id) + ")"
        else:
            sentido = "Sentido no disponible"
    return sentido, headsign, direction_id


def servicio_activo_gtfs(service_id, fecha, horario=None):
    """Aplica calendar.txt y calendar_dates.txt para el GTFS indicado."""
    horario = horario if horario is not None else state.GTFS_T05_SCHEDULE
    fecha_gtfs = fecha.strftime("%Y%m%d")
    for excepcion in horario.get("exceptions", []):
        if excepcion.get("service_id") == service_id and excepcion.get("date") == fecha_gtfs:
            return str(excepcion.get("exception_type")) == "1"

    servicio = horario.get("services", {}).get(service_id)
    if not servicio:
        return False

    try:
        inicio = datetime.strptime(
            str(servicio.get("start_date", "")), "%Y%m%d"
        ).date()
        fin = datetime.strptime(
            str(servicio.get("end_date", "")), "%Y%m%d"
        ).date()
    except (TypeError, ValueError):
        return False
    if not inicio <= fecha <= fin:
        return False

    campos_dias = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    return str(servicio.get(campos_dias[fecha.weekday()], "0")) == "1"


def obtener_vigencia_gtfs(horario):
    """Devuelve la última fecha cubierta por los calendarios y excepciones GTFS."""
    fechas = []
    for servicio in horario.get("services", {}).values():
        try:
            fechas.append(datetime.strptime(
                str(servicio.get("end_date", "")), "%Y%m%d"
            ).date())
        except (TypeError, ValueError):
            pass
    for excepcion in horario.get("exceptions", []):
        try:
            fechas.append(datetime.strptime(
                str(excepcion.get("date", "")), "%Y%m%d"
            ).date())
        except (TypeError, ValueError):
            pass
    return max(fechas) if fechas else None


def obtener_proxima_fecha_servicio_gtfs(horario, service_ids, fecha_inicio, fecha_fin):
    """
    Busca el primer día posterior con servicio para alguno de los calendarios
    asociados a esta parada. Aplica calendar_dates.txt antes del calendario semanal.
    """
    ids = {str(service_id) for service_id in service_ids if service_id}
    if not ids or fecha_inicio > fecha_fin:
        return None

    excepciones = {}
    for excepcion in horario.get("exceptions", []):
        clave = (
            str(excepcion.get("service_id", "")),
            str(excepcion.get("date", ""))
        )
        # Mantener la primera coincidencia, igual que servicio_activo_gtfs.
        if clave not in excepciones:
            excepciones[clave] = str(excepcion.get("exception_type", ""))

    campos_dias = (
        "monday", "tuesday", "wednesday", "thursday",
        "friday", "saturday", "sunday"
    )
    servicios_preparados = {}
    for service_id in ids:
        servicio = horario.get("services", {}).get(service_id)
        if not servicio:
            servicios_preparados[service_id] = None
            continue
        try:
            inicio = datetime.strptime(
                str(servicio.get("start_date", "")), "%Y%m%d"
            ).date()
            fin = datetime.strptime(
                str(servicio.get("end_date", "")), "%Y%m%d"
            ).date()
            servicios_preparados[service_id] = (servicio, inicio, fin)
        except (TypeError, ValueError):
            servicios_preparados[service_id] = None

    fecha = fecha_inicio
    while fecha <= fecha_fin:
        fecha_gtfs = fecha.strftime("%Y%m%d")
        for service_id in ids:
            excepcion = excepciones.get((service_id, fecha_gtfs))
            if excepcion is not None:
                if excepcion == "1":
                    return fecha
                continue

            preparado = servicios_preparados.get(service_id)
            if not preparado:
                continue
            servicio, inicio, fin = preparado
            if inicio <= fecha <= fin and str(
                servicio.get(campos_dias[fecha.weekday()], "0")
            ) == "1":
                return fecha
        fecha += timedelta(days=1)

    return None


def normalizar_nombre_parada_gtfs(valor):
    """Normaliza nombres para comparar destinos aunque GTFS añada puntuación."""
    texto = unicodedata.normalize("NFKD", str(valor or "").casefold())
    sin_acentos = "".join(
        caracter for caracter in texto if not unicodedata.combining(caracter)
    )
    # En GTFS algunos destinos llevan un punto final (p. ej. «Castejón de
    # Monegros.») y el nombre de la parada no. Convertimos la puntuación en
    # espacios para que ambos nombres se comparen como la misma localidad.
    return " ".join(
        "".join(caracter if caracter.isalnum() or caracter.isspace() else " "
                for caracter in sin_acentos).split()
    )


def obtener_ultima_parada_id_viaje_gtfs(dataset, trip_id):
    """Devuelve el stop_id terminal de un viaje usando stop_sequence del lookup."""
    secuencias = dataset.get("lookup", {}).get("trips", {}).get(str(trip_id), {})
    if not isinstance(secuencias, dict) or not secuencias:
        return None
    try:
        ultima_secuencia = max(secuencias, key=lambda valor: int(valor))
    except (TypeError, ValueError):
        ultima_secuencia = max(secuencias)
    stop_id = secuencias.get(ultima_secuencia)
    return str(stop_id) if stop_id else None


def secuencia_lookup_viaje(dataset, trip_id):
    """{stop_id: secuencia} real de un viaje segun el lookup, o {}.

    La secuencia real vive en el lookup (trips[trip_id] = {seq: stop_id});
    los stop_times del dataset no siempre traen stop_sequence: la T05 no
    la trae (todos valen 0) y ordenar por (secuencia, stop_id) dejaba las
    paradas en orden alfabetico de UUID. Si el viaje no esta en el lookup
    se devuelve {} y quien ordene debe conservar el orden de fichero.
    """
    secuencias = (dataset.get("lookup") or {}).get("trips", {}).get(
        str(trip_id), {})
    if not isinstance(secuencias, dict) or not secuencias:
        return {}
    seq_por_parada = {}
    for texto_seq, stop_id in secuencias.items():
        try:
            seq_por_parada.setdefault(str(stop_id), int(texto_seq))
        except (TypeError, ValueError):
            continue
    return seq_por_parada


def es_ultima_parada_viaje_gtfs(dataset, registro):
    """Indica si el registro corresponde al término real de esa expedición."""
    stop_id_final = obtener_ultima_parada_id_viaje_gtfs(
        dataset, registro.get("trip_id")
    )
    return bool(
        stop_id_final and
        str(registro.get("stop_id") or "") == stop_id_final
    )


def obtener_destino_final_viaje_gtfs(dataset, trip_id):
    """Obtiene el nombre de la última parada del viaje."""
    stop_id = obtener_ultima_parada_id_viaje_gtfs(dataset, trip_id)
    if not stop_id:
        return None
    return dataset.get("lookup", {}).get("stops", {}).get(stop_id)


def resolver_destino_horario_gtfs(concesion, registro, info_ruta, dataset):
    """
    Devuelve el destino concreto del viaje, no el nombre general de la línea.

    Algunos GTFS publican como trip_headsign el nombre completo del corredor
    (por ejemplo, «Teruel - Zaragoza»), que no distingue el sentido. En ese
    caso se usa la última parada del viaje. Los headsign específicos, como
    «Fraga» a secas, se conservan. Esto vale también para T05: su headsign
    «Fraga - Zaragoza por Pueblos» es el nombre del corredor y es idéntico
    en ambos sentidos, así que sin la última parada no se distingue si el
    autobús va hacia Fraga o hacia Zaragoza.
    """
    headsign = str(registro.get("headsign") or "").strip()
    nombre_ruta = str(info_ruta.get("long_name") or "").strip()

    headsign_generico = (
        not headsign or
        (nombre_ruta and headsign.casefold() == nombre_ruta.casefold())
    )
    if headsign_generico:
        destino_final = obtener_destino_final_viaje_gtfs(
            dataset, registro.get("trip_id")
        )
        if destino_final:
            return destino_final

    return headsign or nombre_ruta or "Destino no disponible"


def segundos_horario_gtfs(valor):
    """Convierte una hora GTFS, admitiendo horas superiores a 24:00."""
    try:
        horas, minutos, segundos = (int(parte) for parte in str(valor).split(":"))
        if horas < 0 or minutos not in range(60) or segundos not in range(60):
            return None
        return horas * 3600 + minutos * 60 + segundos
    except (TypeError, ValueError):
        return None
