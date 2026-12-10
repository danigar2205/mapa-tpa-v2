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
    if concesion not in datasets.CONCESIONES_REVISADAS:
        # Concesión no revisada contra sus horarios oficiales: no se
        # expone por enlace profundo (I1). El catálogo público
        # (/api/v2/concesiones) la sigue listando como «En preparación».
        return jsonify({"error": "Concesión no revisada (en preparación)",
                        "routes": [], "stops": []}), 404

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
    if codigo not in datasets.CONCESIONES_REVISADAS:
        # Concesión no revisada contra sus horarios oficiales: no se
        # expone por enlace profundo (I1).
        return jsonify({"error": "Concesión no revisada (en preparación)"}), 404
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

    # ?fecha= (por defecto hoy): misma validación que
    # obtener_horarios_parada (I12): fecha pasada o fuera de la
    # vigencia GTFS -> 400 con mensaje claro y próxima fecha con
    # servicio de la línea (nunca se inventan horas).
    fecha_texto = request.args.get("fecha")
    try:
        fecha = (
            datetime.strptime(fecha_texto, "%Y-%m-%d").date()
            if fecha_texto else datetime.now(config.ZONA_HORARIA).date()
        )
    except ValueError:
        return jsonify({"error": "Fecha no válida"}), 400
    horario = dataset.get("schedule", {})
    vigencia_fecha = horarios.obtener_vigencia_gtfs(horario)
    vigencia_hasta = vigencia_fecha.isoformat() if vigencia_fecha else None
    hoy = datetime.now(config.ZONA_HORARIA).date()
    servicios_ruta = {
        str(registro.get("service_id"))
        for registro in horario.get("stop_times", [])
        if str(registro.get("route_id")) == str(route_id)
        and registro.get("service_id")
    }
    if fecha < hoy or (vigencia_fecha and fecha > vigencia_fecha):
        if fecha < hoy:
            mensaje = (
                "La fecha ya pasó: el recorrido solo está disponible "
                "desde hoy hasta el final de la vigencia GTFS."
                + (" El horario GTFS está disponible hasta "
                   + vigencia_hasta + "." if vigencia_hasta else "")
            )
            inicio_busqueda = hoy
        else:
            mensaje = (
                "La fecha está fuera de la vigencia de los horarios "
                "GTFS."
                + (" El horario GTFS está disponible hasta "
                   + vigencia_hasta + "." if vigencia_hasta else "")
            )
            inicio_busqueda = None
        proxima = None
        if inicio_busqueda is not None and vigencia_fecha:
            proxima = horarios.obtener_proxima_fecha_servicio_gtfs(
                horario, servicios_ruta, inicio_busqueda, vigencia_fecha)
        return jsonify({
            "error": mensaje,
            "fecha": fecha.isoformat(),
            "vigencia_gtfs_hasta": vigencia_hasta,
            "proxima_fecha_disponible": (
                proxima.isoformat() if proxima else None),
        }), 400

    sentidos = recorrido.sentidos_recorrido_linea(dataset, route_id, info_ruta)

    # ?fecha=: hora de paso proxima de cada parada.
    proximas, ordenes, resumen, viajes_proximos = _horas_proximas(
        dataset, route_id, fecha)
    # Próxima fecha con servicio de la línea, si ese día no la hay.
    proxima_fecha = None
    if not resumen["servicio_hoy"] and vigencia_fecha \
            and fecha < vigencia_fecha:
        proxima_fecha = horarios.obtener_proxima_fecha_servicio_gtfs(
            horario, servicios_ruta,
            fecha + timedelta(days=1), vigencia_fecha)
    coordenadas = {}
    for paradas_linea in mapa.get("stops", {}).values():
        for parada in paradas_linea:
            sid = str(parada.get("id") or parada.get("stop_id") or "")
            if sid and sid not in coordenadas:
                coordenadas[sid] = parada
    for sentido in sentidos:
        direccion = sentido.get("direccion")
        # Demanda por expedición de la próxima expedición de este
        # sentido (T14-53 06:23): solo esa expedición es a la demanda.
        viaje_proximo = viajes_proximos.get(direccion) or {}
        expedicion_demanda = None
        if info_ruta.get("a_demanda_expediciones") and viaje_proximo:
            expedicion_demanda = demanda.expedicion_a_la_demanda(
                info_ruta, direccion, viaje_proximo.get("hora_salida"))
        # Las horas son de UNA expedición variante, que puede ordenar
        # sus paradas distinto que la línea (I10: la T13-01 dir. 1
        # sirve María Agustín 07:00 antes que Intermodal 07:05; la
        # T12-02 dir. 1 sirve Codo antes que Belchite). Las paradas
        # que sirve esa expedición se reordenan a su secuencia dentro
        # de sus huecos; las demás quedan en su sitio. Así las horas
        # salen monótonas sin tocar el orden de la línea en
        # recorrido.py.
        orden_exp = ordenes.get(direccion)
        if orden_exp:
            posiciones = {sid: i for i, sid in enumerate(orden_exp)}
            paradas = sentido.get("paradas", [])
            huecos = [i for i, p in enumerate(paradas)
                      if str(p.get("id")) in posiciones]
            servidas = sorted(
                (paradas[i] for i in huecos),
                key=lambda p: posiciones[str(p.get("id"))])
            for i, p in zip(huecos, servidas):
                paradas[i] = p
        for parada in sentido.get("paradas", []):
            sid = str(parada.get("id") or "")
            info_parada = coordenadas.get(sid) or {}
            parada["localidad"] = horarios.extraer_localidad_parada_gtfs(
                parada.get("name", ""))
            parada["lat"] = info_parada.get("lat")
            parada["lon"] = info_parada.get("lon")
            parada["hora_proxima"] = proximas.get((sid, direccion))
            # Demanda por expedición (T14-53 06:23): la fila es a la
            # demanda solo si la próxima expedición de este sentido
            # (la que da hora_proxima) es esa expedición. La marca va
            # en un campo propio para no tocar "a_demanda" (por parada
            # o línea), que compara la auditoría de paridad.
            parada["a_demanda_expedicion"] = bool(
                expedicion_demanda is not None
                and proximas.get((sid, direccion)) is not None
            )
        # Demanda de la próxima expedición de este sentido (si la hay):
        # el aviso vive en el sentido, no a nivel de línea.
        sentido["proxima_expedicion_a_demanda"] = (
            expedicion_demanda is not None
        )
        if expedicion_demanda is not None:
            sentido["proxima_expedicion_hora"] = (
                viaje_proximo.get("hora_salida") or ""
            )
            sentido["telefono_reserva"] = (
                str(expedicion_demanda.get("telefono") or "")
            )
            sentido["nota_reserva"] = (
                str(info_ruta.get("nota_reserva", "") or "")
            )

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
        # Demanda por expedición de la línea (si la hay): la vista no
        # enseña el aviso a nivel de línea, sino en el sentido cuya
        # próxima expedición es a la demanda.
        "a_demanda_expediciones": list(
            info_ruta.get("a_demanda_expediciones") or []),
        "fecha": fecha.isoformat(),
        # I8: distinguir «sin expediciones ese día» de «el servicio
        # de hoy ya terminó» (el frontend muestra otro texto).
        "servicio_hoy": resumen["servicio_hoy"],
        "terminado": resumen["terminado"],
        "vigencia_gtfs_hasta": vigencia_hasta,
        "proxima_fecha_disponible": (
            proxima_fecha.isoformat() if proxima_fecha else None),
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
    puerta = _puerta_i1_v2(concesion)
    if puerta is not None:
        return puerta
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
    # Origen de cada viaje (dirección y hora de su primera parada),
    # para la demanda por expedición (T14-53 06:23).
    origenes = demanda.origenes_viaje(horario)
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

        # Demanda por expedición (T14-53 06:23): solo esa expedición
        # es a la demanda, no toda la línea. En una línea con demanda
        # por expedición, el teléfono y la nota solo viajan en esa
        # salida; las demás no llevan ni teléfono ni nota.
        expedicion_demanda = None
        if info_ruta.get("a_demanda_expediciones"):
            origen = origenes.get(str(registro.get("trip_id") or ""))
            if origen is not None:
                expedicion_demanda = demanda.expedicion_a_la_demanda(
                    info_ruta, origen[1], origen[2])
        a_demanda_salida = (
            demanda.parada_a_la_demanda(info_ruta, registro.get("stop_id"))
            or expedicion_demanda is not None
        )
        if info_ruta.get("a_demanda_expediciones"):
            telefono_salida = (
                str((expedicion_demanda or {}).get("telefono") or "")
                if expedicion_demanda is not None else ""
            )
            nota_salida = (
                str(info_ruta.get("nota_reserva", "") or "")
                if expedicion_demanda is not None else ""
            )
        else:
            telefono_salida = info_ruta.get("telefono_reserva", "") or ""
            nota_salida = info_ruta.get("nota_reserva", "") or ""

        salidas_programadas.append({
            "linea": info_ruta.get("short_name", concesion),
            "destino": sentido,
            "sentido": sentido,
            "headsign": headsign,
            "hora": instante.strftime("%H:%M"),
            "timestamp": int(instante.timestamp()),
            "a_demanda": a_demanda_salida,
            "telefono_reserva": telefono_salida,
            "nota_reserva": nota_salida,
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
    puerta = _puerta_i1_v2(request.args.get("concesion", "T05"))
    if puerta is not None:
        return puerta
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

def _horas_proximas(dataset, route_id, fecha, ahora=None):
    """Horas de la proxima expedicion, por sentido, con su resumen.

    Por sentido, todas las horas pertenecen a UNA sola expedicion: la
    proxima. Hoy, una expedicion sigue siendo candidata mientras le
    quede alguna parada por servir (su ultima hora de paso aun no ha
    pasado): filtrar por la salida de origen dejaba fuera al autobus
    en camino (I9: la T13-01 de las 20:30 llega a Calatayud 21:37 pero
    a las 21:00 ya se ensenaba la 23:30). Las paradas que esa
    expedicion no sirve quedan sin hora: nunca se toma la hora de otra
    expedicion (p. ej. Plenas no muestra las 18:28 dentro de la
    expedicion de las 10:00 de la T12-20, que va por Moneva). Sin
    datos -> ({}, {}, resumen) (nunca se inventa una hora).

    Devuelve (proximas, ordenes, resumen, viajes_proximos):
    - proximas: {(stop_id, direction_id): "HH:MM"}.
    - ordenes: {direction_id: [stop_id, ...]} paradas de la
      expedicion elegida en su orden de recorrido (I10: una
      expedicion variante puede ordenar distinto que la linea).
    - resumen: {"servicio_hoy": bool, "terminado": bool}: servicio_hoy
      indica si ese dia hay expediciones activas de la linea;
      terminado, si es hoy, hay servicio ese dia y ya no queda
      ninguna parada por servir (I8).
    - viajes_proximos: {direction_id: {"trip_id": ..., "hora_salida":
      "HH:MM"}} la expedicion elegida por sentido (su hora de salida
      es la de su primera parada), para la demanda por expedición
      (T14-53 06:23) y para no mezclar horas de dos expediciones.
    """
    horario = dataset.get("schedule", {})
    if ahora is None:
        ahora = datetime.now(config.ZONA_HORARIA)
    es_hoy = fecha == ahora.date()
    # Viajes de la ruta activos ese dia, con su primera y su ultima
    # hora de paso y sus horas por parada.
    viajes = {}
    for indice, registro in enumerate(horario.get("stop_times", [])):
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
            "trip_id": trip_id,
            "direccion": direccion,
            "primera_salida": None,
            "ultima_llegada": None,
            "horas": {},
            "pasos": [],
        })
        if (viaje["primera_salida"] is None
                or instante < viaje["primera_salida"]):
            viaje["primera_salida"] = instante
        if (viaje["ultima_llegada"] is None
                or instante > viaje["ultima_llegada"]):
            viaje["ultima_llegada"] = instante
        sid = str(registro.get("stop_id") or "")
        hora = instante.strftime("%H:%M")
        if sid and (sid not in viaje["horas"]
                    or hora < viaje["horas"][sid]):
            viaje["horas"][sid] = hora
        if sid:
            viaje["pasos"].append((indice, sid))
    servicio_hoy = bool(viajes)
    terminado = False
    if es_hoy and servicio_hoy:
        # Quedan expediciones mientras alguna tenga paradas por servir.
        terminado = not any(
            v["ultima_llegada"] is not None
            and v["ultima_llegada"] >= ahora
            for v in viajes.values()
        )
    proximas = {}
    ordenes = {}
    viajes_proximos = {}
    for direccion in (0, 1):
        candidatos = [v for v in viajes.values()
                      if v["direccion"] == direccion]
        if es_hoy:
            # En curso o por salir: basta con que le quede alguna
            # parada por servir (I9).
            candidatos = [v for v in candidatos
                          if v["ultima_llegada"] is not None
                          and v["ultima_llegada"] >= ahora]
        if not candidatos:
            continue
        proximo = min(candidatos, key=lambda v: v["primera_salida"])
        viajes_proximos[direccion] = {
            "trip_id": proximo["trip_id"],
            "hora_salida": proximo["primera_salida"].strftime("%H:%M"),
        }
        for sid, hora in proximo["horas"].items():
            proximas[(sid, direccion)] = hora
        # Orden de paradas de la expedicion elegida: la secuencia
        # real esta en el lookup; sin lookup, orden de fichero
        # (misma regla que recorrido.sentidos_recorrido_linea).
        seq_por_parada = horarios.secuencia_lookup_viaje(
            dataset, proximo["trip_id"])
        if seq_por_parada:
            pasos_ordenados = [
                sid for _, sid in sorted(
                    proximo["pasos"],
                    key=lambda p: (
                        seq_por_parada.get(p[1], 10 ** 9 + p[0]), p[0]),
                )
            ]
        else:
            pasos_ordenados = [sid for _, sid in sorted(proximo["pasos"])]
        orden = []
        for sid in pasos_ordenados:
            if sid not in orden:
                orden.append(sid)
        ordenes[direccion] = orden
    return proximas, ordenes, {
        "servicio_hoy": servicio_hoy,
        "terminado": terminado,
    }, viajes_proximos


def _puerta_i1_v2(concesion):
    """404 en /api/v2/* para concesiones no revisadas (I1).

    Devuelve la respuesta 404 o None. El shim de compatibilidad
    (/api/... y /api/v1/...) mantiene el comportamiento anterior: las
    pruebas de datos a nivel interno y los clientes antiguos siguen
    pudiendo consultar horarios de concesiones no revisadas por esas
    rutas. La puerta I1 solo se aplica bajo /api/v2, igual que en
    /api/v2/.../mapa, /recorrido y /salidas.
    """
    codigo = str(concesion or "").upper()
    if (request.path.startswith("/api/v2")
            and codigo not in datasets.CONCESIONES_REVISADAS):
        return _error("Concesión no revisada (en preparación)", 404)
    return None


def _error(mensaje, codigo_http, **extra):
    payload = {"error": mensaje, "codigo": "ERROR"}
    payload.update(extra)
    return jsonify(payload), codigo_http


@bp.route("/registro/estado", methods=["GET"])
def get_estado_registro():
    """Estado del registro en vivo: si el hilo registrador está vivo,
    cuándo sondeó por última vez y cuántos pasos ha guardado hoy."""
    try:
        from ..gtfsrt import registro as registro_mod
        return jsonify(registro_mod.estado_registrador())
    except Exception:
        return jsonify({"activo": False, "fecha": "", "ultimo_tick": None,
                        "ultimo_tick_nuevos": 0, "pasos_registrados": 0})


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
    puerta = _puerta_i1_v2(codigo)
    if puerta is not None:
        return puerta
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
    ?limite= (max. 50). Solo concesiones revisadas. La consulta se
    tokeniza (I5): «T13 01» y «T13-01» son lo mismo y las palabras
    pueden ir en cualquier orden («Zaragoza Calatayud»).
    """
    texto = (request.args.get("q") or "").strip()
    if not texto:
        return _error("Indica q=", 400)
    from .paradas import (_normalizar_texto, _tokenizar_consulta,
                          _tokens_en_texto, _validar_limite)
    tokens = _tokenizar_consulta(texto)
    # M12: una consulta de 1 carácter es ruido.
    if len("".join(tokens)) < 2:
        return _error("La búsqueda necesita al menos 2 caracteres", 400)
    limite, error_limite = _validar_limite(
        request.args.get("limite", "20"))
    if error_limite is not None:
        return _error(error_limite, 400)
    concesion_param = (request.args.get("concesion") or "").upper()
    codigos = ([concesion_param] if concesion_param
               else sorted(datasets.CONCESIONES_REVISADAS))
    for codigo in codigos:
        if codigo not in datasets.CATALOGO_CONCESIONES:
            return _error("Concesión no reconocida", 404)
        if codigo not in datasets.CONCESIONES_REVISADAS:
            # M12: concesión conocida pero no revisada -> 400 con
            # explicación (no un 200 con []).
            return _error(
                "Concesión no revisada (en preparación): " + codigo, 400)
    lineas = []
    for codigo in codigos:
        dataset = state.obtener_dataset_gtfs(codigo)
        mapa = dataset["map"]
        for route_id, info in mapa.get("routes", {}).items():
            nombre = str(info.get("short_name", ""))
            largo = str(info.get("long_name", ""))
            # Código compacto (sin guiones ni espacios): «T13 01»,
            # «T13-01» y «T1301» casan con «T13-01».
            compacto = _normalizar_texto(nombre).replace("-", "").replace(" ", "")
            hay = all(token in compacto for token in tokens)
            hay = hay or _tokens_en_texto(tokens, largo)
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
    # Relevancia: código exacto, código que empieza por la consulta,
    # código que la contiene y, por último, coincidencia en el nombre
    # del recorrido; por código dentro de cada grupo.
    consulta_compacta = "".join(tokens)

    def _relevancia(item):
        compacto = _normalizar_texto(item["short_name"]).replace(
            "-", "").replace(" ", "")
        if compacto == consulta_compacta:
            grupo = 0
        elif compacto.startswith(consulta_compacta):
            grupo = 1
        elif all(token in compacto for token in tokens):
            grupo = 2
        else:
            grupo = 3
        return (grupo, item["short_name"])

    lineas.sort(key=_relevancia)
    # Reparto round-robin por concesión (I4): ordenar solo por
    # short_name dejaba fuera a todas las concesiones menos la T01
    # cuando el frontend pide limite=10 («Zaragoza» devolvía solo
    # líneas T01). Se conserva el orden de relevancia dentro de cada
    # concesión.
    por_concesion = {}
    for linea in lineas:
        por_concesion.setdefault(linea["concesion"], []).append(linea)
    ordenadas = []
    while any(por_concesion.values()):
        for codigo in sorted(por_concesion):
            cola = por_concesion[codigo]
            if cola:
                ordenadas.append(cola.pop(0))
    return jsonify({"lineas": ordenadas[:limite]})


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
    """Detalle de un viaje (recorrido con programada/estimada/retraso).

    ?fecha=YYYY-MM-DD (por defecto hoy): la fecha pedida y si el
    viaje circula ese día van en el payload (M4), para que la vista
    Bus no enseñe como «pasada» una expedición que ese día no
    circula.
    """
    estado, payload = vehiculos.obtener_detalle_viaje(
        concesion, trip_id, request.args.get("fecha"))
    return jsonify(payload), estado
