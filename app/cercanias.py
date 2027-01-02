"""Trenes de Renfe en Aragón para la API (ARAMOBI): C1 + Regional/
Avant/AVE, solo estaciones y trayectos dentro de Aragón.

Datos programados: ``data/cercanias_c1.json`` (C1 Casetas-
Miraflores, ``scripts/recortar_cercanias_c1.py``) y
``data/renfe_aragon.json`` (Regional/Avant/AVE recortados a las 83
estaciones aragonesas, ``scripts/recortar_renfe_aragon.py``).
Ninguna estación de fuera de Aragón está en los datos: un tren que
sigue fuera se enseña hasta su última parada aragonesa, declarado
con ``continua_fuera_de_aragon``, y no se ofrece ningún trayecto
con destino fuera.

Deduplicación Cercanías/Regional: el mismo tren físico puede venir
como C1 en un GTFS y como Regional en el otro (mismo número y
fecha). El recorte LD marca esos viajes C1 en ``c1_suprimidos`` y
aquí se enseña una sola vez, como Regional y con su recorrido
aragonés completo, en salidas, planificador, En vivo y widget.

Tiempo real: feeds GTFS-RT públicos de Renfe de Cercanías
(https://gtfsrt.renfe.com/{alerts,trip_updates,vehicle_positions}.pb)
y de Larga Distancia (trip_updates_LD.json y
vehicle_positions_LD.pb), con caché de ~30 s y timeout corto. Solo
se muestran trenes que el feed trae de verdad y de hoy: las
entidades viejas (viajes de días anteriores, retrasos de horas,
posiciones con la cabecera caducada) se filtran y nunca se inventa
una posición, un retraso ni una hora real de paso.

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
from .cache_swr import CacheSWR

ATRIBUCION = "Datos: Renfe Operadora, CC BY 4.0"
CONCESION = "RENFE"
LINEA = "C1"
COLOR = "#D90724"
OPERADOR = "Renfe Cercanías"
NOMBRE_LARGO = "Casetas - Miraflores"
# Tipos de tren de la API y su presentación. ``linea`` de cada
# salida/tramo es el tipo (C1/Regional/Avant/AVE): es lo que la app
# enseña en la chapa y lo que distingue un Regional que pasa por
# estaciones C1 de un Cercanías de verdad.
# Daniel, 2026-12-28: fuera AVE y Avant de la app; quedan C1 y
# Regional. Los datos LD siguen en el JSON (reversible): basta
# volver a añadir los tipos aquí y en el planificador.
TIPOS_TREN = ("C1", "Regional")
COLORES_TIPO = {
    "C1": COLOR,
    "Regional": "#007A33",
    "Avant": "#6C3483",
    "AVE": "#5B2D8E",
}
OPERADORES_TIPO = {
    "C1": "Renfe Cercanías",
    "Regional": "Renfe Regional",
    "Avant": "Renfe Avant",
    "AVE": "Renfe AVE",
}
NOMBRES_TIPO = {
    "C1": NOMBRE_LARGO,
    "Regional": "Regional en Aragón",
    "Avant": "Avant Calatayud - Zaragoza",
    "AVE": "AVE en Aragón",
}
# AVE y Avant se venden con plaza reservada y llevan aviso de
# billete; en Regional y C1 no se avisa. Sin precios ni plazas:
# eso no lo dan estos datos.
NECESITA_RESERVA = {"C1": False, "Regional": False,
                    "Avant": True, "AVE": True}
AVISOS_BILLETE = {
    "C1": None,
    "Regional": None,
    "Avant": ("Necesita reserva: compra el billete con plaza "
              "antes de viajar."),
    "AVE": ("Necesita reserva: compra el billete con plaza "
            "antes de viajar."),
}
# Estación de tren que es la misma estación que la Intermodal de
# autobús: sus trenes se mezclan en las salidas de grupo de aquella.
ESTACION_INTERMODAL = "04040"
NOMBRE_INTERMODAL_BUS = "Zaragoza. Estación Intermodal"

_RUTA_DATOS = Path(__file__).resolve().parent.parent / "data" \
    / "cercanias_c1.json"
_RUTA_DATOS_LD = Path(__file__).resolve().parent.parent / "data" \
    / "renfe_aragon.json"
_RUTA_ESTACIONES = Path(__file__).resolve().parent.parent / "data" \
    / "estaciones_tren.json"
_ESTACIONES_LIGERAS = None

_FEEDS_RT = {
    "alertas": "https://gtfsrt.renfe.com/alerts.pb",
    "trip_updates": "https://gtfsrt.renfe.com/trip_updates.pb",
    "vehiculos": "https://gtfsrt.renfe.com/vehicle_positions.pb",
    "trip_updates_ld": "https://gtfsrt.renfe.com/trip_updates_LD.json",
    "vehiculos_ld": "https://gtfsrt.renfe.com/vehicle_positions_LD.pb",
}
# Una entidad LD con un retraso mayor que esto, o con la hora
# estimada ya muy pasada, es resto de un día anterior que el feed
# no ha limpiado (visto el 2026-12-20 de madrugada: cancelaciones
# del 18 y retrasos de 4-6 h): no se aplica a hoy.
_MAX_RETRASO_LD_SEGUNDOS = 3 * 3600
_MAX_ANTIGUEDAD_FEED_SEGUNDOS = 15 * 60
_TTL_RT_SEGUNDOS = 30
_TIMEOUT_RT = (2, 3)
_USER_AGENT = "MapaTPA/2.0 (+https://mapa-tpa-v2.onrender.com)"
# Respaldo propio por la v1 (2027-01-02), igual que GMV: la salida
# de red de este servicio en Render también se cuelga contra Renfe
# («No se pudo consultar el tiempo real de Renfe» en En vivo)
# mientras la v1 descarga feeds de la misma región. Solo si la
# descarga directa falla; nunca se inventan trenes.
_FEEDS_RT_RESPALDO = {
    "alertas": "https://mapa-tpa.onrender.com/api/proxy-rt/renfe-alertas",
    "trip_updates": "https://mapa-tpa.onrender.com/api/proxy-rt/renfe-trip-updates",
    "vehiculos": "https://mapa-tpa.onrender.com/api/proxy-rt/renfe-vehiculos",
    "trip_updates_ld": "https://mapa-tpa.onrender.com/api/proxy-rt/renfe-trip-updates-ld",
    "vehiculos_ld": "https://mapa-tpa.onrender.com/api/proxy-rt/renfe-vehiculos-ld",
}

# ---------------------------------------------------------------- datos
_DATOS = None
_INDICE = None
_LOCK_DATOS = threading.Lock()
_ETAPA_CARGA = "sin cargar"


def _numero_c1(trip_id):
    coincidencia = re.match(r"\d{4}[A-Z](\d+)C1$", str(trip_id or ""))
    return coincidencia.group(1).lstrip("0") if coincidencia else None


def _clave_viaje(viaje):
    """Clave interna única: el trip_id LD se repite entre fechas."""
    return viaje["trip_id"] + "@" + viaje["fecha"]


def _cargar():
    """Datos C1+LD unificados e índices, una sola vez (perezoso).

    Estaciones: las 83 aragonesas (las 6 C1 dentro). Viajes: los
    C1 que no son un Regional disfrazado más los Regional/Avant/
    AVE del recorte LD, cada uno con tipo_tren y numero_tren.
    ``viajes`` indexa por (trip_id, fecha) y ``alias`` resuelve
    cualquier trip_id conocido (C1 suprimido, rama LD fusionada)
    a su viaje de una fecha.
    """
    global _DATOS, _INDICE, _ETAPA_CARGA
    if _DATOS is not None:
        return _DATOS, _INDICE
    with _LOCK_DATOS:
        if _DATOS is None:
            _ETAPA_CARGA = "leyendo json"
            datos_c1 = json.loads(
                _RUTA_DATOS.read_text(encoding="utf-8"))
            try:
                datos_ld = json.loads(
                    _RUTA_DATOS_LD.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                datos_ld = {"estaciones": [], "viajes": [],
                            "c1_suprimidos": [], "vigencia": {}}
            suprimidos = {
                (s["fecha"], s["c1_trip_id"])
                for s in datos_ld.get("c1_suprimidos", [])}
            estaciones = {}
            for est in datos_ld.get("estaciones", []):
                estaciones[est["id"]] = dict(est)
            for est in datos_c1["estaciones"]:
                # La misma estación: manda el nombre C1 ya conocido
                # y se suman los tipos LD que paran en ella.
                previa = estaciones.get(est["id"], {})
                tipos = list(previa.get("tipos") or [])
                fusionada = dict(previa)
                fusionada.update(est)
                fusionada["tipos"] = (
                    [LINEA] + [t for t in tipos if t != LINEA])
                estaciones[est["id"]] = fusionada
            for est in estaciones.values():
                est.setdefault("tipos", [LINEA])
                est["tipos"] = [t for t in TIPOS_TREN
                                if t in est["tipos"]]
            viajes = []
            for viaje in datos_c1["viajes"]:
                if (viaje["fecha"], viaje["trip_id"]) in suprimidos:
                    continue
                viajes.append({
                    **viaje,
                    "tipo_tren": LINEA,
                    "numero_tren": _numero_c1(viaje["trip_id"]),
                    "trip_ids": [viaje["trip_id"]],
                    "route_ids": [viaje["route_id"]],
                    "c1_trip_id": viaje["trip_id"],
                    "incluye_tramo_cercanias": True,
                    "viene_de_fuera": False,
                    "continua_fuera_de_aragon": False,
                })
            for viaje in datos_ld.get("viajes", []):
                if viaje.get("tipo_tren") not in TIPOS_TREN:
                    continue  # AVE/Avant fuera por orden de Daniel.
                viaje = dict(viaje)
                viaje.setdefault("direccion", None)
                viaje.setdefault("route_id",
                                 (viaje.get("route_ids") or [None])[0])
                viajes.append(viaje)
            # Mismo tren físico con distinto número entre GTFS: un
            # C1 cuyas estaciones y horas coinciden todas con el
            # tramo de un Regional del mismo día es ese Regional
            # (visto el 2026-12-20: C1 18652 = Regional 16020,
            # 8 casos ese día). Se enseña una sola vez, como
            # Regional, y el trip_id C1 queda como alias suyo.
            _ETAPA_CARGA = "duplicados c1 regional"
            # Índice por primera parada+horas: antes cada C1 se
            # comparaba con todos los Regionales de su fecha y
            # reconstruía su dict de horas; en la CPU gratuita
            # eso bloqueaba minutos la primera búsqueda/trenes
            # tras un despliegue (cerca-de sin TPA/tren).
            regionales_por_parada = {}
            for viaje in viajes:
                if viaje["tipo_tren"] != "Regional":
                    continue
                for parada in viaje["paradas"]:
                    clave = (viaje["fecha"], parada[0],
                             parada[1] or parada[2],
                             parada[2] or parada[1])
                    regionales_por_parada.setdefault(
                        clave, []).append(viaje)
            duplicados_horario = []
            viajes_sin_duplicar = []
            for viaje in viajes:
                gemelo = None
                if viaje["tipo_tren"] == LINEA \
                        and len(viaje["paradas"]) >= 2:
                    primera = viaje["paradas"][0]
                    clave = (viaje["fecha"], primera[0],
                             primera[1] or primera[2],
                             primera[2] or primera[1])
                    for regional in regionales_por_parada.get(
                            clave, []):
                        horas_regional = {
                            parada[0]: parada
                            for parada in regional["paradas"]}
                        if all(
                                parada[0] in horas_regional
                                and (horas_regional[parada[0]][1]
                                     or horas_regional[parada[0]][2])
                                == (parada[1] or parada[2])
                                and (horas_regional[parada[0]][2]
                                     or horas_regional[parada[0]][1])
                                == (parada[2] or parada[1])
                                for parada in viaje["paradas"]):
                            gemelo = regional
                            break
                if gemelo is None:
                    viajes_sin_duplicar.append(viaje)
                else:
                    duplicados_horario.append({
                        "fecha": viaje["fecha"],
                        "c1_trip_id": viaje["trip_id"],
                        "c1_numero": viaje.get("numero_tren"),
                        "regional_trip_id": gemelo["trip_id"],
                        "regional_numero": gemelo.get("numero_tren"),
                    })
                    gemelo.setdefault("trip_ids", []).append(
                        viaje["trip_id"])
                    if not gemelo.get("c1_trip_id"):
                        gemelo["c1_trip_id"] = viaje["trip_id"]
                    gemelo["incluye_tramo_cercanias"] = True
            viajes = viajes_sin_duplicar
            _ETAPA_CARGA = "indices viajes"
            viajes.sort(key=lambda v: (
                v["fecha"],
                v["paradas"][0][2]
                if v["paradas"][0][2] is not None else 0,
                v["tipo_tren"], v.get("numero_tren") or "",
                v["trip_id"]))
            por_clave = {}
            alias = {}
            por_fecha_estacion = {}
            por_fecha = {}
            por_fecha_numero = {}
            for viaje in viajes:
                por_clave[(viaje["trip_id"], viaje["fecha"])] = viaje
                for alias_id in (viaje.get("trip_ids") or []) + (
                        [viaje["c1_trip_id"]]
                        if viaje.get("c1_trip_id") else []):
                    alias.setdefault(alias_id, {})[
                        viaje["fecha"]] = viaje
                por_fecha.setdefault(viaje["fecha"], []).append(viaje)
                numero = str(viaje.get("numero_tren") or "").lstrip("0")
                if numero:
                    por_fecha_numero.setdefault(
                        (viaje["fecha"], numero), []).append(viaje)
                for posicion, parada in enumerate(viaje["paradas"]):
                    # La última parada es llegada, no salida.
                    if posicion < len(viaje["paradas"]) - 1:
                        por_fecha_estacion.setdefault(
                            (viaje["fecha"], parada[0]), []
                        ).append((viaje, posicion))
            vig_c1 = datos_c1.get("vigencia") or {}
            vig_ld = datos_ld.get("vigencia") or {}
            desde = min([v for v in (vig_c1.get("desde"),
                                     vig_ld.get("desde")) if v],
                        default=None)
            hasta = max([v for v in (vig_c1.get("hasta"),
                                     vig_ld.get("hasta")) if v],
                        default=None)
            datos = {
                "estaciones": sorted(
                    estaciones.values(),
                    key=lambda e: e.get("orden", 999)),
                "estaciones_c1": datos_c1["estaciones"],
                "viajes": viajes,
                "rutas": datos_c1["rutas"],
                "trazados": datos_c1.get("trazados", {}),
                "vigencia": {"desde": desde, "hasta": hasta},
                "vigencia_cercanias": vig_c1,
                "vigencia_ld": vig_ld,
                "cruce_cercanias": datos_ld.get("cruce_cercanias", {}),
                "duplicados_horario": duplicados_horario,
                "c1_suprimidos": datos_ld.get("c1_suprimidos", []),
                "atribucion": ATRIBUCION,
            }
            _INDICE = {
                "estaciones": estaciones,
                "viajes": por_clave,
                "alias": alias,
                "por_fecha": por_fecha,
                "por_fecha_numero": por_fecha_numero,
                "por_fecha_estacion": por_fecha_estacion,
                "rutas_c1": {r["route_id"]
                             for r in datos_c1["rutas"]},
                "rutas_ld": {rid for v in viajes
                             for rid in (v.get("route_ids") or [])},
            }
            _DATOS = datos
            _ETAPA_CARGA = "listo"
    return _DATOS, _INDICE


def _viaje_por_trip_id(trip_id, fecha_iso=None):
    """Viaje de un trip_id (o alias C1/rama) en una fecha.

    Sin fecha, el primero conocido (para detalle sin ?fecha= y
    hermanas de recorrido). None si no es un tren de Aragón.
    """
    _, indice = _cargar()
    por_fecha = indice["alias"].get(str(trip_id or "")) or {}
    if fecha_iso:
        return por_fecha.get(fecha_iso)
    if not por_fecha:
        return None
    return por_fecha[sorted(por_fecha)[0]]


def vigencia():
    """Vigencia conjunta C1+LD (la más larga de las dos)."""
    datos, _ = _cargar()
    return dict(datos["vigencia"])


def vigencia_cercanias():
    datos, _ = _cargar()
    return dict(datos["vigencia_cercanias"])


def vigencia_ld():
    datos, _ = _cargar()
    return dict(datos["vigencia_ld"])


def _vigencia_payload(hoy):
    vig = vigencia()
    hasta = vig.get("hasta")
    caducada = bool(hasta and hoy.isoformat() > hasta)
    if caducada:
        texto = ("Los horarios de trenes en Aragón disponibles "
                 "terminaron el " + _fecha_larga(hasta)
                 + "; ya no están vigentes.")
    elif hasta:
        texto = ("Horarios de trenes en Aragón hasta el "
                 + _fecha_larga(hasta) + ".")
    else:
        texto = "No hay horarios de trenes en Aragón disponibles."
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
    """«70800», «renfe:70800» o «RENFE:70800» -> «70800» si es una
    estación aragonesa; None en caso contrario (fuera de Aragón
    jamás resuelve)."""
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
    """Estación aragonesa con la forma de una parada de la API v2."""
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
        "lineas": list(est.get("tipos") or [LINEA]),
        "tipos_tren": list(est.get("tipos") or [LINEA]),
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
    """Las 83 estaciones aragonesas."""
    datos, _ = _cargar()
    return [estacion_payload(e) for e in datos["estaciones"]]


def cruce_cercanias():
    """Resumen del cruce Cercanías/Regional (para la API)."""
    datos, _ = _cargar()
    return datos.get("cruce_cercanias") or {}


def estaciones_c1_payload():
    """Solo las 6 estaciones C1, en orden de línea."""
    datos, _ = _cargar()
    return [estacion_payload(e) for e in datos["estaciones_c1"]]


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


def _estaciones_ligeras():
    """Solo estaciones (83), sin cargar 3.108 viajes.

    El índice de cercanía y el buscador solo necesitan nombre y
    coordenadas; cargar los JSON completos en la CPU gratuita
    dejaba cerca-de sin TPA/tren minutos tras desplegar.
    """
    global _ESTACIONES_LIGERAS
    if _ESTACIONES_LIGERAS is None:
        try:
            _ESTACIONES_LIGERAS = json.loads(
                _RUTA_ESTACIONES.read_text(encoding="utf-8")
            )["estaciones"]
        except (OSError, ValueError, KeyError):
            datos, _ = _cargar()
            _ESTACIONES_LIGERAS = datos["estaciones"]
    return _ESTACIONES_LIGERAS


def buscar_estaciones(tokens, localidad=None, punto=None, radio_m=None):
    """Estaciones aragonesas que casan con la búsqueda de paradas.

    ``tokens`` ya tokenizados/normalizados por el buscador. Casa por
    nombre y localidad, y por tipo: «C1»/«cercanías» solo las 6 de
    la C1, «regional» las que tienen Regional, «avant»/«ave» las
    suyas, «tren»/«renfe»/«estación» todas. Con ``localidad``
    exacta o ``punto``+``radio_m`` filtra como las paradas de
    autobús. Ninguna estación de fuera de Aragón puede casar: no
    está en los datos.
    """
    resultados = []
    for est in _estaciones_ligeras():
        if localidad and _normalizar_texto(est["localidad"]) \
                != _normalizar_texto(localidad):
            continue
        if tokens:
            tipos = est.get("tipos") or [LINEA]
            genericas = "tren renfe estacion"
            if LINEA in tipos:
                genericas += " C1 cercanias"
            genericas += " " + " ".join(t.lower() for t in tipos)
            palabras = []
            for texto in (est["nombre"], est["nombre_oficial"],
                          est["nombre_corto"], est["localidad"],
                          genericas):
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
_ULTIMO_EMPUJE_RT = 0.0
_LOCKS_RT = {nombre: threading.Lock() for nombre in _FEEDS_RT}
# Copia buena reciente que se sirve mientras se refresca en segundo
# plano: descargar+parsear los feeds (protobuf en Python puro) puede
# pasar de 6 s en la instancia gratuita y las peticiones de la app
# se quedaban en «Comprobando...» o sin trenes (2026-12-20 12:27).
# La cabecera del feed sigue declarando su hora real; pasado este
# margen sin refresco bueno se vuelve a esperar la descarga.
_MAX_COPIA_RT_SEGUNDOS = 5 * 60
_ULTIMO_INTENTO_RT = {}


def _descargar_feed(nombre):
    """Feed GTFS-RT de Renfe parseado, con caché de ~30 s.

    Devuelve (feed_o_None, estado) donde estado dice si respondió,
    cuándo y cuántas entidades traía. Con copia buena de menos de
    5 minutos se sirve esa copia y el refresco va en segundo plano,
    sin bloquear la petición; sin copia, se espera la descarga y
    si falla se declara no disponible, sin inventar nada.
    """
    ahora_mono = time.monotonic()
    entrada = _CACHE_RT.get(nombre)
    if ahora_mono - _ULTIMO_EMPUJE_RT < 600:
        # Modo empuje: la directa se cuelga en DNS/conexión desde
        # Render y su timeout no la acota; no lanzarla nunca.
        if entrada and entrada[1] is not None:
            return entrada[1], dict(entrada[2])
        return None, {"disponible": False, "actualizado": None,
                      "timestamp": None, "entidades": 0,
                      "error": "esperando empuje"}
    if entrada and ahora_mono - entrada[0] < _TTL_RT_SEGUNDOS:
        return entrada[1], dict(entrada[2])
    if entrada and entrada[1] is not None \
            and entrada[2].get("origen") == "empuje" \
            and ahora_mono - entrada[0] < 180:
        # Empuje externo activo: no intentar la directa que se
        # cuelga desde Render ni acumular hilos de refresco.
        return entrada[1], dict(entrada[2])
    if entrada and entrada[1] is not None \
            and ahora_mono - entrada[0] < _MAX_COPIA_RT_SEGUNDOS:
        if ahora_mono - _ULTIMO_INTENTO_RT.get(nombre, 0) \
                >= _TTL_RT_SEGUNDOS \
                and _LOCKS_RT[nombre].acquire(blocking=False):
            def _refrescar():
                try:
                    _descargar_feed_bloqueante(nombre, ya_bloqueado=True)
                except Exception:
                    pass
            threading.Thread(
                target=_refrescar, daemon=True,
                name="renfe-rt-" + nombre).start()
        return entrada[1], dict(entrada[2])
    return _descargar_feed_bloqueante(nombre)


def _descargar_feed_bloqueante(nombre, ya_bloqueado=False):
    if not ya_bloqueado:
        _LOCKS_RT[nombre].acquire()
    try:
        return _descargar_feed_con_lock(nombre)
    finally:
        _LOCKS_RT[nombre].release()


def _descargar_feed_con_lock(nombre):
    if True:
        entrada = _CACHE_RT.get(nombre)
        if entrada and time.monotonic() - entrada[0] < _TTL_RT_SEGUNDOS:
            return entrada[1], dict(entrada[2])
        if entrada and entrada[1] is not None \
                and entrada[2].get("origen") == "empuje" \
                and time.monotonic() - entrada[0] < 180:
            return entrada[1], dict(entrada[2])
        feed = None
        estado = {"disponible": False, "actualizado": None,
                  "timestamp": None, "entidades": 0, "error": None}
        try:
            os.environ.setdefault(
                "PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")
            from google.transit import gtfs_realtime_pb2
            try:
                respuesta = requests.get(
                    _FEEDS_RT[nombre], timeout=_TIMEOUT_RT,
                    headers={"User-Agent": _USER_AGENT,
                             "Accept": "application/octet-stream"})
                if respuesta.status_code != 200 \
                        or not respuesta.content:
                    raise requests.RequestException(
                        "HTTP %s" % respuesta.status_code)
            except Exception:
                respaldo = _FEEDS_RT_RESPALDO.get(nombre)
                if not respaldo:
                    raise
                respuesta = requests.get(
                    respaldo, timeout=(2, 4),
                    headers={"User-Agent": _USER_AGENT,
                             "Accept": "application/octet-stream"})
            if respuesta.status_code != 200 or not respuesta.content:
                estado["error"] = "HTTP %s" % respuesta.status_code
            else:
                candidato = gtfs_realtime_pb2.FeedMessage()
                if _FEEDS_RT[nombre].endswith(".json"):
                    # trip_updates_LD.json: GTFS-RT en JSON
                    # (camelCase), mismo mensaje protobuf.
                    from google.protobuf import json_format
                    json_format.ParseDict(
                        respuesta.json(), candidato,
                        ignore_unknown_fields=True)
                else:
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
                    "obsoleto": bool(
                        cabecera_ts and time.time() - cabecera_ts
                        > _MAX_ANTIGUEDAD_FEED_SEGUNDOS),
                }
        except Exception as exc:  # red, TLS, parseo: se declara
            estado["error"] = type(exc).__name__
        _ULTIMO_INTENTO_RT[nombre] = time.monotonic()
        actual = _CACHE_RT.get(nombre)
        if feed is None and actual and actual[1] is not None \
                and actual[2].get("origen") == "empuje" \
                and time.monotonic() - actual[0] < 180:
            # Un empuje llegó mientras esta descarga colgada
            # esperaba: no pisar la copia buena con el error.
            return actual[1], dict(actual[2])
        if feed is None and entrada and entrada[1] is not None \
                and time.monotonic() - entrada[0] \
                < _MAX_COPIA_RT_SEGUNDOS:
            # Un refresco fallido no borra la última copia buena
            # reciente: se sigue sirviendo con su hora de cabecera.
            return entrada[1], dict(entrada[2])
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


def guardar_feed_empujado(nombre, contenido):
    """Feed Renfe empujado desde fuera (hook), validado y cacheado.

    Misma raíz que GMV: la salida de este servicio se cuelga
    contra Renfe. Solo nombres fijos; nunca se inventan trenes.
    """
    global _ULTIMO_EMPUJE_RT
    if nombre not in _FEEDS_RT or not contenido:
        return False
    _ULTIMO_EMPUJE_RT = time.monotonic()
    try:
        os.environ.setdefault(
            "PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")
        from google.transit import gtfs_realtime_pb2
        feed = gtfs_realtime_pb2.FeedMessage()
        if _FEEDS_RT[nombre].endswith(".json"):
            from google.protobuf import json_format
            json_format.ParseDict(
                json.loads(contenido.decode("utf-8")), feed,
                ignore_unknown_fields=True)
        else:
            feed.ParseFromString(contenido)
    except Exception:
        return False
    cabecera_ts = int(feed.header.timestamp) \
        if feed.header.HasField("timestamp") else None
    estado = {
        "disponible": True,
        "actualizado": (
            datetime.fromtimestamp(
                cabecera_ts, config.ZONA_HORARIA).strftime("%H:%M:%S")
            if cabecera_ts else None),
        "timestamp": cabecera_ts,
        "entidades": len(feed.entity),
        "error": None,
        "obsoleto": bool(
            cabecera_ts and time.time() - cabecera_ts
            > _MAX_ANTIGUEDAD_FEED_SEGUNDOS),
        "origen": "empuje",
    }
    _CACHE_RT[nombre] = (time.monotonic(), feed, estado)
    _ULTIMO_INTENTO_RT[nombre] = time.monotonic()
    return True


def _es_viaje_aragon(trip_id, route_id, indice):
    """True si la entidad RT es de un tren/estación de Aragón."""
    if trip_id and trip_id in indice["alias"]:
        return True
    return bool(route_id) and (
        route_id in indice["rutas_c1"]
        or route_id in indice["rutas_ld"])


# Compatibilidad con el nombre anterior.
_es_viaje_c1 = _es_viaje_aragon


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


# --- Alertas de líneas de otro núcleo que pasan por Aragón ---
# Caso real cazado por Daniel (2026-12-28): AVISO_470390, plan
# alternativo por carretera Zaragoza-Teruel-Sagunto-València, solo
# trae rutas de la C-5 de Cercanías València (40T...C5), sin
# stop_id aragonés ni viaje conocido, y el filtro por
# informed_entity lo perdía. La C-5 es la línea
# Zaragoza-Teruel-Sagunto-València, pero un aviso de todo el
# núcleo de València también lista las rutas C5 entre las demás
# (p. ej. horarios de fiestas), así que la ruta sola no basta:
# cuenta como aragonesa si TODAS sus rutas son de la C-5 (aviso
# específico de esa línea) o si el título/texto/URL menciona un
# lugar aragonés inequívoco. La mención cubre también el corredor
# Zaragoza-Guadalajara (Calatayud, Ariza, Alhama de Aragón, Ateca,
# Ricla, Morata de Jalón, Épila...), cuyas rutas serían de otro
# núcleo: «Guadalajara» a secas NO cuenta, porque es terminal de
# Cercanías Madrid y saldría el ascensor madrileño sentido
# Alcalá-Guadalajara; un aviso de esa línea que afecte a Aragón
# mencionará Zaragoza o una estación aragonesa del corredor.
# Fuera de la lista los nombres comunes o repetidos fuera de
# Aragón (Casetas, Quinto, Samper, Villahermosa, Paracuellos...).
_RUTA_C5_VALENCIA = re.compile(r"^40T\d{4}C5$")
_MENCIONES_ARAGON = (
    "zaragoza", "teruel", "huesca", "aragon",
    "alagon", "alhama de aragon", "anzanigo", "aranales de muel",
    "ariza", "ateca", "ayerbe", "badules", "binefar", "bubierca",
    "cabanas de ebro", "calamocha", "calatayud", "calatorao",
    "caldearenas", "caminreal", "canfranc", "carinena", "caspe",
    "cella", "cetina", "cuencabuena", "embid de jalon",
    "encinacorba", "fabara", "ferreruela", "fuentes de ebro",
    "gallur", "granen", "grisen", "jaca", "la puebla de hijar",
    "la zaida", "lechago", "longares", "luceni", "maria de huerva",
    "monreal de ariza", "monreal del campo", "monzon",
    "mora de rubielos", "morata de jalon", "mores", "nonaspe",
    "paracuellos de la ribera", "pedrola", "plasencia de jalon",
    "puebla de valverde", "purroy", "ricla", "riglos",
    "rubielos de mora", "rueda de jalon", "sabinan", "sabinanigo",
    "salillas de jalon", "santa eulalia del campo",
    "santa maria y la pena", "sarinena", "sarrion", "tardienta",
    "terrer", "torrijo del campo", "utebo", "villadoz",
    "villafranca del campo", "villanueva de gallego", "villanua",
    "villarreal de huerva", "epila",
)


def _normalizar_para_mencion(texto):
    """Minúsculas sin acentos y separadores como espacios.

    Así la URL .../plan-alternativo-carretera-zaragoza-teruel-...
    y «Épila»/«Epila» casan igual que el texto normal.
    """
    sin_acentos = "".join(
        c for c in unicodedata.normalize("NFD", str(texto or ""))
        if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9]+", " ", sin_acentos.lower()).strip()


def _menciones_aragon_en(textos):
    """Lugares aragoneses inequívocos mencionados, como conjunto."""
    junto = " " + " ".join(
        _normalizar_para_mencion(t) for t in textos if t) + " "
    return {m for m in _MENCIONES_ARAGON if " " + m + " " in junto}


def _menciona_estacion(menciones, indice, estacion_id):
    """True si la mención aragonesa es de esa estación/localidad.

    Para el filtro por estación: un aviso que solo menciona
    Zaragoza sale en las estaciones de Zaragoza, no en todas.
    """
    if not menciones:
        return False
    est = indice["estaciones"].get(str(estacion_id)) or {}
    nombres = {_normalizar_para_mencion(est.get(clave))
               for clave in ("nombre_oficial", "localidad",
                             "nombre_corto")}
    return bool(menciones & nombres)


def _alertas_de_feed(feed, estacion_id=None):
    """Alertas de trenes/estaciones de Aragón, vigentes o futuras.

    Filtra por informed_entity: route_id C1 o de un viaje LD en
    Aragón, stop_id de una estación aragonesa o viaje conocido.
    Además, líneas de otro núcleo que pasan por Aragón (C-5 de
    València, corredor Zaragoza-Guadalajara): aviso específico de
    la C-5 o mención a un lugar aragonés en título/texto/URL; ver
    _MENCIONES_ARAGON. Las ya terminadas no se enseñan; las que
    empiezan en el futuro sí (aviso anticipado), con su inicio
    declarado.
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
        titulo = _texto_traduccion(
            alerta.header_text
            if alerta.HasField("header_text") else None)
        descripcion = _texto_traduccion(
            alerta.description_text
            if alerta.HasField("description_text") else None)
        url = _texto_traduccion(
            alerta.url if alerta.HasField("url") else None)
        menciones = _menciones_aragon_en((titulo, descripcion, url))
        # Aviso específico de la C-5 de València (todas sus rutas
        # son 40T...C5): la línea es Zaragoza-Teruel-Sagunto-
        # València. Si mezcla rutas de otras líneas es un aviso de
        # todo el núcleo y solo entra si menciona Aragón.
        es_c5_valencia = bool(rutas) and all(
            _RUTA_C5_VALENCIA.match(r) for r in rutas)
        es_aragon = (
            any(r in indice["rutas_c1"] or r in indice["rutas_ld"]
                for r in rutas)
            or any(e in indice["estaciones"] for e in estaciones)
            or any(v in indice["alias"] for v in viajes)
            or es_c5_valencia
            or bool(menciones))
        if not es_aragon:
            continue
        if estacion_id is not None and not (
                estacion_id in estaciones
                or any(r in indice["rutas_c1"]
                       or r in indice["rutas_ld"] for r in rutas)
                or any(v in indice["alias"] for v in viajes)
                or _menciona_estacion(menciones, indice, estacion_id)):
            continue
        tipo_alerta = LINEA if any(
            r in indice["rutas_c1"] for r in rutas) else None
        if tipo_alerta is None:
            for viaje_id in viajes:
                viaje = _viaje_por_trip_id(viaje_id)
                if viaje is not None:
                    tipo_alerta = viaje["tipo_tren"]
                    break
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
        alertas.append({
            "id": str(entidad.id or ""),
            "titulo": titulo,
            "url": url,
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
            "linea": tipo_alerta,
            "tipo_tren": tipo_alerta,
            "concesion": CONCESION,
            "atribucion": ATRIBUCION,
        })
    return alertas


def alertas(estacion_id=None):
    """(alertas, estado_feed): alertas de Aragón ahora mismo."""
    feed, estado = _descargar_feed("alertas")
    lista = _alertas_de_feed(feed, estacion_id)
    estado = dict(estado)
    estado["entidades_c1"] = len(lista)
    estado["entidades_aragon"] = len(lista)
    return lista, estado


def _viaje_ld_por_numero(trip_id_feed, fecha_iso, parada_id=None):
    """Viaje LD de hoy por número de tren del trip_id del feed.

    El feed LD trae trip_id con otra fecha que el GTFS guardado
    (p. ej. 1565512026-12-19 en el feed frente a
    1565512026-12-18 guardado, visto en servicio el 2026-12-20),
    así que casar por trip_id exacto descarta trenes reales. El
    número de tren sí coincide: se casa por número y fecha de
    servicio de hoy, y si hay varios con el mismo número manda el
    que para en la estación que trae la entidad.
    """
    coincidencia = re.match(
        r"0*(\d+?)(\d)\d{4}-\d{2}-\d{2}$",
        str(trip_id_feed or ""))
    if not coincidencia:
        return None
    numero = coincidencia.group(1).lstrip("0")
    # El dígito antes de la fecha es la rama: el mismo número puede
    # tener varias ramas el mismo día (18500 tiene 4), y la base
    # número+rama del feed coincide con la del GTFS guardado.
    base_feed = re.sub(
        r"\d{4}-\d{2}-\d{2}$", "", str(trip_id_feed)).lstrip("0")
    _, indice = _cargar()
    candidatos = [
        viaje for viaje in indice["por_fecha_numero"].get(
            (fecha_iso, numero), [])
        if viaje["tipo_tren"] != LINEA]
    misma_rama = [
        viaje for viaje in candidatos
        if re.sub(r"\d{4}-\d{2}-\d{2}$", "",
                  viaje["trip_id"]).lstrip("0") == base_feed]
    if misma_rama:
        candidatos = misma_rama
    if not candidatos:
        return None
    if parada_id:
        con_parada = [
            viaje for viaje in candidatos
            if parada_id in {parada[0] for parada in viaje["paradas"]}]
        if con_parada:
            candidatos = con_parada
    return candidatos[0] if len(candidatos) == 1 else None


def _actualizaciones_viajes(feed, hoy=None, es_ld=False, ahora=None):
    """TripUpdates de Aragón de hoy, por clave interna de viaje.

    Devuelve ({clave: {cancelado, retraso_segundos, paradas,
    trip_id, tipo_tren, numero_tren}}, total_aragon, descartadas).
    Solo viajes conocidos que circulan hoy (por trip_id o alias
    C1/rama): sin horario no hay destino real que enseñar y no se
    inventa. Del feed LD se descartan las entidades viejas:
    retraso de más de 3 h, horas estimadas ya muy pasadas o una
    cancelación de un viaje cuya salida de hoy ya pasó hace más
    de 2 h (resto del día anterior que el feed no limpió).
    """
    if feed is None:
        return {}, 0, 0
    _, indice = _cargar()
    ahora = ahora or datetime.now(config.ZONA_HORARIA)
    hoy = hoy or ahora.date()
    actualizaciones = {}
    total_aragon = 0
    descartadas = 0
    for entidad in feed.entity:
        if not entidad.HasField("trip_update"):
            continue
        tu = entidad.trip_update
        if not tu.HasField("trip"):
            continue
        trip_id = str(tu.trip.trip_id or "")
        route_id = str(tu.trip.route_id or "")
        viaje = _viaje_por_trip_id(trip_id, hoy.isoformat())
        if viaje is None and es_ld:
            primera_parada = next(
                (str(stu.stop_id) for stu in tu.stop_time_update
                 if str(stu.stop_id or "") in indice["estaciones"]),
                None)
            viaje = _viaje_ld_por_numero(
                trip_id, hoy.isoformat(), primera_parada)
        if viaje is None:
            if _es_viaje_aragon(trip_id, route_id, indice):
                total_aragon += 1
                descartadas += 1
            continue
        total_aragon += 1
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
            # En el feed LD arrival.time viene ~1 h por detrás de
            # la hora real y el delay sí es correcto (visto en
            # servicio el 2026-12-20): con delay, manda el delay
            # y se descarta el timestamp desfasado.
            timestamp_rt = (int(evento.time)
                            if evento is not None
                            and evento.HasField("time") else None)
            if es_ld and evento is not None \
                    and evento.HasField("delay"):
                timestamp_rt = None
            paradas[estacion_id] = {
                "timestamp": timestamp_rt,
                "retraso_segundos": (int(evento.delay)
                                     if evento is not None
                                     and evento.HasField("delay")
                                     else None),
                "saltada": saltada,
            }
        if es_ld:
            marcas = [p["timestamp"] for p in paradas.values()
                      if p["timestamp"] is not None]
            retrasos = [retraso_viaje] + [
                p["retraso_segundos"] for p in paradas.values()
                if p["retraso_segundos"] is not None]
            salida_hoy = _instante(
                hoy, viaje["paradas"][0][2]
                if viaje["paradas"][0][2] is not None
                else viaje["paradas"][0][1])
            vieja = (
                any(r is not None
                    and abs(r) > _MAX_RETRASO_LD_SEGUNDOS
                    for r in retrasos)
                or (marcas and all(
                    m < ahora.timestamp() - 2 * 3600
                    or m > ahora.timestamp() + 18 * 3600
                    for m in marcas))
                or (cancelado and not marcas
                    and salida_hoy.timestamp()
                    < ahora.timestamp() - 2 * 3600))
            if vieja:
                descartadas += 1
                continue
        for estacion_id, parada_rt in paradas.items():
            if parada_rt.get("timestamp") is not None:
                _registrar_prevista_tren(
                    viaje, estacion_id, parada_rt["timestamp"])
        actualizaciones[_clave_viaje(viaje)] = {
            "cancelado": cancelado,
            "retraso_segundos": retraso_viaje,
            "paradas": paradas,
            "trip_id": viaje["trip_id"],
            "tipo_tren": viaje["tipo_tren"],
            "numero_tren": viaje.get("numero_tren"),
            "vehicle_id": (str(tu.vehicle.id)
                           if tu.HasField("vehicle") and tu.vehicle.id
                           else None),
        }
    return actualizaciones, total_aragon, descartadas


def _actualizaciones_hoy(ahora=None, feeds=None):
    """TripUpdates C1+LD de hoy fusionados, sin duplicar el tren.

    El mismo Regional puede venir en los dos feeds (como C1 y como
    Regional): manda el feed de su tipo correcto. Devuelve
    (actualizaciones_por_clave, estado_resumen).
    """
    ahora = ahora or datetime.now(config.ZONA_HORARIA)
    hoy = ahora.date()
    if feeds is None:
        feeds = _descargar_varios(
            ["trip_updates", "trip_updates_ld"])
    act_c1, total_c1, desc_c1 = _actualizaciones_viajes(
        feeds["trip_updates"][0], hoy, es_ld=False, ahora=ahora)
    act_ld, total_ld, desc_ld = _actualizaciones_viajes(
        feeds["trip_updates_ld"][0], hoy, es_ld=True, ahora=ahora)
    fusionadas = dict(act_c1)
    for clave, actualizacion in act_ld.items():
        previa = fusionadas.get(clave)
        if previa is None or actualizacion["tipo_tren"] != LINEA:
            fusionadas[clave] = actualizacion
    estado_c1 = feeds["trip_updates"][1]
    estado_ld = feeds["trip_updates_ld"][1]
    estado = {
        "disponible": bool(estado_c1.get("disponible")
                           or estado_ld.get("disponible")),
        "actualizado": estado_ld.get("actualizado")
        or estado_c1.get("actualizado"),
        "timestamp": estado_ld.get("timestamp")
        or estado_c1.get("timestamp"),
        "entidades": (estado_c1.get("entidades", 0)
                      + estado_ld.get("entidades", 0)),
        "entidades_c1": total_c1,
        "entidades_ld": total_ld,
        "entidades_aragon": len(fusionadas),
        "descartadas_viejas": desc_c1 + desc_ld,
        "error": estado_c1.get("error") or estado_ld.get("error"),
        "cercanias": estado_c1,
        "ld": estado_ld,
    }
    if not estado["disponible"]:
        estado["mensaje"] = ("No se pudo consultar el tiempo real de "
                             "Renfe; se muestra el horario programado "
                             "del tren.")
    elif not fusionadas:
        estado["mensaje"] = ("Ahora mismo los feeds de Renfe no "
                             "publican trenes en Aragón; se muestra "
                             "el horario programado del tren.")
    else:
        estado["mensaje"] = None
    return fusionadas, estado


def _actualizaciones_y_alertas(ahora=None):
    """TripUpdates C1+LD y alertas en paralelo (una sola espera)."""
    ahora = ahora or datetime.now(config.ZONA_HORARIA)
    feeds = _descargar_varios(
        ["trip_updates", "trip_updates_ld", "alertas"])
    actualizaciones, estado = _actualizaciones_hoy(ahora, feeds)
    feed_al, estado_al = feeds["alertas"]
    return actualizaciones, estado, feed_al, estado_al


def tiempo_real_planificador(ahora=None):
    """Retrasos/cancelados/alertas de hoy para el planificador.

    Solo lo que traen los feeds GTFS-RT de Renfe (Cercanías y LD):
    retraso del viaje, de una parada o derivado de su hora
    estimada frente al horario programado de hoy. Sin feed o sin
    dato de un tren, ese tren queda programado (nunca se inventa
    un retraso). Devuelve {retrasos: {trip_id: segundos},
    cancelados: [trip_id], alertas: [...], estado: {...},
    atribucion}. El trip_id es el canónico del viaje enseñado
    (Regional si el tren es Regional, aunque el dato viniera por
    el feed de Cercanías).
    """
    ahora = ahora or datetime.now(config.ZONA_HORARIA)
    hoy = ahora.date()
    actualizaciones, estado, feed_al, estado_al = \
        _actualizaciones_y_alertas(ahora)
    retrasos = {}
    cancelados = []
    for actualizacion in actualizaciones.values():
        trip_id = actualizacion["trip_id"]
        if actualizacion.get("cancelado"):
            cancelados.append(trip_id)
            continue
        retraso = actualizacion.get("retraso_segundos")
        if retraso is None:
            viaje = _viaje_por_trip_id(trip_id, hoy.isoformat()) or {}
            for estacion_id, parada_rt in (
                    actualizacion.get("paradas") or {}).items():
                if parada_rt.get("retraso_segundos") is not None:
                    retraso = int(parada_rt["retraso_segundos"])
                    break
                timestamp = parada_rt.get("timestamp")
                if timestamp is None:
                    continue
                for parada in viaje.get("paradas") or []:
                    if parada[0] == estacion_id:
                        programada = _instante(
                            hoy, parada[2] if parada[2] is not None
                            else parada[1])
                        retraso = int(timestamp) - int(
                            programada.timestamp())
                        break
                if retraso is not None:
                    break
        if retraso is not None:
            # Salida de tren nunca antes de la programada.
            retrasos[trip_id] = _retraso_salida_tren(retraso)
    lista_alertas = _alertas_de_feed(feed_al)
    estado = dict(estado)
    estado["alertas_disponible"] = bool(estado_al.get("disponible"))
    estado["alertas_c1"] = len(lista_alertas)
    estado["alertas_aragon"] = len(lista_alertas)
    return {
        "retrasos": retrasos,
        "cancelados": sorted(cancelados),
        "alertas": lista_alertas,
        "estado": estado,
        "atribucion": ATRIBUCION,
    }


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


def _retraso_salida_tren(retraso_segundos):
    """Regla de Daniel: un tren nunca sale antes de su hora.

    Aunque Renfe prevea llegar antes a una estación, la salida
    es a la hora programada: el retraso de salida nunca es
    negativo. La llegada al destino final sí puede ser antes
    (eso se distingue en los campos de llegada). Los autobuses
    GMV no usan esto: pueden pasar antes.
    """
    if retraso_segundos is None:
        return None
    return max(0, int(retraso_segundos))


def _texto_paso(hora_real, estimado, pasada):
    """Texto corto de paso que la app pinta tal cual."""
    if hora_real and estimado:
        return "pasó sobre las %s · estimado" % hora_real
    if hora_real:
        return "pasó a las %s · hora real" % hora_real
    if pasada:
        return "ya pasó · sin registro de paso"
    return None


def _retraso_de_actualizacion(viaje, actualizacion, fecha):
    """Retraso actual del tren en segundos, o None si no se sabe.

    El feed de Cercanías no manda campo delay: manda solo la hora
    prevista de llegada a la próxima estación (visto en servicio el
    2026-12-20: 359 entidades, ninguna con delay de viaje, una sola
    stop_time_update por tren con arrival.time). El retraso se
    deriva de esa hora frente a la programada de esa estación. El
    feed LD sí manda delay. Sin ninguno de los dos, None: no se
    inventa puntualidad.
    """
    if not actualizacion:
        return None
    if actualizacion.get("retraso_segundos") is not None:
        return int(actualizacion["retraso_segundos"])
    paradas_rt = actualizacion.get("paradas") or {}
    for estacion_id, llegada_seg, salida_seg in viaje["paradas"]:
        parada_rt = paradas_rt.get(estacion_id) or {}
        if parada_rt.get("retraso_segundos") is not None:
            return int(parada_rt["retraso_segundos"])
        if parada_rt.get("timestamp") is not None:
            segundos = llegada_seg if llegada_seg is not None \
                else salida_seg
            if segundos is not None:
                return int(parada_rt["timestamp"]) - int(
                    _instante(fecha, segundos).timestamp())
    return None


# Registro de pasos de tren observados en vivo: el feed de Renfe
# solo estima la próxima estación, así que la hora de paso por
# estaciones anteriores solo se puede enseñar si este servidor la
# ha visto de verdad siguiéndolo (tren parado en la estación,
# próxima estación que avanza, o última hora prevista guardada).
# Un hilo mira los feeds cada 30 s desde que arranca el servidor
# —no solo cuando alguien abre En vivo o una ficha— y el registro
# se persiste en el Redis ya existente (sin coste nuevo) para no
# perderlo en cada reinicio/despliegue. Nunca se rellena hacia
# atrás: si el tren ya había pasado cuando empezamos a seguirlo,
# se dice así, sin culpar a Renfe.
_PASOS_TREN = {}
_ULTIMA_VISTA_TREN = {}
_PREVISTAS_TREN = {}
_LOCK_PASOS = threading.Lock()
_HILO_PASOS = None
_PASOS_CARGADOS = False
_CLAVE_REDIS_PASOS = "mapa-tpa:pasos-tren-renfe"
# Histórico de puntualidad C1/Regional para Datos: clave propia
# en el mismo Redis (sin coste nuevo), TTL 90 días renovado en
# cada guardado y poda de observaciones de más de 90 días.
_CLAVE_REDIS_PUNTUALIDAD = "mapa-tpa:puntualidad-tren-renfe:v1"
_TTL_PUNTUALIDAD_SEGUNDOS = 90 * 24 * 3600
_HISTORICO_PUNTUALIDAD = {}
_HISTORICO_PUNTUALIDAD_CARGADO = False
_ULTIMO_GUARDADO_PUNTUALIDAD = 0


_CLIENTE_REDIS_PASOS = None
_CLIENTE_REDIS_PASOS_URL = None


def _cliente_redis_pasos():
    """Cliente Redis cacheado (antes se creaba uno por llamada) con
    timeout corto: Redis está en la misma región y responde en ms;
    si cae, ninguna petición debe esperar 2+2 s por él."""
    global _CLIENTE_REDIS_PASOS, _CLIENTE_REDIS_PASOS_URL
    url = getattr(config, "REGISTRO_VIVO_REDIS_URL", "") or ""
    if not url:
        return None
    if _CLIENTE_REDIS_PASOS is not None \
            and _CLIENTE_REDIS_PASOS_URL == url:
        return _CLIENTE_REDIS_PASOS
    try:
        import redis as _redis
        _CLIENTE_REDIS_PASOS = _redis.Redis.from_url(
            url, socket_connect_timeout=1, socket_timeout=1,
            health_check_interval=30)
        _CLIENTE_REDIS_PASOS_URL = url
        return _CLIENTE_REDIS_PASOS
    except Exception:
        return None


def _cargar_pasos_persistidos():
    global _PASOS_CARGADOS
    with _LOCK_PASOS:
        if _PASOS_CARGADOS:
            return
        _PASOS_CARGADOS = True
    cliente = _cliente_redis_pasos()
    if cliente is None:
        return
    try:
        crudo = cliente.get(_CLAVE_REDIS_PASOS)
        if not crudo:
            return
        datos = json.loads(crudo)
        limite = int(time.time()) - 6 * 3600
        with _LOCK_PASOS:
            for clave, pasos in (datos.get("pasos") or {}).items():
                limpios = {e: p for e, p in pasos.items()
                           if int(p.get("timestamp", 0)) >= limite}
                if limpios:
                    _PASOS_TREN.setdefault(clave, {}).update(limpios)
            for clave, vista in (datos.get("vistas") or {}).items():
                if int(vista[1]) >= limite:
                    _ULTIMA_VISTA_TREN.setdefault(
                        clave, (int(vista[0]), int(vista[1])))
            for clave, previstas in (
                    datos.get("previstas") or {}).items():
                limpias = {e: int(t) for e, t in previstas.items()
                           if int(t) >= limite}
                if limpias:
                    _PREVISTAS_TREN.setdefault(clave, {}).update(limpias)
    except Exception:
        pass


_ULTIMO_GUARDADO_PASOS = 0.0
_TEMPORIZADOR_GUARDADO_PASOS = None
_INTERVALO_GUARDADO_PASOS_SEGUNDOS = 30.0


def _programar_guardado_pasos():
    """Guarda los pasos en Redis como mucho cada 30 s, en segundo
    plano y coalesciendo cambios.

    Antes cada prevista/vista que cambiaba hacía en la propia
    petición (o en el hilo de vehículos) un SET completo en Redis
    más la acumulación de puntualidad entera: con decenas de
    trenes eso eran decenas de escrituras y escaneos por ciclo,
    compitiendo por la CPU gratuita con las peticiones de la app.
    Los pasos ya están en memoria al instante; persistirlos con
    hasta 30 s de retraso no pierde nada salvo si el proceso muere
    justo en esa ventana (el hilo de pasos vuelve a ver el tren)."""
    global _TEMPORIZADOR_GUARDADO_PASOS
    ahora = time.monotonic()
    espera = _INTERVALO_GUARDADO_PASOS_SEGUNDOS - (
        ahora - _ULTIMO_GUARDADO_PASOS)
    with _LOCK_PASOS:
        if _TEMPORIZADOR_GUARDADO_PASOS is not None:
            return  # ya hay un guardado programado: verá lo último
        temporizador = threading.Timer(
            max(0.0, espera), _guardar_pasos_programado)
        temporizador.daemon = True
        _TEMPORIZADOR_GUARDADO_PASOS = temporizador
    temporizador.start()


def _guardar_pasos_programado():
    global _TEMPORIZADOR_GUARDADO_PASOS
    with _LOCK_PASOS:
        _TEMPORIZADOR_GUARDADO_PASOS = None
    try:
        _guardar_pasos_persistidos()
    except Exception:
        pass


def _guardar_pasos_persistidos():
    global _ULTIMO_GUARDADO_PASOS
    _ULTIMO_GUARDADO_PASOS = time.monotonic()
    cliente = _cliente_redis_pasos()
    if cliente is None:
        return
    with _LOCK_PASOS:
        datos = {
            "pasos": {k: dict(v) for k, v in _PASOS_TREN.items()},
            "vistas": {k: list(v)
                       for k, v in _ULTIMA_VISTA_TREN.items()},
            "previstas": {k: dict(v)
                          for k, v in _PREVISTAS_TREN.items()},
        }
    try:
        cliente.set(_CLAVE_REDIS_PASOS, json.dumps(datos), ex=12 * 3600)
    except Exception:
        pass
    try:
        _acumular_puntualidad()
    except Exception:
        pass


def _registrar_vista_tren(viaje, estacion_actual, estado, marca,
                          lat=None, lon=None, indice=None,
                          retraso=None):
    """Anota paso observado/estimado de un tren visto en el feed.

    El feed de Cercanías trae stop_id y estado; el LD no trae
    ninguno de los dos, solo posición y retraso (visto el
    2026-12-28 con el Regional 15640 Zaragoza-Canfranc: posición
    y 11 min de retraso todo el recorrido y ni un paso
    registrado, todas «sin registro de paso»). Por eso también
    se registra por posición: proyectada sobre el recorrido de
    estaciones, las ya superadas quedan como paso estimado con
    la hora programada más el retraso que publica Renfe (o la
    hora de la vista si no hay retraso), y la estación a menos
    de 300 m como observada. Sin inventar: estimado rotulado.
    """
    if marca is None:
        return
    ids = [parada[0] for parada in viaje["paradas"]]
    clave = _clave_viaje(viaje)
    _cargar_pasos_persistidos()
    cambio = False
    with _LOCK_PASOS:
        pasos = _PASOS_TREN.setdefault(clave, {})
        previa = _ULTIMA_VISTA_TREN.get(clave)
        indice_actual = None
        if estacion_actual in ids:
            indice_actual = ids.index(estacion_actual)
            if estado == 2 and estacion_actual not in pasos:
                pasos[estacion_actual] = {
                    "timestamp": int(marca), "tipo": "observado"}
                cambio = True
            if previa is not None and indice_actual > previa[0]:
                for indice_pasada in range(previa[0],
                                           indice_actual):
                    estacion_pasada = ids[indice_pasada]
                    if estacion_pasada not in pasos:
                        pasos[estacion_pasada] = {
                            "timestamp": int(marca),
                            "tipo": "estimado"}
                        cambio = True
        # Por posición (feed LD sin stop_id).
        if lat is not None and lon is not None and indice:
            coords = []
            for estacion_id in ids:
                est = indice["estaciones"].get(estacion_id) or {}
                coords.append((est.get("lat"), est.get("lon")))
            if all(c[0] is not None for c in coords):
                # Distancia acumulada de cada estación y progreso
                # del tren proyectado sobre los tramos.
                acumulada = [0.0]
                for i in range(1, len(coords)):
                    acumulada.append(acumulada[-1] + _distancia_m(
                        coords[i - 1][0], coords[i - 1][1],
                        coords[i][0], coords[i][1]))
                progreso = None
                for i in range(len(coords) - 1):
                    ax, ay = coords[i][1], coords[i][0]
                    bx, by = coords[i + 1][1], coords[i + 1][0]
                    dx, dy = bx - ax, by - ay
                    denominador = dx * dx + dy * dy
                    t = 0.0 if not denominador else max(0.0, min(
                        1.0, ((lon - ax) * dx + (lat - ay) * dy)
                        / denominador))
                    px, py = ax + t * dx, ay + t * dy
                    dist = _distancia_m(lat, lon, py, px)
                    candidato = acumulada[i] + t * (
                        acumulada[i + 1] - acumulada[i])
                    if progreso is None or dist < progreso[1]:
                        progreso = (candidato, dist)
                if progreso is not None and progreso[1] < 5000:
                    fecha = datetime.strptime(
                        viaje["fecha"], "%Y-%m-%d").date()
                    for i, estacion_id in enumerate(ids):
                        dist_est = _distancia_m(
                            lat, lon, coords[i][0], coords[i][1])
                        if dist_est <= 300:
                            if estacion_id not in pasos:
                                pasos[estacion_id] = {
                                    "timestamp": int(marca),
                                    "tipo": "observado"}
                                cambio = True
                            indice_actual = max(
                                indice_actual or 0, i)
                        elif acumulada[i] < progreso[0] - 300:
                            if estacion_id in pasos:
                                continue
                            segundos = viaje["paradas"][i][2]
                            if segundos is None:
                                segundos = viaje["paradas"][i][1]
                            ts = int(marca)
                            if segundos is not None \
                                    and retraso is not None:
                                ts = int(_instante(
                                    fecha, segundos).timestamp()) \
                                    + int(retraso)
                            if ts <= int(marca) + 60:
                                pasos[estacion_id] = {
                                    "timestamp": ts,
                                    "tipo": "estimado"}
                                cambio = True
        if indice_actual is not None:
            _ULTIMA_VISTA_TREN[clave] = (indice_actual,
                                         int(marca))
        limite = int(marca) - 6 * 3600
        for clave_vieja in list(_PASOS_TREN):
            if all(paso["timestamp"] < limite
                   for paso in _PASOS_TREN[clave_vieja].values()):
                del _PASOS_TREN[clave_vieja]
                _ULTIMA_VISTA_TREN.pop(clave_vieja, None)
    if cambio:
        _programar_guardado_pasos()

def _pasos_tren(viaje):
    """Pasos registrados y, si falta alguno, la última hora
    prevista que Renfe publicó para esa estación ya pasada,
    rotulada como estimada: el feed solo estima la próxima
    estación y no certifica el paso, pero esa previsión guardada
    es el mejor dato real disponible, sin inventar la hora."""
    clave = _clave_viaje(viaje)
    _cargar_pasos_persistidos()
    ahora_ts = int(time.time())
    with _LOCK_PASOS:
        pasos = dict(_PASOS_TREN.get(clave) or {})
        for estacion_id, prevista in (
                _PREVISTAS_TREN.get(clave) or {}).items():
            if estacion_id not in pasos and prevista < ahora_ts - 30:
                pasos[estacion_id] = {
                    "timestamp": int(prevista), "tipo": "prevista"}
        return pasos


def _registrar_prevista_tren(viaje, estacion_id, timestamp):
    if timestamp is None:
        return
    _cargar_pasos_persistidos()
    clave = _clave_viaje(viaje)
    with _LOCK_PASOS:
        previas = _PREVISTAS_TREN.setdefault(clave, {})
        if previas.get(estacion_id) == int(timestamp):
            return
        previas[estacion_id] = int(timestamp)
    _programar_guardado_pasos()



# ------------------------------------------------- puntualidad trenes
# Datos de puntualidad C1 y Regional con cifras reales de los
# pasos que este servidor registra del feed de Renfe. Sin
# histórico inventado: la muestra empieza cuando el servidor
# empezó a registrar (2026-12-20) y la respuesta dice cuántos
# pasos hay y desde cuándo; si es pequeña, se rotula como tal.
# Criterio de Daniel: en hora = hasta 2 min antes/después.
_TIPOS_PUNTUALIDAD = ("C1", "Regional")
_NOMBRES_PUNTUALIDAD = {
    "C1": "Cercanías C1 Zaragoza",
    "Regional": "Regionales en Aragón",
}
_CALIDAD_PASO = {"observado": 3, "estimado": 2, "prevista": 1}


def _observaciones_pasos_actuales(ahora_ts=None):
    """Pasos actuales convertidos en observaciones de puntualidad.

    Una observación por tren y estación: retraso del paso
    registrado frente a su hora programada (llegada, o salida en
    origen). Solo C1 y Regional; desfases de más de 3 h se
    descartan por no ser de este servicio.
    """
    if ahora_ts is None:
        ahora_ts = int(time.time())
    _cargar_pasos_persistidos()
    _, indice = _cargar()
    with _LOCK_PASOS:
        pasos = {k: dict(v) for k, v in _PASOS_TREN.items()}
        previstas = {k: dict(v)
                     for k, v in _PREVISTAS_TREN.items()}
    observaciones = {}
    for clave, pasos_viaje in pasos.items():
        for estacion_id, paso in pasos_viaje.items():
            observaciones[(clave, estacion_id)] = (
                int(paso["timestamp"]), paso.get("tipo"))
    for clave, previstas_viaje in previstas.items():
        for estacion_id, prevista in previstas_viaje.items():
            if (clave, estacion_id) not in observaciones \
                    and int(prevista) < ahora_ts - 30:
                observaciones[(clave, estacion_id)] = (
                    int(prevista), "prevista")
    resultado = {}
    for (clave, estacion_id), (timestamp, tipo_paso) in \
            observaciones.items():
        trip_id, _, fecha_iso = clave.rpartition("@")
        viaje = indice["viajes"].get((trip_id, fecha_iso))
        if viaje is None or viaje.get("tipo_tren") not in \
                _TIPOS_PUNTUALIDAD:
            continue
        posicion = next((i for i, x in enumerate(viaje["paradas"])
                         if x[0] == estacion_id), None)
        if posicion is None:
            continue
        parada = viaje["paradas"][posicion]
        es_destino_final = posicion == len(viaje["paradas"]) - 1
        # Destino final: puntualidad de llegada (puede llegar
        # antes). Resto: puntualidad de salida, nunca antes de
        # la programada aunque llegara antes a la estación.
        segundos = (parada[1] if parada[1] is not None else parada[2]) \
            if es_destino_final else \
            (parada[2] if parada[2] is not None else parada[1])
        if segundos is None:
            continue
        try:
            fecha = datetime.strptime(
                fecha_iso, "%Y-%m-%d").date()
        except ValueError:
            continue
        programada_ts = int(_instante(fecha, segundos).timestamp())
        retraso = int(timestamp) - programada_ts
        if abs(retraso) > 3 * 3600:
            continue
        if not es_destino_final:
            retraso = _retraso_salida_tren(retraso)
        resultado[clave + "|" + estacion_id] = {
            "tipo_tren": viaje["tipo_tren"],
            "fecha": fecha_iso,
            "timestamp": int(timestamp),
            "programada_ts": programada_ts,
            "retraso_segundos": retraso,
            "es_destino_final": es_destino_final,
            "tipo_paso": tipo_paso or "observado",
        }
    return resultado


def _cargar_historico_puntualidad():
    global _HISTORICO_PUNTUALIDAD_CARGADO
    with _LOCK_PASOS:
        if _HISTORICO_PUNTUALIDAD_CARGADO:
            return
        _HISTORICO_PUNTUALIDAD_CARGADO = True
    cliente = _cliente_redis_pasos()
    if cliente is None:
        return
    try:
        crudo = cliente.get(_CLAVE_REDIS_PUNTUALIDAD)
        if not crudo:
            return
        datos = json.loads(crudo)
        limite = int(time.time()) - _TTL_PUNTUALIDAD_SEGUNDOS
        with _LOCK_PASOS:
            for clave, obs in (datos.get("observaciones")
                               or {}).items():
                if int(obs.get("timestamp", 0)) >= limite:
                    _HISTORICO_PUNTUALIDAD.setdefault(clave, obs)
    except Exception:
        pass


def _acumular_puntualidad():
    """Fusiona los pasos actuales en el histórico y lo persiste.

    Unión sin perder: si una observación ya existe, solo la
    sustituye otra de mejor calidad (observado > estimado >
    prevista). Guardado en Redis como mucho cada 5 minutos.
    """
    global _ULTIMO_GUARDADO_PUNTUALIDAD
    _cargar_historico_puntualidad()
    actuales = _observaciones_pasos_actuales()
    limite = int(time.time()) - _TTL_PUNTUALIDAD_SEGUNDOS
    with _LOCK_PASOS:
        for clave, obs in actuales.items():
            previa = _HISTORICO_PUNTUALIDAD.get(clave)
            if previa is None or _CALIDAD_PASO.get(
                    obs["tipo_paso"], 0) > _CALIDAD_PASO.get(
                        previa.get("tipo_paso"), 0):
                _HISTORICO_PUNTUALIDAD[clave] = obs
        for clave in [k for k, o in _HISTORICO_PUNTUALIDAD.items()
                      if int(o.get("timestamp", 0)) < limite]:
            del _HISTORICO_PUNTUALIDAD[clave]
        historico = dict(_HISTORICO_PUNTUALIDAD)
    ahora_ts = int(time.time())
    if ahora_ts - _ULTIMO_GUARDADO_PUNTUALIDAD < 300:
        return historico
    cliente = _cliente_redis_pasos()
    if cliente is not None:
        try:
            cliente.set(
                _CLAVE_REDIS_PUNTUALIDAD,
                json.dumps({"observaciones": historico}),
                ex=_TTL_PUNTUALIDAD_SEGUNDOS)
            _ULTIMO_GUARDADO_PUNTUALIDAD = ahora_ts
        except Exception:
            pass
    return historico


def _estadistica_puntualidad(observaciones):
    """Cifras de una lista de observaciones, criterio ±2 min."""
    muestra = len(observaciones)
    if not muestra:
        return {
            "muestra_pasos": 0, "muestra_trenes": 0,
            "en_hora": 0, "adelantado": 0, "tarde": 0,
            "en_hora_porcentaje": None,
            "adelantado_porcentaje": None,
            "tarde_porcentaje": None,
            "retraso_medio_segundos": None,
            "retraso_mediano_segundos": None,
            "desde": None, "hasta": None,
        }
    retrasos = sorted(o["retraso_segundos"]
                      for o in observaciones)
    en_hora = sum(1 for r in retrasos if abs(r) <= 120)
    adelantado = sum(1 for r in retrasos if r < -120)
    tarde = sum(1 for r in retrasos if r > 120)
    mediana = retrasos[muestra // 2] if muestra % 2 else (
        retrasos[muestra // 2 - 1] + retrasos[muestra // 2]) / 2
    marcas = [o["timestamp"] for o in observaciones]
    return {
        "muestra_pasos": muestra,
        "muestra_trenes": len({
            o["fecha"] + "|" + str(o.get("tren", ""))
            for o in observaciones}),
        "en_hora": en_hora,
        "adelantado": adelantado,
        "tarde": tarde,
        "en_hora_porcentaje": round(100.0 * en_hora / muestra, 1),
        "adelantado_porcentaje": round(
            100.0 * adelantado / muestra, 1),
        "tarde_porcentaje": round(100.0 * tarde / muestra, 1),
        "retraso_medio_segundos": round(
            sum(retrasos) / muestra),
        "retraso_mediano_segundos": round(mediana),
        "desde": datetime.fromtimestamp(
            min(marcas), config.ZONA_HORARIA).isoformat(),
        "hasta": datetime.fromtimestamp(
            max(marcas), config.ZONA_HORARIA).isoformat(),
    }


_CACHE_PUNTUALIDAD_TRENES = CacheSWR(
    ttl_segundos=60, max_obsoleto_segundos=600, max_entradas=8)


def puntualidad_trenes(ahora=None):
    """Puntualidad C1 y Regional para Datos, con muestra real.

    Cacheada (TTL 60 s, stale-while-revalidate hasta 10 min) con
    clave por huella de los datos: si entran pasos nuevos la huella
    cambia y se recalcula; si no, no se repite la acumulación ni la
    estadística en cada petición (la primera tras un reinicio
    además lee el histórico de Redis: eso era la espera de
    segundos medida en /api/v2/trenes/puntualidad). Con ``ahora``
    explícito se calcula siempre, sin caché."""
    if ahora is not None:
        return _puntualidad_trenes_sin_cache(ahora)
    ahora = datetime.now(config.ZONA_HORARIA)
    with _LOCK_PASOS:
        huella = (
            ahora.date().isoformat(),
            len(_HISTORICO_PUNTUALIDAD),
            sum(len(v) for v in _PASOS_TREN.values()),
            sum(len(v) for v in _PREVISTAS_TREN.values()),
            sum(int(p.get("timestamp", 0))
                for v in _PASOS_TREN.values() for p in v.values()),
            sum(int(t) for v in _PREVISTAS_TREN.values()
                for t in v.values()),
        )
    return _CACHE_PUNTUALIDAD_TRENES.obtener(
        huella, lambda: _puntualidad_trenes_sin_cache(
            datetime.now(config.ZONA_HORARIA)))


def _puntualidad_trenes_sin_cache(ahora):
    historico = _acumular_puntualidad()
    hoy_iso = ahora.date().isoformat()
    hace_30 = int(ahora.timestamp()) - 30 * 24 * 3600
    servicios = []
    for tipo in _TIPOS_PUNTUALIDAD:
        obs = []
        for clave, observacion in historico.items():
            if observacion.get("tipo_tren") != tipo:
                continue
            copia = dict(observacion)
            if not copia.get("es_destino_final"):
                copia["retraso_segundos"] = _retraso_salida_tren(
                    copia["retraso_segundos"])
            copia["tren"] = clave.rpartition("|")[0]
            obs.append(copia)
        total = _estadistica_puntualidad(obs)
        hoy = _estadistica_puntualidad(
            [o for o in obs if o["fecha"] == hoy_iso])
        ultimos_30 = _estadistica_puntualidad(
            [o for o in obs if o["timestamp"] >= hace_30])
        por_tipo_paso = {}
        for o in obs:
            por_tipo_paso[o["tipo_paso"]] = \
                por_tipo_paso.get(o["tipo_paso"], 0) + 1
        muestra = total["muestra_pasos"]
        if not muestra:
            aviso = ("Sin pasos registrados todavía: la muestra "
                     "empieza cuando el servidor vea pasar "
                     "trenes en el feed de Renfe.")
        elif muestra < 50:
            aviso = ("Muestra pequeña: %d pasos desde el %s."
                     % (muestra, total["desde"][:10]))
        else:
            aviso = None
        servicios.append({
            "linea": tipo,
            "tipo_tren": tipo,
            "nombre": _NOMBRES_PUNTUALIDAD[tipo],
            "operador": OPERADORES_TIPO[tipo],
            "color": COLORES_TIPO[tipo],
            "criterio_en_hora_minutos": 2,
            "periodo": {
                "desde": total["desde"],
                "hasta": total["hasta"],
                "texto": (
                    "desde el %s" % total["desde"][:10]
                    if total["desde"] else "sin muestra todavía"),
            },
            "muestra_pasos": muestra,
            "muestra_trenes": total["muestra_trenes"],
            "muestra_pequena": muestra < 50,
            "muestra_por_tipo_paso": por_tipo_paso,
            "aviso_muestra": aviso,
            "en_hora": total["en_hora"],
            "adelantado": total["adelantado"],
            "tarde": total["tarde"],
            "en_hora_porcentaje": total["en_hora_porcentaje"],
            "adelantado_porcentaje":
                total["adelantado_porcentaje"],
            "tarde_porcentaje": total["tarde_porcentaje"],
            "retraso_medio_segundos":
                total["retraso_medio_segundos"],
            "retraso_mediano_segundos":
                total["retraso_mediano_segundos"],
            "hoy": hoy,
            "ultimos_30_dias": ultimos_30,
        })
    return {
        "modo": "tren",
        "concesion": CONCESION,
        "criterio_en_hora_minutos": 2,
        "fuente": ("Pasos registrados por el servidor desde el "
                   "feed de Renfe: observados en estación, "
                   "estimados al avanzar la próxima estación o "
                   "última hora prevista publicada por Renfe."),
        "actualizado": ahora.isoformat(),
        "servicios": servicios,
        "atribucion": ATRIBUCION,
    }


def arrancar_registro_pasos():
    _arrancar_registro_pasos()


def _arrancar_registro_pasos():
    """Hilo que mira los feeds de Renfe cada 30 s y registra pasos.

    Sin esto, el paso solo se registraba cuando alguien pedía
    En vivo o una ficha justo en ese momento: unas estaciones
    quedaban registradas y otras no en el mismo tren (Miraflores
    sí y Goya no, 2026-12-20). Solo lee feeds de Renfe; no toca
    el registro de autobuses T05-01.
    """
    global _HILO_PASOS
    with _LOCK_PASOS:
        if _HILO_PASOS is not None and _HILO_PASOS.is_alive():
            return
        def bucle():
            # No competir con el precalentado de cerca-de al
            # arrancar: cargar trenes+feeds a la vez en la CPU
            # gratuita dejaba la primera pantalla sin cargar.
            time.sleep(45)
            _cargar_pasos_persistidos()
            while True:
                try:
                    vehiculos(forzar=True)
                except Exception:
                    pass
                time.sleep(20)
        _HILO_PASOS = threading.Thread(
            target=bucle, daemon=True, name="pasos-tren-renfe")
        _HILO_PASOS.start()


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
        elif _retraso_de_actualizacion(
                viaje, actualizacion, fecha) is not None:
            # Sin hora prevista propia para esta estación, se aplica
            # el retraso actual del tren (derivado de su próxima
            # estación): es la previsión honesta, rotulada tiempo
            # real en la app.
            retraso = _retraso_de_actualizacion(
                viaje, actualizacion, fecha)
            timestamp = int(instante.timestamp()) + retraso
            hora = datetime.fromtimestamp(
                timestamp, config.ZONA_HORARIA).strftime("%H:%M")
            fuente = "Tiempo real"
            estado = "en_vivo"
    # El tren puede llegar antes a la estación, pero no sale
    # antes de su hora: salida prevista y cuenta atrás se
    # quedan en la programada.
    llegada_prevista = None
    if timestamp < int(instante.timestamp()):
        llegada_prevista = hora
        timestamp = int(instante.timestamp())
        hora = instante.strftime("%H:%M")
        retraso = 0
    elif retraso is not None:
        retraso = _retraso_salida_tren(retraso)
    tipo = viaje.get("tipo_tren") or LINEA
    return {
        "modo": "tren",
        "concesion": CONCESION,
        "linea": tipo,
        "tipo_tren": tipo,
        "numero_tren": viaje.get("numero_tren"),
        "operador": OPERADORES_TIPO.get(tipo, "Renfe"),
        "color": COLORES_TIPO.get(tipo, COLOR),
        "necesita_reserva": bool(NECESITA_RESERVA.get(tipo)),
        "aviso_billete": AVISOS_BILLETE.get(tipo),
        "viene_de_fuera_de_aragon": bool(
            viaje.get("viene_de_fuera")),
        "continua_fuera_de_aragon": bool(
            viaje.get("continua_fuera_de_aragon")),
        "destino_en_aragon": destino_est["nombre_corto"],
        "origen_en_aragon": origen_est["nombre_corto"],
        "route_id": viaje.get("route_id"),
        "fecha": fecha.isoformat(),
        "enlace_linea": (
            "/linea/" + CONCESION + "/" + quote(tipo, safe="")
            + "?fecha=" + fecha.isoformat()
            + "&expedicion=" + quote(viaje["trip_id"], safe="")),
        # Destino real completo aunque esté fuera de Aragón
        # (Daniel, 2026-12-28); el de Aragón queda en
        # destino_en_aragon para la última parada enseñada.
        "destino": viaje.get("destino_real")
                   or destino_est["nombre_corto"],
        "destino_real": viaje.get("destino_real")
                        or destino_est["nombre_corto"],
        "destino_id": destino_est["stop_id"],
        "sentido": viaje.get("destino_real")
                   or destino_est["nombre_corto"],
        "headsign": viaje.get("destino_real")
                    or destino_est["nombre_corto"],
        "origen": origen_est["nombre_corto"],
        "origen_id": origen_est["stop_id"],
        "hora": hora,
        "hora_salida_prevista": hora,
        "hora_llegada_prevista": llegada_prevista,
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
        "c1_trip_id": viaje.get("c1_trip_id"),
        "direccion": (str(viaje["direccion"])
                      if viaje.get("direccion") is not None else ""),
        "direction_id": viaje.get("direccion"),
        "vehicle_id": vehicle_id,
        "pasado": False,
        "a_demanda": False,
        "telefono_reserva": "",
        "nota_reserva": "",
        "tramo_a_demanda": [],
        "alertas": alertas_estacion,
        "atribucion": ATRIBUCION,
        "_paradas_restantes": len(viaje["paradas"]) - posicion,
        "_llegada_destino": (viaje["paradas"][-1][1]
                             if viaje["paradas"][-1][1] is not None
                             else viaje["paradas"][-1][2]),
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
            primera.pop("_paradas_restantes", None)
            primera.pop("_llegada_destino", None)
            return {
                "fecha": primera["fecha"],
                "fecha_salida": primera["fecha_salida"],
                "dia_siguiente": primera["dia_siguiente"],
                "hora": primera["hora"],
                "modo": "tren",
                "concesion": CONCESION,
                "linea": primera["linea"],
                "tipo_tren": primera["tipo_tren"],
                "numero_tren": primera["numero_tren"],
                "necesita_reserva": primera["necesita_reserva"],
                "aviso_billete": primera["aviso_billete"],
                "destino": primera["destino"],
                "trip_id": primera["trip_id"],
                "a_demanda": False,
                "telefono_reserva": "",
                "atribucion": ATRIBUCION,
            }
        fecha += timedelta(days=1)
    return None


def salidas_estacion(estacion_id, fecha_texto=None, ahora=None):
    """Salidas de tren de una estación: (codigo_http, payload).

    Mezcla C1, Regional, Avant y AVE por hora, cada tren una sola
    vez con su tipo correcto (el Regional que el GTFS de Cercanías
    enseña como C1 sale solo como Regional).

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
                       "los horarios de trenes en Aragón "
                       "disponibles. " + vig["texto"])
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
        actualizaciones, estado_rt, feed_al, estado_alertas = \
            _actualizaciones_y_alertas(ahora)
        alertas_estacion = _alertas_de_feed(feed_al, estacion_id)
        estado_alertas = dict(estado_alertas,
                              entidades_c1=len(alertas_estacion),
                              entidades_aragon=len(alertas_estacion))
        mensaje_rt = estado_rt.get("mensaje")

    candidatas = indice["por_fecha_estacion"].get(
        (fecha.isoformat(), estacion_id), [])
    salidas = []
    for viaje, posicion in candidatas:
        actualizacion = actualizaciones.get(_clave_viaje(viaje)) \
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
    # Relaciones LD que se solapan (Teruel): si el mismo número de
    # tren sale a la misma hora de esta estación en dos variantes,
    # es una sola salida física; se enseña la de destino más
    # lejano en Aragón (más paradas por delante).
    unicas = {}
    for salida in salidas:
        clave = (salida["tipo_tren"], salida["numero_tren"],
                 salida["timestamp"])
        previa = unicas.get(clave)
        if previa is None or salida["_paradas_restantes"] \
                > previa["_paradas_restantes"]:
            unicas[clave] = salida
    salidas = list(unicas.values())
    # Acoplados/comerciales idénticos con distinto número y mismo
    # tipo (AVE 3272 y 10272 Huesca-Calatayud, mismas paradas y
    # horas): un tren físico, una salida; se queda el número
    # menor. Avant y AVE a la misma hora son tipos distintos y
    # se enseñan los dos.
    identicas = {}
    for salida in salidas:
        clave = (salida["tipo_tren"], salida["hora_programada"],
                 salida["destino_id"],
                 salida["_paradas_restantes"],
                 salida["_llegada_destino"])
        previa = identicas.get(clave)
        if previa is None or int(salida["numero_tren"] or 0) \
                < int(previa["numero_tren"] or 0):
            identicas[clave] = salida
    salidas = list(identicas.values())
    for salida in salidas:
        salida.pop("_paradas_restantes", None)
        salida.pop("_llegada_destino", None)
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
        mensaje = ("Sin trenes en esta estación en la fecha "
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
        "linea": (est.get("tipos") or [LINEA])[0],
        "tipos_tren": list(est.get("tipos") or [LINEA]),
        "lineas": list(est.get("tipos") or [LINEA]),
        "tiempo_real_disponible": bool(
            es_hoy and estado_rt["disponible"]),
        "actualizado": estado_rt.get("actualizado") if es_hoy else None,
        "estado_feed": estado_rt if es_hoy else None,
        "mensaje_tiempo_real": mensaje_rt,
        "vigencia": vig,
        "vigencia_cercanias": vigencia_cercanias(),
        "vigencia_ld": vigencia_ld(),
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
        "alertas_renfe": alertas_estacion,
        "estado_feed_alertas": estado_alertas if es_hoy else None,
        "concesiones": [CONCESION],
        "concesiones_sin_horarios": [],
        "atribucion": ATRIBUCION,
        "atribucion_renfe": ATRIBUCION,
    }
    return 200, payload


_CACHE_VEHICULOS = None
_LOCK_VEHICULOS = threading.Lock()


def vehiculos(forzar=False):
    """Trenes en vivo, reutilizando el último cálculo reciente.

    El hilo de registro recalcula cada 30 s (forzar=True); las
    peticiones de la app reutilizan ese resultado hasta 20 s y,
    si hay un cálculo en curso, sirven el último bueno en vez de
    encolarse recalculando lo mismo (2026-12-20: En vivo vacío y
    «Comprobando...» con el servidor saturado).
    """
    global _CACHE_VEHICULOS
    copia = _CACHE_VEHICULOS
    if copia is not None and copia[4] is not _descargar_feed:
        copia = None
    if not forzar and copia is not None \
            and time.monotonic() - copia[0] < 20:
        return (json.loads(json.dumps(copia[1])),
                json.loads(json.dumps(copia[2])), copia[3])
    if not _LOCK_VEHICULOS.acquire(blocking=False):
        if copia is not None \
                and time.monotonic() - copia[0] < 600:
            # Hay un cálculo en curso (hilo de pasos o otra
            # petición): se sirve la última copia con su hora de
            # feed declarada en vez de encolar esta petición tras
            # descargas+parseos de Renfe ocupando un hilo de
            # gunicorn. La antigüedad la filtra el propio cálculo
            # al refrescar; aquí solo se evita la cola.
            return (json.loads(json.dumps(copia[1])),
                    json.loads(json.dumps(copia[2])), copia[3])
        if not _LOCK_VEHICULOS.acquire(timeout=2):
            # Sin copia y con un cálculo colgado en descargas que
            # no responden: no encolar otro cálculo idéntico tras
            # él (cada petición abandonada dejaba uno en cola y
            # En vivo no salía nunca del 503, 2027-01-02).
            return [], {"disponible": False}, (
                "No se pudo consultar el tiempo real de Renfe; "
                "no se muestran posiciones inventadas.")
    try:
        resultado = _vehiculos_calcular()
        _CACHE_VEHICULOS = (time.monotonic(),) + resultado \
            + (_descargar_feed,)
        return (json.loads(json.dumps(resultado[0])),
                json.loads(json.dumps(resultado[1])), resultado[2])
    finally:
        _LOCK_VEHICULOS.release()


# Contorno aproximado de Aragón (lon, lat): un tren cuya posición
# real está fuera (viene de Barcelona, ya salió hacia Madrid o
# Lleida...) no se enseña en En vivo hasta que entra en Aragón, y
# desaparece al salir (Daniel, 2026-12-28: salía un AVE en
# Cataluña, lat 41,36 lon 1,72, destino Zaragoza Delicias).
_ARAGON_POLIGONO = (
    (-1.05, 42.85), (0.00, 42.90), (0.75, 42.75), (0.65, 42.20),
    (0.45, 41.90), (0.40, 41.40), (0.30, 41.00), (0.00, 40.60),
    (-0.90, 39.85), (-1.60, 40.00), (-2.17, 41.20), (-1.85, 41.90),
    # Borde oeste afinado el 2026-12-28: Tudela (Navarra,
    # 42,06/-1,60) caía dentro del polígono basto y un Regional
    # ya fuera de Aragón se seguía viendo en el mapa.
    (-1.62, 41.92), (-1.47, 42.02), (-1.42, 42.15),
    (-1.28, 42.35),
)


def _posicion_en_aragon(lat, lon):
    dentro = False
    puntos = _ARAGON_POLIGONO
    j = len(puntos) - 1
    for i in range(len(puntos)):
        xi, yi = puntos[i]
        xj, yj = puntos[j]
        if (yi > lat) != (yj > lat) and lon < \
                (xj - xi) * (lat - yi) / (yj - yi) + xi:
            dentro = not dentro
        j = i
    return dentro


def _sin_duplicados_cabecera(lista, indice, ahora):
    """Un tren físico en cabecera, una sola posición.

    Renfe publica la expedición de vuelta ya parada en la
    estación de origen antes de que llegue el tren que da la
    vuelta (visto el 2026-12-28: el 31517 aún en Utebo camino
    de Casetas, llegada 12:05, y el 31514 ya pintado en
    Casetas para salir a las 12:10; es el mismo tren). Mientras
    el que llega no esté en la estación, la vuelta no se
    enseña: su posición en origen es anticipada, no real. Si
    el que llega ya está en la estación y la vuelta también,
    se enseña solo la vuelta (la llegada ya terminó). Sin
    inventar posiciones: se quita la duplicada, nada más.
    """
    hoy = ahora.date().isoformat()
    ahora_s = (ahora.hour * 3600 + ahora.minute * 60
               + ahora.second)
    info = []
    for entrada in lista:
        viaje = indice["viajes"].get((entrada["trip_id"], hoy))
        if viaje is None or not viaje.get("paradas"):
            info.append(None)
            continue
        origen = viaje["paradas"][0]
        destino = viaje["paradas"][-1]
        est_origen = indice["estaciones"].get(origen[0]) or {}
        est_destino = indice["estaciones"].get(destino[0]) or {}
        info.append({
            "origen": origen[0],
            "destino": destino[0],
            "salida": origen[2] if origen[2] is not None
                      else origen[1],
            "llegada": destino[1] if destino[1] is not None
                       else destino[2],
            "dist_origen": _distancia_m(
                entrada["lat"], entrada["lon"],
                est_origen.get("lat") or 0,
                est_origen.get("lon") or 0),
            "dist_destino": _distancia_m(
                entrada["lat"], entrada["lon"],
                est_destino.get("lat") or 0,
                est_destino.get("lon") or 0),
        })
    ocultar = set()
    for i, salida in enumerate(info):
        if salida is None or salida["salida"] is None:
            continue
        # Vuelta aún sin salir, pintada en su estación de origen.
        if ahora_s >= salida["salida"] \
                or salida["dist_origen"] > 300:
            continue
        for j, llegada in enumerate(info):
            if i == j or llegada is None \
                    or llegada["llegada"] is None:
                continue
            if llegada["destino"] != salida["origen"]:
                continue
            # Vuelta inmediata: llega poco antes de que salga.
            if not salida["salida"] - 1800 <= llegada["llegada"] \
                    <= salida["salida"] + 900:
                continue
            if llegada["dist_destino"] > 300:
                # El tren que da la vuelta aún viene de camino:
                # la posición de la vuelta en origen sobra.
                ocultar.add(i)
            else:
                # Ya llegó: la expedición terminada sobra.
                ocultar.add(j)
    return [e for i, e in enumerate(lista) if i not in ocultar]




def _fuera_del_tramo_aragones(viaje, lat, lon, indice):
    """Posición más allá de la primera/última estación aragonesa
    del recorrido, proyectada sobre el primer/último tramo con
    margen de 2 km. Caza lo que el polígono basto no caza en la
    frontera (Tudela, Lleida, Valencia...)."""
    ids = [parada[0] for parada in viaje.get("paradas") or []]
    if len(ids) < 2:
        return False
    coords = []
    for estacion_id in ids:
        est = indice["estaciones"].get(estacion_id) or {}
        if est.get("lat") is None:
            return False
        coords.append((est["lat"], est["lon"]))

    def _proyeccion(a, b):
        ax, ay = a[1], a[0]
        bx, by = b[1], b[0]
        dx, dy = bx - ax, by - ay
        denominador = dx * dx + dy * dy
        if not denominador:
            return 0.0
        return ((lon - ax) * dx + (lat - ay) * dy) / denominador

    # Antes de la primera estación aragonesa viniendo de fuera.
    if viaje.get("viene_de_fuera"):
        t = _proyeccion(coords[0], coords[1])
        tramo = _distancia_m(coords[0][0], coords[0][1],
                             coords[1][0], coords[1][1])
        if t * tramo < -2000:
            return True
    # Después de la última estación aragonesa, ya fuera.
    if viaje.get("continua_fuera_de_aragon"):
        t = _proyeccion(coords[-2], coords[-1])
        tramo = _distancia_m(coords[-2][0], coords[-2][1],
                             coords[-1][0], coords[-1][1])
        if (t - 1) * tramo > 2000:
            return True
    return False


def _vehiculos_calcular():
    """Trenes en vivo en Aragón según Renfe: (vehiculos, estado,
    mensaje).

    Solo posiciones que traen los feeds (Cercanías y LD), de
    viajes que circulan hoy en Aragón, con destino/retraso del
    horario y de TripUpdates cuando casan. El mismo tren físico
    en los dos feeds (Regional enseñado como C1) sale una sola
    vez, con su tipo correcto y la posición del feed LD. Feed
    vacío, caído u obsoleto: lista vacía y estado honesto, sin
    posiciones inventadas.
    """
    _, indice = _cargar()
    _arrancar_registro_pasos()
    ahora = datetime.now(config.ZONA_HORARIA)
    hoy = ahora.date().isoformat()
    feeds = _descargar_varios(
        ["vehiculos", "vehiculos_ld",
         "trip_updates", "trip_updates_ld"])
    actualizaciones, _estado_tu = _actualizaciones_hoy(ahora, feeds)
    por_tren = {}
    total_aragon = 0
    estados = {}
    for nombre, es_ld in (("vehiculos", False),
                          ("vehiculos_ld", True)):
        feed_vp, estado_feed = feeds[nombre]
        estados[nombre] = estado_feed
        if feed_vp is None:
            continue
        desfase_cabecera = 0
        if estado_feed.get("obsoleto"):
            # La cabecera del feed LD viene ~1 h por detrás aunque
            # las posiciones son de ahora (visto en servicio el
            # 2026-12-20: cabecera 10:36 con trenes de las 11:36 en
            # su sitio). Solo se acepta ese desfase conocido, y
            # cada entidad debe casar con un tren de hoy; cualquier
            # otra antigüedad se sigue descartando.
            cabecera = estado_feed.get("timestamp")
            desfase = int(ahora.timestamp()) - int(cabecera) \
                if cabecera else None
            if not es_ld or desfase is None \
                    or not 3000 <= desfase <= 4200:
                continue
            desfase_cabecera = 3600
        for entidad in feed_vp.entity:
            if not entidad.HasField("vehicle"):
                continue
            vehiculo = entidad.vehicle
            trip_id = str(vehiculo.trip.trip_id or "") \
                if vehiculo.HasField("trip") else ""
            route_id = str(vehiculo.trip.route_id or "") \
                if vehiculo.HasField("trip") else ""
            viaje = _viaje_por_trip_id(trip_id, hoy)
            if viaje is None and es_ld:
                viaje = _viaje_ld_por_numero(
                    trip_id, hoy,
                    str(vehiculo.stop_id or "")
                    if vehiculo.HasField("stop_id") else None)
            if viaje is None:
                continue
            total_aragon += 1
            if not vehiculo.HasField("position"):
                continue
            lat = float(vehiculo.position.latitude)
            lon = float(vehiculo.position.longitude)
            if not (math.isfinite(lat) and math.isfinite(lon)
                    and -90 <= lat <= 90 and -180 <= lon <= 180
                    and (lat != 0 or lon != 0)):
                continue
            if not _posicion_en_aragon(lat, lon):
                continue
            if _fuera_del_tramo_aragones(viaje, lat, lon, indice):
                # Ya salió de Aragón (o aún viene de fuera):
                # no se enseña hasta entrar / al salir desaparece.
                continue
            marca = (int(vehiculo.timestamp)
                     if vehiculo.HasField("timestamp") else None)
            if marca is None and desfase_cabecera:
                # Sin timestamp propio y cabecera desfasada 1 h: la
                # posición es de ahora según la cabecera corregida.
                marca = int(estado_feed["timestamp"]) + desfase_cabecera
            if marca is not None and ahora.timestamp() - marca \
                    > _MAX_ANTIGUEDAD_FEED_SEGUNDOS:
                continue
            destino = viaje.get("destino_real") or indice[
                "estaciones"][viaje["destino"]]["nombre_corto"]
            estacion_actual = str(vehiculo.stop_id or "") \
                if vehiculo.HasField("stop_id") else ""
            proxima = (indice["estaciones"][estacion_actual]
                       ["nombre_corto"]
                       if estacion_actual in indice["estaciones"]
                       else "En trayecto")
            actualizacion = actualizaciones.get(
                _clave_viaje(viaje)) or {}
            retraso = _retraso_de_actualizacion(
                viaje, actualizacion, ahora.date())
            if estacion_actual != viaje["paradas"][-1][0]:
                # En ruta hacia una estación intermedia: salida
                # nunca antes de la programada. Hacia el destino
                # final la llegada sí puede adelantarse.
                retraso = _retraso_salida_tren(retraso)
            _registrar_vista_tren(
                viaje, estacion_actual,
                int(vehiculo.current_status)
                if vehiculo.HasField("current_status") else None,
                marca, lat=lat, lon=lon, indice=indice,
                retraso=retraso)
            velocidad_kmh = None
            if vehiculo.position.HasField("speed"):
                velocidad_kmh = round(
                    float(vehiculo.position.speed) * 3.6, 1)
            vehicle_id = str(vehiculo.vehicle.id or "") \
                if vehiculo.HasField("vehicle") else ""
            etiqueta = str(vehiculo.vehicle.label or "") \
                if vehiculo.HasField("vehicle") else ""
            tipo = viaje["tipo_tren"]
            entrada = {
                "id": vehicle_id or etiqueta or str(entidad.id or ""),
                "modo": "tren",
                "concesion": CONCESION,
                "route_id": route_id or viaje.get("route_id"),
                "trip_id": viaje["trip_id"],
                "trip_id_feed": trip_id or None,
                "linea": tipo,
                "tipo_tren": tipo,
                "numero_tren": viaje.get("numero_tren"),
                "operador": OPERADORES_TIPO.get(tipo, "Renfe"),
                "color": COLORES_TIPO.get(tipo, COLOR),
                "necesita_reserva": bool(NECESITA_RESERVA.get(tipo)),
                "aviso_billete": AVISOS_BILLETE.get(tipo),
                "coche": etiqueta,
                "matricula": "",
                "lat": lat,
                "lon": lon,
                "ocupacion": "Sin datos",
                "ocupacion_color": "gray",
                "velocidad_kmh": velocidad_kmh,
                "velocidad_disponible": velocidad_kmh is not None,
                "nota_velocidad": (
                    None if velocidad_kmh is not None else
                    "Renfe no publica la velocidad de este tren."),
                "retraso": _retraso_texto(retraso),
                "retraso_segundos": retraso,
                "proxima_parada": proxima,
                "destino": destino,
                "continua_fuera_de_aragon": bool(
                    viaje.get("continua_fuera_de_aragon")),
                "timestamp": marca,
                "estado": (int(vehiculo.current_status)
                           if vehiculo.HasField("current_status")
                           else None),
                "stop_id": ("renfe:" + estacion_actual
                            if estacion_actual in indice["estaciones"]
                            else None),
                "enlace_linea": (
                    "/linea/" + CONCESION + "/"
                    + quote(tipo, safe="")
                    + "?fecha=" + hoy
                    + "&expedicion="
                    + quote(viaje["trip_id"], safe="")),
                "atribucion": ATRIBUCION,
                "_es_ld": es_ld,
            }
            clave = _clave_viaje(viaje)
            previa = por_tren.get(clave)
            # Un tren, una posición: manda el feed LD para los
            # trenes LD y el de Cercanías para la C1.
            if previa is None or (
                    es_ld and viaje["tipo_tren"] != LINEA
                    and not previa["_es_ld"]):
                por_tren[clave] = entrada
    lista = _sin_duplicados_cabecera(
        list(por_tren.values()), indice, ahora)
    for entrada in lista:
        entrada.pop("_es_ld", None)
    lista.sort(key=lambda v: (v["tipo_tren"],
                              v.get("numero_tren") or ""))
    disponible = any(e.get("disponible") and not e.get("obsoleto")
                     for e in estados.values())
    estado = {
        "disponible": disponible,
        "actualizado": (estados["vehiculos"].get("actualizado")
                        or estados["vehiculos_ld"].get("actualizado")),
        "timestamp": (estados["vehiculos"].get("timestamp")
                      or estados["vehiculos_ld"].get("timestamp")),
        "entidades": sum(e.get("entidades", 0)
                         for e in estados.values()),
        "entidades_c1": total_aragon,
        "entidades_aragon": total_aragon,
        "error": (estados["vehiculos"].get("error")
                  or estados["vehiculos_ld"].get("error")),
        "cercanias": estados["vehiculos"],
        "ld": estados["vehiculos_ld"],
    }
    if not disponible:
        mensaje = ("No se pudo consultar el tiempo real de Renfe; "
                   "no se muestran posiciones inventadas.")
    elif not lista:
        mensaje = ("Ahora mismo los feeds de Renfe no publican "
                   "trenes en circulación en Aragón.")
    else:
        mensaje = None
    return lista, estado, mensaje


def detalle_viaje(trip_id, fecha_texto=None, ahora=None):
    """Detalle de una expedición de tren: (codigo_http, payload).

    Forma compatible con /api/v2/viaje/<concesion>/<trip_id> de
    autobús, solo con paradas aragonesas. Acepta el trip_id
    canónico y los alias (el C1 suprimido de un Regional, una rama
    LD fusionada). Sin fecha se usa la primera fecha conocida de
    la expedición; con fecha, la expedición de ese día si el
    trip_id circula ese día. Tiempo real solo si esa fecha es
    hoy; la hora real de paso nunca se inventa (hora_real queda a
    None: el feed estima, no certifica el paso).
    """
    _, indice = _cargar()
    ahora = ahora or datetime.now(config.ZONA_HORARIA)
    hoy = ahora.date()
    try:
        fecha = (datetime.strptime(fecha_texto, "%Y-%m-%d").date()
                 if fecha_texto else None)
    except (TypeError, ValueError):
        return 400, {"error": "Fecha no válida",
                     "atribucion": ATRIBUCION}
    viaje = _viaje_por_trip_id(
        trip_id, fecha.isoformat() if fecha else None)
    if viaje is None and fecha is not None:
        # No circula ese día: se enseña la expedición conocida y
        # se dice que ese día no circula, como antes con la C1.
        viaje = _viaje_por_trip_id(trip_id)
    if viaje is None:
        return 404, {"error": "Viaje no encontrado",
                     "atribucion": ATRIBUCION}
    if fecha is None:
        fecha = datetime.strptime(viaje["fecha"], "%Y-%m-%d").date()
    circula = fecha.isoformat() == viaje["fecha"]
    es_hoy = fecha == hoy and circula

    actualizacion = {}
    alertas_viaje = []
    vehiculo = None
    estado_rt = None
    if es_hoy:
        actualizaciones, estado_rt, feed_al, _estado_al = \
            _actualizaciones_y_alertas(ahora)
        actualizacion = actualizaciones.get(_clave_viaje(viaje), {})
        alertas_viaje = _alertas_de_feed(feed_al)
        lista_vehiculos, _estado_vp, _mensaje = vehiculos()
        vehiculo = next(
            (v for v in lista_vehiculos
             if v.get("trip_id") == viaje["trip_id"]), None)

    destino_est = indice["estaciones"][viaje["destino"]]
    origen_est = indice["estaciones"][viaje["origen"]]
    paradas = []
    proxima_marcada = False
    retraso_viaje = _retraso_de_actualizacion(
        viaje, actualizacion, fecha)
    pasos_registrados = _pasos_tren(viaje) if es_hoy else {}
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
        fuente_estimada = (
            "prevista" if estimada is not None else None)
        # Llegada prevista tal cual la dice Renfe; salida
        # prevista nunca antes de la programada (destino final:
        # la llegada sí puede ser antes).
        es_destino_final = posicion == len(viaje["paradas"]) - 1
        estimada_llegada = estimada
        estimada_llegada_ts = estimada_ts
        if not es_destino_final and estimada_ts is not None \
                and instante is not None \
                and estimada_ts < int(instante.timestamp()):
            estimada_ts = int(instante.timestamp())
            estimada = instante.strftime("%H:%M")
            retraso = 0
        elif not es_destino_final and retraso is not None:
            retraso = _retraso_salida_tren(retraso)
        if estimada is None and retraso_viaje is not None \
                and instante is not None and es_hoy \
                and int(instante.timestamp()) + int(retraso_viaje) \
                >= int(ahora.timestamp()) - 60:
            # Estación futura sin hora prevista propia en el feed:
            # se estima con el retraso actual del tren, rotulado.
            retraso = int(retraso_viaje)
            if not es_destino_final:
                retraso = _retraso_salida_tren(retraso)
            estimada_ts = int(instante.timestamp()) + retraso
            estimada = datetime.fromtimestamp(
                estimada_ts, config.ZONA_HORARIA).strftime("%H:%M")
            estimada_llegada_ts = int(instante.timestamp()) \
                + int(retraso_viaje)
            estimada_llegada = datetime.fromtimestamp(
                estimada_llegada_ts,
                config.ZONA_HORARIA).strftime("%H:%M")
            fuente_estimada = "estimada"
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
                ajuste = retraso_viaje
                if not es_destino_final:
                    ajuste = _retraso_salida_tren(ajuste)
                referencia = int(instante.timestamp()) + (
                    int(ajuste) if ajuste is not None else 0)
            if referencia is not None \
                    and referencia < int(ahora.timestamp()) - 60:
                estado = "pasada"
            elif not proxima_marcada:
                estado = "proxima"
                proxima_marcada = True
            else:
                estado = "futura"
        paso_registrado = pasos_registrados.get(estacion_id)
        # Paso/salida registrada nunca antes de la programada:
        # si el tren llegó antes y esperó, salió a su hora. En
        # destino final la llegada registrada sí puede ser antes.
        paso_ts = None
        llegada_real_txt = None
        if paso_registrado:
            paso_ts = int(paso_registrado["timestamp"])
            llegada_real_txt = datetime.fromtimestamp(
                paso_ts, config.ZONA_HORARIA).strftime("%H:%M")
            if not es_destino_final and instante is not None:
                paso_ts = max(paso_ts, int(instante.timestamp()))
        hora_real_txt = (
            datetime.fromtimestamp(
                paso_ts, config.ZONA_HORARIA).strftime("%H:%M")
            if paso_ts is not None else None)
        paso_estimado = bool(
            paso_registrado
            and paso_registrado.get("tipo") in ("estimado",
                                                "prevista"))
        texto_paso = _texto_paso(
            hora_real_txt if paso_ts is not None
            and paso_ts <= int(ahora.timestamp()) else None,
            paso_estimado, estado == "pasada")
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
            "estimada_salida": (
                None if es_destino_final else estimada),
            "estimada_llegada": estimada_llegada,
            "fuente_estimada": fuente_estimada,
            "hora_real": hora_real_txt,
            "hora_salida_real": (
                None if es_destino_final else hora_real_txt),
            "hora_llegada_real": llegada_real_txt,
            "fuente_hora_real": (
                "estimado" if paso_estimado
                else "hora real" if paso_registrado else None),
            "hora_real_estimada_gps": paso_estimado,
            # Texto corto de paso para la app, tal cual:
            # «pasó a las HH:MM · hora real», «pasó sobre las
            # HH:MM · estimado» o «ya pasó · sin registro de
            # paso». Sin frases largas.
            "texto_paso": texto_paso,
            "nota_paso": (
                texto_paso if texto_paso
                and "sin registro" in texto_paso else None),
            "retraso_segundos": retraso,
            "estado": estado,
            "a_demanda": False,
            "modo": "tren",
        })
    mensaje = None
    if not circula:
        mensaje = ("Esta expedición circula el "
                   + _fecha_larga(viaje["fecha"]) + ", no en la fecha "
                   "seleccionada.")
    elif actualizacion.get("cancelado"):
        mensaje = "Renfe marca esta expedición como cancelada."
    tipo = viaje.get("tipo_tren") or LINEA
    return 200, {
        "modo": "tren",
        "concesion": CONCESION,
        "linea": tipo,
        "tipo_tren": tipo,
        "numero_tren": viaje.get("numero_tren"),
        "operador": OPERADORES_TIPO.get(tipo, "Renfe"),
        "color": COLORES_TIPO.get(tipo, COLOR),
        "necesita_reserva": bool(NECESITA_RESERVA.get(tipo)),
        "aviso_billete": AVISOS_BILLETE.get(tipo),
        "viene_de_fuera_de_aragon": bool(
            viaje.get("viene_de_fuera")),
        "continua_fuera_de_aragon": bool(
            viaje.get("continua_fuera_de_aragon")),
        "long_name": NOMBRES_TIPO.get(tipo, NOMBRE_LARGO),
        "route_id": viaje.get("route_id"),
        "trip_id": viaje["trip_id"],
        "c1_trip_id": viaje.get("c1_trip_id"),
        "direccion": viaje.get("direccion"),
        "origen": viaje.get("origen_real")
                  or origen_est["nombre_corto"],
        "origen_en_aragon": origen_est["nombre_corto"],
        "origen_id": origen_est["stop_id"],
        "destino": viaje.get("destino_real")
                   or destino_est["nombre_corto"],
        "destino_real": viaje.get("destino_real")
                        or destino_est["nombre_corto"],
        "destino_en_aragon": destino_est["nombre_corto"],
        "destino_id": destino_est["stop_id"],
        "headsign": viaje.get("destino_real")
                    or destino_est["nombre_corto"],
        "hora_salida": paradas[0]["programada"] if paradas else None,
        "hora_llegada": paradas[-1]["programada"] if paradas else None,
        "retraso": _retraso_texto(
            _retraso_salida_tren(retraso_viaje)),
        "retraso_segundos": _retraso_salida_tren(retraso_viaje),
        "retraso_llegada_segundos": retraso_viaje,
        "cancelado": bool(actualizacion.get("cancelado")),
        "vehiculo": vehiculo,
        "servicio_hoy": bool(circula),
        "servicio_en_fecha": bool(circula),
        "fecha": fecha.isoformat(),
        "fecha_expedicion": viaje["fecha"],
        "mensaje": mensaje,
        "paradas": paradas,
        "alertas": alertas_viaje,
        "alertas_renfe": alertas_viaje,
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
    tipo = viaje.get("tipo_tren") or LINEA
    return {
        "trip_id": viaje["trip_id"],
        "tipo_tren": tipo,
        "numero_tren": viaje.get("numero_tren"),
        "necesita_reserva": bool(NECESITA_RESERVA.get(tipo)),
        "aviso_billete": AVISOS_BILLETE.get(tipo),
        "continua_fuera_de_aragon": bool(
            viaje.get("continua_fuera_de_aragon")),
        "direccion": viaje.get("direccion"),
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
                    "name": viaje.get("destino_real")
                            or destino["nombre"]},
        "destino_real": viaje.get("destino_real")
                        or destino["nombre_corto"],
        "destino_en_aragon": destino["nombre_corto"],
        "destino_corto": viaje.get("destino_real")
                         or destino["nombre_corto"],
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
        "linea": tipo,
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
                        "horarios de trenes en Aragón. "
                        + vig["texto"])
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
    viajes_fecha = [v for v in indice["por_fecha"].get(
        fecha.isoformat(), []) if v["tipo_tren"] == LINEA]

    elegida_info = None
    viaje_elegido = None
    elegida_no_circula = False
    if expedicion_param:
        solicitado = str(expedicion_param)
        base = _viaje_por_trip_id(solicitado, fecha.isoformat()) \
            or _viaje_por_trip_id(solicitado)
        if base is not None and base["tipo_tren"] != LINEA:
            base = None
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
                return (v.get("direccion"), v["paradas"][0][2],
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
        actualizaciones, _estado_rt, feed_al, _estado_al = \
            _actualizaciones_y_alertas(ahora)
        alertas_linea = _alertas_de_feed(feed_al)

    sentidos = []
    for direccion in (0, 1):
        expediciones = sorted(
            (v for v in viajes_fecha
             if v.get("direccion") == direccion),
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
                     if v["tipo_tren"] == LINEA
                     and v.get("direccion") == direccion),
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
                and viaje_elegido.get("direccion") == direccion:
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

        orden_estaciones = datos["estaciones_c1"] \
            if direccion == 0 else list(
                reversed(datos["estaciones_c1"]))
        horas_mostrada = {}
        if mostrada is not None and not elegida_no_circula:
            for estacion_id, llegada_seg, salida_seg in \
                    mostrada["paradas"]:
                segundos = salida_seg if salida_seg is not None \
                    else llegada_seg
                horas_mostrada[estacion_id] = segundos
        actualizacion_mostrada = actualizaciones.get(
            _clave_viaje(mostrada), {}) \
            if mostrada is not None else {}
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


def linea_payload(tipo=LINEA):
    """Línea/tipo de tren con la forma de /api/v2/lineas/buscar."""
    datos, _ = _cargar()
    if tipo not in TIPOS_TREN:
        tipo = LINEA
    paradas = sum(1 for e in datos["estaciones"]
                  if tipo in (e.get("tipos") or []))
    return {
        "route_id": "70T0001C1" if tipo == LINEA else "RENFE-" + tipo,
        "short_name": tipo,
        "long_name": NOMBRES_TIPO.get(tipo, NOMBRE_LARGO),
        "color": COLORES_TIPO.get(tipo, COLOR),
        "concesion": CONCESION,
        "operador": OPERADORES_TIPO.get(tipo, "Renfe"),
        "modo": "tren",
        "tipo_tren": tipo,
        "necesita_reserva": bool(NECESITA_RESERVA.get(tipo)),
        "aviso_billete": AVISOS_BILLETE.get(tipo),
        "a_demanda": False,
        "telefono_reserva": "",
        "nota_reserva": "",
        "paradas_a_demanda": [],
        "a_demanda_paradas": [],
        "a_demanda_paradas_sentido": {},
        "a_demanda_expediciones": [],
        "paradas": paradas,
        "atribucion": ATRIBUCION,
    }


def lineas_payload():
    """Los 4 tipos de tren en Aragón: C1, Regional, Avant, AVE."""
    return [linea_payload(tipo) for tipo in TIPOS_TREN]


def recorrido_tipo(tipo, fecha_texto=None, expedicion_param=None,
                   ahora=None):
    """Expediciones de un tipo (Regional/Avant/AVE) en una fecha.

    No es una línea con dos sentidos: es una red de relaciones.
    Se devuelve un sentido con las estaciones que ese tipo sirve
    en Aragón y las expediciones del día (cada una tocable por su
    detalle, solo con paradas aragonesas), en la forma de
    recorrido que la app ya conoce. La C1 va por ``recorrido``.
    """
    if tipo == LINEA:
        return recorrido(fecha_texto, expedicion_param, ahora)
    if tipo not in TIPOS_TREN:
        return 404, {"error": "Línea no encontrada",
                     "atribucion": ATRIBUCION}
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
                        "horarios de trenes en Aragón. "
                        + vig["texto"])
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
    viajes_fecha = [v for v in indice["por_fecha"].get(
        fecha.isoformat(), []) if v["tipo_tren"] == tipo]
    # Una expedición por tren físico y hora de salida en Aragón:
    # las relaciones que se solapan con el mismo número y hora no
    # se repiten en la lista.
    unicas = {}
    for viaje in viajes_fecha:
        clave = (viaje.get("numero_tren"),
                 viaje["paradas"][0][2], viaje["origen"])
        previa = unicas.get(clave)
        if previa is None or len(viaje["paradas"]) \
                > len(previa["paradas"]):
            unicas[clave] = viaje
    viajes_fecha = sorted(
        unicas.values(),
        key=lambda v: (v["paradas"][0][2] or 0,
                       v.get("numero_tren") or ""))
    elegida = None
    elegida_info = None
    if expedicion_param:
        solicitado = str(expedicion_param)
        elegida = _viaje_por_trip_id(solicitado, fecha.isoformat())
        if elegida is None or elegida["tipo_tren"] != tipo:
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
        elegida_info = {
            "trip_id_solicitado": solicitado,
            "trip_id": elegida["trip_id"],
            "encontrada": True,
            "circula_en_fecha": True,
            "resuelta_por_hora": False,
        }
    es_hoy = fecha == hoy
    en_curso = None
    futura = None
    for viaje in viajes_fecha:
        salida = _instante(fecha, viaje["paradas"][0][2]
                           if viaje["paradas"][0][2] is not None
                           else viaje["paradas"][0][1])
        llegada = _instante(fecha, viaje["paradas"][-1][1]
                            if viaje["paradas"][-1][1] is not None
                            else viaje["paradas"][-1][2])
        if es_hoy and salida <= ahora <= llegada \
                and en_curso is None:
            en_curso = viaje
        if (not es_hoy or salida >= ahora) and futura is None:
            futura = viaje
    mostrada = elegida or en_curso or futura
    estado_mostrada = ("elegida" if elegida is not None
                       else "en_curso" if en_curso is not None
                       else "proxima" if es_hoy else "primera_del_dia")

    def _estado(viaje):
        if viaje is en_curso:
            return "en_curso"
        if viaje is futura:
            return "proxima" if es_hoy else "programada"
        if es_hoy:
            llegada = _instante(
                fecha, viaje["paradas"][-1][1]
                if viaje["paradas"][-1][1] is not None
                else viaje["paradas"][-1][2])
            if llegada < ahora:
                return "terminada"
        return "programada"

    horas_mostrada = {}
    if mostrada is not None:
        for estacion_id, llegada_seg, salida_seg in \
                mostrada["paradas"]:
            horas_mostrada[estacion_id] = (
                salida_seg if salida_seg is not None else llegada_seg)
    paradas = []
    for est in datos["estaciones"]:
        if tipo not in (est.get("tipos") or []):
            continue
        segundos = horas_mostrada.get(est["id"])
        hora = _hora_texto(segundos)
        instante = _instante(fecha, segundos) \
            if segundos is not None else None
        paradas.append({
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
            "motivo_sin_hora": (None if hora is not None
                                else "no_para_en_esta_expedicion"
                                if mostrada is not None
                                else "sin_servicio_en_la_fecha"),
            "para_en_expedicion": segundos is not None,
            "dia_siguiente": bool(
                instante is not None and instante.date() > fecha),
            "modo": "tren",
            "tipo_tren": tipo,
        })
    servicio = bool(viajes_fecha)
    terminado_hoy = bool(es_hoy and servicio and en_curso is None
                         and futura is None)
    sentido = {
        "direccion": 0,
        "destino": "Aragón",
        "origen": "Aragón",
        "paradas": paradas,
        "tramos_a_demanda": [],
        "trazado": [],
        "shape_id": None,
        "expediciones": [
            _payload_expedicion(
                v, fecha, _estado(v),
                es_elegida=(elegida is not None
                            and v["trip_id"] == elegida["trip_id"]),
                es_mostrada=(mostrada is not None
                             and v["trip_id"] == mostrada["trip_id"]))
            for v in viajes_fecha],
        "expedicion_mostrada": (
            _payload_expedicion(mostrada, fecha, estado_mostrada,
                                es_elegida=elegida is not None,
                                es_mostrada=True)
            if mostrada is not None else None),
        "expedicion_en_curso": (
            _payload_expedicion(en_curso, fecha, "en_curso")
            if en_curso is not None else None),
        "proxima_expedicion": (
            _payload_expedicion(futura, fecha, "proxima")
            if futura is not None else None),
        "servicio_en_fecha": servicio,
        "terminado_hoy": terminado_hoy,
        "proxima_fecha_servicio": None,
        "expedicion_mostrada_a_demanda": False,
        "proxima_expedicion_a_demanda": False,
        "modo": "tren",
        "tipo_tren": tipo,
    }
    return 200, {
        "modo": "tren",
        "concesion": CONCESION,
        "linea": tipo,
        "tipo_tren": tipo,
        "long_name": NOMBRES_TIPO.get(tipo, tipo),
        "operador": OPERADORES_TIPO.get(tipo, "Renfe"),
        "color": COLORES_TIPO.get(tipo, COLOR),
        "necesita_reserva": bool(NECESITA_RESERVA.get(tipo)),
        "aviso_billete": AVISOS_BILLETE.get(tipo),
        "a_demanda": False,
        "telefono_reserva": "",
        "nota_reserva": "",
        "paradas_a_demanda": [],
        "a_demanda_expediciones": [],
        "fecha": fecha.isoformat(),
        "servicio_hoy": servicio,
        "servicio_en_fecha": servicio,
        "terminado": terminado_hoy,
        "servicio_terminado_hoy": terminado_hoy,
        "estado_servicio": ("terminado_hoy" if terminado_hoy
                            else "con_servicio" if servicio
                            else "sin_servicio_en_fecha"),
        "mensaje": (None if servicio else
                    "Sin trenes " + tipo + " en Aragón en esta "
                    "fecha. " + vig["texto"]),
        "dias_circulacion": {
            "texto": "hasta el " + _fecha_larga(vig["hasta"])
            if vig["hasta"] else "sin horarios disponibles",
            "categorias": ["dias_concretos"],
            "servicio_desde": vig["desde"],
            "servicio_hasta": vig["hasta"],
        },
        "servicio_desde": vig["desde"],
        "servicio_hasta": vig["hasta"],
        "vigencia_concesion": vig,
        "proxima_expedicion": sentido["proxima_expedicion"],
        "proxima_fecha_servicio": None,
        "proxima_fecha_disponible": None,
        "expedicion_elegida": elegida_info,
        "vigencia": vig,
        "vigencia_caducada": vig["caducada"],
        "vigencia_gtfs_hasta": vig["hasta"],
        "sentidos": [sentido],
        "alertas": [],
        "atribucion": ATRIBUCION,
    }


def mapa_payload():
    """Mapa de trenes en Aragón: /api/v2/concesiones/RENFE/mapa."""
    datos, _ = _cargar()
    rutas = []
    for tipo in TIPOS_TREN:
        linea = linea_payload(tipo)
        rutas.append({
            "route_id": linea["route_id"],
            "short_name": tipo,
            "long_name": linea["long_name"],
            "color": linea["color"],
            "a_demanda": False,
            "telefono_reserva": "",
            "nota_reserva": "",
            "paradas_a_demanda": [],
            "a_demanda_paradas": [],
            "a_demanda_paradas_sentido": {},
            "a_demanda_expediciones": [],
            "modo": "tren",
            "tipo_tren": tipo,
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
bp_trenes = Blueprint("api_v2_trenes", __name__,
                      url_prefix="/api/v2/trenes")


def _respuesta(payload, codigo=200):
    respuesta = jsonify(payload)
    respuesta.headers["Cache-Control"] = "no-store"
    return respuesta, codigo


@bp_cercanias.route("/estaciones", methods=["GET"])
def get_estaciones():
    """Las 6 estaciones C1 (compatibilidad), con vigencia.

    Las 83 estaciones aragonesas van en /api/v2/trenes/estaciones;
    aquí se mantiene el contrato C1 que ya consume la app y se
    añade el total aragonés para que no parezca que solo hay 6.
    """
    hoy = datetime.now(config.ZONA_HORARIA).date()
    return _respuesta({
        "estaciones": estaciones_c1_payload(),
        "linea": LINEA,
        "tipos_tren": list(TIPOS_TREN),
        "total_aragon": len(estaciones_payload()),
        "concesion": CONCESION,
        "modo": "tren",
        "vigencia": vigencia_cercanias(),
        "vigencia_trenes": _vigencia_payload(hoy),
        "vigencia_ld": vigencia_ld(),
        "atribucion": ATRIBUCION,
    })


@bp_trenes.route("/estaciones", methods=["GET"])
def get_estaciones_trenes():
    """Las 83 estaciones de tren en Aragón, con sus tipos."""
    hoy = datetime.now(config.ZONA_HORARIA).date()
    return _respuesta({
        "estaciones": estaciones_payload(),
        "tipos_tren": list(TIPOS_TREN),
        "lineas": lineas_payload(),
        "concesion": CONCESION,
        "modo": "tren",
        "vigencia": _vigencia_payload(hoy),
        "vigencia_cercanias": vigencia_cercanias(),
        "vigencia_ld": vigencia_ld(),
        "cruce_cercanias": cruce_cercanias(),
        "atribucion": ATRIBUCION,
    })


@bp_cercanias.route("/estaciones/<estacion_id>/salidas", methods=["GET"])
@bp_trenes.route("/estaciones/<estacion_id>/salidas", methods=["GET"])
def get_salidas_estacion(estacion_id):
    """Salidas de tren de una estación (?fecha=YYYY-MM-DD).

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
@bp_trenes.route("/viaje/<trip_id>", methods=["GET"])
def get_viaje(trip_id):
    """Detalle de una expedición (?fecha=YYYY-MM-DD)."""
    codigo, payload = detalle_viaje(
        trip_id, request.args.get("fecha"))
    return _respuesta(payload, codigo)


@bp_cercanias.route("/vehiculos", methods=["GET"])
@bp_trenes.route("/vehiculos", methods=["GET"])
def get_vehiculos():
    """Trenes en vivo en Aragón; vacío honesto sin feed."""
    lista, estado, mensaje = vehiculos()
    return _respuesta({
        "vehiculos": lista,
        "total": len(lista),
        "modo": "tren",
        "linea": None,
        "tipos_tren": list(TIPOS_TREN),
        "concesion": CONCESION,
        "tiempo_real_disponible": bool(estado["disponible"]),
        "actualizado": estado.get("actualizado"),
        "estado_feed": estado,
        "mensaje": mensaje,
        "atribucion": ATRIBUCION,
    })


@bp_cercanias.route("/alertas", methods=["GET"])
@bp_trenes.route("/alertas", methods=["GET"])
def get_alertas():
    """Alertas de tren en Aragón (?estacion=70800)."""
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
        mensaje = ("Sin alertas de trenes en Aragón en el feed "
                   "de Renfe ahora mismo.")
    else:
        mensaje = None
    return _respuesta({
        "alertas": lista,
        "total": len(lista),
        "estacion": ("renfe:" + estacion_id if estacion_id else None),
        "modo": "tren",
        "linea": None,
        "tipos_tren": list(TIPOS_TREN),
        "concesion": CONCESION,
        "tiempo_real_disponible": bool(estado["disponible"]),
        "actualizado": estado.get("actualizado"),
        "estado_feed": estado,
        "mensaje": mensaje,
        "atribucion": ATRIBUCION,
    })


@bp_cercanias.route("/puntualidad", methods=["GET"])
@bp_trenes.route("/puntualidad", methods=["GET"])
def get_puntualidad_trenes():
    """Datos: puntualidad C1 y Regional con muestra real."""
    return _respuesta(puntualidad_trenes())
