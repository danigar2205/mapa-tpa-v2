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



# Acceso básico al listado privado de Avanza. En Render se pueden sustituir
# estos valores mediante variables de entorno sin cambiar el código.
AVANZA_LOGIN_USER = os.environ.get("AVANZA_LOGIN_USER", "user").strip() or "user"


AVANZA_LOGIN_PASSWORD = os.environ.get("AVANZA_LOGIN_PASSWORD", "busero").strip() or "busero"


# Las credenciales publicadas como acceso inicial siguen siendo válidas aunque
# Render tenga configurada una pareja antigua en sus variables de entorno.
AVANZA_LOGIN_CREDENCIALES_INICIALES = ("user", "busero")


ZONA_HORARIA = ZoneInfo('Europe/Madrid')


# Solo GMV: las URLs de Sintram dejaron de ser un feed (comprobado
# el 2026-12-13: responden 301 a la portada de www.ctaz.es, 313 KB
# de HTML). Descargar esa portada en cada familia y cada tick
# saturaba la CPU gratuita de Render y la v2 dejó de localizar
# autobuses que la v1 sí veía. Si Sintram vuelve a publicar GTFS-RT,
# basta reañadir sus URLs aquí.
VEHICLES_ENDPOINTS = [
    "https://tpaits.gmv.com/gtfsrtapi/api/vehiclepositions",
]


TRIPUPDATES_ENDPOINTS = [
    "https://tpaits.gmv.com/gtfsrtapi/api/tripupdates/",
]


# Un único feed GTFS-RT (GMV) para toda la red: hoy solo publica
# vehículos de la T05, pero cada entidad se identifica contra los
# datasets de las 15 concesiones (app/gtfsrt/identidad.py), así que
# si GMV añade otra concesión sale automáticamente sin tocar
# código ni descargar nada más: es el mismo feed, una sola vez.
FUENTES_GTFSRT = {
    "vehiclepositions": VEHICLES_ENDPOINTS,
    "tripupdates": TRIPUPDATES_ENDPOINTS,
}

# Compatibilidad: las mismas fuentes para cualquier concesión.
# OJO: no iterar esto para descargar (serían 15 descargas del mismo
# feed); quien sondea usa FUENTES_GTFSRT una sola vez.
FUENTES_GTFSRT_POR_CONCESION = {
    codigo: FUENTES_GTFSRT
    for codigo in (
        "T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08",
        "T09", "T10", "T11", "T12", "T13", "T14", "T15")
}


def fuentes_gtfsrt(concesion=None):
    """Fuentes del feed único; {} si la concesión no existe."""
    if concesion is None:
        return FUENTES_GTFSRT
    return FUENTES_GTFSRT_POR_CONCESION.get(
        str(concesion or "").upper(), {})


# T05-01: Fraga
PARADAS_FRAGA_A_ZARAGOZA = [
    "Fraga. Estación", "Candasnos. C/Zaragoza Nº83", "Peñalba",
    "Bujaraloz. Rte español (original)", "Venta de Santa Lucía",
    "Pina de Ebro. Plaza de España", "Osera de Ebro. C/ San Martín S/N",
    "Villafranca de Ebro. Avenida Zaragoza Nº 1", "Condado (El)",
    "Nuez de Ebro. Avenida Zaragoza, 1", "Alfajarín. Avenida Europa 127",
    "La Puebla Alfindén", "Lugarico de Cerdán", "Zaragoza. Estación Intermodal"
]


PARADAS_ZARAGOZA_A_FRAGA = [
    "Zaragoza. Estación Intermodal", "Lugarico de Cerdán", "La Puebla Alfindén",
    "Alfajarín. Avenida Europa 127", "Nuez de Ebro. Avenida Zaragoza, 1",
    "Condado (El)", "Villafranca de Ebro. Avenida Zaragoza Nº 1",
    "Osera de Ebro. C/ San Martín S/N", "Pina de Ebro. Plaza de España",
    "Venta de Santa Lucía", "Bujaraloz. Rte español (original)", "Peñalba",
    "Candasnos. C/Zaragoza Nº83", "Fraga. Estación"
]


# T05-20: Castejón de Monegros
PARADAS_CASTEJON_A_ZARAGOZA = [
    "Castejón de Monegros", "La Almolda. C/ San Antonio", "Bujaraloz. Rte español",
    "Venta de Santa Lucía", "Pina de Ebro. Plaza de España", "Osera de Ebro. C/ San Martín S/N",
    "Villafranca de Ebro. Avenida Zaragoza Nº 1", "Condado (El)", "Nuez de Ebro. Avenida Zaragoza, 1",
    "Alfajarín. Avenida Europa 127", "La Puebla Alfindén", "Lugarico de Cerdán",
    "Zaragoza. Av. De Cataluña N.º 159", "Zaragoza. Av. Salvador Allende N.º 107",
    "Zaragoza. Plaza Europa", "Zaragoza. Estación Intermodal"
]


PARADAS_ZARAGOZA_A_CASTEJON = [
    "Zaragoza. Estación Intermodal", "Zaragoza. Av. Pablo Gargallo / Plaza Europa",
    "Zaragoza. Av. Salvador Allende / San Juan De La Peña",
    "Zaragoza. Av. De Cataluña N.º 188",
    "Lugarico de Cerdán", "La Puebla Alfindén", "Alfajarín. Avenida Europa 127",
    "Nuez de Ebro. Avenida Zaragoza, 1", "Condado (El)", "Villafranca de Ebro. Avenida Zaragoza Nº 1",
    "Osera de Ebro. C/ San Martín S/N", "Pina de Ebro. Plaza de España",
    "Venta de Santa Lucía", "Bujaraloz. Rte español", "La Almolda. C/ San Antonio",
    "Castejón de Monegros"
]


# --- DICCIONARIO ESTRUCTURADO DE CONCESIONES ---
CONCESIONES = {
    "T05": {
        "d3efc296-1916-41c3-90c2-166ff0e8e4fb": {
            "nombre": "Zaragoza - Fraga",
            "dir_0": {"destino": "Zaragoza", "paradas": PARADAS_FRAGA_A_ZARAGOZA},
            "dir_1": {"destino": "Fraga", "paradas": PARADAS_ZARAGOZA_A_FRAGA}
        },
        "61b2122d-39cc-44e6-89f0-3057b6528c54": {
            "nombre": "Castejón de Monegros - Zaragoza",
            "dir_0": {"destino": "Zaragoza", "paradas": PARADAS_CASTEJON_A_ZARAGOZA},
            "dir_1": {"destino": "Castejón de Monegros", "paradas": PARADAS_ZARAGOZA_A_CASTEJON}
        }
    }
    # Para añadir T01, T02, etc., basta con agregar sus claves aquí
}


TRADUCCION_OCUPACION = {
    'EMPTY': ('Vacío', 'green'),
    'MANY_SEATS_AVAILABLE': ('Asientos libres', 'green'),
    'FEW_SEATS_AVAILABLE': ('Pocos asientos', 'yellow'),
    'STANDING_ROOM_ONLY': ('Solo de pie', 'orange'),
    'CRUSHED_STANDING_ROOM_ONLY': ('Espacio muy reducido', 'red'),
    'FULL': ('Lleno', 'red'),
    'NOT_ACCEPTING_PASSENGERS': ('No admite pasajeros', 'red'),
    'NO_DATA_AVAILABLE': ('Sin datos', 'gray'),
    'NOT_BOARDABLE': ('No admite viajeros', 'gray')
}


BUZON_VENTANA_SEGUNDOS = 24 * 60 * 60


BUZON_MAX_DISPOSITIVO = 2


BUZON_MAX_IP = 5


BUZON_COOKIE_DISPOSITIVO = "mapatpa_buzon_id"


# Moderación básica del buzón. Se aplica en el servidor antes de contactar
# con Resend o SMTP, por lo que no depende de la validación del navegador.
PALABRAS_OFENSIVAS_BUZON = frozenset({
    "gilipollas", "imbecil", "idiota", "estupido", "estupida",
    "subnormal", "retrasado", "retrasada", "cabrón", "cabron",
    "cabrona", "capullo", "capulla", "puto", "puta", "mierda",
    "joder", "zorra", "maricon", "maricona", "soplapollas",
    "mamón", "mamon", "pendejo", "pelotudo", "boludo", "hdp",
    "hijoputa", "fuck", "fucking", "shit", "bitch", "asshole",
    "bastard", "bastarda", "moron", "idiot", "dumbass", "cunt",
    "motherfucker",
})


FRASES_OFENSIVAS_BUZON = (
    "hijo de puta",
    "hija de puta",
    "vete a la mierda",
    "vete a tomar por culo",
    "que te jodan",
    "que os jodan",
    "me cago en ti",
    "te voy a matar",
    "os voy a matar",
    "voy a matarte",
    "voy a mataros",
    "te voy a partir la cara",
    "os voy a partir la cara",
    "te voy a reventar",
    "os voy a reventar",
    "ojala te mueras",
    "ojala os murais",
)


_ABREVIATURAS_VIA = {
    "av", "avda", "avd", "c", "c/", "calle", "pl", "plaza", "pº", "paseo",
    "ronda", "camino", "ctra", "travesia", "travesía", "poligono",
    "polígono",
}


AVANZA_URBANOS_ENDPOINT = (
    "https://gps.avanzabus.com/index.php/zaragoza/fRefrescaEmpresaExternos"
)


AVANZA_HTTP_USER_AGENT = "MapaTPA/1.1 (+https://github.com/danigar2205/mapa-tpa)"


AVANZA_LINEAS_URL = "https://zaragoza.avanzagrupo.com/lineas-y-horarios/"


AVANZA_AJAX_URL = "https://zaragoza.avanzagrupo.com/wp-admin/admin-ajax.php"


AVANZA_URBANOS_TTL = 360


# Incrementar cuando cambie el significado de los datos de un barrido.
# La caché anterior se considera histórica y no se mezcla con el siguiente ciclo.
AVANZA_SCAN_VERSION = 10


# Incrementar cuando cambie la forma de descubrir recorridos/paradas de Avanza.
# La caché antigua puede omitir líneas aunque el GPS se haya actualizado.
AVANZA_CATALOGO_VERSION = 2


AVANZA_CATALOGO_POSTES_TTL = 21600


AVANZA_PAUSA_RECORRIDOS = 0.0


AVANZA_PAUSA_POSTES = 0.0


# La consulta de recorridos va separada para reservar capacidad al GPS de paradas.
AVANZA_CONCURRENCIA_RECORRIDOS = 12


# El GPS se consulta poste a poste. Evitamos acumular conexiones abiertas cuando la fuente tarda.
AVANZA_CONCURRENCIA_GPS = 8


AVANZA_GPS_TIMEOUT_CONNECT = 4.0


AVANZA_GPS_TIMEOUT_READ = 8.0


# Ritmo máximo moderado: permite terminar antes el barrido completo de la red
# sin lanzar ráfagas ilimitadas contra el GPS de Avanza.
AVANZA_GPS_PETICIONES_POR_SEGUNDO = 4.0


AVANZA_GPS_REINTENTOS_FINALES = 2


AVANZA_GPS_REFRESCOS_POR_LOTE = 1


AVANZA_GPS_SEGUIMIENTO_LOTE = 14


AVANZA_GPS_SEGUIMIENTO_NOVEDADES = 8


AVANZA_GPS_SEGUIMIENTO_INTERVALO = 6.0


AVANZA_GPS_BUS_ANTIGUEDAD_MAX = 600.0


try:
    AVANZA_URBANOS_TTL = max(120, int(os.environ.get("AVANZA_URBANOS_TTL", AVANZA_URBANOS_TTL)))
except (TypeError, ValueError):
    pass


try:
    AVANZA_PAUSA_RECORRIDOS = max(0.0, float(os.environ.get("AVANZA_PAUSA_RECORRIDOS", AVANZA_PAUSA_RECORRIDOS)))
    AVANZA_PAUSA_POSTES = max(0.0, float(os.environ.get("AVANZA_PAUSA_POSTES", AVANZA_PAUSA_POSTES)))
    AVANZA_CONCURRENCIA_RECORRIDOS = min(16, max(1, int(os.environ.get("AVANZA_CONCURRENCIA_RECORRIDOS", AVANZA_CONCURRENCIA_RECORRIDOS))))
    AVANZA_CONCURRENCIA_GPS = min(8, max(1, int(os.environ.get("AVANZA_CONCURRENCIA_GPS", AVANZA_CONCURRENCIA_GPS))))
    AVANZA_GPS_PETICIONES_POR_SEGUNDO = min(4.0, max(1.0, float(os.environ.get("AVANZA_GPS_PETICIONES_POR_SEGUNDO", AVANZA_GPS_PETICIONES_POR_SEGUNDO))))
    AVANZA_GPS_REINTENTOS_FINALES = min(3, max(1, int(os.environ.get("AVANZA_GPS_REINTENTOS_FINALES", AVANZA_GPS_REINTENTOS_FINALES))))
except (TypeError, ValueError):
    pass


try:
    AVANZA_GPS_TIMEOUT_CONNECT = max(1.0, min(10.0, float(os.environ.get("AVANZA_GPS_TIMEOUT_CONNECT", AVANZA_GPS_TIMEOUT_CONNECT))))
    AVANZA_GPS_TIMEOUT_READ = max(1.0, min(10.0, float(os.environ.get("AVANZA_GPS_TIMEOUT_READ", AVANZA_GPS_TIMEOUT_READ))))
except (TypeError, ValueError):
    pass


AVANZA_SHARED_STATE_PATH = os.environ.get(
    "AVANZA_SHARED_STATE_PATH",
    "/tmp/mapa-tpa-avanza-state.json",
)


AVANZA_SHARED_LOCK_PATH = os.environ.get(
    "AVANZA_SHARED_LOCK_PATH",
    "/tmp/mapa-tpa-avanza-scan.lock",
)


AVANZA_SHARED_STATE_DATA_PATH = os.environ.get(
    "AVANZA_SHARED_STATE_DATA_PATH", AVANZA_SHARED_STATE_PATH + ".state"
)


AVANZA_SHARED_CACHE_DATA_PATH = os.environ.get(
    "AVANZA_SHARED_CACHE_DATA_PATH", AVANZA_SHARED_STATE_PATH + ".cache"
)


AVANZA_SHARED_CATALOG_DATA_PATH = os.environ.get(
    "AVANZA_SHARED_CATALOG_DATA_PATH", AVANZA_SHARED_STATE_PATH + ".catalogo"
)


AVANZA_REDIS_URL = (
    os.environ.get("AVANZA_REDIS_URL", "").strip()
    or os.environ.get("REDIS_URL", "").strip()
)


AVANZA_REDIS_STATE_KEY = os.environ.get(
    "AVANZA_REDIS_STATE_KEY", "mapa-tpa:avanza:shared-state"
)


AVANZA_REDIS_STATE_DATA_KEY = os.environ.get(
    "AVANZA_REDIS_STATE_DATA_KEY", AVANZA_REDIS_STATE_KEY + ":state"
)


AVANZA_REDIS_CACHE_DATA_KEY = os.environ.get(
    "AVANZA_REDIS_CACHE_DATA_KEY", AVANZA_REDIS_STATE_KEY + ":cache"
)


AVANZA_REDIS_CATALOG_DATA_KEY = os.environ.get(
    "AVANZA_REDIS_CATALOG_DATA_KEY", AVANZA_REDIS_STATE_KEY + ":catalogo"
)


AVANZA_REDIS_LOCK_KEY = os.environ.get(
    "AVANZA_REDIS_LOCK_KEY", "mapa-tpa:avanza:scan-lock"
)


AVANZA_REDIS_LOCK_TTL = 60


# Registro en vivo (GTFS-RT): dónde guarda los pasos observados.
# Reutiliza el mismo Redis que Avanza (instancia gratuita
# «mapa-tpa-avanza» en Render, plan free): en la v1 esa URL llega por
# AVANZA_REDIS_URL; en la v2 hay que configurar la misma variable en
# el servicio mapa-tpa-v2 (ver render.yaml). Sin URL, el registro
# sigue funcionando solo con el fichero local (que se pierde al
# reiniciarse la instancia gratuita de Render).
REGISTRO_VIVO_REDIS_URL = (
    os.environ.get("REGISTRO_VIVO_REDIS_URL", "").strip()
    or AVANZA_REDIS_URL
)


# Clave propia del registro en Redis (prefijo mapa-tpa:), distinta de
# las de Avanza, para no mezclar sus datos.
REGISTRO_VIVO_REDIS_KEY = os.environ.get(
    "REGISTRO_VIVO_REDIS_KEY", "mapa-tpa:registro-vivo"
)
