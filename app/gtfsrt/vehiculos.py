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
from . import llegadas as llegadas

try:
    from . import registro as registro
except Exception:  # pragma: no cover - el registro es opcional
    registro = None


def texto_paso(hora_real, estimado, pasada):
    """Texto corto de paso que la app pinta tal cual."""
    if hora_real and estimado:
        return "pasó sobre las %s · estimado" % hora_real
    if hora_real:
        return "pasó a las %s · hora real" % hora_real
    if pasada:
        return "ya pasó · sin registro de paso"
    return None


def obtener_vehiculos(linea=None):
    """Vehiculos en vivo del feed único de GMV.

    ``linea``: concesión concreta (T01…T15) o None para todas las
    que traiga el feed. Cada entidad se identifica contra las 15
    concesiones (identidad.py): hoy GMV solo publica la T05, pero
    otra concesión aparecería sin tocar código. Entidades que no
    casan con ninguna ruta conocida no se muestran con línea
    inventada; quedan contadas en la presencia observable.
    Devuelve (codigo_http, payload): 200 con la lista de buses,
    404 si la concesión no existe, 503 si ningun feed responde.
    """
    linea_objetivo = str(linea or "").upper() or None
    if linea_objetivo and linea_objetivo not in state.GTFS_DATASETS:
        return 404, {"error": "Concesión desconocida: " + linea_objetivo}
    fuentes = config.fuentes_gtfsrt(linea_objetivo)
    if not fuentes:
        return 404, {"error": "Concesión desconocida: " + str(linea)}
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
        'Accept': '*/*'
    }
    # Estimaciones solo de la concesión pedida (o de todas si se
    # piden todos los vehículos): mismo feed, parseo cacheado.
    if linea_objetivo:
        estimaciones_por_concesion = {
            linea_objetivo: llegadas.obtener_estimaciones_tripupdates(
                linea_objetivo)}
    else:
        estimaciones_por_concesion = {}
    buses_por_identidad = {}
    feed_disponible = False

    for url in cliente.urls_sin_duplicadas(fuentes.get("vehiclepositions", [])):
        try:
            # Espera en frío corta (antes 9 s): la descarga típica
            # de GMV es ~1,6 s; si tarda más, se responde con lo
            # que haya (trenes) y el refresco en segundo plano deja
            # la foto para la siguiente poll de la app, en vez de
            # tener la pantalla y un hilo de gunicorn esperando.
            res = cliente.obtener_respuesta_cacheada(
                url, "vehiclepositions", 15, headers, 8,
                permitir_obsoleta=True, espera_frio=4
            )
            if res.status_code != 200 or not res.content:
                continue
            content = res.content
            if content.startswith(b'\x1f\x8b'):
                try:
                    content = gzip.decompress(content)
                except (OSError, EOFError):
                    continue
            feed = cliente.parsear_feed(content)
            feed_disponible = True
            identidades = []
            ejemplos_sin = []
            for entity in feed.entity:
                if not entity.HasField('vehicle'):
                    continue
                v = entity.vehicle
                r_id = str(v.trip.route_id) if v.HasField('trip') else ""
                trip_id = str(v.trip.trip_id) if v.HasField('trip') else ""
                direction_id = (
                    v.trip.direction_id
                    if v.HasField('trip') and v.trip.HasField('direction_id')
                    else None
                )
                paradas_feed = []
                if cliente.leer_campo_protobuf_opcional(
                        v, 'current_stop_sequence') is not None:
                    paradas_feed.append((
                        int(v.current_stop_sequence),
                        str(v.stop_id) if v.HasField('stop_id')
                        and v.stop_id else None))
                identidad_viaje = identidad.identificar_descriptor(
                    v.trip if v.HasField('trip') else None,
                    paradas_feed)
                identidades.append(identidad_viaje)
                if identidad_viaje is None:
                    ejemplos_sin.append(
                        {"route_id": r_id, "trip_id": trip_id})
                    continue
                codigo = identidad_viaje["concesion"]
                if linea_objetivo and codigo != linea_objetivo:
                    continue
                trip_interno = identidad_viaje.get("trip_id_interno")
                coche_num = (
                    str(v.vehicle.label)
                    if v.HasField('vehicle') and v.vehicle.label else ""
                )
                matricula = (
                    str(v.vehicle.license_plate)
                    if v.HasField('vehicle') and hasattr(v.vehicle, 'license_plate')
                    else ""
                )
                entity_id = str(entity.id or "")
                vehicle_id = (
                    str(v.vehicle.id)
                    if v.HasField('vehicle') and v.vehicle.id else ""
                )
                vehicle_key = vehicle_id or coche_num or entity_id
                lat = v.position.latitude if v.HasField('position') else None
                lon = v.position.longitude if v.HasField('position') else None
                coordenadas = cliente.validar_coordenadas(lat, lon)
                if coordenadas is None:
                    continue
                lat, lon = coordenadas
                raw_occ = cliente.leer_campo_protobuf_opcional(v, 'occupancy_status')
                raw_occ_percentage = cliente.leer_campo_protobuf_opcional(v, 'occupancy_percentage')
                occ_texto, occ_color = cliente.procesar_ocupacion(
                    raw_occ, raw_occ_percentage
                )
                velocidad_mps = (
                    cliente.leer_campo_protobuf_opcional(v.position, 'speed')
                    if v.HasField('position') else None
                )
                velocidad_kmh = cliente.convertir_velocidad_kmh(velocidad_mps)
                dest_defecto, _ = cliente.resolver_destino_y_parada(
                    codigo, identidad_viaje["route_id"], direction_id,
                    None, trip_id=trip_interno
                )
                if codigo not in estimaciones_por_concesion:
                    estimaciones_por_concesion[codigo] = (
                        llegadas.obtener_estimaciones_tripupdates(codigo))
                estimaciones = estimaciones_por_concesion[codigo]
                info_est = (
                    estimaciones.get(trip_interno) or
                    estimaciones.get(trip_id) or
                    estimaciones.get(vehicle_id) or
                    estimaciones.get(coche_num) or
                    {
                        'retraso': 'Sin datos',
                        'retraso_segundos': None,
                        'proxima_parada': 'En trayecto',
                        'destino': dest_defecto,
                    }
                )
                destino_final = info_est.get('destino')
                if not destino_final or destino_final in ['Desconocido', 'En trayecto']:
                    destino_final = dest_defecto
                bus = {
                    'id': vehicle_key,
                    'concesion': codigo,
                    'route_id': identidad_viaje["route_id"],
                    # trip_id interno: es el que conocen recorrido,
                    # salidas y registro. El del feed va aparte.
                    'trip_id': trip_interno or trip_id,
                    'trip_id_feed': trip_id,
                    'linea': identidad_viaje["linea"],
                    'coche': coche_num,
                    'matricula': matricula,
                    'lat': float(lat),
                    'lon': float(lon),
                    'ocupacion': occ_texto,
                    'ocupacion_color': occ_color,
                    'velocidad_kmh': velocidad_kmh,
                    'retraso': info_est.get('retraso', 'Sin datos'),
                    'retraso_segundos': info_est.get('retraso_segundos'),
                    'proxima_parada': info_est.get('proxima_parada', 'En trayecto'),
                    'destino': destino_final,
                    'timestamp': cliente.leer_campo_protobuf_opcional(v, 'timestamp'),
                }
                try:
                    _corregir_proxima_por_gps(
                        codigo, trip_interno, bus)
                except Exception:
                    pass
                if trip_interno or trip_id:
                    identidad_bus = ("trip", codigo,
                                     trip_interno or trip_id)
                elif vehicle_id or coche_num:
                    identidad_bus = ("vehicle", codigo,
                                     vehicle_id or coche_num)
                elif entity_id:
                    identidad_bus = (
                        "entity", codigo, entity_id,
                        round(float(lat), 6), round(float(lon), 6)
                    )
                else:
                    identidad_bus = (
                        "position", url, codigo,
                        round(float(lat), 6), round(float(lon), 6)
                    )
                buses_por_identidad.setdefault(identidad_bus, bus)
            identidad.registrar_presencia(
                "vehiclepositions", identidades)
            identidad.registrar_sin_identificar(
                "vehiclepositions", ejemplos_sin)
        except Exception as exc:
            print(f"[API ERROR {url}]: {exc}")

    if buses_por_identidad:
        return 200, list(buses_por_identidad.values())
    if feed_disponible:
        return 200, []
    return 503, {
        "error": "No se pudo conectar con ningún feed de posiciones GTFS-RT."
    }


def _formatear_hora_corta_hhmm(segundos):
    """HH:MM desde segundos desde medianoche (puede pasar de 24 h)."""
    if segundos is None:
        return None
    try:
        total = int(segundos)
    except (TypeError, ValueError):
        return None
    return f"{(total // 3600) % 24:02d}:{(total % 3600) // 60:02d}"


def obtener_actualizaciones_viaje_tripupdates(concesion, trip_id):
    """Devuelve {stop_id: (timestamp_estimado, retraso_segundos)} del feed
    TripUpdates para un viaje concreto. Sin datos -> {}: nunca se inventan
    estimaciones; si el feed no publica una parada, esa parada no lleva
    hora estimada."""
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
        'Accept': '*/*'
    }
    actualizaciones = {}
    fuentes = config.fuentes_gtfsrt(concesion)
    if not fuentes:
        return actualizaciones

    dataset = state.obtener_dataset_gtfs(str(concesion or "").upper())
    horario = dataset.get("schedule", {})
    ahora = time.time()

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
                identidad_viaje = identidad.identificar_descriptor(
                    tu.trip, identidad.paradas_feed_tripupdate(tu))
                identidades.append(identidad_viaje)
                if identidad_viaje is None:
                    ejemplos_sin.append({
                        "route_id": str(tu.trip.route_id or ""),
                        "trip_id": str(tu.trip.trip_id or "")})
                    continue
                if identidad_viaje["concesion"] != str(
                        concesion or "").upper():
                    continue
                if (identidad_viaje.get("trip_id_interno")
                        != str(trip_id)
                        and str(tu.trip.trip_id or "") != str(trip_id)):
                    continue
                fecha_servicio = cliente.obtener_fecha_servicio_trip_descriptor(tu.trip)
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
                    stop_seq = (
                        stu.stop_sequence if stu.HasField('stop_sequence') else None
                    )
                    stop_id = (
                        str(stu.stop_id)
                        if stu.HasField('stop_id') and stu.stop_id else None
                    )
                    if not stop_id and stop_seq is not None:
                        stop_id = str(
                            dataset.get("lookup", {})
                            .get("trips", {})
                            .get(str(trip_id), {})
                            .get(str(int(stop_seq)), "")
                        ) or None
                    if not stop_id:
                        continue
                    timestamp_estimado, retraso = cliente.resolver_evento_horario_gtfs(
                        horario,
                        str(trip_id),
                        stop_id,
                        tipo_evento=evento_tipo,
                        timestamp_evento=evento_time,
                        delay_evento=evento_delay,
                        fecha_servicio=fecha_servicio,
                        ahora=ahora,
                    )
                    if timestamp_estimado is not None or retraso is not None:
                        actualizaciones.setdefault(
                            stop_id, (timestamp_estimado, retraso)
                        )
            identidad.registrar_presencia(
                "tripupdates", identidades)
            identidad.registrar_sin_identificar(
                "tripupdates", ejemplos_sin)
        except Exception as exc:
            print(f"[VIAJE TRIPUPDATES ERROR {url}]: {exc}")

    return actualizaciones


def obtener_vehiculo_viaje_gtfsrt(concesion, trip_id):
    """Posición en vivo del vehículo que hace este viaje, o None si el feed
    de posiciones no lo publica en este momento."""
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
        'Accept': '*/*'
    }
    fuentes = config.fuentes_gtfsrt(concesion)
    if not fuentes:
        return None

    for url in cliente.urls_sin_duplicadas(fuentes.get("vehiclepositions", [])):
        try:
            res = cliente.obtener_respuesta_cacheada(
                url, "vehiclepositions", 15, headers, 8,
                permitir_obsoleta=True, espera_frio=0
            )
            if res.status_code != 200 or not res.content:
                continue
            content = res.content
            if content.startswith(b'\x1f\x8b'):
                try:
                    content = gzip.decompress(content)
                except (OSError, EOFError):
                    continue

            feed = cliente.parsear_feed(content)
            identidades = []
            ejemplos_sin = []
            for entity in feed.entity:
                if not entity.HasField('vehicle'):
                    continue
                v = entity.vehicle
                if not v.HasField('trip'):
                    continue
                identidad_viaje = identidad.identificar_descriptor(
                    v.trip)
                identidades.append(identidad_viaje)
                if identidad_viaje is None:
                    ejemplos_sin.append({
                        "route_id": str(v.trip.route_id or ""),
                        "trip_id": str(v.trip.trip_id or "")})
                    continue
                if identidad_viaje["concesion"] != str(
                        concesion or "").upper():
                    continue
                if (identidad_viaje.get("trip_id_interno")
                        != str(trip_id)
                        and str(v.trip.trip_id or "") != str(trip_id)):
                    continue
                lat = v.position.latitude if v.HasField('position') else None
                lon = v.position.longitude if v.HasField('position') else None
                coordenadas = cliente.validar_coordenadas(lat, lon)
                if coordenadas is None:
                    continue
                lat, lon = coordenadas
                velocidad_mps = (
                    cliente.leer_campo_protobuf_opcional(v.position, 'speed')
                    if v.HasField('position') else None
                )
                occ_texto, occ_color = cliente.procesar_ocupacion(
                    cliente.leer_campo_protobuf_opcional(v, 'occupancy_status'),
                    cliente.leer_campo_protobuf_opcional(v, 'occupancy_percentage'),
                )
                identidad.registrar_presencia(
                    "vehiclepositions", identidades)
                identidad.registrar_sin_identificar(
                    "vehiclepositions", ejemplos_sin)
                return {
                    'concesion': identidad_viaje["concesion"],
                    'linea': identidad_viaje["linea"],
                    'trip_id': (identidad_viaje.get("trip_id_interno")
                                or str(trip_id)),
                    'trip_id_feed': str(v.trip.trip_id or ""),
                    'id': (
                        str(v.vehicle.id)
                        if v.HasField('vehicle') and v.vehicle.id else
                        str(entity.id or "")
                    ),
                    'coche': (
                        str(v.vehicle.label)
                        if v.HasField('vehicle') and v.vehicle.label else ""
                    ),
                    'matricula': (
                        str(v.vehicle.license_plate)
                        if v.HasField('vehicle')
                        and hasattr(v.vehicle, 'license_plate') else ""
                    ),
                    'lat': float(lat),
                    'lon': float(lon),
                    'velocidad_kmh': cliente.convertir_velocidad_kmh(velocidad_mps),
                    'ocupacion': occ_texto,
                    'ocupacion_color': occ_color,
                    'timestamp': cliente.leer_campo_protobuf_opcional(v, 'timestamp'),
                }
        except Exception as exc:
            print(f"[VIAJE VEHICLE ERROR {url}]: {exc}")

    return None


def _progreso_esperado_por_horario(instantes, ahora_epoch):
    """Índice (con decimales) donde debería ir la expedición según
    su horario programado. Solo sirve para desempatar la proyección
    GPS en recorridos que se cruzan o vuelven sobre sí mismos."""
    validos = [(i, float(t)) for i, t in enumerate(instantes or [])
               if t is not None]
    if not validos:
        return None
    if ahora_epoch <= validos[0][1]:
        return float(validos[0][0])
    for (i1, t1), (i2, t2) in zip(validos, validos[1:]):
        if t1 <= ahora_epoch <= t2:
            if t2 <= t1:
                return float(i2)
            return i1 + (i2 - i1) * (ahora_epoch - t1) / (t2 - t1)
    return float(validos[-1][0])


def frontera_pasada_por_gps(paradas, vehiculo, ahora_epoch,
                            instantes=None):
    """Último índice de parada que el vehículo ya ha superado según
    su posición GPS actual, o None si no se puede afirmar.

    La posición se proyecta sobre la polilínea de paradas de la
    expedición (en orden de ocurrencia). Solo se afirma si la
    proyección cae cerca del recorrido (≤2,5 km de la recta entre
    paradas: en autovía saltándose pueblos la recta y la carretera
    se separan, pero no tanto) y la posición es reciente. No da
    ninguna hora: solo dice «ya está más allá de esta parada»,
    para que tras un corte del feed el recorrido no enseñe como
    próxima una parada que el autobús ya dejó atrás."""
    if not vehiculo or not paradas or len(paradas) < 2:
        return None
    try:
        lat_v = float(vehiculo.get("lat"))
        lon_v = float(vehiculo.get("lon"))
    except (TypeError, ValueError):
        return None
    timestamp = vehiculo.get("timestamp")
    if timestamp:
        try:
            edad = float(ahora_epoch) - float(timestamp)
        except (TypeError, ValueError):
            edad = 0
        # Posición vieja (foto obsoleta tras un corte) o futura:
        # no afirma nada sobre dónde está ahora el autobús.
        if edad > 300 or edad < -120:
            return None
    # Metros locales alrededor del vehículo.
    metros_lat = 111320.0
    metros_lon = 111320.0 * max(0.2, math.cos(math.radians(lat_v)))

    def _xy(lat, lon):
        return ((float(lon) - lon_v) * metros_lon,
                (float(lat) - lat_v) * metros_lat)

    puntos = []
    for parada in paradas:
        try:
            puntos.append(_xy(parada.get("lat"), parada.get("lon")))
        except (TypeError, ValueError):
            puntos.append(None)
    candidatos = []  # (distancia_m, progreso_en_paradas)
    for i in range(len(puntos) - 1):
        a, b = puntos[i], puntos[i + 1]
        if a is None or b is None:
            continue
        dx, dy = b[0] - a[0], b[1] - a[1]
        largo2 = dx * dx + dy * dy
        if largo2 <= 0:
            continue
        # El vehículo es el origen (0, 0).
        t = -(a[0] * dx + a[1] * dy) / largo2
        t_clamp = min(1.0, max(0.0, t))
        px, py = a[0] + t_clamp * dx, a[1] + t_clamp * dy
        distancia = math.hypot(px, py)
        if distancia <= 2500:
            candidatos.append((distancia, i + t_clamp))
    if not candidatos:
        return None
    mejor_distancia = min(d for d, _ in candidatos)
    # Entre tramos casi igual de cercanos (ida y vuelta por la
    # misma carretera), manda el progreso esperado por horario.
    cercanos = [c for c in candidatos
                if c[0] <= mejor_distancia + 500]
    esperado = _progreso_esperado_por_horario(instantes, ahora_epoch)
    if esperado is not None and len(cercanos) > 1:
        distancia, progreso = min(
            cercanos, key=lambda c: abs(c[1] - esperado))
    else:
        distancia, progreso = min(cercanos)
    ultimo = len(paradas) - 1
    # Llegada al término: en la parada final o ya más allá de ella
    # en la dirección del último tramo.
    if progreso >= ultimo - 0.02 and puntos[ultimo] is not None:
        dist_final = math.hypot(*puntos[ultimo])
        anterior = next(
            (p for p in reversed(puntos[:-1]) if p is not None), None)
        mas_alla = False
        if anterior is not None:
            # Vector del último tramo y del término al vehículo
            # (el vehículo es el origen): mismo sentido = ya pasó.
            vx = puntos[ultimo][0] - anterior[0]
            vy = puntos[ultimo][1] - anterior[1]
            mas_alla = (-puntos[ultimo][0] * vx
                        - puntos[ultimo][1] * vy) > 0
        if dist_final <= 300 or mas_alla:
            return ultimo
    # En la parada k (progreso entero) aún no la ha pasado: es su
    # parada actual/próxima, no una pasada.
    frontera = math.floor(progreso - 1e-9)
    if frontera < 0:
        return None
    return min(frontera, ultimo)


_CACHE_PARADAS_VIAJE = {}


def _paradas_ordenadas_viaje(codigo, trip_id):
    """Paradas de una expedición en orden de ocurrencia, con nombre,
    coordenadas y segundos programados. Cacheado por despliegue:
    los datasets no cambian sin redespliegue."""
    clave = (str(codigo or "").upper(), str(trip_id or ""))
    if clave in _CACHE_PARADAS_VIAJE:
        return _CACHE_PARADAS_VIAJE[clave]
    dataset = state.obtener_dataset_gtfs(clave[0])
    registros = [
        r for r in dataset.get("schedule", {}).get("stop_times", [])
        if str(r.get("trip_id") or "") == clave[1]
    ]
    seq = horarios.secuencia_lookup_viaje(dataset, clave[1])
    if seq:
        registros = [
            r for _, r in sorted(
                enumerate(registros),
                key=lambda par: (
                    seq.get(str(par[1].get("stop_id") or ""),
                            10 ** 9 + par[0]),
                    par[0]))]
    paradas_por_id = {}
    for paradas_linea in dataset["map"].get("stops", {}).values():
        for parada in paradas_linea:
            ids = {
                str(v) for v in (parada.get("stop_ids") or [
                    parada.get("id") or parada.get("stop_id") or ""])
                if v
            }
            for stop_id in ids:
                paradas_por_id.setdefault(stop_id, parada)
    paradas = []
    for registro_horario in registros:
        stop_id = str(registro_horario.get("stop_id") or "")
        parada = paradas_por_id.get(stop_id) or {}
        paradas.append({
            "stop_id": stop_id,
            "nombre": parada.get("name") or stop_id,
            "lat": parada.get("lat"),
            "lon": parada.get("lon"),
            "segundos": horarios.segundos_horario_gtfs(
                registro_horario.get("departure_time")
                or registro_horario.get("arrival_time")),
        })
    if len(_CACHE_PARADAS_VIAJE) >= 512:
        _CACHE_PARADAS_VIAJE.clear()
    _CACHE_PARADAS_VIAJE[clave] = paradas
    return paradas


def _corregir_proxima_por_gps(codigo, trip_id, bus):
    """Próxima parada coherente con la posición GPS: si el feed de
    horarios viene vacío u obsoleto tras un corte, su «próxima»
    puede ser una parada ya superada. Sin inventar minutos."""
    if not trip_id:
        return
    paradas = _paradas_ordenadas_viaje(codigo, trip_id)
    if len(paradas) < 2:
        return
    hoy = datetime.now(config.ZONA_HORARIA).date()
    base = datetime.combine(
        hoy, datetime.min.time(), tzinfo=config.ZONA_HORARIA)
    instantes = [
        (base + timedelta(seconds=int(p["segundos"]))).timestamp()
        if p.get("segundos") is not None else None
        for p in paradas
    ]
    frontera = frontera_pasada_por_gps(
        paradas, bus, time.time(), instantes)
    if frontera is None:
        return
    siguiente = min(frontera + 1, len(paradas) - 1)
    proxima_actual = str(bus.get("proxima_parada") or "")
    indice_actual = None
    for i, parada in enumerate(paradas):
        if proxima_actual.startswith(str(parada["nombre"])):
            indice_actual = i
            break
    if indice_actual is not None and indice_actual > frontera:
        return  # el feed va por delante del GPS: manda el feed
    bus["proxima_parada"] = str(paradas[siguiente]["nombre"])


def obtener_detalle_viaje(concesion, trip_id, fecha_texto=None):
    """Detalle de un viaje (funcion pura).

    Devuelve (codigo_http, payload) con el recorrido, horas
    programadas y estimadas. Sin datos en vivo no se inventa nada.
    ?fecha= (por defecto hoy, M4): el payload lleva la fecha pedida
    y si el viaje circula ese día (``fecha`` y ``servicio_hoy``),
    para que la vista Bus no enseñe entero como «pasada» un viaje
    que ese día no circula. El tiempo real solo se aplica si la fecha
    es hoy: el feed en vivo es del día actual.
    """
    """Detalle de un viaje: recorrido con horas programadas y estimadas.

    El panel del autobús en vivo enseña, para su expedición, cada parada
    con la hora programada, la estimada en vivo (si el feed la publica) y
    el retraso; la próxima parada es la primera con hora futura. El
    sentido es la localidad del término (Fraga o Zaragoza), nunca el
    headsign genérico del corredor. Sin datos en vivo no se inventa nada:
    la hora estimada y el retraso quedan a null / "Sin datos"."""
    codigo = str(concesion or "").upper()
    if codigo not in datasets.CATALOGO_CONCESIONES:
        return 404, {"error": "Concesión no reconocida"}
    if codigo not in datasets.CONCESIONES_REVISADAS:
        # I1: concesión no revisada -> 404 por enlace profundo.
        return 404, {"error": "Concesión no revisada (en preparación)"}
    dataset = state.obtener_dataset_gtfs(codigo)
    horario = dataset.get("schedule", {})
    trip_id_texto = str(trip_id or "")
    registros = [
        registro_horario
        for registro_horario in horario.get("stop_times", [])
        if str(registro_horario.get("trip_id") or "") == trip_id_texto
    ]
    if not registros:
        return 404, {"error": "Viaje no encontrado"}
    hoy = datetime.now(config.ZONA_HORARIA).date()
    try:
        fecha = (
            datetime.strptime(str(fecha_texto), "%Y-%m-%d").date()
            if fecha_texto else hoy
        )
    except (TypeError, ValueError):
        return 400, {"error": "Fecha no válida"}

    # Orden de recorrido: la secuencia real esta en el lookup (la T05 no
    # trae stop_sequence en stop_times, todos valen 0). Sin lookup, sort
    # estable solo por secuencia = orden de fichero (nunca por stop_id:
    # ordenar tuplas (secuencia, stop_id) dejaba las paradas en orden
    # alfabetico de UUID).
    seq_por_parada = horarios.secuencia_lookup_viaje(dataset, trip_id_texto)
    if seq_por_parada:
        registros = [
            registro_horario for _, registro_horario in sorted(
                enumerate(registros),
                key=lambda par: (
                    seq_por_parada.get(
                        str(par[1].get("stop_id") or ""), 10 ** 9 + par[0]),
                    par[0]),
            )
        ]
    else:
        def _secuencia(registro_horario):
            try:
                return int(registro_horario.get("stop_sequence"))
            except (TypeError, ValueError):
                return 0

        registros.sort(key=_secuencia)
    primer_registro = registros[0]
    route_id = str(primer_registro.get("route_id") or "")
    info_ruta = dataset["map"].get("routes", {}).get(route_id, {})
    nombre_linea = info_ruta.get("short_name", codigo)
    try:
        direccion = int(primer_registro.get("direction_id"))
    except (TypeError, ValueError):
        direccion = None

    sentido, headsign, direccion_final = horarios.resolver_sentido_llegada_gtfs(
        dataset, trip_id_texto, direccion, None
    )
    if direccion_final in (0, 1):
        direccion = direccion_final

    # Índice stop_id -> parada (nombre y coordenadas), con las paradas
    # fusionadas (una estación agrupa varios stop_id).
    paradas_por_id = {}
    for paradas_linea in dataset["map"].get("stops", {}).values():
        for parada in paradas_linea:
            ids = {
                str(valor) for valor in (parada.get("stop_ids") or [
                    parada.get("id") or parada.get("stop_id") or ""
                ]) if valor
            }
            for stop_id in ids:
                paradas_por_id.setdefault(stop_id, parada)

    service_id = str(primer_registro.get("service_id") or "")
    # El viaje circula (o no) en la fecha pedida, no solo hoy (M4).
    servicio_hoy = (
        horarios.servicio_activo_gtfs(service_id, fecha, horario)
        if service_id else False
    )
    ahora = datetime.now(config.ZONA_HORARIA)
    ahora_epoch = time.time()

    # Tiempo real solo para hoy: el feed en vivo es del día actual;
    # para otra fecha no se aplica nada (ni estimaciones ni vehículo).
    if fecha == hoy:
        actualizaciones = obtener_actualizaciones_viaje_tripupdates(
            codigo, trip_id_texto
        )
        estimaciones = llegadas.obtener_estimaciones_tripupdates(codigo)
        vehiculo = obtener_vehiculo_viaje_gtfsrt(codigo, trip_id_texto)
    else:
        actualizaciones = {}
        estimaciones = {}
        vehiculo = None
    info_est = estimaciones.get(trip_id_texto) or {}

    demanda_linea = bool(info_ruta.get("a_demanda"))
    paradas_a_demanda = {
        str(valor) for valor in (info_ruta.get("a_demanda_paradas") or [])
    }

    paradas = []
    proxima_marcada = False
    # Desviación del viaje (del TripUpdates): si una parada no trae
    # estimación propia, su hora programada se ajusta con este retraso
    # para decidir si el autobús ya ha pasado por ella. Sin datos en
    # vivo no se ajusta nada: no se inventa puntualidad ni retraso.
    retraso_viaje = info_est.get('retraso_segundos')
    try:
        retraso_viaje = int(retraso_viaje) if retraso_viaje is not None else None
    except (TypeError, ValueError):
        retraso_viaje = None
    # Posiciones que el feed todavía publica: una parada anterior
    # ausente, con una posterior presente, ya quedó atrás aunque su
    # hora programada sea futura (autobús adelantado).
    posiciones_actualizaciones = [
        indice for indice, registro_horario in enumerate(registros)
        if str(registro_horario.get("stop_id") or "") in actualizaciones
    ]
    # Para la frontera monótona de paradas pasadas (ver post-paso
    # tras el bucle): índices con paso registrado o estimación ya
    # pasada, coordenadas e instantes programados por ocurrencia.
    _indices_paso_conocido = []
    _coords_ocurrencias = []
    _instantes_ocurrencias = []
    _estimadas_epoch = []
    _referencias = []
    _previsiones_a_guardar = []
    for indice_registro, registro_horario in enumerate(registros):
        stop_id = str(registro_horario.get("stop_id") or "")
        parada = paradas_por_id.get(stop_id) or {}
        segundos = horarios.segundos_horario_gtfs(
            registro_horario.get("departure_time")
            or registro_horario.get("arrival_time")
        )
        programada = _formatear_hora_corta_hhmm(segundos)
        estimada_epoch, retraso = actualizaciones.get(stop_id, (None, None))
        estimada = None
        if estimada_epoch is not None:
            estimada = datetime.fromtimestamp(
                int(estimada_epoch), config.ZONA_HORARIA
            ).strftime("%H:%M")

        # Instante de referencia: la estimación en vivo cuando existe; si
        # no, la hora programada ajustada con el retraso del viaje.
        if estimada_epoch is not None:
            instante_referencia = float(estimada_epoch)
        elif segundos is not None:
            ajuste = retraso_viaje or 0
            instante_referencia = (
                datetime.combine(fecha, datetime.min.time(), tzinfo=config.ZONA_HORARIA)
                + timedelta(seconds=int(segundos) + ajuste)
            ).timestamp()
        else:
            instante_referencia = None

        # Paso observado en el registro: manda sobre la hora
        # programada futura de una expedición adelantada. Si el
        # viaje pasa dos veces por la parada, el paso pertenece a
        # la ocurrencia programada más cercana.
        hora_real_epoch = None
        paso_reg = None
        if fecha == hoy and registro is not None:
            try:
                paso_reg = registro.paso_registrado(
                    trip_id_texto, stop_id)
            except Exception:
                paso_reg = None
            if paso_reg is not None:
                hora_real_epoch = paso_reg.get("epoch")
            else:
                try:
                    hora_real_epoch = registro.hora_real_paso(
                        trip_id_texto, stop_id)
                except Exception:
                    hora_real_epoch = None
            if hora_real_epoch is not None:
                ocurrencias = [
                    indice for indice, otro in enumerate(registros)
                    if str(otro.get("stop_id") or "") == stop_id]
                if len(ocurrencias) > 1 and segundos is not None:
                    def _instante_ocurrencia(indice):
                        otro = registros[indice]
                        segundos_otro = horarios.segundos_horario_gtfs(
                            otro.get("departure_time")
                            or otro.get("arrival_time"))
                        if segundos_otro is None:
                            return float("inf")
                        return abs((
                            datetime.combine(
                                fecha, datetime.min.time(),
                                tzinfo=config.ZONA_HORARIA)
                            + timedelta(seconds=int(segundos_otro))
                        ).timestamp() - hora_real_epoch)
                    if min(ocurrencias,
                           key=_instante_ocurrencia) != indice_registro:
                        hora_real_epoch = None
                        paso_reg = None

        paso_registrado = bool(
            hora_real_epoch is not None
            and hora_real_epoch <= ahora_epoch)
        paso_detectado_rt = bool(
            fecha == hoy
            and stop_id not in actualizaciones
            and any(posicion > indice_registro
                    for posicion in posiciones_actualizaciones))
        if paso_registrado or paso_detectado_rt:
            estado = "pasada"
        elif (estimada_epoch is not None
                and estimada_epoch <= ahora_epoch
                and retraso is not None and retraso < 0):
            estado = "pasada"
        elif instante_referencia is None:
            estado = "futura"
        elif instante_referencia < ahora_epoch - 60:
            estado = "pasada"
        elif not proxima_marcada:
            estado = "proxima"
            proxima_marcada = True
        else:
            estado = "futura"

        # Hora real de paso: el feed deja de estimar las paradas ya
        # pasadas, así que la hora real registrada por el servidor
        # tiene preferencia; si no hay registro y el feed aún trae
        # una estimación pasada, se usa esa; si no, None. Solo para
        # hoy: el registro guarda los pasos del día actual. Si el
        # módulo registro falla, la hora real queda a None sin tumbar
        # el detalle.
        hora_real = None
        hora_real_del_registro = False
        if fecha == hoy and estado == "pasada":
            if not paso_registrado:
                hora_real_epoch = None
            if hora_real_epoch is not None:
                hora_real_del_registro = True
            elif (estimada_epoch is not None
                    and estimada_epoch < ahora_epoch):
                hora_real_epoch = estimada_epoch
                # La previsión que se enseña se guarda estimada en
                # el registro: si no, desaparece al terminar el
                # servicio (2026-12-20, Villafranca y Nuez).
                _previsiones_a_guardar.append(
                    (stop_id, int(estimada_epoch), indice_registro,
                     segundos))
            if hora_real_epoch is not None:
                hora_real = datetime.fromtimestamp(
                    int(hora_real_epoch), config.ZONA_HORARIA
                ).strftime("%H:%M")
                # Retraso real (solo con hora del registro): diferencia
                # entre la hora real y la programada. Con hora del feed
                # se conserva el retraso del feed.
                if hora_real_del_registro and segundos is not None:
                    instante_programado = (
                        datetime.combine(
                            fecha, datetime.min.time(),
                            tzinfo=config.ZONA_HORARIA)
                        + timedelta(seconds=int(segundos))
                    ).timestamp()
                    retraso = (
                        int(hora_real_epoch) - int(instante_programado)
                    )

        if paso_registrado or (
                estimada_epoch is not None
                and estimada_epoch <= ahora_epoch
                and retraso is not None and retraso < 0):
            _indices_paso_conocido.append(indice_registro)
        _coords_ocurrencias.append(
            {"lat": parada.get("lat"), "lon": parada.get("lon")})
        _instantes_ocurrencias.append(
            (datetime.combine(
                fecha, datetime.min.time(),
                tzinfo=config.ZONA_HORARIA)
             + timedelta(seconds=int(segundos))).timestamp()
            if segundos is not None else None)
        _estimadas_epoch.append(estimada_epoch)
        _referencias.append(instante_referencia)
        paradas.append({
            "stop_id": stop_id,
            "nombre": parada.get("name") or stop_id,
            "lat": parada.get("lat"),
            "lon": parada.get("lon"),
            "programada": programada,
            "estimada": estimada,
            "hora_real": hora_real,
            # Fuente de la hora real: «gps» = estimación de cruce
            # por GPS (texto corto «pasó sobre las HH:MM ·
            # estimado»); sin paso del registro, None.
            "fuente_hora_real": (
                paso_reg.get("fuente")
                if hora_real_del_registro and paso_reg
                else "prevision" if hora_real else None),
            "paso_estimado": bool(
                hora_real and (not hora_real_del_registro
                               or (paso_reg
                                   and paso_reg.get("estimado")))),
            "hora_real_estimada_gps": bool(
                hora_real_del_registro and paso_reg
                and paso_reg.get("estimado_gps")),
            # Hora del feed sin registro también es estimación,
            # nunca hora real observada.
            "texto_paso": texto_paso(
                hora_real,
                bool((hora_real_del_registro and paso_reg
                      and paso_reg.get("estimado"))
                     or (hora_real and not hora_real_del_registro)),
                estado == "pasada"),
            "nota_paso": None,
            "retraso_segundos": retraso,
            "estado": estado,
            "a_demanda": bool(demanda_linea or stop_id in paradas_a_demanda),
        })

    # Frontera monótona de paradas pasadas. Tras un corte del feed
    # el autobús puede reaparecer ya en destino mientras TripUpdates
    # aún no publica nada (o publica estimaciones viejas): sin esto
    # el recorrido marcaba como próxima una parada de hace varios
    # pueblos (19:43 La Puebla con el bus ya en Delicias). Si una
    # parada posterior consta pasada (registro, feed) o la posición
    # GPS ya está más allá, todas las anteriores están pasadas, sin
    # inventar su hora: «sin registro de paso».
    if fecha == hoy and paradas:
        frontera = -1
        if _indices_paso_conocido:
            frontera = max(frontera, max(_indices_paso_conocido))
        if posiciones_actualizaciones:
            # El feed solo publica por delante: todo lo anterior a
            # la primera parada publicada ya quedó atrás.
            frontera = max(
                frontera, min(posiciones_actualizaciones) - 1)
        frontera_gps = frontera_pasada_por_gps(
            _coords_ocurrencias, vehiculo, ahora_epoch,
            _instantes_ocurrencias)
        if frontera_gps is not None:
            frontera = max(frontera, frontera_gps)
        if frontera >= 0:
            proxima_marcada = False
            for indice, parada in enumerate(paradas):
                if indice <= frontera:
                    if parada["estado"] != "pasada":
                        parada["estado"] = "pasada"
                        parada["paso_detectado_rt"] = True
                        if frontera_gps is not None \
                                and indice <= frontera_gps:
                            parada["paso_detectado_gps"] = True
                        # Estimación ya pasada del feed: puede ser
                        # la hora de paso; una futura es vieja y no
                        # se convierte en hora real inventada.
                        estimada_epoch = _estimadas_epoch[indice]
                        if parada["hora_real"] is None \
                                and estimada_epoch is not None \
                                and estimada_epoch < ahora_epoch:
                            parada["hora_real"] = (
                                datetime.fromtimestamp(
                                    int(estimada_epoch),
                                    config.ZONA_HORARIA
                                ).strftime("%H:%M"))
                            parada["fuente_hora_real"] = "prevision"
                            parada["paso_estimado"] = True
                            _previsiones_a_guardar.append(
                                (parada["stop_id"],
                                 int(estimada_epoch), indice, None))
                    continue
                if parada["estado"] == "pasada" \
                        and frontera_gps is None:
                    continue
                referencia = _referencias[indice]
                if frontera_gps is not None:
                    # La posición manda sobre el reloj: si el GPS
                    # aún no ha superado esta parada, es la próxima
                    # (o futura) aunque su hora programada ya
                    # pasara; la próxima no avanza por horario.
                    if not proxima_marcada:
                        parada["estado"] = "proxima"
                        proxima_marcada = True
                    else:
                        parada["estado"] = "futura"
                elif referencia is not None \
                        and referencia < ahora_epoch - 60:
                    parada["estado"] = "pasada"
                elif not proxima_marcada:
                    parada["estado"] = "proxima"
                    proxima_marcada = True
                else:
                    parada["estado"] = "futura"

    # Guardar las previsiones enseñadas, estimadas y persistidas,
    # para que no desaparezcan al acabar el servicio. En origen,
    # una previsión más de 2 min antes de la salida no es salida.
    if fecha == hoy and registro is not None \
            and _previsiones_a_guardar:
        try:
            _cambios = False
            for _sid, _epoch, _indice, _segundos in \
                    _previsiones_a_guardar:
                if _indice == 0 and _segundos is not None:
                    _salida = (datetime.combine(
                        fecha, datetime.min.time(),
                        tzinfo=config.ZONA_HORARIA)
                        + timedelta(seconds=int(_segundos))
                    ).timestamp()
                    if _epoch < _salida - 120:
                        continue
                if registro.registrar_paso(
                        trip_id_texto, _sid, _epoch,
                        fuente="prevision"):
                    _cambios = True
            if _cambios:
                registro.guardar_registro_pronto()
        except Exception:
            pass

    for parada in paradas:
        estimado = bool(
            parada.get("paso_estimado")
            or parada.get("hora_real_estimada_gps")
            or parada.get("fuente_hora_real") in ("gps", "prevision")
            or (parada.get("hora_real")
                and not parada.get("fuente_hora_real")))
        parada["paso_estimado"] = estimado and bool(
            parada.get("hora_real"))
        parada["texto_paso"] = texto_paso(
            parada.get("hora_real"), estimado,
            parada.get("estado") == "pasada")
        parada["nota_paso"] = (
            parada["texto_paso"] if parada["texto_paso"]
            and "sin registro" in parada["texto_paso"] else None)

    return 200, {
        "concesion": codigo,
        "linea": nombre_linea,
        "long_name": info_ruta.get("long_name", ""),
        "trip_id": trip_id_texto,
        "direccion": direccion,
        "destino": sentido,
        "headsign": headsign,
        "retraso": info_est.get("retraso", "Sin datos"),
        "retraso_segundos": info_est.get("retraso_segundos"),
        "vehiculo": vehiculo,
        "servicio_hoy": bool(servicio_hoy),
        "fecha": fecha.isoformat(),
        "paradas": paradas,
    }
