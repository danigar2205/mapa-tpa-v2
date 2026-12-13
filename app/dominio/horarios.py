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

# --- Cachés de rendimiento (2026-12-13) -------------------------------
# En Render gratuito la CPU es compartida y muy limitada: una sola
# petición de recorrido T01 hacía ~4.455 strptime (servicio_activo
# parseaba start/end_date en cada llamada y fechas_activas lo llama
# día a día) más escaneos lineales de excepciones. Los datasets son
# estáticos por despliegue, así que se cachea por identidad del
# horario con huella (tamaños) y referencias vivas acotadas para que
# un id reutilizado nunca devuelva datos de otro horario.
import copy as _copy
import functools as _functools
import threading as _threading

_BLOQUEO_CACHES_HORARIOS = _threading.Lock()
_CACHE_HORARIO = {}   # id(horario) -> (horario, huella, datos)
_CACHE_RESUMEN_DIAS = {}  # (id(horario), ids) -> (horario, resumen)


@_functools.lru_cache(maxsize=4096)
def _parse_fecha_gtfs(texto):
    """date de 'YYYYMMDD' o None; cacheado (pocas fechas distintas)."""
    try:
        return datetime.strptime(str(texto), "%Y%m%d").date()
    except (TypeError, ValueError):
        return None


def _datos_horario(horario):
    """Índices derivados de un horario, calculados una sola vez:
    excepciones por (service_id, fecha), ventana de vigencia y
    vigencia máxima. La huella detecta horarios de test mutados."""
    horario = horario or {}
    huella = (len(horario.get("exceptions", [])),
              len(horario.get("services", {})))
    clave = id(horario)
    with _BLOQUEO_CACHES_HORARIOS:
        entrada = _CACHE_HORARIO.get(clave)
        if entrada and entrada[0] is horario and entrada[1] == huella:
            return entrada[2]
    excepciones = {}
    fechas_excepciones = []
    for excepcion in horario.get("exceptions", []):
        # Primera coincidencia, igual que el escaneo original.
        excepciones.setdefault(
            (excepcion.get("service_id"), excepcion.get("date")),
            str(excepcion.get("exception_type")))
        fecha = _parse_fecha_gtfs(excepcion.get("date", ""))
        if fecha:
            fechas_excepciones.append(fecha)
    inicios, fines = [], []
    for servicio in horario.get("services", {}).values():
        inicio = _parse_fecha_gtfs(servicio.get("start_date", ""))
        fin = _parse_fecha_gtfs(servicio.get("end_date", ""))
        if inicio:
            inicios.append(inicio)
        if fin:
            fines.append(fin)
    hasta = max(fines + fechas_excepciones) if (fines or fechas_excepciones) else None
    desde = min(inicios + fechas_excepciones) if (inicios or fechas_excepciones) else None
    datos = {
        "excepciones": excepciones,
        "ventana": (desde, hasta) if (desde and hasta) else (None, hasta),
        "vigencia": hasta,
    }
    with _BLOQUEO_CACHES_HORARIOS:
        if len(_CACHE_HORARIO) >= 64:
            _CACHE_HORARIO.clear()
        _CACHE_HORARIO[clave] = (horario, huella, datos)
    return datos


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

    Auditoría 2026-12-13: también se recortan los detalles que el
    nombre trae sin punto separador, porque si no la «localidad» era
    el nombre entero y rompía buscador y la regla de Zaragoza
    ciudad: «Zaragoza Vía Ibérica (Hospital Militar)» -> «Zaragoza»,
    «Belchite C/Mayor 78» -> «Belchite», «Cella (Plaza Celfa)» ->
    «Cella», «Ontinar de Salz (vuelta)» -> «Ontinar de Salz»,
    «Sesa A-131» -> «Sesa», «La Muela R.2 - Gasolinera» ->
    «La Muela», «Estación Mora de Rubielos» -> «Mora de Rubielos».
    Un punto pegado a un dígito («R.2», «P.km») no separa localidad.
    """
    texto = " ".join(str(nombre_parada or "").split())
    if not texto:
        return None
    if texto.casefold().startswith("c/"):
        return None
    primer_token = texto.split(None, 1)[0].casefold().rstrip(".")
    if primer_token in _PREFIJOS_TIPO_VIA:
        return None
    # «Localidad. Detalle»: el punto separa solo si va seguido de
    # espacio o cierra el nombre («Daroca.»).
    corte = re.search(r"\.(?:\s|$)", texto)
    localidad = texto[:corte.start()] if corte else texto
    for separador in (" - ", ", ", " (", " C/", " Centro de salud",
                      " Centro salud", " Vía ", " Avenida ",
                      " Calle "):
        if separador in localidad:
            localidad = localidad.split(separador, 1)[0]
    # Código de carretera o de sector al final («Sesa A-131»,
    # «Hostal de Ipiés N-330», «La Muela R.2»).
    localidad = re.sub(
        r"\s+(?:[A-Z]{1,3}-?\d[\w.+-]*|R\.\d+)$", "", localidad)
    # «Estación Mora de Rubielos»: la localidad va tras «Estación»
    # (pero «Estación (La)» es un pueblo y ya quedó «Estación»).
    if localidad.casefold().startswith("estación "):
        resto = localidad.split(None, 1)[1].strip()
        if len(resto.split()) >= 2:
            localidad = resto
    localidad = localidad.strip(" .,-")
    return localidad or None


def desenvolver_segundos_viaje(segundos_lista):
    """Segundos absolutos de un viaje que cruza la medianoche.

    Algunos PDF escriben la llegada de madrugada como 00:03/01:00 en
    vez de 24:03/25:00 (T11-05: Zaragoza 22:45 -> Teruel 01:00): en
    crudo la hora «retrocede» casi un día y el planificador descartaba
    el tramo (llegada < salida) y las salidas enseñaban las 00:03
    como primera salida del día. Si una hora cae más de 6 h respecto
    a la anterior del mismo viaje, es del día siguiente (+24 h). Las
    erratas pequeñas del PDF (p. ej. 06:25 -> 06:10 en la T02-66) no
    se tocan: se conservan tal cual están impresas.
    """
    resultado = []
    desplazamiento = 0
    anterior = None
    for segundos in segundos_lista:
        if segundos is None:
            resultado.append(None)
            continue
        valor = int(segundos) + desplazamiento
        if anterior is not None and valor < anterior - 6 * 3600:
            desplazamiento += 86400
            valor += 86400
        resultado.append(valor)
        anterior = valor
    return resultado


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
    excepcion = _datos_horario(horario)["excepciones"].get(
        (service_id, fecha_gtfs))
    if excepcion is not None:
        return excepcion == "1"

    servicio = horario.get("services", {}).get(service_id)
    if not servicio:
        return False

    inicio = _parse_fecha_gtfs(servicio.get("start_date", ""))
    fin = _parse_fecha_gtfs(servicio.get("end_date", ""))
    if inicio is None or fin is None:
        return False
    if not inicio <= fecha <= fin:
        return False

    campos_dias = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    return str(servicio.get(campos_dias[fecha.weekday()], "0")) == "1"


def obtener_vigencia_gtfs(horario):
    """Devuelve la última fecha cubierta por los calendarios y excepciones GTFS."""
    return _datos_horario(horario)["vigencia"]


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
        inicio = _parse_fecha_gtfs(servicio.get("start_date", ""))
        fin = _parse_fecha_gtfs(servicio.get("end_date", ""))
        servicios_preparados[service_id] = (
            (servicio, inicio, fin)
            if inicio is not None and fin is not None else None)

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


_NOMBRES_DIA = (
    "lunes", "martes", "miércoles", "jueves", "viernes",
    "sábado", "domingo",
)
_NOMBRES_DIA_PLURAL = (
    "lunes", "martes", "miércoles", "jueves", "viernes",
    "sábados", "domingos",
)
_NOMBRES_MES = (
    "enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
    "agosto", "septiembre", "octubre", "noviembre", "diciembre",
)


def fecha_larga(fecha):
    """«14 de diciembre de 2026» (para textos al usuario, sin jerga)."""
    if fecha is None:
        return ""
    return "%d de %s de %d" % (
        fecha.day, _NOMBRES_MES[fecha.month - 1], fecha.year)


def _fecha_corta(fecha):
    return "%d de %s" % (fecha.day, _NOMBRES_MES[fecha.month - 1])


def _lista_fechas_cortas(fechas):
    """«7, 8 y 25 de diciembre y 1 de enero» a partir de fechas reales."""
    grupos = []
    for fecha in fechas:
        if grupos and grupos[-1][0] == (fecha.month, fecha.year):
            grupos[-1][1].append(fecha.day)
        else:
            grupos.append(((fecha.month, fecha.year), [fecha.day]))
    partes = []
    for (mes, _ano), dias in grupos:
        if len(dias) == 1:
            texto_dias = str(dias[0])
        else:
            texto_dias = ", ".join(str(d) for d in dias[:-1])
            texto_dias += " y " + str(dias[-1])
        partes.append(texto_dias + " de " + _NOMBRES_MES[mes - 1])
    if len(partes) == 1:
        return partes[0]
    return ", ".join(partes[:-1]) + " y " + partes[-1]


def ventana_vigencia(horario):
    """(primera, última) fecha cubierta por los horarios oficiales.

    La primera es el mínimo entre los inicios de calendario y las
    excepciones; la última, ``obtener_vigencia_gtfs``. (None, None)
    si no hay calendarios. Cacheada en ``_datos_horario``.
    """
    return _datos_horario(horario)["ventana"]


def fechas_activas_servicios(horario, service_ids):
    """Fechas reales en las que circula alguno de estos servicios.

    Ojo: en estos datos cada service_id es una fecha concreta (los
    siete días de la semana a «1» con inicio=fin y excepciones que
    añaden fechas), así que los días de circulación NO se pueden leer
    de los campos monday..sunday: hay que aplicar el calendario fecha
    a fecha dentro de la vigencia. Eso es lo que hace esta función, y
    es la única fuente veraz para decir «laborables», «sábados», etc.
    """
    ids = [str(s) for s in (service_ids or []) if s]
    desde, hasta = ventana_vigencia(horario)
    if not ids or desde is None or hasta is None:
        return []
    activas = []
    fecha = desde
    while fecha <= hasta:
        if any(servicio_activo_gtfs(sid, fecha, horario) for sid in ids):
            activas.append(fecha)
        fecha += timedelta(days=1)
    return activas


def resumen_dias_circulacion(horario, service_ids):
    """Resumen cacheado: es función pura del horario (estático por
    despliegue) y de los service_ids; sin caché cada recorrido lo
    recomputaba día a día para cada expedición. Devuelve copia."""
    ids = tuple(sorted({str(s) for s in (service_ids or []) if s}))
    huella = (len((horario or {}).get("exceptions", [])),
              len((horario or {}).get("services", {})))
    clave = (id(horario), huella, ids)
    with _BLOQUEO_CACHES_HORARIOS:
        entrada = _CACHE_RESUMEN_DIAS.get(clave)
        if entrada and entrada[0] is horario:
            return _copy.deepcopy(entrada[1])
    resumen = _resumen_dias_circulacion(horario, service_ids)
    with _BLOQUEO_CACHES_HORARIOS:
        if len(_CACHE_RESUMEN_DIAS) >= 1024:
            _CACHE_RESUMEN_DIAS.clear()
        _CACHE_RESUMEN_DIAS[clave] = (horario, resumen)
    return _copy.deepcopy(resumen)


def _resumen_dias_circulacion(horario, service_ids):
    """Resumen veraz de los días de circulación de unos servicios.

    Se deriva de las fechas reales activas dentro de la vigencia (ver
    ``fechas_activas_servicios``), nunca de los campos de día de la
    semana del calendario. Devuelve texto listo para el usuario y los
    datos estructurados detrás del texto:

    - ``texto``: p. ej. «De lunes a viernes laborables (sin servicio
      el 7, 8 y 25 de diciembre y el 1 de enero)», «Sábados, domingos
      y festivos», «Solo los jueves», «Todos los días».
    - ``categorias``: subconjunto de «todos_los_dias», «laborables»,
      «sabados», «domingos», «domingos_y_festivos», «dias_concretos».
    - ``dias_semana``: días (0=lunes) con alguna fecha activa.
    - ``fechas_activas`` / ``numero_fechas``: las fechas concretas.
    - ``excepciones_sin_servicio``: fechas de un día habitual sin
      servicio (los festivos dentro de un patrón laborable, etc.).
    - ``lectivo``: siempre None. El dato lectivo/no lectivo de los PDF
      no llega al dataset en tiempo de ejecución (solo está en el
      registro de correcciones), así que no se afirma: cuando una
      expedición lectiva deja de circular al acabar el trimestre, el
      texto lo dice con fechas («hasta el 22 de diciembre de 2026»),
      que es lo que los datos sí prueban.
    """
    desde, hasta = ventana_vigencia(horario)
    activas = fechas_activas_servicios(horario, service_ids)
    base = {
        "texto": "Sin fechas de circulación en los horarios "
                 "oficiales disponibles",
        "categorias": [],
        "dias_semana": [],
        "circula_laborables": False,
        "circula_sabados": False,
        "circula_domingos": False,
        "domingos_y_festivos": False,
        "fechas_activas": [f.isoformat() for f in activas],
        "numero_fechas": len(activas),
        "excepciones_sin_servicio": [],
        "servicio_desde": activas[0].isoformat() if activas else None,
        "servicio_hasta": activas[-1].isoformat() if activas else None,
        "lectivo": None,
        "lectivo_conocido": False,
        "vigencia_desde": desde.isoformat() if desde else None,
        "vigencia_hasta": hasta.isoformat() if hasta else None,
    }
    if not activas or desde is None or hasta is None:
        return base

    conjunto = set(activas)
    if len(activas) <= 4:
        # Pocas fechas concretas (T09-22: solo 23 y 30 de
        # diciembre): decir «Solo los miércoles desde el 23»
        # contradice la página el miércoles 16 y sugiere un
        # patrón que no existe. Se enumeran las fechas reales.
        base.update({
            "texto": "Solo el " + _lista_fechas_cortas(activas),
            "categorias": ["dias_concretos"],
            "dias_semana": sorted({f.weekday() for f in activas}),
            "circula_sabados": any(f.weekday() == 5 for f in activas),
            "circula_domingos": any(f.weekday() == 6 for f in activas),
            "circula_laborables": any(f.weekday() < 5 for f in activas),
        })
        return base
    dias = sorted({f.weekday() for f in activas})
    base["dias_semana"] = dias
    base["circula_sabados"] = 5 in dias
    base["circula_domingos"] = 6 in dias

    # Ventana efectiva: una expedición que solo circula en un tramo de
    # la vigencia (lectiva hasta el 22-12, no lectiva desde el 23-12)
    # se describe con ese tramo, no como si faltara medio calendario.
    inicio_efectivo, fin_efectivo = desde, hasta
    notas_tramo = []
    if (activas[0] - desde).days > 10:
        inicio_efectivo = activas[0]
        notas_tramo.append("desde el " + fecha_larga(activas[0]))
    if (hasta - activas[-1]).days > 10:
        fin_efectivo = activas[-1]
        notas_tramo.append("hasta el " + fecha_larga(activas[-1]))

    ventana = []
    fecha = inicio_efectivo
    while fecha <= fin_efectivo:
        ventana.append(fecha)
        fecha += timedelta(days=1)
    # Días habituales: los que aparecen en la ventana efectiva. Las
    # fechas de esos días sin servicio son las excepciones (festivos).
    excepciones = [f for f in ventana
                   if f.weekday() in dias and f not in conjunto]
    base["excepciones_sin_servicio"] = [f.isoformat() for f in excepciones]

    def _con_excepciones(texto):
        if notas_tramo:
            texto += " " + " y ".join(notas_tramo)
        if excepciones:
            if len(excepciones) <= 8:
                texto += (" (sin servicio: "
                          + _lista_fechas_cortas(excepciones) + ")")
            else:
                texto += " (con fechas concretas sin servicio)"
        return texto

    if conjunto == set(ventana) and not notas_tramo:
        base.update({
            "texto": "Todos los días",
            "categorias": ["todos_los_dias"],
            "circula_laborables": True,
            "excepciones_sin_servicio": [],
        })
        return base

    laborables = [d for d in dias if d < 5]
    # Patrón domingos y festivos (código DF de los PDF): circulan los
    # domingos y algunas fechas concretas entre semana, pero ningún
    # día laborable circula de forma regular (cada día de lunes a
    # viernes falta en la mayoría de sus fechas de la ventana).
    es_df = False
    if 6 in dias and laborables:
        regulares = []
        for dia in laborables:
            fechas_dia = [f for f in ventana if f.weekday() == dia]
            activas_dia = [f for f in fechas_dia if f in conjunto]
            if fechas_dia and len(activas_dia) * 2 >= len(fechas_dia):
                regulares.append(dia)
        es_df = not regulares
    base["domingos_y_festivos"] = es_df
    base["circula_laborables"] = bool(laborables) and not es_df

    if es_df:
        fechas_festivo = [f for f in activas if f.weekday() < 5]
        partes = []
        categorias = []
        if 5 in dias:
            partes.append("Sábados")
            categorias.append("sabados")
        partes.append("domingos y festivos" if partes
                      else "Domingos y festivos")
        categorias.append("domingos_y_festivos")
        texto = ", ".join(partes)
        if notas_tramo:
            texto += " " + " y ".join(notas_tramo)
        if fechas_festivo:
            texto += (" (también: "
                      + _lista_fechas_cortas(fechas_festivo) + ")")
        base.update({"texto": texto, "categorias": categorias})
        return base

    if dias == [5]:
        base.update({"texto": _con_excepciones("Solo los sábados"),
                     "categorias": ["sabados"]})
        return base
    if dias == [6]:
        base.update({"texto": _con_excepciones("Solo los domingos"),
                     "categorias": ["domingos"]})
        return base
    if dias == [5, 6]:
        base.update({"texto": _con_excepciones("Sábados y domingos"),
                     "categorias": ["sabados", "domingos"]})
        return base
    if len(dias) == 1:
        base.update({
            "texto": _con_excepciones(
                "Solo los " + _NOMBRES_DIA_PLURAL[dias[0]]),
            "categorias": ["dias_concretos"],
        })
        return base
    if laborables and 5 not in dias and 6 not in dias:
        if laborables == [0, 1, 2, 3, 4]:
            texto = "De lunes a viernes laborables"
        else:
            nombres = [_NOMBRES_DIA[d] for d in laborables]
            texto = (", ".join(nombres[:-1]) + " y " + nombres[-1]
                     + " laborables")
            texto = texto[0].upper() + texto[1:]
        base.update({"texto": _con_excepciones(texto),
                     "categorias": ["laborables"]})
        return base

    # Patrón mixto no reducible a las categorías anteriores: se dicen
    # los días reales, sin inventar una etiqueta.
    nombres = [_NOMBRES_DIA_PLURAL[d] for d in dias]
    texto = ", ".join(nombres[:-1]) + " y " + nombres[-1]
    texto = texto[0].upper() + texto[1:]
    categorias = ["dias_concretos"]
    if laborables:
        categorias.append("laborables")
    if 5 in dias:
        categorias.append("sabados")
    if 6 in dias:
        categorias.append("domingos")
    base.update({"texto": _con_excepciones(texto),
                 "categorias": categorias})
    return base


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


def ordenar_pasos_viaje(dataset, trip_id, pasos):
    """Pasos de un viaje en orden de recorrido, por ocurrencia.

    ``pasos`` es una lista de tuplas cuyo primer elemento es el índice
    de fichero, el segundo la stop_sequence del registro (0 o vacía si
    no la trae, como la T05) y el tercero el stop_id; el resto de la
    tupla se conserva tal cual. Devuelve la lista ordenada.

    Una misma parada puede aparecer varias veces en un viaje (la
    circular T15-50 empieza y termina en Ejea; la T09-02 pasa dos
    veces por Mora de Rubielos): cada ocurrencia tiene su secuencia y
    debe quedar en su sitio. Ordenar por un dict {stop_id: secuencia}
    colapsaba todas las ocurrencias en la primera: la circular salía
    con el origen duplicado al principio y sin parada final, y Mora
    salía dos veces seguidas con la primera hora. Aquí la secuencia
    del registro manda si la trae; si no, se asignan las secuencias
    del lookup por ocurrencia en orden de fichero; lo que no esté en
    el lookup queda al final, en orden de fichero.
    """
    por_parada = {}
    for secuencia, stop_id in _secuencias_viaje_gtfs(
            dataset, trip_id).items():
        por_parada.setdefault(stop_id, []).append(secuencia)
    for secuencias in por_parada.values():
        secuencias.sort()
    consumidas = {}
    claves = []
    for paso in pasos:
        indice, secuencia, stop_id = paso[0], paso[1], str(paso[2])
        try:
            secuencia = int(secuencia or 0)
        except (TypeError, ValueError):
            secuencia = 0
        if secuencia <= 0:
            candidatas = por_parada.get(stop_id) or []
            posicion = consumidas.get(stop_id, 0)
            consumidas[stop_id] = posicion + 1
            secuencia = (candidatas[posicion]
                         if posicion < len(candidatas)
                         else 10 ** 9 + indice)
        claves.append((secuencia, indice))
    return [paso for _, paso in sorted(zip(claves, pasos))]


def _secuencias_viaje_gtfs(dataset, trip_id):
    """{secuencia:int -> stop_id} del lookup, o {} si no hay lookup."""
    secuencias = dataset.get("lookup", {}).get("trips", {}).get(
        str(trip_id), {})
    if not isinstance(secuencias, dict):
        return {}
    resultado = {}
    for texto_seq, stop_id in secuencias.items():
        try:
            resultado[int(texto_seq)] = str(stop_id)
        except (TypeError, ValueError):
            continue
    return resultado


def es_ultima_parada_viaje_gtfs(dataset, registro):
    """Indica si el registro corresponde al término real de esa expedición.

    En una expedición circular (T15-50 Ejea–El Sabinar–Ejea, T11-58
    Daroca–…–Daroca) el mismo stop_id es origen y término: sin mirar
    la secuencia, la salida del origen se tomaba por llegada terminal
    y desaparecía de las salidas de la parada. Si el registro trae
    stop_sequence, manda la secuencia; sin ella (tiempo real T05) se
    conserva el criterio anterior por stop_id.
    """
    stop_id_final = obtener_ultima_parada_id_viaje_gtfs(
        dataset, registro.get("trip_id")
    )
    if not stop_id_final or str(registro.get("stop_id") or "") != stop_id_final:
        return False
    try:
        secuencia = int(registro.get("stop_sequence"))
    except (TypeError, ValueError):
        return True
    secuencias = _secuencias_viaje_gtfs(dataset, registro.get("trip_id"))
    if not secuencias:
        return True
    return secuencia == max(secuencias)


def es_viaje_circular_gtfs(dataset, trip_id):
    """True si la expedición empieza y termina en el mismo stop_id."""
    secuencias = _secuencias_viaje_gtfs(dataset, trip_id)
    return (
        len(secuencias) >= 2
        and secuencias[min(secuencias)] == secuencias[max(secuencias)]
    )


def es_origen_circular_gtfs(dataset, registro):
    """True si el registro es la salida del origen de una circular.

    La expedición empieza y termina en el mismo stop_id y este
    registro es su primera parada: es una salida real aunque el
    destino final sea la misma parada.
    """
    secuencias = _secuencias_viaje_gtfs(dataset, registro.get("trip_id"))
    if len(secuencias) < 2:
        return False
    try:
        secuencia = int(registro.get("stop_sequence"))
    except (TypeError, ValueError):
        return False
    stop_id = str(registro.get("stop_id") or "")
    return (
        secuencia == min(secuencias)
        and secuencias[min(secuencias)] == stop_id
        and secuencias[max(secuencias)] == stop_id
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
