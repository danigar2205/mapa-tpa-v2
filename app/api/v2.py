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
from ..data import catalogo as catalogo
from ..data import correcciones as correcciones
from ..data import datasets as datasets
from ..data import indice as indice
from ..dominio import demanda as demanda
from ..dominio import horarios as horarios
from ..dominio import recorrido as recorrido
from ..gtfsrt import cliente as cliente
from ..gtfsrt import llegadas as llegadas
from ..gtfsrt import vehiculos as vehiculos

bp = Blueprint("api_v2", __name__, url_prefix="/api/v2")

def _construir_mapa(dataset, codigo):
    """Rutas y paradas fusionadas de una codigo (logica de /api/mapa v1).

    Devuelve (rutas, paradas). La regla del rojo exclusivo vive aqui y la
    usan tambien la busqueda y el detalle de parada.
    """
    dataset = state.obtener_dataset_gtfs(codigo)
    mapa = dataset["map"]
    rutas = []
    paradas_por_id = {}
    for route_id, info in mapa.get("routes", {}).items():
        rutas.append({
            "route_id": route_id,
            "short_name": info.get("short_name", codigo),
            "long_name": info.get("long_name", ""),
            "color": "#" + str(info.get("color", "2563EB")).lstrip("#"),
            "a_demanda": bool(info.get("a_demanda")),
            "telefono_reserva": info.get("telefono_reserva", "") or "",
            "nota_reserva": info.get("nota_reserva", "") or "",
            "paradas_a_demanda": list(info.get("a_demanda_paradas") or []),
        })
        nombre_linea = info.get("short_name", codigo)
        for parada_original in mapa.get("stops", {}).get(nombre_linea, []):
            parada = dict(parada_original)
            parada["concesion"] = codigo
            stop_id = str(parada.get("id") or parada.get("stop_id") or "")
            if not stop_id:
                continue
            if stop_id not in paradas_por_id:
                parada["lineas"] = []
                paradas_por_id[stop_id] = parada
            if nombre_linea not in paradas_por_id[stop_id]["lineas"]:
                paradas_por_id[stop_id]["lineas"].append(nombre_linea)

    paradas = list(paradas_por_id.values())
    rutas_por_nombre = {r["short_name"]: r for r in rutas}
    for parada in paradas:
        parada["lineas"].sort()
        # Rojo en el mapa solo si la parada es exclusivamente a la
        # demanda: todas las líneas que paran en ella son a la demanda
        # para esa parada. Una parada mixta (p. ej. Blesa: la T12-20
        # normal y la T12-53 a la demanda, o Calatayud Estación: solo
        # la T13-68 a la demanda) no va en rojo; la demanda se indica
        # en el popup de la parada y en el recorrido de cada línea.
        ids_parada = {
            str(parada.get("id") or parada.get("stop_id") or "")
        } | {
            str(valor) for valor in (parada.get("stop_ids") or []) if valor
        }
        ids_parada.discard("")
        exclusiva = True
        for nombre_linea in parada["lineas"]:
            info = rutas_por_nombre.get(nombre_linea) or {}
            if bool(info.get("a_demanda")):
                continue
            demanda = {
                str(valor) for valor in (info.get("paradas_a_demanda") or [])
            }
            if not (ids_parada & demanda):
                exclusiva = False
                break
        parada["a_demanda_exclusiva"] = bool(parada["lineas"]) and exclusiva

    return rutas, paradas


@bp.route("/concesiones/<linea>/mapa", methods=["GET"])
def get_mapa_lineas(linea):
    """Devuelve las paradas GTFS y las líneas que pasan por cada una."""
    concesion = linea.upper()
    if concesion not in datasets.CATALOGO_CONCESIONES:
        return jsonify({"error": "Concesión no reconocida", "routes": [], "stops": []}), 404

    dataset = state.obtener_dataset_gtfs(concesion)
    rutas, paradas = _construir_mapa(dataset, concesion)
    return jsonify({
        "concesion": concesion,
        "routes": rutas,
        "stops": paradas,
        "funciones": {
            "paradas": dataset["has_map"],
            "horarios": dataset["has_schedules"],
            "tiempo_real": dataset["has_realtime"],
        }
    })


@bp.route("/lineas/<concesion>/<linea>/recorrido", methods=["GET"])
def get_recorrido_linea(concesion, linea):
    """Recorrido ordenado de una línea, con las paradas a la demanda.

    Vista de la línea: las paradas en el orden del recorrido (no
    alfabético), por sentido, marcando las que son a la demanda
    (línea entera o solo algunas paradas, según el PDF oficial) y el
    teléfono de reserva. El orden se obtiene de los viajes del horario:
    se parte del viaje más largo de cada sentido y se insertan las
    paradas que solo aparecen en otros viajes (desvíos por variante,
    p. ej. Moneva/Plenas en la T12-20) entre sus vecinas de ese viaje.
    """
    codigo = str(concesion or "").upper()
    if codigo not in datasets.CATALOGO_CONCESIONES:
        return jsonify({"error": "Concesión no reconocida"}), 404
    dataset = state.obtener_dataset_gtfs(codigo)
    mapa = dataset["map"]
    nombre_buscado = str(linea or "").upper()
    info_ruta = None
    route_id = None
    for rid, info in mapa.get("routes", {}).items():
        if str(info.get("short_name", "")).upper() == nombre_buscado:
            info_ruta = info
            route_id = rid
            break
    if info_ruta is None:
        return jsonify({"error": "Línea no encontrada"}), 404

    sentidos = recorrido.sentidos_recorrido_linea(dataset, route_id, info_ruta)

    # ?fecha= (por defecto hoy): hora de paso proxima de cada parada.
    fecha_texto = request.args.get("fecha")
    try:
        fecha = (
            datetime.strptime(fecha_texto, "%Y-%m-%d").date()
            if fecha_texto else datetime.now(config.ZONA_HORARIA).date()
        )
    except ValueError:
        return jsonify({"error": "Fecha no válida"}), 400
    proximas = _horas_proximas(dataset, route_id, fecha)
    coordenadas = {}
    for paradas_linea in mapa.get("stops", {}).values():
        for parada in paradas_linea:
            sid = str(parada.get("id") or parada.get("stop_id") or "")
            if sid and sid not in coordenadas:
                coordenadas[sid] = parada
    for sentido in sentidos:
        direccion = sentido.get("direccion")
        for parada in sentido.get("paradas", []):
            sid = str(parada.get("id") or "")
            info_parada = coordenadas.get(sid) or {}
            parada["localidad"] = horarios.extraer_localidad_parada_gtfs(
                parada.get("name", ""))
            parada["lat"] = info_parada.get("lat")
            parada["lon"] = info_parada.get("lon")
            parada["hora_proxima"] = proximas.get((sid, direccion))

    return jsonify({
        "concesion": codigo,
        "linea": info_ruta.get("short_name", nombre_buscado),
        "long_name": info_ruta.get("long_name", ""),
        "operador": catalogo.OPERADORES.get(codigo, ""),
        "color": "#" + str(info_ruta.get("color", "2563EB")).lstrip("#"),
        "a_demanda": bool(info_ruta.get("a_demanda")),
        "telefono_reserva": info_ruta.get("telefono_reserva", "") or "",
        "nota_reserva": info_ruta.get("nota_reserva", "") or "",
        "paradas_a_demanda": list(info_ruta.get("a_demanda_paradas") or []),
        "fecha": fecha.isoformat(),
        "sentidos": sentidos,
    })


@bp.route("/concesiones", methods=["GET"])
def get_concesiones():
    """Catálogo público: activa solo las concesiones revisadas (ver
    CONCESIONES_REVISADAS en gtfs_datasets.py) que tengan datos cargados."""
    return jsonify({"concesiones": catalogo.construir_catalogo_publico_v2(state.GTFS_DATASETS)})


@bp.route("/paradas/<stop_id>/llegadas", methods=["GET"])
def get_llegadas_parada(stop_id):
    """Próximas llegadas para una parada de una concesión."""
    concesion = request.args.get("concesion", "T05").upper()
    dataset = state.obtener_dataset_gtfs(concesion)
    ids_disponibles = set()
    for paradas in dataset["map"].get("stops", {}).values():
        for parada in paradas:
            ids_disponibles.update(
                str(valor) for valor in (parada.get("stop_ids") or [
                    parada.get("id") or parada.get("stop_id") or ""
                ]) if valor
            )

    if str(stop_id) not in ids_disponibles:
        return jsonify({"error": "Parada no encontrada", "llegadas": []}), 404

    ids_solicitados = {str(stop_id)}
    ids_parametro = request.args.get("stop_ids", "")
    ids_solicitados.update(
        valor.strip() for valor in ids_parametro.split(",") if valor.strip()
    )
    ids_consultados = ids_solicitados.intersection(ids_disponibles)
    return jsonify(llegadas.obtener_llegadas_en_tiempo_real(
        stop_id, concesion, ids_consultados
    ))


def obtener_horarios_parada(stop_id, concesion="T05", fecha_texto=None,
                            stop_ids_texto=""):
    """Salidas programadas de una parada (funcion pura).

    Devuelve (codigo_http, payload) con la misma forma que
    GET /api/paradas/<id>/horarios de la v1.
    """
    concesion = str(concesion or "T05").upper()
    dataset = state.obtener_dataset_gtfs(concesion)
    horario = dataset["schedule"]
    ids_disponibles = set()
    for paradas in dataset["map"].get("stops", {}).values():
        for parada in paradas:
            ids_disponibles.update(
                str(valor) for valor in (parada.get("stop_ids") or [
                    parada.get("id") or parada.get("stop_id") or ""
                ]) if valor
            )
    ids_solicitados = {str(stop_id)}
    ids_parametro = stop_ids_texto or ""
    ids_solicitados.update(valor.strip() for valor in ids_parametro.split(",") if valor.strip())
    ids_consultados = ids_solicitados.intersection(ids_disponibles)
    if str(stop_id) not in ids_disponibles:
        return 404, {"error": "Parada no encontrada", "horarios": []}

    # Nombres del marcador fusionado: se ocultan los servicios cuyo destino
    # vuelve a ser exactamente esta misma parada/estación.
    nombres_parada_marcada = set()
    for paradas in dataset["map"].get("stops", {}).values():
        for parada in paradas:
            ids_parada = {
                str(valor) for valor in (parada.get("stop_ids") or [
                    parada.get("id") or parada.get("stop_id") or ""
                ]) if valor
            }
            if ids_parada.intersection(ids_consultados):
                nombres_parada_marcada.add(
                    horarios.normalizar_nombre_parada_gtfs(parada.get("name"))
                )

    vigencia_fecha = horarios.obtener_vigencia_gtfs(horario)
    vigencia_hasta = vigencia_fecha.isoformat() if vigencia_fecha else None

    try:
        fecha = (
            datetime.strptime(fecha_texto, "%Y-%m-%d").date()
            if fecha_texto else datetime.now(config.ZONA_HORARIA).date()
        )
    except ValueError:
        return 400, {
            "error": "Fecha no válida",
            "horarios": [],
            "vigencia_gtfs_hasta": vigencia_hasta
        }

    hoy = datetime.now(config.ZONA_HORARIA).date()
    fecha_fuera_de_vigencia = (
        fecha > vigencia_fecha if vigencia_fecha else fecha > hoy
    )
    if fecha < hoy or fecha_fuera_de_vigencia:
        limite = (
            " El horario GTFS está disponible hasta " + vigencia_hasta + "."
            if vigencia_hasta else " No hay una vigencia futura de horarios disponible."
        )
        return 400, {
            "error": "La fecha debe estar entre hoy y el final de la vigencia GTFS." + limite,
            "horarios": [],
            "vigencia_gtfs_hasta": vigencia_hasta
        }

    ahora = datetime.now(config.ZONA_HORARIA)
    salidas_programadas = []
    servicios_en_parada = set()
    # Tramos a la demanda por ruta y sentido (perezoso, una vez por ruta):
    # el popup enseña el tramo aunque la parada pulsada no sea a la
    # demanda (p. ej. desde Calatayud en la T13-08, Tierga–Purujosa).
    tramos_por_ruta = {}
    for registro in horario.get("stop_times", []):
        if str(registro.get("stop_id")) not in ids_consultados:
            continue
        # La última parada de cada expedición no es una salida hacia sí misma.
        if horarios.es_ultima_parada_viaje_gtfs(dataset, registro):
            continue

        segundos = horarios.segundos_horario_gtfs(
            registro.get("departure_time") or registro.get("arrival_time")
        )
        if segundos is None:
            continue

        info_ruta = horario.get("routes", {}).get(registro.get("route_id"), {})
        destino = horarios.resolver_destino_horario_gtfs(
            concesion, registro, info_ruta, dataset
        )
        if horarios.normalizar_nombre_parada_gtfs(destino) in nombres_parada_marcada:
            continue

        # Sentido de la salida programada: el headsign puede ser el nombre
        # genérico del corredor («Fraga - Zaragoza por Pueblos»), idéntico
        # en ambos sentidos, así que el sentido es la localidad de la última
        # parada del viaje (Fraga o Zaragoza). Sin esto, todas las salidas
        # de T05-01 se agrupaban juntas y la de las 19:42 a Zaragoza no se
        # distinguía de las de las 16:46 y 18:31 a Fraga. El destino que se
        # enseña es esa localidad, igual que en las llegadas en tiempo real,
        # para que el emparejamiento entre programado y tiempo real funcione.
        try:
            direccion_registro = int(registro.get("direction_id"))
        except (TypeError, ValueError):
            direccion_registro = None
        sentido, headsign, direccion_final = horarios.resolver_sentido_llegada_gtfs(
            dataset, registro.get("trip_id"), direccion_registro, destino
        )

        service_id = registro.get("service_id")
        if service_id:
            servicios_en_parada.add(str(service_id))
        if not horarios.servicio_activo_gtfs(service_id, fecha, horario):
            continue

        instante = datetime.combine(
            fecha, datetime.min.time(), tzinfo=config.ZONA_HORARIA
        ) + timedelta(seconds=segundos)
        # Una salida programada ya pasada no se muestra como "Llegando":
        # si su hora ya pasó, se retira (antes se conservaba hasta 1 min).
        if fecha == hoy and instante < ahora:
            continue

        # Tramo a la demanda de esta línea en este sentido (solo si la
        # línea es parcial en ese sentido; si es entera o no tiene
        # demanda, la lista queda vacía).
        route_id_registro = registro.get("route_id")
        if route_id_registro not in tramos_por_ruta:
            tramos_por_ruta[route_id_registro] = {
                sentido_rec["direccion"]: sentido_rec.get("tramos_a_demanda", [])
                for sentido_rec in recorrido.sentidos_recorrido_linea(
                    dataset, route_id_registro, info_ruta
                )
            }
        direccion_tramo = (
            direccion_registro
            if direccion_registro is not None
            else direccion_final
        )
        tramo_a_demanda = (
            tramos_por_ruta[route_id_registro].get(direccion_tramo, [])
            if direccion_tramo is not None
            else []
        )

        salidas_programadas.append({
            "linea": info_ruta.get("short_name", concesion),
            "destino": sentido,
            "sentido": sentido,
            "headsign": headsign,
            "hora": instante.strftime("%H:%M"),
            "timestamp": int(instante.timestamp()),
            "a_demanda": demanda.parada_a_la_demanda(info_ruta, registro.get("stop_id")),
            "telefono_reserva": info_ruta.get("telefono_reserva", "") or "",
            "nota_reserva": info_ruta.get("nota_reserva", "") or "",
            "tramo_a_demanda": tramo_a_demanda,
            "direccion": str(
                direccion_final
                if direccion_final is not None
                else registro.get("direction_id", "")
            ),
            "direction_id": direccion_final,
            "trip_id": registro.get("trip_id"),
            "fuente": "Horario oficial"
        })

    salidas_programadas.sort(key=lambda item: item["timestamp"])
    proxima_fecha = None
    if not salidas_programadas and vigencia_fecha and fecha < vigencia_fecha:
        proxima_fecha = horarios.obtener_proxima_fecha_servicio_gtfs(
            horario,
            servicios_en_parada,
            fecha + timedelta(days=1),
            vigencia_fecha
        )

    return 200, {
        "fecha": fecha.isoformat(),
        "horarios": salidas_programadas,
        "vigencia_gtfs_hasta": vigencia_hasta,
        "proxima_fecha_disponible": (
            proxima_fecha.isoformat() if proxima_fecha else None
        ),
        "mensaje": None if salidas_programadas else "El GTFS no contiene salidas para esta parada en la fecha seleccionada."
    }


@bp.route("/paradas/<stop_id>/horarios", methods=["GET"])
def get_horarios_parada(stop_id):
    """Devuelve salidas programadas para la concesión solicitada."""
    estado, payload = obtener_horarios_parada(
        stop_id,
        request.args.get("concesion", "T05"),
        request.args.get("fecha"),
        request.args.get("stop_ids", ""),
    )
    return jsonify(payload), estado


# ---------------------------------------------------------------------------
# Endpoints nuevos de la API v2 (DESIGN.md §3.2)
# ---------------------------------------------------------------------------

def _horas_proximas(dataset, route_id, fecha):
    """{(stop_id, direction_id): "HH:MM"} de la proxima expedicion.

    Por sentido, todas las horas pertenecen a UNA sola expedicion: la
    proxima (la primera salida desde la primera parada del sentido que
    aun no ha pasado, activa ese dia). Las paradas que esa expedicion no
    sirve quedan sin hora: nunca se toma la hora de otra expedicion (p.
    ej. Plenas no muestra las 18:28 dentro de la expedicion de las
    10:00 de la T12-20, que va por Moneva). Sin datos -> {} (nunca se
    inventa una hora).
    """
    horario = dataset.get("schedule", {})
    ahora = datetime.now(config.ZONA_HORARIA)
    es_hoy = fecha == ahora.date()
    # Viajes de la ruta activos ese dia, con su primera salida (la hora
    # mas temprana del viaje: las horas crecen a lo largo del recorrido)
    # y sus horas de paso por parada.
    viajes = {}
    for registro in horario.get("stop_times", []):
        if str(registro.get("route_id")) != str(route_id):
            continue
        if not horarios.servicio_activo_gtfs(
                registro.get("service_id"), fecha, horario):
            continue
        try:
            direccion = int(registro.get("direction_id"))
        except (TypeError, ValueError):
            continue
        if direccion not in (0, 1):
            continue
        segundos = horarios.segundos_horario_gtfs(
            registro.get("departure_time") or registro.get("arrival_time"))
        if segundos is None:
            continue
        instante = datetime.combine(
            fecha, datetime.min.time(), tzinfo=config.ZONA_HORARIA
        ) + timedelta(seconds=segundos)
        trip_id = str(registro.get("trip_id") or "")
        if not trip_id:
            continue
        viaje = viajes.setdefault(trip_id, {
            "direccion": direccion,
            "primera_salida": None,
            "horas": {},
        })
        if (viaje["primera_salida"] is None
                or instante < viaje["primera_salida"]):
            viaje["primera_salida"] = instante
        sid = str(registro.get("stop_id") or "")
        hora = instante.strftime("%H:%M")
        if sid and (sid not in viaje["horas"]
                    or hora < viaje["horas"][sid]):
            viaje["horas"][sid] = hora
    proximas = {}
    for direccion in (0, 1):
        candidatos = [v for v in viajes.values()
                      if v["direccion"] == direccion]
        if es_hoy:
            candidatos = [v for v in candidatos
                          if v["primera_salida"] >= ahora]
        if not candidatos:
            continue
        proximo = min(candidatos, key=lambda v: v["primera_salida"])
        for sid, hora in proximo["horas"].items():
            proximas[(sid, direccion)] = hora
    return proximas


def _error(mensaje, codigo_http, **extra):
    payload = {"error": mensaje, "codigo": "ERROR"}
    payload.update(extra)
    return jsonify(payload), codigo_http


@bp.route("/estado", methods=["GET"])
def get_estado():
    """Salud global: vigencia GTFS, concesiones revisadas y feeds RT (v2)."""
    correc = correcciones.cargar_correcciones(state.DATA_DIR)
    resumen = correcciones.resumen_correcciones(correc)
    vigencias = []
    for codigo in datasets.CONCESIONES_REVISADAS:
        dataset = state.obtener_dataset_gtfs(codigo)
        vigencia = horarios.obtener_vigencia_gtfs(dataset.get("schedule", {}))
        if vigencia:
            vigencias.append(vigencia)
    vigencia_hasta = max(vigencias).isoformat() if vigencias else None
    feeds_rt = {}
    for codigo in sorted(datasets.CONCESIONES_CON_TIEMPO_REAL):
        estado_feed = {"vehiclepositions": "sin datos",
                       "tripupdates": "sin datos", "actualizado": None}
        for familia, clave in (("vehiclepositions", "vehiclepositions"),
                               ("tripupdates", "tripupdates")):
            for url in (config.FUENTES_GTFSRT_POR_CONCESION
                        .get(codigo, {}).get(familia, [])):
                entrada = state.CACHE_RESPUESTAS_GTFSRT.get((familia, url))
                if not entrada:
                    continue
                antiguedad = time.monotonic() - entrada.get("timestamp", 0)
                if entrada.get("status_code") == 200 and entrada.get("content"):
                    estado_feed[clave] = "ok" if antiguedad < 30 else "obsoleto"
                else:
                    estado_feed[clave] = "error"
                estado_feed["actualizado"] = datetime.fromtimestamp(
                    time.time() - antiguedad,
                    tz=config.ZONA_HORARIA).strftime("%H:%M:%S")
                break
        feeds_rt[codigo] = estado_feed
    return jsonify({
        "app": "mapa-tpa-v2",
        "vigencia_gtfs_hasta": vigencia_hasta,
        "concesiones_revisadas": sorted(datasets.CONCESIONES_REVISADAS),
        "tiempo_real_concesiones": sorted(datasets.CONCESIONES_CON_TIEMPO_REAL),
        "feeds_rt": feeds_rt,
        "version_datos": (
            "2026-12-03+correcciones v"
            f"{resumen.get('version') or 1}"
        ),
    })


@bp.route("/concesiones/<codigo>", methods=["GET"])
def get_concesion(codigo):
    """Detalle de una concesion: catalogo + numero de lineas y paradas."""
    codigo = str(codigo or "").upper()
    catalogo_v2 = catalogo.construir_catalogo_publico_v2(state.GTFS_DATASETS)
    entrada = next((c for c in catalogo_v2 if c["codigo"] == codigo), None)
    if entrada is None:
        return _error("Concesión no reconocida", 404)
    dataset = state.obtener_dataset_gtfs(codigo)
    _, paradas = _construir_mapa(dataset, codigo)
    entrada["lineas"] = len(dataset["map"].get("routes", {}))
    entrada["paradas"] = len(paradas)
    return jsonify(entrada)


@bp.route("/concesiones/<codigo>/lineas", methods=["GET"])
def get_lineas_concesion(codigo):
    """Lista ligera de lineas de una concesion (para filtros, sin paradas)."""
    codigo = str(codigo or "").upper()
    if codigo not in datasets.CATALOGO_CONCESIONES:
        return _error("Concesión no reconocida", 404)
    dataset = state.obtener_dataset_gtfs(codigo)
    mapa = dataset["map"]
    lineas = []
    for route_id, info in mapa.get("routes", {}).items():
        nombre = info.get("short_name", codigo)
        paradas = mapa.get("stops", {}).get(nombre, [])
        lineas.append({
            "route_id": route_id,
            "short_name": nombre,
            "long_name": info.get("long_name", ""),
            "color": "#" + str(info.get("color", "2563EB")).lstrip("#"),
            "a_demanda": bool(info.get("a_demanda")),
            "telefono_reserva": info.get("telefono_reserva", "") or "",
            "nota_reserva": info.get("nota_reserva", "") or "",
            "paradas_a_demanda": list(info.get("a_demanda_paradas") or []),
            "paradas": len(paradas),
        })
    lineas.sort(key=lambda item: item["short_name"])
    return jsonify({"concesion": codigo, "lineas": lineas})


@bp.route("/lineas/buscar", methods=["GET"])
def buscar_lineas():
    """Busqueda ligera de lineas por texto (para el buscador P1).

    ?q= texto (codigo o nombre del recorrido), ?concesion= para limitar,
    ?limite= (max. 50). Solo concesiones revisadas.
    """
    texto = (request.args.get("q") or "").strip()
    if not texto:
        return _error("Indica q=", 400)
    try:
        limite = int(request.args.get("limite", "20"))
    except ValueError:
        return _error("limite no válido", 400)
    limite = max(1, min(50, limite))
    concesion_param = (request.args.get("concesion") or "").upper()
    codigos = ([concesion_param] if concesion_param
               else sorted(datasets.CONCESIONES_REVISADAS))
    for codigo in codigos:
        if codigo not in datasets.CATALOGO_CONCESIONES:
            return _error("Concesión no reconocida", 404)
    from .paradas import _normalizar_texto
    texto_norm = _normalizar_texto(texto)
    lineas = []
    for codigo in codigos:
        dataset = state.obtener_dataset_gtfs(codigo)
        mapa = dataset["map"]
        for route_id, info in mapa.get("routes", {}).items():
            nombre = str(info.get("short_name", ""))
            largo = str(info.get("long_name", ""))
            hay = texto_norm in _normalizar_texto(nombre)
            hay = hay or texto_norm in _normalizar_texto(largo)
            if not hay:
                continue
            paradas = mapa.get("stops", {}).get(nombre, [])
            lineas.append({
                "route_id": route_id,
                "short_name": nombre,
                "long_name": largo,
                "color": "#" + str(info.get("color", "2563EB")).lstrip("#"),
                "concesion": codigo,
                "operador": catalogo.OPERADORES.get(codigo, ""),
                "a_demanda": bool(info.get("a_demanda")),
                "telefono_reserva": info.get("telefono_reserva", "") or "",
                "nota_reserva": info.get("nota_reserva", "") or "",
                "paradas_a_demanda": list(
                    info.get("a_demanda_paradas") or []),
                "paradas": len(paradas),
            })
    lineas.sort(key=lambda item: item["short_name"])
    return jsonify({"lineas": lineas[:limite]})


@bp.route("/vehiculos", methods=["GET"])
def get_vehiculos():
    """Vehiculos en vivo (solo T05). ?concesion=T05&linea=T05-01 opcional.

    Misma semantica que /api/buses/<linea> v1: 200 [] sin vehiculos,
    404 concesion desconocida, 503 si ningun feed responde.
    """
    concesion = (request.args.get("concesion") or "T05").upper()
    linea = (request.args.get("linea") or "").upper()
    if concesion not in datasets.CATALOGO_CONCESIONES:
        return _error("Concesión desconocida: " + concesion, 404)
    if concesion not in datasets.CONCESIONES_CON_TIEMPO_REAL:
        return jsonify([])
    estado, payload = vehiculos.obtener_vehiculos(concesion)
    if estado != 200:
        return jsonify(payload), estado
    if linea:
        payload = [b for b in payload
                   if str(b.get("linea", "")).upper() == linea]
    respuesta = jsonify(payload)
    respuesta.headers["Cache-Control"] = "no-store"
    return respuesta


@bp.route("/viaje/<concesion>/<trip_id>", methods=["GET"])
def get_viaje(concesion, trip_id):
    """Detalle de un viaje (recorrido con programada/estimada/retraso)."""
    estado, payload = vehiculos.obtener_detalle_viaje(concesion, trip_id)
    return jsonify(payload), estado
