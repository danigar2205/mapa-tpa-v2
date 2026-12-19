"""Renfe Cercanías C1 de Zaragoza (Casetas-Miraflores) en Mapa TPA.

Datos programados: ``data/cercanias_c1.json``, recorte del GTFS de
Renfe Cercanías generado con ``scripts/recortar_cercanias_c1.py``
(6 estaciones, calendario por fecha concreta, origen/destino reales
de cada expedición: muchos trenes son parciales Delicias-Miraflores
o Miraflores-Delicias, no Casetas-Miraflores). Carga perezosa: el
JSON solo se lee en la primera petición que lo necesita.

Tiempo real: feeds GTFS-RT públicos de Renfe
(https://gtfsrt.renfe.com/{alerts,trip_updates,vehicle_positions}.pb)
con caché de ~30 s y timeout corto. Solo se muestran trenes que el
feed trae de verdad: si el feed viene vacío o no responde se dice,
nunca se inventa una posición, un retraso ni una hora real de paso.

Atribución obligatoria en toda respuesta con datos de Renfe:
«Datos: Renfe Operadora, CC BY 4.0».
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import requests
from flask import Blueprint, jsonify, request

from . import config as config

ATRIBUCION = "Datos: Renfe Operadora, CC BY 4.0"
CONCESION = "RENFE"
LINEA = "C1"
COLOR = "#D90724"
OPERADOR = "Renfe Cercanías"
NOMBRE_LARGO = "Casetas - Miraflores"
# Estación de tren que es la misma estación que la Intermodal de
# autobús: sus trenes se mezclan en las salidas de grupo de aquella.
ESTACION_INTERMODAL = "04040"
NOMBRE_INTERMODAL_BUS = "Zaragoza. Estación Intermodal"

_RUTA_DATOS = Path(__file__).resolve().parent.parent / "data" \
    / "cercanias_c1.json"

_FEEDS_RT = {
    "alertas": "https://gtfsrt.renfe.com/alerts.pb",
    "trip_updates": "https://gtfsrt.renfe.com/trip_updates.pb",
    "vehiculos": "https://gtfsrt.renfe.com/vehicle_positions.pb",
}
_TTL_RT_SEGUNDOS = 30
_TIMEOUT_RT = (2, 3)
_USER_AGENT = "MapaTPA/2.0 (+https://mapa-tpa-v2.onrender.com)"

# ---------------------------------------------------------------- datos
_DATOS = None
_INDICE = None
_LOCK_DATOS = threading.Lock()


def _cargar():
    """Datos C1 e índices, cargados una sola vez (perezoso)."""
    global _DATOS, _INDICE
    if _DATOS is not None:
        return _DATOS, _INDICE
    with _LOCK_DATOS:
        if _DATOS is None:
            datos = json.loads(_RUTA_DATOS.read_text(encoding="utf-8"))
            estaciones = {e["id"]: e for e in datos["estaciones"]}
            viajes = {}
            por_fecha_estacion = {}
            por_fecha = {}
            for viaje in datos["viajes"]:
                viajes[viaje["trip_id"]] = viaje
                por_fecha.setdefault(viaje["fecha"], []).append(viaje)
                for posicion, parada in enumerate(viaje["paradas"]):
                    # La última parada es llegada, no salida.
                    if posicion < len(viaje["paradas"]) - 1:
                        por_fecha_estacion.setdefault(
                            (viaje["fecha"], parada[0]), []
                        ).append((viaje, posicion))
            _INDICE = {
                "estaciones": estaciones,
                "viajes": viajes,
                "por_fecha": por_fecha,
                "por_fecha_estacion": por_fecha_estacion,
                "rutas_c1": {r["route_id"] for r in datos["rutas"]},
            }
            _DATOS = datos
    return _DATOS, _INDICE


def vigencia():
    datos, _ = _cargar()
    return dict(datos["vigencia"])


def _vigencia_payload(hoy):
    vig = vigencia()
    hasta = vig.get("hasta")
    caducada = bool(hasta and hoy.isoformat() > hasta)
    if caducada:
        texto = ("Los horarios de Cercanías C1 disponibles terminaron "
                 "el " + _fecha_larga(hasta) + "; ya no están vigentes.")
    elif hasta:
        texto = ("Horarios de Cercanías C1 hasta el "
                 + _fecha_larga(hasta) + ".")
    else:
        texto = "No hay horarios de Cercanías C1 disponibles."
    return {
        "desde": vig.get("desde"),
        "hasta": hasta,
        "vigente": bool(hasta) and not caducada,
        "caducada": caducada,
        "texto": texto,
    }


_MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio",
          "julio", "agosto", "septiembre", "octubre", "noviembre",
          "diciembre")


def _fecha_larga(fecha_iso):
    try:
        fecha = datetime.strptime(fecha_iso, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return str(fecha_iso)
    return "%d de %s de %d" % (fecha.day, _MESES[fecha.month - 1],
                               fecha.year)


def normalizar_id_estacion(valor):
    """«70800», «renfe:70800» o «RENFE:70800» -> «70800» si es una de
    las 6 estaciones C1; None en caso contrario."""
    texto = str(valor or "").strip()
    if ":" in texto:
        prefijo, _, resto = texto.partition(":")
        if prefijo.casefold() != "renfe":
            return None
        texto = resto.strip()
    _, indice = _cargar()
    return texto if texto in indice["estaciones"] else None


def es_id_renfe(valor):
    return normalizar_id_estacion(valor) is not None


def estacion(estacion_id):
    _, indice = _cargar()
    return indice["estaciones"].get(estacion_id)


def _hora_texto(segundos):
    if segundos is None:
        return None
    return "%02d:%02d" % ((segundos // 3600) % 24,
                          (segundos % 3600) // 60)


def _instante(fecha, segundos):
    return datetime.combine(
        fecha, datetime.min.time(), tzinfo=config.ZONA_HORARIA
    ) + timedelta(seconds=int(segundos))


def estacion_payload(est):
    """Estación C1 con la forma de una parada de la API v2."""
    payload = {
        "stop_id": est["stop_id"],
        "stop_ids": [est["stop_id"]],
        "id": est["stop_id"],
        "renfe_id": est["id"],
        "name": est["nombre"],
        "nombre": est["nombre"],
        "nombre_oficial": est["nombre_oficial"],
        "nombre_corto": est["nombre_corto"],
        "localidad": est["localidad"],
        "lat": est["lat"],
        "lon": est["lon"],
        "concesion": CONCESION,
        "concesiones": [CONCESION],
        "lineas": [LINEA],
        "modo": "tren",
        "a_demanda": False,
        "a_demanda_exclusiva": False,
        "atribucion": ATRIBUCION,
    }
    if est["id"] == ESTACION_INTERMODAL:
        payload["tambien_autobuses"] = True
        payload["parada_autobus"] = NOMBRE_INTERMODAL_BUS
    return payload


def estaciones_payload():
    datos, _ = _cargar()
    return [estacion_payload(e) for e in datos["estaciones"]]


def _normalizar_texto(valor):
    texto = unicodedata.normalize("NFKD", str(valor or "").casefold())
    return "".join(c for c in texto if not unicodedata.combining(c))


def _distancia_m(lat1, lon1, lat2, lon2):
    radio = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = (math.sin(dp / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2)
    return 2 * radio * math.asin(math.sqrt(a))


def buscar_estaciones(tokens, localidad=None, punto=None, radio_m=None):
    """Estaciones C1 que casan con la búsqueda de paradas.

    ``tokens`` ya tokenizados/normalizados por el buscador. Casa por
    nombre, localidad y por «C1», «tren», «cercanías», «renfe» y
    «estación» (todas son estaciones de Cercanías). Con ``localidad``
    exacta o ``punto``+``radio_m`` filtra como las paradas de autobús.
    """
    datos, _ = _cargar()
    resultados = []
    for est in datos["estaciones"]:
        if localidad and _normalizar_texto(est["localidad"]) \
                != _normalizar_texto(localidad):
            continue
        if tokens:
            palabras = []
            for texto in (est["nombre"], est["nombre_oficial"],
                          est["nombre_corto"], est["localidad"],
                          "C1 tren cercanias renfe estacion"):
                palabras.extend(
                    t for t in re.split(
                        r"[^a-z0-9]+", _normalizar_texto(texto)) if t)
            if not all(any(p == token if token.isdigit()
                           else p.startswith(token) for p in palabras)
                       for token in tokens):
                continue
        item = estacion_payload(est)
        if punto is not None:
            dist = _distancia_m(punto[0], punto[1],
                                est["lat"], est["lon"])
            if radio_m is not None and dist > radio_m:
                continue
            item["distancia_m"] = round(dist)
        resultados.append(item)
    return resultados


# ------------------------------------------------------------ tiempo real
_CACHE_RT = {}
_LOCKS_RT = {nombre: threading.Lock() for nombre in _FEEDS_RT}


def _descargar_feed(nombre):
    """Feed GTFS-RT de Renfe parseado, con caché de ~30 s.

    Devuelve (feed_o_None, estado) donde estado dice si respondió,
    cuándo y cuántas entidades traía. Sin respuesta no se sirve una
    copia vieja como si fuera actual: se declara no disponible y el
    llamador degrada a lo programado sin inventar nada.
    """
    ahora_mono = time.monotonic()
    entrada = _CACHE_RT.get(nombre)
    if entrada and ahora_mono - entrada[0] < _TTL_RT_SEGUNDOS:
        return entrada[1], dict(entrada[2])
    with _LOCKS_RT[nombre]:
        entrada = _CACHE_RT.get(nombre)
        if entrada and time.monotonic() - entrada[0] < _TTL_RT_SEGUNDOS:
            return entrada[1], dict(entrada[2])
        feed = None
        estado = {"disponible": False, "actualizado": None,
                  "timestamp": None, "entidades": 0, "error": None}
        try:
            os.environ.setdefault(
                "PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")
            from google.transit import gtfs_realtime_pb2
            respuesta = requests.get(
                _FEEDS_RT[nombre], timeout=_TIMEOUT_RT,
                headers={"User-Agent": _USER_AGENT,
                         "Accept": "application/octet-stream"})
            if respuesta.status_code != 200 or not respuesta.content:
                estado["error"] = "HTTP %s" % respuesta.status_code
            else:
                candidato = gtfs_realtime_pb2.FeedMessage()
                candidato.ParseFromString(respuesta.content)
                feed = candidato
                cabecera_ts = int(candidato.header.timestamp) \
                    if candidato.header.HasField("timestamp") else None
                estado = {
                    "disponible": True,
                    "actualizado": (
                        datetime.fromtimestamp(
                            cabecera_ts, config.ZONA_HORARIA
                        ).strftime("%H:%M:%S") if cabecera_ts else None),
                    "timestamp": cabecera_ts,
                    "entidades": len(candidato.entity),
                    "error": None,
                }
        except Exception as exc:  # red, TLS, parseo: se declara
            estado["error"] = type(exc).__name__
        _CACHE_RT[nombre] = (time.monotonic(), feed, estado)
        return feed, dict(estado)


def _descargar_varios(nombres):
    """Varios feeds en paralelo: {nombre: (feed, estado)}."""
    if len(nombres) == 1:
        nombre = nombres[0]
        return {nombre: _descargar_feed(nombre)}
    with ThreadPoolExecutor(max_workers=len(nombres)) as executor:
        futuros = {n: executor.submit(_descargar_feed, n)
                   for n in nombres}
        return {n: f.result() for n, f in futuros.items()}


def _es_viaje_c1(trip_id, route_id, indice):
    if trip_id and trip_id in indice["viajes"]:
        return True
    return bool(route_id) and route_id in indice["rutas_c1"]


def _texto_traduccion(campo):
    """Texto en español de un TranslatedString GTFS-RT, o None."""
    if campo is None:
        return None
    mejor = None
    for traduccion in campo.translation:
        if traduccion.language and traduccion.language.startswith("es"):
            return traduccion.text or None
        if mejor is None and traduccion.text:
            mejor = traduccion.text
    return mejor


def _alertas_de_feed(feed, estacion_id=None):
    """Alertas C1 / de las 6 estaciones, vigentes o futuras.

    Filtra por informed_entity: route_id de la C1, stop_id de una de
    las 6 estaciones o viaje C1 conocido. Las ya terminadas no se
    enseñan; las que empiezan en el futuro sí (aviso anticipado),
    con su inicio declarado.
    """
    if feed is None:
        return []
    _, indice = _cargar()
    ahora_ts = int(time.time())
    alertas = []
    for entidad in feed.entity:
        if not entidad.HasField("alert"):
            continue
        alerta = entidad.alert
        rutas = []
        estaciones = []
        viajes = []
        for informada in alerta.informed_entity:
            if informada.route_id:
                rutas.append(informada.route_id)
            if informada.stop_id:
                estaciones.append(informada.stop_id)
            if informada.HasField("trip") and informada.trip.trip_id:
                viajes.append(informada.trip.trip_id)
                if informada.trip.route_id:
                    rutas.append(informada.trip.route_id)
        es_c1 = (
            any(r in indice["rutas_c1"] for r in rutas)
            or any(e in indice["estaciones"] for e in estaciones)
            or any(v in indice["viajes"] for v in viajes))
        if not es_c1:
            continue
        if estacion_id is not None and not (
                estacion_id in estaciones
                or any(r in indice["rutas_c1"] for r in rutas)
                or any(v in indice["viajes"] for v in viajes)):
            continue
        inicio = fin = None
        vigente = True
        if alerta.active_period:
            periodos = []
            for periodo in alerta.active_period:
                ini = int(periodo.start) if periodo.HasField("start") \
                    else None
                fin_p = int(periodo.end) if periodo.HasField("end") \
                    else None
                periodos.append((ini, fin_p))
            # Terminada si todos sus periodos acabaron.
            if all(fin_p is not None and fin_p < ahora_ts
                   for _, fin_p in periodos):
                vigente = False
            inicios = [i for i, _ in periodos if i is not None]
            fines = [f for _, f in periodos if f is not None]
            inicio = min(inicios) if inicios else None
            fin = max(fines) if fines else None
        if not vigente:
            continue
        descripcion = _texto_traduccion(
            alerta.description_text
            if alerta.HasField("description_text") else None)
        titulo = _texto_traduccion(
            alerta.header_text
            if alerta.HasField("header_text") else None)
        alertas.append({
            "id": str(entidad.id or ""),
            "titulo": titulo,
            "texto": descripcion,
            "descripcion": descripcion,
            "causa": (alerta.cause if alerta.HasField("cause")
                      else None),
            "efecto": (alerta.effect if alerta.HasField("effect")
                       else None),
            "inicio": (datetime.fromtimestamp(
                inicio, config.ZONA_HORARIA).isoformat()
                if inicio else None),
            "fin": (datetime.fromtimestamp(
                fin, config.ZONA_HORARIA).isoformat() if fin else None),
            "rutas": sorted(set(rutas)),
            "estaciones": ["renfe:" + e for e in sorted(set(estaciones))
                           if e in indice["estaciones"]],
            "viajes": sorted(set(viajes)),
            "modo": "tren",
            "linea": LINEA,
            "concesion": CONCESION,
            "atribucion": ATRIBUCION,
        })
    return alertas


def alertas(estacion_id=None):
    """(alertas, estado_feed): alertas C1/Zaragoza ahora mismo."""
    feed, estado = _descargar_feed("alertas")
    lista = _alertas_de_feed(feed, estacion_id)
    estado = dict(estado)
    estado["entidades_c1"] = len(lista)
    return lista, estado


def tiempo_real_planificador(ahora=None):
    """Retrasos/cancelados/alertas C1 de hoy para el planificador.

    Solo lo que trae el feed GTFS-RT de Renfe: retraso del viaje,
    de una parada o derivado de su hora estimada frente al horario
    programado de hoy. Sin feed o sin dato de un tren, ese tren
    queda programado (nunca se inventa un retraso). Devuelve
    {retrasos: {trip_id: segundos}, cancelados: [trip_id],
     alertas: [...], estado: {...}, atribucion}.
    """
    ahora = ahora or datetime.now(config.ZONA_HORARIA)
    hoy = ahora.date()
    feeds = _descargar_varios(["trip_updates", "alertas"])
    feed_tu, estado_tu = feeds["trip_updates"]
    feed_al, estado_al = feeds["alertas"]
    actualizaciones, total_c1 = _actualizaciones_viajes(feed_tu)
    _, indice = _cargar()
    retrasos = {}
    cancelados = []
    for trip_id, actualizacion in actualizaciones.items():
        if actualizacion.get("cancelado"):
            cancelados.append(trip_id)
            continue
        retraso = actualizacion.get("retraso_segundos")
        if retraso is None:
            viaje = indice["viajes"].get(trip_id) or {}
            for estacion_id, parada_rt in (
                    actualizacion.get("paradas") or {}).items():
                if parada_rt.get("retraso_segundos") is not None:
                    retraso = int(parada_rt["retraso_segundos"])
                    break
                timestamp = parada_rt.get("timestamp")
                if timestamp is None or viaje.get("fecha") != \
                        hoy.isoformat():
                    continue
                for parada in viaje.get("paradas") or []:
                    if parada[0] == estacion_id:
                        # Hora programada de salida (llegada en la
                        # ultima estacion) frente a la estimada.
                        programada = _instante(hoy, parada[2])
                        retraso = int(timestamp) - int(
                            programada.timestamp())
                        break
                if retraso is not None:
                    break
        if retraso is not None:
            retrasos[trip_id] = int(retraso)
    lista_alertas = _alertas_de_feed(feed_al)
    estado = {
        "disponible": bool(estado_tu.get("disponible")),
        "actualizado": estado_tu.get("actualizado"),
        "timestamp": estado_tu.get("timestamp"),
        "entidades": estado_tu.get("entidades", 0),
        "entidades_c1": total_c1,
        "error": estado_tu.get("error"),
        "alertas_disponible": bool(estado_al.get("disponible")),
        "alertas_c1": len(lista_alertas),
    }
    if not estado["disponible"]:
        estado["mensaje"] = ("No se pudo consultar el tiempo real de "
                             "Renfe; se muestra el horario programado "
                             "del tren.")
    elif total_c1 == 0:
        estado["mensaje"] = ("Ahora mismo el feed de Renfe no publica "
                             "trenes C1; se muestra el horario "
                             "programado del tren.")
    else:
        estado["mensaje"] = None
    return {
        "retrasos": retrasos,
        "cancelados": sorted(cancelados),
        "alertas": lista_alertas,
        "estado": estado,
        "atribucion": ATRIBUCION,
    }


def _actualizaciones_viajes(feed):
    """TripUpdates C1: {trip_id: {cancelado, retraso_segundos,
    paradas: {estacion_id: {timestamp, retraso_segundos, saltada}}}}.

    Solo viajes conocidos del horario C1: sin horario no hay destino
    real que enseñar y no se inventa. El route_id puede venir vacío
    en el feed; manda el trip_id.
    """
    if feed is None:
        return {}, 0
    _, indice = _cargar()
    actualizaciones = {}
    total_c1 = 0
    for entidad in feed.entity:
        if not entidad.HasField("trip_update"):
            continue
        tu = entidad.trip_update
        if not tu.HasField("trip"):
            continue
        trip_id = str(tu.trip.trip_id or "")
        route_id = str(tu.trip.route_id or "")
        if not _es_viaje_c1(trip_id, route_id, indice):
            continue
        total_c1 += 1
        if trip_id not in indice["viajes"]:
            continue
        # schedule_relationship del viaje: 3 = CANCELED en GTFS-RT.
        cancelado = bool(
            tu.trip.HasField("schedule_relationship")
            and int(tu.trip.schedule_relationship) == 3)
        retraso_viaje = int(tu.delay) if tu.HasField("delay") else None
        paradas = {}
        for stu in tu.stop_time_update:
            estacion_id = str(stu.stop_id or "")
            if estacion_id not in indice["estaciones"]:
                continue
            # schedule_relationship de la parada: 1 = SKIPPED.
            saltada = bool(
                stu.HasField("schedule_relationship")
                and int(stu.schedule_relationship) == 1)
            evento = None
            for nombre in ("departure", "arrival"):
                if stu.HasField(nombre):
                    candidato = getattr(stu, nombre)
                    if candidato.HasField("time") \
                            or candidato.HasField("delay"):
                        evento = candidato
                        break
            paradas[estacion_id] = {
                "timestamp": (int(evento.time)
                              if evento is not None
                              and evento.HasField("time") else None),
                "retraso_segundos": (int(evento.delay)
                                     if evento is not None
                                     and evento.HasField("delay")
                                     else None),
                "saltada": saltada,
            }
        actualizaciones[trip_id] = {
            "cancelado": cancelado,
            "retraso_segundos": retraso_viaje,
            "paradas": paradas,
            "vehicle_id": (str(tu.vehicle.id)
                           if tu.HasField("vehicle") and tu.vehicle.id
                           else None),
        }
    return actualizaciones, total_c1


def _retraso_texto(retraso_segundos):
    """Desviación en palabras, con el criterio ±2 min = en hora."""
    if retraso_segundos is None:
        return "Sin datos"
    if abs(retraso_segundos) <= 120:
        return "En hora"
    minutos = int(round(abs(retraso_segundos) / 60.0))
    if retraso_segundos > 0:
        return "%d min de retraso" % minutos
    return "%d min adelantado" % minutos


def _salida_payload(viaje, posicion, fecha, ahora, actualizacion,
                    alertas_estacion):
    """Una salida de tren con la forma de las salidas de autobús."""
    _, indice = _cargar()
    estacion_id, llegada_seg, salida_seg = viaje["paradas"][posicion]
    segundos = salida_seg if salida_seg is not None else llegada_seg
    if segundos is None:
        return None
    instante = _instante(fecha, segundos)
    destino_est = indice["estaciones"][viaje["destino"]]
    origen_est = indice["estaciones"][viaje["origen"]]
    hora = instante.strftime("%H:%M")
    timestamp = int(instante.timestamp())
    retraso = None
    fuente = "Horario oficial"
    estado = "programado"
    vehicle_id = None
    if actualizacion is not None:
        vehicle_id = actualizacion.get("vehicle_id")
        parada_rt = actualizacion["paradas"].get(estacion_id) or {}
        if parada_rt.get("timestamp") is not None:
            timestamp = int(parada_rt["timestamp"])
            retraso = timestamp - int(instante.timestamp())
            hora = datetime.fromtimestamp(
                timestamp, config.ZONA_HORARIA).strftime("%H:%M")
            fuente = "Tiempo real"
            estado = "en_vivo"
        elif parada_rt.get("retraso_segundos") is not None:
            retraso = int(parada_rt["retraso_segundos"])
            timestamp = int(instante.timestamp()) + retraso
            hora = datetime.fromtimestamp(
                timestamp, config.ZONA_HORARIA).strftime("%H:%M")
            fuente = "Tiempo real"
            estado = "en_vivo"
        elif actualizacion.get("retraso_segundos") is not None:
            retraso = int(actualizacion["retraso_segundos"])
            timestamp = int(instante.timestamp()) + retraso
            hora = datetime.fromtimestamp(
                timestamp, config.ZONA_HORARIA).strftime("%H:%M")
            fuente = "Tiempo real"
            estado = "en_vivo"
    return {
        "modo": "tren",
        "concesion": CONCESION,
        "linea": LINEA,
        "route_id": viaje["route_id"],
        "fecha": fecha.isoformat(),
        "enlace_linea": (
            "/linea/" + CONCESION + "/" + LINEA
            + "?fecha=" + fecha.isoformat()
            + "&expedicion=" + quote(viaje["trip_id"], safe="")),
        "destino": destino_est["nombre_corto"],
        "destino_id": destino_est["stop_id"],
        "sentido": destino_est["nombre_corto"],
        "headsign": destino_est["nombre_corto"],
        "origen": origen_est["nombre_corto"],
        "origen_id": origen_est["stop_id"],
        "hora": hora,
        "hora_programada": instante.strftime("%H:%M"),
        "dia_siguiente": instante.date() > fecha,
        "fecha_salida": datetime.fromtimestamp(
            timestamp, config.ZONA_HORARIA).date().isoformat(),
        "timestamp": timestamp,
        "minutos": int((timestamp - ahora.timestamp()) // 60),
        "retraso_segundos": retraso,
        "retraso": _retraso_texto(retraso),
        "fuente": fuente,
        "estado": estado,
        "trip_id": viaje["trip_id"],
        "direccion": str(viaje["direccion"]),
        "direction_id": viaje["direccion"],
        "vehicle_id": vehicle_id,
        "pasado": False,
        "a_demanda": False,
        "telefono_reserva": "",
        "nota_reserva": "",
        "tramo_a_demanda": [],
        "alertas": alertas_estacion,
        "atribucion": ATRIBUCION,
    }


def _proxima_salida_estacion(estacion_id, desde_fecha, ahora):
    """Primera salida programada de la estación desde una fecha."""
    _, indice = _cargar()
    vig = vigencia()
    fecha = desde_fecha
    while vig.get("hasta") and fecha.isoformat() <= vig["hasta"]:
        candidatas = []
        for viaje, posicion in indice["por_fecha_estacion"].get(
                (fecha.isoformat(), estacion_id), []):
            salida = _salida_payload(viaje, posicion, fecha, ahora,
                                     None, [])
            if salida is not None:
                candidatas.append(salida)
        if candidatas:
            primera = min(candidatas, key=lambda s: s["timestamp"])
            return {
                "fecha": primera["fecha"],
                "fecha_salida": primera["fecha_salida"],
                "dia_siguiente": primera["dia_siguiente"],
                "hora": primera["hora"],
                "modo": "tren",
                "concesion": CONCESION,
                "linea": LINEA,
                "destino": primera["destino"],
                "trip_id": primera["trip_id"],
                "a_demanda": False,
                "telefono_reserva": "",
                "atribucion": ATRIBUCION,
            }
        fecha += timedelta(days=1)
    return None


def salidas_estacion(estacion_id, fecha_texto=None, ahora=None):
    """Salidas C1 de una estación: (codigo_http, payload).

    Hoy mezcla TripUpdates y alertas de Renfe si el feed responde;
    una fecha futura es solo horario programado. Fecha pasada o
    fuera de vigencia: 400 con explicación, como las salidas de
    autobús. Sin salidas quedan estado/mensaje/proxima_salida.
    """
    datos, indice = _cargar()
    est = indice["estaciones"].get(estacion_id)
    if est is None:
        return 404, {"error": "Estación no encontrada", "salidas": []}
    ahora = ahora or datetime.now(config.ZONA_HORARIA)
    hoy = ahora.date()
    try:
        fecha = (datetime.strptime(fecha_texto, "%Y-%m-%d").date()
                 if fecha_texto else hoy)
    except (TypeError, ValueError):
        return 400, {"error": "Fecha no válida", "salidas": [],
                     "atribucion": ATRIBUCION}
    vig = _vigencia_payload(hoy)
    if fecha < hoy or (vig["hasta"] and fecha.isoformat() > vig["hasta"]) \
            or (vig["desde"] and fecha.isoformat() < vig["desde"]
                and fecha >= hoy):
        if vig["caducada"] and fecha >= hoy:
            mensaje = vig["texto"]
        else:
            mensaje = ("La fecha debe estar entre hoy y el final de "
                       "los horarios de Cercanías C1 disponibles. "
                       + vig["texto"])
        return 400, {
            "error": mensaje,
            "salidas": [],
            "fecha": fecha.isoformat(),
            "vigencia": vig,
            "vigencia_caducada": vig["caducada"],
            "vigencia_gtfs_hasta": vig["hasta"],
            "atribucion": ATRIBUCION,
        }

    es_hoy = fecha == hoy
    actualizaciones = {}
    alertas_estacion = []
    estado_rt = {"disponible": False, "actualizado": None,
                 "timestamp": None, "entidades": 0, "entidades_c1": 0,
                 "error": None}
    estado_alertas = dict(estado_rt)
    mensaje_rt = None
    if es_hoy:
        feeds = _descargar_varios(["trip_updates", "alertas"])
        feed_tu, estado_rt = feeds["trip_updates"]
        actualizaciones, total_c1 = _actualizaciones_viajes(feed_tu)
        estado_rt = dict(estado_rt, entidades_c1=total_c1)
        feed_al, estado_alertas = feeds["alertas"]
        alertas_estacion = _alertas_de_feed(feed_al, estacion_id)
        estado_alertas = dict(estado_alertas,
                              entidades_c1=len(alertas_estacion))
        if not estado_rt["disponible"]:
            mensaje_rt = ("No se pudo consultar el tiempo real de "
                          "Renfe; se muestra el horario programado.")
        elif total_c1 == 0:
            mensaje_rt = ("Ahora mismo el feed de Renfe no publica "
                          "trenes C1; se muestra el horario programado.")

    candidatas = indice["por_fecha_estacion"].get(
        (fecha.isoformat(), estacion_id), [])
    salidas = []
    for viaje, posicion in candidatas:
        actualizacion = actualizaciones.get(viaje["trip_id"]) \
            if es_hoy else None
        if actualizacion is not None and actualizacion["cancelado"]:
            continue
        if actualizacion is not None:
            parada_rt = actualizacion["paradas"].get(estacion_id) or {}
            if parada_rt.get("saltada"):
                continue
        salida = _salida_payload(viaje, posicion, fecha, ahora,
                                 actualizacion, alertas_estacion)
        if salida is None:
            continue
        if es_hoy and salida["timestamp"] < int(ahora.timestamp()):
            # Ya salió (o su estimación ya pasó): no es una salida
            # pendiente y no se enseña como «llegando».
            continue
        salidas.append(salida)
    salidas.sort(key=lambda s: s["timestamp"])

    servicio_en_fecha = bool(candidatas)
    proxima_salida = None
    proxima_fecha = None
    if salidas:
        estado_servicio = "con_salidas"
        mensaje = None
        motivo = None
    elif servicio_en_fecha and es_hoy:
        estado_servicio = "terminado_hoy"
        mensaje = "El servicio de hoy ya ha terminado en esta estación."
        motivo = {"codigo": "servicio_terminado_hoy", "texto": mensaje}
        proxima_salida = _proxima_salida_estacion(
            estacion_id, fecha + timedelta(days=1), ahora)
    else:
        estado_servicio = "sin_servicio_en_fecha"
        mensaje = ("Sin trenes C1 en esta estación en la fecha "
                   "seleccionada. " + vig["texto"])
        motivo = {"codigo": "sin_servicio_en_fecha", "texto": mensaje}
        proxima_salida = _proxima_salida_estacion(
            estacion_id, fecha + timedelta(days=1), ahora)
    if proxima_salida is not None:
        proxima_fecha = proxima_salida["fecha"]

    payload = {
        "fecha": fecha.isoformat(),
        "stop_id": est["stop_id"],
        "renfe_id": estacion_id,
        "estacion": estacion_payload(est),
        "modo": "tren",
        "concesion": CONCESION,
        "linea": LINEA,
        "tiempo_real_disponible": bool(
            es_hoy and estado_rt["disponible"]),
        "actualizado": estado_rt.get("actualizado") if es_hoy else None,
        "estado_feed": estado_rt if es_hoy else None,
        "mensaje_tiempo_real": mensaje_rt,
        "vigencia": vig,
        "vigencia_caducada": vig["caducada"],
        "vigencia_gtfs_hasta": vig["hasta"],
        "proxima_fecha_disponible": proxima_fecha,
        "proxima_fecha_servicio": proxima_fecha,
        "proxima_salida": proxima_salida,
        "estado_servicio": estado_servicio,
        "servicio_en_fecha": servicio_en_fecha,
        "terminado_hoy": estado_servicio == "terminado_hoy",
        "motivo_sin_salidas": motivo,
        "mensaje": mensaje,
        "sin_hora_publicada": [],
        "salidas": salidas,
        "alertas": alertas_estacion,
        "alertas_cercanias": alertas_estacion,
        "estado_feed_alertas": estado_alertas if es_hoy else None,
        "concesiones": [CONCESION],
        "concesiones_sin_horarios": [],
        "atribucion": ATRIBUCION,
        "atribucion_renfe": ATRIBUCION,
    }
    return 200, payload


def vehiculos():
    """Trenes C1 en vivo según Renfe: (vehiculos, estado_feed).

    Solo posiciones que trae el feed, con destino/retraso del horario
    y de TripUpdates cuando casan por trip_id. Feed vacío o caído:
    lista vacía y estado honesto, sin posiciones inventadas.
    """
    _, indice = _cargar()
    feeds = _descargar_varios(["vehiculos", "trip_updates"])
    feed_vp, estado = feeds["vehiculos"]
    feed_tu, _estado_tu = feeds["trip_updates"]
    actualizaciones, _total_tu = _actualizaciones_viajes(feed_tu)
    lista = []
    total_c1 = 0
    if feed_vp is not None:
        hoy = datetime.now(config.ZONA_HORARIA).date().isoformat()
        for entidad in feed_vp.entity:
            if not entidad.HasField("vehicle"):
                continue
            vehiculo = entidad.vehicle
            trip_id = str(vehiculo.trip.trip_id or "") \
                if vehiculo.HasField("trip") else ""
            route_id = str(vehiculo.trip.route_id or "") \
                if vehiculo.HasField("trip") else ""
            if not _es_viaje_c1(trip_id, route_id, indice):
                continue
            total_c1 += 1
            if not vehiculo.HasField("position"):
                continue
            lat = float(vehiculo.position.latitude)
            lon = float(vehiculo.position.longitude)
            if not (math.isfinite(lat) and math.isfinite(lon)
                    and -90 <= lat <= 90 and -180 <= lon <= 180
                    and (lat != 0 or lon != 0)):
                continue
            viaje = indice["viajes"].get(trip_id)
            destino = None
            proxima = "En trayecto"
            if viaje is not None:
                destino = indice["estaciones"][
                    viaje["destino"]]["nombre_corto"]
                route_id = route_id or viaje["route_id"]
            estacion_actual = str(vehiculo.stop_id or "") \
                if vehiculo.HasField("stop_id") else ""
            if estacion_actual in indice["estaciones"]:
                proxima = indice["estaciones"][
                    estacion_actual]["nombre_corto"]
            actualizacion = actualizaciones.get(trip_id) or {}
            retraso = actualizacion.get("retraso_segundos")
            if retraso is None:
                # Retraso de la primera parada que el feed aún estima.
                for parada_rt in actualizacion.get("paradas", {}).values():
                    if parada_rt.get("retraso_segundos") is not None:
                        retraso = parada_rt["retraso_segundos"]
                        break
            velocidad_kmh = None
            if vehiculo.position.HasField("speed"):
                velocidad_kmh = round(
                    float(vehiculo.position.speed) * 3.6, 1)
            vehicle_id = str(vehiculo.vehicle.id or "") \
                if vehiculo.HasField("vehicle") else ""
            etiqueta = str(vehiculo.vehicle.label or "") \
                if vehiculo.HasField("vehicle") else ""
            fecha_viaje = viaje["fecha"] if viaje else hoy
            lista.append({
                "id": vehicle_id or etiqueta or str(entidad.id or ""),
                "modo": "tren",
                "concesion": CONCESION,
                "route_id": route_id or None,
                "trip_id": trip_id or None,
                "trip_id_feed": trip_id or None,
                "linea": LINEA,
                "coche": etiqueta,
                "matricula": "",
                "lat": lat,
                "lon": lon,
                "ocupacion": "Sin datos",
                "ocupacion_color": "gray",
                "velocidad_kmh": velocidad_kmh,
                "retraso": (
                    "Sin datos" if retraso is None
                    else "En hora" if abs(retraso) <= 120
                    else ("+%s min retraso" % (
                        int(round(retraso / 60.0)))
                        if retraso > 0 else "-%s min adelanto" % (
                            int(round(abs(retraso) / 60.0))))),
                "retraso_segundos": retraso,
                "proxima_parada": proxima,
                "destino": destino,
                "timestamp": (int(vehiculo.timestamp)
                              if vehiculo.HasField("timestamp")
                              else None),
                "estado": (int(vehiculo.current_status)
                           if vehiculo.HasField("current_status")
                           else None),
                "stop_id": ("renfe:" + estacion_actual
                            if estacion_actual in indice["estaciones"]
                            else None),
                "enlace_linea": (
                    "/linea/" + CONCESION + "/" + LINEA
                    + "?fecha=" + fecha_viaje
                    + "&expedicion=" + quote(trip_id, safe="")
                    if trip_id else None),
                "atribucion": ATRIBUCION,
            })
    estado = dict(estado)
    estado["entidades_c1"] = total_c1
    if not estado["disponible"]:
        mensaje = ("No se pudo consultar el tiempo real de Renfe; "
                   "no se muestran posiciones inventadas.")
    elif not lista:
        mensaje = ("Ahora mismo el feed de Renfe no publica trenes "
                   "C1 en circulación.")
    else:
        mensaje = None
    return lista, estado, mensaje


def detalle_viaje(trip_id, fecha_texto=None, ahora=None):
    """Detalle de una expedición C1: (codigo_http, payload).

    Forma compatible con /api/v2/viaje/<concesion>/<trip_id> de
    autobús. Sin fecha se usa la fecha propia de la expedición (cada
    trip_id de Renfe es de un día concreto). Tiempo real solo si esa
    fecha es hoy; la hora real de paso nunca se inventa (hora_real
    queda a None: el feed estima, no certifica el paso).
    """
    _, indice = _cargar()
    viaje = indice["viajes"].get(str(trip_id or ""))
    if viaje is None:
        return 404, {"error": "Viaje no encontrado",
                     "atribucion": ATRIBUCION}
    ahora = ahora or datetime.now(config.ZONA_HORARIA)
    hoy = ahora.date()
    try:
        fecha = (datetime.strptime(fecha_texto, "%Y-%m-%d").date()
                 if fecha_texto
                 else datetime.strptime(
                     viaje["fecha"], "%Y-%m-%d").date())
    except (TypeError, ValueError):
        return 400, {"error": "Fecha no válida",
                     "atribucion": ATRIBUCION}
    circula = fecha.isoformat() == viaje["fecha"]
    es_hoy = fecha == hoy and circula

    actualizacion = {}
    alertas_viaje = []
    vehiculo = None
    estado_rt = None
    if es_hoy:
        feeds = _descargar_varios(
            ["trip_updates", "alertas", "vehiculos"])
        actualizaciones, _total = _actualizaciones_viajes(
            feeds["trip_updates"][0])
        actualizacion = actualizaciones.get(viaje["trip_id"], {})
        estado_rt = feeds["trip_updates"][1]
        alertas_viaje = _alertas_de_feed(feeds["alertas"][0])
        lista_vehiculos, _estado_vp, _mensaje = vehiculos()
        vehiculo = next(
            (v for v in lista_vehiculos
             if v.get("trip_id") == viaje["trip_id"]), None)

    destino_est = indice["estaciones"][viaje["destino"]]
    origen_est = indice["estaciones"][viaje["origen"]]
    paradas = []
    proxima_marcada = False
    retraso_viaje = actualizacion.get("retraso_segundos")
    for posicion, (estacion_id, llegada_seg, salida_seg) in enumerate(
            viaje["paradas"]):
        est = indice["estaciones"][estacion_id]
        segundos = salida_seg if salida_seg is not None else llegada_seg
        programada = _hora_texto(segundos)
        instante = _instante(fecha, segundos) \
            if segundos is not None else None
        parada_rt = (actualizacion.get("paradas") or {}).get(
            estacion_id) or {}
        estimada = None
        estimada_ts = None
        retraso = parada_rt.get("retraso_segundos")
        if parada_rt.get("timestamp") is not None:
            estimada_ts = int(parada_rt["timestamp"])
            estimada = datetime.fromtimestamp(
                estimada_ts, config.ZONA_HORARIA).strftime("%H:%M")
            if instante is not None:
                retraso = estimada_ts - int(instante.timestamp())
        elif retraso is not None and instante is not None:
            estimada_ts = int(instante.timestamp()) + int(retraso)
            estimada = datetime.fromtimestamp(
                estimada_ts, config.ZONA_HORARIA).strftime("%H:%M")
        if not circula:
            estado = "no_circula_en_fecha"
        elif actualizacion.get("cancelado"):
            estado = "cancelada"
        elif parada_rt.get("saltada"):
            estado = "no_para"
        elif fecha < hoy:
            estado = "pasada"
        elif fecha > hoy:
            estado = "futura"
        else:
            referencia = estimada_ts
            if referencia is None and instante is not None:
                referencia = int(instante.timestamp()) + (
                    int(retraso_viaje) if retraso_viaje is not None
                    else 0)
            if referencia is not None \
                    and referencia < int(ahora.timestamp()) - 60:
                estado = "pasada"
            elif not proxima_marcada:
                estado = "proxima"
                proxima_marcada = True
            else:
                estado = "futura"
        paradas.append({
            "stop_id": est["stop_id"],
            "renfe_id": estacion_id,
            "nombre": est["nombre"],
            "name": est["nombre"],
            "nombre_oficial": est["nombre_oficial"],
            "nombre_corto": est["nombre_corto"],
            "localidad": est["localidad"],
            "lat": est["lat"],
            "lon": est["lon"],
            "programada": programada,
            "hora_llegada": _hora_texto(llegada_seg),
            "hora_salida": _hora_texto(salida_seg),
            "estimada": estimada,
            "hora_real": None,
            "fuente_hora_real": None,
            "hora_real_estimada_gps": False,
            "retraso_segundos": retraso,
            "estado": estado,
            "a_demanda": False,
            "modo": "tren",
        })
    if retraso_viaje is None:
        for parada in paradas:
            if parada["retraso_segundos"] is not None:
                retraso_viaje = parada["retraso_segundos"]
                break
    mensaje = None
    if not circula:
        mensaje = ("Esta expedición circula el "
                   + _fecha_larga(viaje["fecha"]) + ", no en la fecha "
                   "seleccionada.")
    elif actualizacion.get("cancelado"):
        mensaje = "Renfe marca esta expedición como cancelada."
    return 200, {
        "modo": "tren",
        "concesion": CONCESION,
        "linea": LINEA,
        "long_name": NOMBRE_LARGO,
        "route_id": viaje["route_id"],
        "trip_id": viaje["trip_id"],
        "direccion": viaje["direccion"],
        "origen": origen_est["nombre_corto"],
        "origen_id": origen_est["stop_id"],
        "destino": destino_est["nombre_corto"],
        "destino_id": destino_est["stop_id"],
        "headsign": destino_est["nombre_corto"],
        "hora_salida": paradas[0]["programada"] if paradas else None,
        "hora_llegada": paradas[-1]["programada"] if paradas else None,
        "retraso": _retraso_texto(retraso_viaje),
        "retraso_segundos": retraso_viaje,
        "cancelado": bool(actualizacion.get("cancelado")),
        "vehiculo": vehiculo,
        "servicio_hoy": bool(circula),
        "servicio_en_fecha": bool(circula),
        "fecha": fecha.isoformat(),
        "fecha_expedicion": viaje["fecha"],
        "mensaje": mensaje,
        "paradas": paradas,
        "alertas": alertas_viaje,
        "estado_feed": estado_rt,
        "atribucion": ATRIBUCION,
    }


def _payload_expedicion(viaje, fecha, estado, es_elegida=False,
                        es_mostrada=False):
    _, indice = _cargar()
    origen = indice["estaciones"][viaje["origen"]]
    destino = indice["estaciones"][viaje["destino"]]
    primera = viaje["paradas"][0]
    ultima = viaje["paradas"][-1]
    return {
        "trip_id": viaje["trip_id"],
        "direccion": viaje["direccion"],
        "fecha": fecha.isoformat() if fecha else None,
        "hora_salida": _hora_texto(
            primera[2] if primera[2] is not None else primera[1]),
        "hora_llegada": _hora_texto(
            ultima[1] if ultima[1] is not None else ultima[2]),
        "hora_salida_dia_siguiente": bool(
            (primera[2] or primera[1] or 0) >= 86400),
        "hora_llegada_dia_siguiente": bool(
            (ultima[1] or ultima[2] or 0) >= 86400),
        "origen": {"id": origen["stop_id"], "name": origen["nombre"]},
        "destino": {"id": destino["stop_id"],
                    "name": destino["nombre"]},
        "destino_corto": destino["nombre_corto"],
        "a_demanda": False,
        "a_demanda_paradas": [],
        "telefono_reserva": "",
        "nota_reserva": "",
        "estado": estado,
        "es_elegida": bool(es_elegida),
        "es_mostrada": bool(es_mostrada),
        "dias_circulacion": {
            "texto": "el " + _fecha_larga(viaje["fecha"]),
            "categorias": ["dias_concretos"],
        },
        "modo": "tren",
        "concesion": CONCESION,
        "linea": LINEA,
    }


def recorrido(fecha_texto=None, expedicion_param=None, ahora=None):
    """Recorrido C1 por sentidos: (codigo_http, payload).

    Forma compatible con /api/v2/lineas/<concesion>/<linea>/recorrido
    de autobús: sentidos con las 6 estaciones en orden, expediciones
    de la fecha (con su origen/destino reales, también parciales),
    expedición mostrada/en curso/próxima y trazado simplificado.
    """
    datos, indice = _cargar()
    ahora = ahora or datetime.now(config.ZONA_HORARIA)
    hoy = ahora.date()
    try:
        fecha = (datetime.strptime(fecha_texto, "%Y-%m-%d").date()
                 if fecha_texto else hoy)
    except (TypeError, ValueError):
        return 400, {"error": "Fecha no válida",
                     "atribucion": ATRIBUCION}
    vig = _vigencia_payload(hoy)
    if fecha < hoy or (vig["hasta"]
                       and fecha.isoformat() > vig["hasta"]):
        mensaje = (vig["texto"] if vig["caducada"] and fecha >= hoy
                   else "La fecha está fuera de la vigencia de los "
                        "horarios de Cercanías C1. " + vig["texto"])
        return 400, {
            "error": mensaje,
            "fecha": fecha.isoformat(),
            "vigencia": vig,
            "vigencia_caducada": vig["caducada"],
            "vigencia_gtfs_hasta": vig["hasta"],
            "proxima_fecha_servicio": None,
            "proxima_fecha_disponible": None,
            "atribucion": ATRIBUCION,
        }
    es_hoy = fecha == hoy
    viajes_fecha = indice["por_fecha"].get(fecha.isoformat(), [])

    elegida_info = None
    viaje_elegido = None
    elegida_no_circula = False
    if expedicion_param:
        solicitado = str(expedicion_param)
        base = indice["viajes"].get(solicitado)
        if base is None:
            return 404, {
                "error": "La expedición indicada no pertenece a "
                         "esta línea.",
                "fecha": fecha.isoformat(),
                "expedicion_elegida": {
                    "trip_id_solicitado": solicitado,
                    "encontrada": False,
                    "circula_en_fecha": False,
                },
                "vigencia": vig,
                "vigencia_caducada": vig["caducada"],
                "vigencia_gtfs_hasta": vig["hasta"],
                "atribucion": ATRIBUCION,
            }
        if base["fecha"] == fecha.isoformat():
            viaje_elegido = base
            elegida_info = {
                "trip_id_solicitado": solicitado,
                "trip_id": solicitado,
                "encontrada": True,
                "circula_en_fecha": True,
                "resuelta_por_hora": False,
            }
        else:
            # Hermana de la fecha: misma dirección, hora de salida y
            # destino (cada día tiene su propio trip_id en Renfe).
            def _clave(v):
                return (v["direccion"], v["paradas"][0][2],
                        v["origen"], v["destino"])
            hermanas = [v for v in viajes_fecha
                        if _clave(v) == _clave(base)]
            if hermanas:
                viaje_elegido = hermanas[0]
                elegida_info = {
                    "trip_id_solicitado": solicitado,
                    "trip_id": viaje_elegido["trip_id"],
                    "encontrada": True,
                    "circula_en_fecha": True,
                    "resuelta_por_hora": True,
                }
            else:
                viaje_elegido = base
                elegida_no_circula = True
                elegida_info = {
                    "trip_id_solicitado": solicitado,
                    "trip_id": solicitado,
                    "encontrada": True,
                    "circula_en_fecha": False,
                    "resuelta_por_hora": False,
                    "proxima_fecha_circulacion": base["fecha"],
                }

    actualizaciones = {}
    alertas_linea = []
    if es_hoy:
        feeds = _descargar_varios(["trip_updates", "alertas"])
        actualizaciones, _total = _actualizaciones_viajes(
            feeds["trip_updates"][0])
        alertas_linea = _alertas_de_feed(feeds["alertas"][0])

    sentidos = []
    for direccion in (0, 1):
        expediciones = sorted(
            (v for v in viajes_fecha if v["direccion"] == direccion),
            key=lambda v: v["paradas"][0][2]
            if v["paradas"][0][2] is not None else 0)

        def _instantes(viaje):
            primera = viaje["paradas"][0]
            ultima = viaje["paradas"][-1]
            salida = primera[2] if primera[2] is not None else primera[1]
            llegada = ultima[1] if ultima[1] is not None else ultima[2]
            return (_instante(fecha, salida) if salida is not None
                    else None,
                    _instante(fecha, llegada) if llegada is not None
                    else None)

        en_curso = None
        futura = None
        if es_hoy:
            for viaje in expediciones:
                salida, llegada = _instantes(viaje)
                if salida is not None and llegada is not None \
                        and salida <= ahora <= llegada:
                    en_curso = viaje
                    break
            futuras = [v for v in expediciones
                       if _instantes(v)[0] is not None
                       and _instantes(v)[0] >= ahora]
            futura = futuras[0] if futuras else None
        elif expediciones:
            futura = expediciones[0]
        terminado_hoy = bool(es_hoy and expediciones
                             and en_curso is None and futura is None)

        proxima_fecha = None
        proximo_viaje = futura
        proxima_fecha_viaje = fecha if futura is not None else None
        if futura is None and vig["hasta"]:
            candidata = fecha + timedelta(days=1)
            while candidata.isoformat() <= vig["hasta"]:
                siguientes = sorted(
                    (v for v in indice["por_fecha"].get(
                        candidata.isoformat(), [])
                     if v["direccion"] == direccion),
                    key=lambda v: v["paradas"][0][2] or 0)
                if siguientes:
                    proxima_fecha = candidata
                    proximo_viaje = siguientes[0]
                    proxima_fecha_viaje = candidata
                    break
                candidata += timedelta(days=1)

        mostrada = None
        estado_mostrada = None
        if viaje_elegido is not None \
                and viaje_elegido["direccion"] == direccion:
            mostrada = viaje_elegido
            estado_mostrada = ("no_circula" if elegida_no_circula
                               else "elegida")
        elif en_curso is not None:
            mostrada, estado_mostrada = en_curso, "en_curso"
        elif futura is not None:
            mostrada = futura
            estado_mostrada = "proxima" if es_hoy else "primera_del_dia"

        def _estado(viaje):
            if viaje is en_curso:
                return "en_curso"
            if viaje is futura:
                return "proxima" if es_hoy else "programada"
            if es_hoy:
                _salida, llegada = _instantes(viaje)
                if llegada is not None and llegada < ahora:
                    return "terminada"
            return "programada"

        orden_estaciones = datos["estaciones"] if direccion == 0 \
            else list(reversed(datos["estaciones"]))
        horas_mostrada = {}
        if mostrada is not None and not elegida_no_circula:
            for estacion_id, llegada_seg, salida_seg in \
                    mostrada["paradas"]:
                segundos = salida_seg if salida_seg is not None \
                    else llegada_seg
                horas_mostrada[estacion_id] = segundos
        actualizacion_mostrada = actualizaciones.get(
            mostrada["trip_id"], {}) if mostrada is not None else {}
        paradas = []
        for est in orden_estaciones:
            segundos = horas_mostrada.get(est["id"])
            hora = _hora_texto(segundos)
            instante = _instante(fecha, segundos) \
                if segundos is not None else None
            parada = {
                "id": est["stop_id"],
                "stop_id": est["stop_id"],
                "renfe_id": est["id"],
                "name": est["nombre"],
                "nombre_oficial": est["nombre_oficial"],
                "nombre_corto": est["nombre_corto"],
                "localidad": est["localidad"],
                "lat": est["lat"],
                "lon": est["lon"],
                "a_demanda": False,
                "a_demanda_expedicion": False,
                "a_demanda_en_expedicion": False,
                "hora_proxima": hora,
                "hora_paso": hora,
                "ya_paso": bool(es_hoy and instante is not None
                                and instante < ahora),
                "motivo_sin_hora": (
                    None if hora is not None
                    else "expedicion_no_circula_en_la_fecha"
                    if elegida_no_circula
                    and mostrada is viaje_elegido
                    else "servicio_terminado_hoy" if terminado_hoy
                    and mostrada is None
                    else "sin_servicio_en_la_fecha"
                    if mostrada is None
                    else "no_para_en_esta_expedicion"),
                "para_en_expedicion": segundos is not None,
                "dia_siguiente": bool(
                    instante is not None and instante.date() > fecha),
                "modo": "tren",
            }
            if es_hoy and segundos is not None:
                parada_rt = (actualizacion_mostrada.get("paradas")
                             or {}).get(est["id"]) or {}
                estimada_ts = parada_rt.get("timestamp")
                if estimada_ts is None \
                        and parada_rt.get("retraso_segundos") is not None \
                        and instante is not None:
                    estimada_ts = int(instante.timestamp()) + int(
                        parada_rt["retraso_segundos"])
                if estimada_ts is not None \
                        and estimada_ts > int(ahora.timestamp()):
                    hora_prevista = datetime.fromtimestamp(
                        int(estimada_ts),
                        config.ZONA_HORARIA).strftime("%H:%M")
                    parada["hora_prevista_rt"] = hora_prevista
                    parada["hora_prevista"] = hora_prevista
                    if instante is not None:
                        diferencia = int(estimada_ts) - int(
                            instante.timestamp())
                        parada["diferencia_prevista_segundos"] = \
                            diferencia
                        parada["diferencia_segundos"] = diferencia
            paradas.append(parada)

        destino_sentido = orden_estaciones[-1]["nombre_corto"]
        sentidos.append({
            "direccion": direccion,
            "destino": destino_sentido,
            "origen": orden_estaciones[0]["nombre_corto"],
            "paradas": paradas,
            "tramos_a_demanda": [],
            "trazado": datos["trazados"].get(
                "70_C1" if direccion == 0 else "70_C1_INV", []),
            "shape_id": "70_C1" if direccion == 0 else "70_C1_INV",
            "expediciones": [
                _payload_expedicion(
                    v, fecha, _estado(v),
                    es_elegida=(viaje_elegido is not None
                                and v["trip_id"]
                                == viaje_elegido["trip_id"]
                                and not elegida_no_circula),
                    es_mostrada=(mostrada is not None
                                 and v["trip_id"] == mostrada["trip_id"]
                                 and not elegida_no_circula))
                for v in expediciones
            ],
            "expedicion_mostrada": (
                _payload_expedicion(
                    mostrada,
                    None if elegida_no_circula
                    and mostrada is viaje_elegido else fecha,
                    estado_mostrada,
                    es_elegida=(viaje_elegido is not None
                                and mostrada["trip_id"]
                                == viaje_elegido["trip_id"]),
                    es_mostrada=True)
                if mostrada is not None else None),
            "expedicion_en_curso": (
                _payload_expedicion(en_curso, fecha, "en_curso")
                if en_curso is not None else None),
            "proxima_expedicion": (
                _payload_expedicion(proximo_viaje,
                                    proxima_fecha_viaje, "proxima")
                if proximo_viaje is not None else None),
            "servicio_en_fecha": bool(expediciones),
            "terminado_hoy": terminado_hoy,
            "proxima_fecha_servicio": (
                proxima_fecha.isoformat() if proxima_fecha else None),
            "expedicion_mostrada_a_demanda": False,
            "proxima_expedicion_a_demanda": False,
            "modo": "tren",
        })

    servicio_en_fecha = bool(viajes_fecha)
    terminado = bool(es_hoy and servicio_en_fecha and all(
        s["terminado_hoy"] or not s["servicio_en_fecha"]
        for s in sentidos) and any(s["terminado_hoy"] for s in sentidos))
    if terminado:
        estado_servicio = "terminado_hoy"
        mensaje = "El servicio de hoy ya ha terminado."
    elif not servicio_en_fecha:
        estado_servicio = "sin_servicio_en_fecha"
        mensaje = ("Sin servicio en esta fecha. " + vig["texto"])
    else:
        estado_servicio = "con_servicio"
        mensaje = None
    proximas = [s["proxima_expedicion"] for s in sentidos
                if s.get("proxima_expedicion")]
    proxima_linea = min(
        proximas,
        key=lambda e: (e["fecha"] or "", e["hora_salida"] or "")
    ) if proximas else None
    proximas_fechas = [s["proxima_fecha_servicio"] for s in sentidos
                       if s["proxima_fecha_servicio"]]
    return 200, {
        "modo": "tren",
        "concesion": CONCESION,
        "linea": LINEA,
        "long_name": NOMBRE_LARGO,
        "operador": OPERADOR,
        "color": COLOR,
        "a_demanda": False,
        "telefono_reserva": "",
        "nota_reserva": "",
        "paradas_a_demanda": [],
        "a_demanda_expediciones": [],
        "fecha": fecha.isoformat(),
        "servicio_hoy": servicio_en_fecha,
        "servicio_en_fecha": servicio_en_fecha,
        "terminado": terminado,
        "servicio_terminado_hoy": terminado,
        "estado_servicio": estado_servicio,
        "mensaje": mensaje,
        "dias_circulacion": {
            "texto": "todos los días hasta el "
                     + _fecha_larga(vig["hasta"]) if vig["hasta"]
                     else "sin horarios disponibles",
            "categorias": ["todos_los_dias"],
            "servicio_desde": vig["desde"],
            "servicio_hasta": vig["hasta"],
        },
        "servicio_desde": vig["desde"],
        "servicio_hasta": vig["hasta"],
        "vigencia_concesion": vig,
        "proxima_expedicion": proxima_linea,
        "proxima_fecha_servicio": (
            min(proximas_fechas) if proximas_fechas else None),
        "proxima_fecha_disponible": (
            min(proximas_fechas) if proximas_fechas else None),
        "expedicion_elegida": elegida_info,
        "vigencia": vig,
        "vigencia_caducada": vig["caducada"],
        "vigencia_gtfs_hasta": vig["hasta"],
        "sentidos": sentidos,
        "alertas": alertas_linea,
        "atribucion": ATRIBUCION,
    }


def linea_payload():
    """Línea C1 con la forma de /api/v2/lineas/buscar y de líneas
    de una concesión."""
    datos, _ = _cargar()
    return {
        "route_id": "70T0001C1",
        "short_name": LINEA,
        "long_name": NOMBRE_LARGO,
        "color": COLOR,
        "concesion": CONCESION,
        "operador": OPERADOR,
        "modo": "tren",
        "a_demanda": False,
        "telefono_reserva": "",
        "nota_reserva": "",
        "paradas_a_demanda": [],
        "a_demanda_paradas": [],
        "a_demanda_paradas_sentido": {},
        "a_demanda_expediciones": [],
        "paradas": len(datos["estaciones"]),
        "atribucion": ATRIBUCION,
    }


def mapa_payload():
    """Mapa C1 con la forma de /api/v2/concesiones/<c>/mapa."""
    datos, _ = _cargar()
    rutas = []
    for ruta in datos["rutas"]:
        rutas.append({
            "route_id": ruta["route_id"],
            "short_name": LINEA,
            "long_name": NOMBRE_LARGO,
            "color": COLOR,
            "a_demanda": False,
            "telefono_reserva": "",
            "nota_reserva": "",
            "paradas_a_demanda": [],
            "a_demanda_paradas": [],
            "a_demanda_paradas_sentido": {},
            "a_demanda_expediciones": [],
            "modo": "tren",
            "concesion": CONCESION,
        })
    paradas = []
    for est in datos["estaciones"]:
        parada = estacion_payload(est)
        parada["id"] = est["stop_id"]
        paradas.append(parada)
    return {
        "concesion": CONCESION,
        "modo": "tren",
        "routes": rutas,
        "stops": paradas,
        "trazados": datos["trazados"],
        "funciones": {
            "paradas": True,
            "horarios": True,
            "tiempo_real": True,
        },
        "atribucion": ATRIBUCION,
    }


# ------------------------------------------------------------------- API
bp_cercanias = Blueprint("api_v2_cercanias", __name__,
                         url_prefix="/api/v2/cercanias")


def _respuesta(payload, codigo=200):
    respuesta = jsonify(payload)
    respuesta.headers["Cache-Control"] = "no-store"
    return respuesta, codigo


@bp_cercanias.route("/estaciones", methods=["GET"])
def get_estaciones():
    """Las 6 estaciones C1, con vigencia y atribución."""
    hoy = datetime.now(config.ZONA_HORARIA).date()
    return _respuesta({
        "estaciones": estaciones_payload(),
        "linea": LINEA,
        "concesion": CONCESION,
        "modo": "tren",
        "vigencia": _vigencia_payload(hoy),
        "atribucion": ATRIBUCION,
    })


@bp_cercanias.route("/estaciones/<estacion_id>/salidas", methods=["GET"])
def get_salidas_estacion(estacion_id):
    """Salidas C1 de una estación (?fecha=YYYY-MM-DD).

    El id puede ser «70800» o «renfe:70800».
    """
    normalizado = normalizar_id_estacion(estacion_id)
    if normalizado is None:
        return _respuesta({
            "error": "Estación no encontrada", "salidas": [],
            "atribucion": ATRIBUCION}, 404)
    codigo, payload = salidas_estacion(
        normalizado, request.args.get("fecha"))
    return _respuesta(payload, codigo)


@bp_cercanias.route("/viaje/<trip_id>", methods=["GET"])
def get_viaje(trip_id):
    """Detalle de una expedición C1 (?fecha=YYYY-MM-DD)."""
    codigo, payload = detalle_viaje(
        trip_id, request.args.get("fecha"))
    return _respuesta(payload, codigo)


@bp_cercanias.route("/vehiculos", methods=["GET"])
def get_vehiculos():
    """Trenes C1 en vivo; vacío honesto si el feed no trae ninguno."""
    lista, estado, mensaje = vehiculos()
    return _respuesta({
        "vehiculos": lista,
        "total": len(lista),
        "modo": "tren",
        "linea": LINEA,
        "concesion": CONCESION,
        "tiempo_real_disponible": bool(estado["disponible"]),
        "actualizado": estado.get("actualizado"),
        "estado_feed": estado,
        "mensaje": mensaje,
        "atribucion": ATRIBUCION,
    })


@bp_cercanias.route("/alertas", methods=["GET"])
def get_alertas():
    """Alertas C1/Zaragoza (?estacion=70800 o renfe:70800)."""
    estacion_param = request.args.get("estacion") or ""
    estacion_id = None
    if estacion_param:
        estacion_id = normalizar_id_estacion(estacion_param)
        if estacion_id is None:
            return _respuesta({
                "error": "Estación no encontrada", "alertas": [],
                "atribucion": ATRIBUCION}, 404)
    lista, estado = alertas(estacion_id)
    if not estado["disponible"]:
        mensaje = ("No se pudo consultar el feed de alertas de Renfe; "
                   "no se puede confirmar si hay avisos.")
    elif not lista:
        mensaje = ("Sin alertas de Cercanías C1 ni de las estaciones "
                   "de Zaragoza en el feed de Renfe ahora mismo.")
    else:
        mensaje = None
    return _respuesta({
        "alertas": lista,
        "total": len(lista),
        "estacion": ("renfe:" + estacion_id if estacion_id else None),
        "modo": "tren",
        "linea": LINEA,
        "concesion": CONCESION,
        "tiempo_real_disponible": bool(estado["disponible"]),
        "actualizado": estado.get("actualizado"),
        "estado_feed": estado,
        "mensaje": mensaje,
        "atribucion": ATRIBUCION,
    })
