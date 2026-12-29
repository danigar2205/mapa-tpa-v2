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
from ..dominio import horarios as horarios
from . import cliente as cliente
from . import identidad as identidad
from ..data import indice as indice


# Estimaciones cacheadas por (concesión, hash del feed, minuto):
# escanear todas las entidades TripUpdates en cada petición de
# vehículos/recorrido/planificador era CPU repetida sobre el mismo
# feed (foto de 15 s). El minuto entra en la clave porque la
# próxima parada lleva «(X min)».
_CACHE_ESTIMACIONES = {}
_BLOQUEO_ESTIMACIONES = threading.Lock()


def obtener_estimaciones_tripupdates(linea_objetivo):
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
        'Accept': '*/*'
    }
    estimaciones = {}
    codigo = str(linea_objetivo or "").upper()
    fuentes = config.fuentes_gtfsrt(codigo)
    if not fuentes:
        return estimaciones

    dataset = state.obtener_dataset_gtfs(codigo)
    horario = dataset.get("schedule", {})

    for url in cliente.urls_sin_duplicadas(fuentes.get("tripupdates", [])):
        try:
            res = cliente.obtener_respuesta_cacheada(url, "tripupdates", 15, headers, 8, permitir_obsoleta=True, espera_frio=0)
            if res.status_code != 200 or not res.content:
                continue

            content = res.content
            if content.startswith(b'\x1f\x8b'):
                try:
                    content = gzip.decompress(content)
                except Exception:
                    pass

            ahora = time.time()
            clave_cache = (
                codigo,
                hashlib.sha1(content or b"").hexdigest(),
                int(ahora // 60))
            with _BLOQUEO_ESTIMACIONES:
                cacheadas = _CACHE_ESTIMACIONES.get(clave_cache)
            if cacheadas is not None:
                return dict(cacheadas)

            from google.transit import gtfs_realtime_pb2
            feed = cliente.parsear_feed(content)
            identidades = []
            ejemplos_sin = []
            for entity in feed.entity:
                if not entity.HasField('trip_update'):
                    continue

                tu = entity.trip_update
                if not tu.HasField('trip'):
                    continue
                viaje = tu.trip
                r_id = str(viaje.route_id or "")
                trip_id = str(viaje.trip_id or "")
                v_id = (
                    str(tu.vehicle.id)
                    if tu.HasField('vehicle') and tu.vehicle.id else ""
                )
                coche_label = (
                    str(tu.vehicle.label)
                    if tu.HasField('vehicle') and tu.vehicle.label else ""
                )
                direction_id = (
                    viaje.direction_id
                    if viaje.HasField('direction_id') else None
                )

                identidad_viaje = identidad.identificar_descriptor(
                    viaje, identidad.paradas_feed_tripupdate(tu))
                identidades.append(identidad_viaje)
                if identidad_viaje is None:
                    ejemplos_sin.append(
                        {"route_id": r_id, "trip_id": trip_id})
                    continue
                if identidad_viaje["concesion"] != codigo:
                    continue
                trip_interno = identidad_viaje.get("trip_id_interno")
                # Sin expedición interna casada, el trip del feed
                # puede ser el original del GTFS: sirve para horario.
                viaje_horario = trip_interno or trip_id
                if (
                    viaje.HasField('schedule_relationship')
                    and viaje.schedule_relationship
                    == gtfs_realtime_pb2.TripDescriptor.CANCELED
                ):
                    continue

                fecha_servicio = cliente.obtener_fecha_servicio_trip_descriptor(viaje)
                delay_trip = int(tu.delay) if tu.HasField('delay') else None
                delay_sec = delay_trip
                proxima_parada = "En trayecto"

                destino, _ = cliente.resolver_destino_y_parada(
                    codigo, r_id, direction_id, None,
                    trip_id=viaje_horario
                )

                # Se conserva el tipo de evento (llegada/salida) junto a su
                # hora y desviación: no se deben cruzar arrival.delay y departure.time.
                actualizaciones_parada = []
                for stu in tu.stop_time_update:
                    relacion = (
                        stu.schedule_relationship
                        if stu.HasField('schedule_relationship') else None
                    )
                    if relacion in (
                        gtfs_realtime_pb2.TripUpdate.StopTimeUpdate.SKIPPED,
                        gtfs_realtime_pb2.TripUpdate.StopTimeUpdate.NO_DATA,
                    ):
                        continue

                    evento_tipo = None
                    evento = None
                    for nombre_evento in ("arrival", "departure"):
                        if not stu.HasField(nombre_evento):
                            continue
                        candidato = getattr(stu, nombre_evento)
                        if candidato.HasField('time') or candidato.HasField('delay'):
                            evento_tipo = nombre_evento
                            evento = candidato
                            break

                    if evento is None:
                        continue

                    evento_time = (
                        int(evento.time) if evento.HasField('time') else None
                    )
                    evento_delay = (
                        int(evento.delay) if evento.HasField('delay') else None
                    )
                    if evento_time is not None and evento_time > ahora:
                        actualizaciones_parada.append(
                            (stu, evento_tipo, evento_time, evento_delay, True)
                        )
                    elif evento_time is None:
                        actualizaciones_parada.append(
                            (stu, evento_tipo, None, evento_delay, False)
                        )

                # El feed ordena las paradas por secuencia: se usa la primera
                # predicción futura; si solo hay delay, la primera con datos.
                elegida = next(
                    (item for item in actualizaciones_parada if item[4]),
                    None
                )
                if elegida is None:
                    elegida = next(
                        (item for item in actualizaciones_parada if not item[4]),
                        None
                    )

                if elegida:
                    stu, evento_tipo, evento_time, evento_delay, tiene_hora_futura = elegida
                    minutos = (
                        max(0, int((evento_time - ahora) / 60))
                        if tiene_hora_futura else None
                    )
                    stop_seq = (
                        stu.stop_sequence if stu.HasField('stop_sequence') else None
                    )
                    stop_id = (
                        str(stu.stop_id)
                        if stu.HasField('stop_id') and stu.stop_id else None
                    )
                    if not stop_id and viaje_horario and stop_seq is not None:
                        stop_id = str(
                            dataset.get("lookup", {})
                            .get("trips", {})
                            .get(viaje_horario, {})
                            .get(str(int(stop_seq)), "")
                        ) or None

                    _, nombre_parada = cliente.resolver_destino_y_parada(
                        codigo, r_id, direction_id,
                        stop_seq, stop_id, viaje_horario
                    )
                    proxima_parada = (
                        f"{nombre_parada}"
                        + (f" ({minutos} min)" if minutos is not None else "")
                    )

                    _, delay_calculado = cliente.resolver_evento_horario_gtfs(
                        horario,
                        viaje_horario,
                        stop_id,
                        tipo_evento=evento_tipo,
                        timestamp_evento=evento_time,
                        delay_evento=evento_delay,
                        fecha_servicio=fecha_servicio,
                        ahora=ahora,
                    )
                    # StopTimeEvent tiene prioridad sobre TripUpdate.delay.
                    # Si no se puede emparejar una hora absoluta con GTFS,
                    # se conserva el delay explícito del evento o el global.
                    if delay_calculado is not None:
                        delay_sec = delay_calculado
                    elif evento_delay is not None:
                        delay_sec = evento_delay

                info = {
                    'retraso': cliente.formatear_retraso_gtfs(delay_sec),
                    'retraso_segundos': delay_sec,
                    'proxima_parada': proxima_parada,
                    'destino': destino,
                }
                if v_id:
                    estimaciones.setdefault(v_id, info)
                if coche_label:
                    estimaciones.setdefault(coche_label, info)
                if trip_interno:
                    estimaciones.setdefault(trip_interno, info)
                if trip_id:
                    estimaciones.setdefault(trip_id, info)
            identidad.registrar_presencia(
                "tripupdates", identidades)
            identidad.registrar_sin_identificar(
                "tripupdates", ejemplos_sin)
            with _BLOQUEO_ESTIMACIONES:
                if len(_CACHE_ESTIMACIONES) >= 32:
                    _CACHE_ESTIMACIONES.clear()
                _CACHE_ESTIMACIONES[clave_cache] = dict(estimaciones)
        except Exception as exc:
            print(f"[TRIPUPDATES ERROR {url}]: {exc}")

    return estimaciones


def obtener_llegadas_en_tiempo_real(stop_id, concesion="T05", stop_ids=None):
    """Consulta GTFS-RT y devuelve predicciones para una o varias paradas fusionadas."""
    ids_parada_objetivo = {str(stop_id)}
    ids_parada_objetivo.update(
        str(valor) for valor in (stop_ids or []) if valor
    )
    codigo = str(concesion or "").upper()
    dataset = state.obtener_dataset_gtfs(codigo)
    fuentes = config.fuentes_gtfsrt(codigo)
    if not fuentes or not dataset["has_map"]:
        return {
            "llegadas": [],
            "tiempo_real_disponible": False,
            "actualizado": None,
        }

    mapa = dataset["map"]
    lookup = dataset["lookup"]
    ahora = time.time()

    # Nombres de las paradas seleccionadas, incluidos los marcadores fusionados.
    # Sirve como segunda protección cuando el proveedor RT no permite resolver
    # el stop_sequence terminal mediante el trip_id estático.
    nombres_parada_objetivo = set()
    for paradas_linea in mapa.get("stops", {}).values():
        for parada in paradas_linea:
            ids_registro = {
                str(valor) for valor in (parada.get("stop_ids") or [
                    parada.get("id") or parada.get("stop_id") or ""
                ]) if valor
            }
            if ids_registro.intersection(ids_parada_objetivo):
                nombre = horarios.normalizar_nombre_parada_gtfs(parada.get("name"))
                if nombre:
                    nombres_parada_objetivo.add(nombre)

    llegadas = []
    feed_disponible = False
    indice_viajes = indice.construir_indice_viajes_gtfs(dataset)
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; MapaTPA/1.0)",
        "Accept": "*/*"
    }

    from google.transit import gtfs_realtime_pb2

    for url in cliente.urls_sin_duplicadas(fuentes.get("tripupdates", [])):
        try:
            respuesta = cliente.obtener_respuesta_cacheada(url, "tripupdates", 15, headers, 7, permitir_obsoleta=True, espera_frio=0)
            if respuesta.status_code != 200 or not respuesta.content:
                continue

            contenido = respuesta.content
            if contenido.startswith(b"\x1f\x8b"):
                try:
                    contenido = gzip.decompress(contenido)
                except (OSError, EOFError):
                    pass

            feed = cliente.parsear_feed(contenido)
            feed_disponible = True
            identidades = []
            ejemplos_sin = []

            for entidad in feed.entity:
                if not entidad.HasField("trip_update"):
                    continue

                actualizacion = entidad.trip_update
                if not actualizacion.HasField("trip"):
                    continue

                viaje = actualizacion.trip
                route_id = str(viaje.route_id or "")
                trip_id = str(viaje.trip_id or "")
                entity_id = str(entidad.id or "")
                vehicle_id = (
                    str(actualizacion.vehicle.id)
                    if actualizacion.HasField("vehicle") and actualizacion.vehicle.id
                    else ""
                )
                identidad_viaje = identidad.identificar_descriptor(
                    viaje, identidad.paradas_feed_tripupdate(actualizacion))
                identidades.append(identidad_viaje)
                if identidad_viaje is None:
                    ejemplos_sin.append(
                        {"route_id": route_id, "trip_id": trip_id})
                    continue
                if identidad_viaje["concesion"] != codigo:
                    continue
                trip_interno = identidad_viaje.get("trip_id_interno")
                viaje_horario = trip_interno or trip_id
                info_ruta = mapa.get("routes", {}).get(route_id)
                if not info_ruta:
                    continue

                if viaje.HasField("schedule_relationship") and viaje.schedule_relationship == gtfs_realtime_pb2.TripDescriptor.CANCELED:
                    continue

                direccion = viaje.direction_id if viaje.HasField("direction_id") else None
                destino, _ = cliente.resolver_destino_y_parada(
                    codigo, route_id, direccion, None,
                    trip_id=viaje_horario)
                if not destino or destino == "En trayecto":
                    destino = info_ruta.get("long_name", "Destino no disponible")

                # No anunciar como salida un servicio cuyo destino es la misma
                # parada terminal seleccionada (incluida puntuación variable).
                if horarios.normalizar_nombre_parada_gtfs(destino) in nombres_parada_objetivo:
                    continue

                # GMV deja de publicar una parada cuando el autobús ya
                # la ha pasado. Si el viaje sigue en el feed con paradas
                # posteriores y la objetivo ya no está por delante, eso
                # también es una marca de paso: sin ella, una expedición
                # adelantada reaparecía con su hora programada futura.
                secuencias_viaje = (
                    lookup.get("trips", {}).get(viaje_horario, {})
                    if viaje_horario else {})
                secuencias_objetivo = []
                secuencia_por_parada = {}
                for texto_seq, stop_id_seq in secuencias_viaje.items():
                    try:
                        secuencia = int(texto_seq)
                    except (TypeError, ValueError):
                        continue
                    stop_id_seq = str(stop_id_seq or "")
                    if not stop_id_seq:
                        continue
                    secuencia_por_parada.setdefault(
                        stop_id_seq, secuencia)
                    if stop_id_seq in ids_parada_objetivo:
                        secuencias_objetivo.append(secuencia)
                secuencias_restantes = []
                objetivo_sin_datos = False

                for actualizacion_parada in actualizacion.stop_time_update:
                    relacion_parada = (
                        actualizacion_parada.schedule_relationship
                        if actualizacion_parada.HasField(
                            "schedule_relationship") else None)
                    stop_id_actualizacion = (
                        str(actualizacion_parada.stop_id)
                        if actualizacion_parada.HasField("stop_id") and actualizacion_parada.stop_id
                        else ""
                    )
                    secuencia_actualizacion = (
                        int(actualizacion_parada.stop_sequence)
                        if actualizacion_parada.HasField("stop_sequence")
                        else None)
                    if not stop_id_actualizacion and viaje_horario \
                            and secuencia_actualizacion is not None:
                        stop_id_actualizacion = str(
                            secuencias_viaje.get(
                                str(secuencia_actualizacion), ""))
                    if secuencia_actualizacion is None \
                            and stop_id_actualizacion:
                        secuencia_actualizacion = (
                            secuencia_por_parada.get(
                                stop_id_actualizacion))

                    if relacion_parada in (
                            gtfs_realtime_pb2.TripUpdate.StopTimeUpdate.SKIPPED,
                            gtfs_realtime_pb2.TripUpdate.StopTimeUpdate.NO_DATA):
                        if (relacion_parada
                                == gtfs_realtime_pb2.TripUpdate
                                .StopTimeUpdate.NO_DATA
                                and stop_id_actualizacion
                                in ids_parada_objetivo):
                            # Sin datos no es «ya pasó»: puede seguir
                            # por delante sin predicción.
                            objetivo_sin_datos = True
                        continue

                    # Solo cuentan como «por delante» las actualizaciones
                    # que no son un evento ya pasado conservado por el
                    # feed. Sin hora absoluta (solo delay) el feed la
                    # sigue publicando como parada venidera.
                    evento_crudo = None
                    for nombre_evento in ("departure", "arrival"):
                        if actualizacion_parada.HasField(nombre_evento):
                            candidato = getattr(
                                actualizacion_parada, nombre_evento)
                            if candidato.HasField("time") \
                                    or candidato.HasField("delay"):
                                evento_crudo = candidato
                                break
                    if secuencia_actualizacion is not None and (
                            evento_crudo is None
                            or not evento_crudo.HasField("time")
                            or int(evento_crudo.time) >= ahora - 60):
                        secuencias_restantes.append(
                            secuencia_actualizacion)

                    if stop_id_actualizacion not in ids_parada_objetivo:
                        continue
                    if horarios.es_ultima_parada_viaje_gtfs(dataset, {
                        "trip_id": viaje_horario,
                        "stop_id": stop_id_actualizacion,
                    }):
                        continue

                    if (
                        actualizacion_parada.HasField("schedule_relationship")
                        and actualizacion_parada.schedule_relationship
                        in (
                            gtfs_realtime_pb2.TripUpdate.StopTimeUpdate.SKIPPED,
                            gtfs_realtime_pb2.TripUpdate.StopTimeUpdate.NO_DATA,
                        )
                    ):
                        continue

                    evento_tipo = None
                    evento = None
                    # El horario mostrado en la parada representa salidas; por
                    # tanto, departure es la referencia principal. Si el feed
                    # solo publica arrival, se utiliza como respaldo.
                    for nombre_evento in ("departure", "arrival"):
                        if not actualizacion_parada.HasField(nombre_evento):
                            continue
                        candidato = getattr(actualizacion_parada, nombre_evento)
                        if candidato.HasField("time") or candidato.HasField("delay"):
                            evento_tipo = nombre_evento
                            evento = candidato
                            break
                    if evento is None:
                        continue

                    timestamp_evento = (
                        int(evento.time) if evento.HasField("time") else None
                    )
                    delay_evento = (
                        int(evento.delay) if evento.HasField("delay") else None
                    )
                    fecha_servicio = cliente.obtener_fecha_servicio_trip_descriptor(viaje)
                    instante, retraso_segundos = cliente.resolver_evento_horario_gtfs(
                        dataset.get("schedule", {}),
                        viaje_horario,
                        stop_id_actualizacion,
                        tipo_evento=evento_tipo,
                        timestamp_evento=timestamp_evento,
                        delay_evento=delay_evento,
                        fecha_servicio=fecha_servicio,
                        ahora=ahora,
                    )

                    if instante is None or instante < ahora - 30 * 60 or instante > ahora + 12 * 3600:
                        continue

                    # Una expedición adelantada puede haber pasado ya aunque su
                    # hora oficial siga en el futuro. Se conserva durante 30 min
                    # como marca de paso, para retirar su salida teórica.
                    pasado = bool(
                        instante <= ahora
                        and retraso_segundos is not None
                        and retraso_segundos < 0
                    )
                    if instante < ahora - 60 and not pasado:
                        continue

                    fecha_hora = datetime.fromtimestamp(instante, config.ZONA_HORARIA)
                    minutos = max(0, math.ceil((instante - ahora) / 60))
                    sentido, headsign, direction_id_final = horarios.resolver_sentido_llegada_gtfs(
                        dataset, viaje_horario, direccion, destino, indice_viajes
                    )
                    llegadas.append({
                        "linea": info_ruta.get("short_name", codigo),
                        "destino": sentido,
                        "sentido": sentido,
                        "headsign": headsign,
                        "direction_id": direction_id_final,
                        "hora": fecha_hora.strftime("%H:%M"),
                        "minutos": minutos,
                        "timestamp": instante,
                        "retraso_segundos": retraso_segundos,
                        "pasado": pasado,
                        "fuente": "Tiempo real",
                        "trip_id": trip_interno or trip_id,
                        "trip_id_feed": trip_id,
                        "concesion": codigo,
                        "direccion": str(direccion) if direccion is not None else "",
                        "vehicle_id": vehicle_id,
                        "entity_id": entity_id,
                        "stop_id": stop_id_actualizacion
                    })

                if (not objetivo_sin_datos
                        and secuencias_objetivo
                        and secuencias_restantes
                        and min(secuencias_restantes)
                        > min(secuencias_objetivo)
                        and min(secuencias_objetivo)
                        not in secuencias_restantes):
                    # La parada ya no está por delante y el viaje sigue
                    # hacia paradas posteriores: pasó, aunque su hora
                    # programada todavía sea futura. No se inventa la
                    # hora real; el registro la aporta si la observó.
                    stop_id_objetivo = str(secuencias_viaje.get(
                        str(min(secuencias_objetivo)), "") or stop_id)
                    sentido, headsign, direction_id_final = (
                        horarios.resolver_sentido_llegada_gtfs(
                            dataset, viaje_horario, direccion, destino,
                            indice_viajes))
                    llegadas.append({
                        "linea": info_ruta.get("short_name", codigo),
                        "destino": sentido,
                        "sentido": sentido,
                        "headsign": headsign,
                        "direction_id": direction_id_final,
                        "hora": datetime.fromtimestamp(
                            ahora, config.ZONA_HORARIA).strftime("%H:%M"),
                        "minutos": 0,
                        "timestamp": int(ahora),
                        "retraso_segundos": None,
                        "pasado": True,
                        "fuente": "Tiempo real",
                        "trip_id": trip_interno or trip_id,
                        "trip_id_feed": trip_id,
                        "concesion": codigo,
                        "direccion": (
                            str(direccion)
                            if direccion is not None else ""),
                        "vehicle_id": vehicle_id,
                        "entity_id": entity_id,
                        "stop_id": stop_id_objetivo,
                    })
            identidad.registrar_presencia(
                "tripupdates", identidades)
            identidad.registrar_sin_identificar(
                "tripupdates", ejemplos_sin)
        except Exception as exc:
            print(f"[LLEGADAS GTFS-RT ERROR {url}]: {exc}")

    # Conserva la primera fuente para cada viaje/parada y añade los servicios
    # que solo estén presentes en los feeds secundarios.
    unicas_por_viaje = {}
    anonimas = []
    for llegada in llegadas:
        identificador = (
            llegada.get("trip_id") or
            llegada.get("vehicle_id") or
            llegada.get("entity_id")
        )
        if identificador:
            clave = (
                identificador,
                llegada["linea"],
                llegada.get("stop_id", ""),
                # Una primera pasada ya pasada y una segunda futura
                # del mismo viaje/parada son dos hechos distintos.
                bool(llegada.get("pasado")),
            )
            unicas_por_viaje.setdefault(clave, llegada)
        else:
            anonimas.append(llegada)
    unicas = list(unicas_por_viaje.values()) + anonimas
    unicas.sort(key=lambda item: item["timestamp"])

    return {
        "llegadas": unicas,
        "tiempo_real_disponible": feed_disponible,
        "actualizado": datetime.now(config.ZONA_HORARIA).strftime("%H:%M:%S")
    }
