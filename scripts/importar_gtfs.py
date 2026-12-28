#!/usr/bin/env python3
"""Convierte una concesión de un ZIP GTFS estático al formato de Mapa TPA.

Uso:
  python scripts/importar_gtfs.py T02 descarga_gtfs.zip

Si el ZIP contiene varias agencias, se seleccionan las rutas cuyo agency_id
coincide con el código de concesión solicitado.
"""
from __future__ import annotations

import argparse
import base64
import csv
import gzip
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import zipfile
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any


def localizar_fichero(zip_file: zipfile.ZipFile, nombre: str) -> str | None:
    """Encuentra un fichero GTFS incluso si el ZIP contiene una carpeta raíz."""
    coincidencias = [
        item for item in zip_file.namelist()
        if not item.endswith("/") and item.rsplit("/", 1)[-1].lower() == nombre.lower()
    ]
    if not coincidencias:
        return None
    coincidencias.sort(key=lambda item: (item.count("/"), len(item)))
    return coincidencias[0]


def leer_csv(zip_file: zipfile.ZipFile, nombre: str, obligatorio: bool = False) -> list[dict[str, str]]:
    ruta = localizar_fichero(zip_file, nombre)
    if not ruta:
        if obligatorio:
            raise ValueError(f"El ZIP GTFS no contiene {nombre}.")
        return []
    with zip_file.open(ruta) as fichero:
        texto = io.TextIOWrapper(fichero, encoding="utf-8-sig", newline="")
        return [
            {str(k or "").strip(): str(v or "").strip() for k, v in fila.items()}
            for fila in csv.DictReader(texto)
        ]


def numero(valor: str, defecto: float | None = None) -> float | None:
    try:
        resultado = float(valor)
        return resultado if resultado == resultado and abs(resultado) != float("inf") else defecto
    except (TypeError, ValueError):
        return defecto


def color_gtfs(valor: str) -> str:
    color = re.sub(r"[^0-9A-Fa-f]", "", valor or "")
    return color.upper() if len(color) == 6 else "2563EB"


def escribir_json_comprimido(ruta: Path, datos: dict[str, Any]) -> None:
    """Escribe de forma atómica: temporal en el mismo directorio + os.replace.

    Así un fallo a mitad de escritura nunca deja un fichero a medias
    sobrescribiendo los datos buenos anteriores.
    """
    contenido = json.dumps(datos, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    comprimido = gzip.compress(contenido, mtime=0)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporal = tempfile.mkstemp(dir=ruta.parent, prefix=ruta.name + ".", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "wb") as fichero:
            fichero.write(base64.b64encode(comprimido))
        os.replace(temporal, ruta)
    except BaseException:
        try:
            os.unlink(temporal)
        except OSError:
            pass
        raise


def cargar_correcciones(data_dir: Path) -> dict[str, Any]:
    """Lee data/correcciones_gtfs.json (horarios oficiales en PDF).

    Si no existe o es inválido, se devuelve {} y la importación sigue
    con los datos del GTFS tal cual.
    """
    ruta = data_dir / "correcciones_gtfs.json"
    if not ruta.is_file():
        return {}
    try:
        with ruta.open(encoding="utf-8") as fichero:
            datos = json.load(fichero)
    except (OSError, ValueError):
        return {}
    return datos if isinstance(datos, dict) else {}


def _fechas_por_servicio(
    calendario_csv: list[dict[str, str]], excepciones_csv: list[dict[str, str]]
) -> dict[str, list[date]]:
    """Fechas de circulación de cada service_id del GTFS.

    El calendario cubre un único día de la semana por servicio (o DF:
    domingos y festivos); las excepciones de tipo 1 añaden fechas y
    las de tipo 2 las quitan.
    """
    dias_semana = (
        "monday", "tuesday", "wednesday", "thursday",
        "friday", "saturday", "sunday",
    )
    fechas_por_servicio: dict[str, list[date]] = {}
    for fila in calendario_csv:
        service_id = fila.get("service_id")
        if not service_id:
            continue
        try:
            inicio = datetime.strptime(fila.get("start_date", ""), "%Y%m%d").date()
            fin = datetime.strptime(fila.get("end_date", ""), "%Y%m%d").date()
        except ValueError:
            continue
        fechas: list[date] = []
        dia = inicio
        while dia <= fin:
            if fila.get(dias_semana[dia.weekday()], "0") == "1":
                fechas.append(dia)
            dia += timedelta(days=1)
        fechas_por_servicio[service_id] = fechas
    for fila in excepciones_csv:
        service_id = fila.get("service_id")
        if service_id not in fechas_por_servicio:
            continue
        try:
            fecha = datetime.strptime(fila.get("date", ""), "%Y%m%d").date()
        except ValueError:
            continue
        if fila.get("exception_type") == "1" and fecha not in fechas_por_servicio[service_id]:
            fechas_por_servicio[service_id].append(fecha)
        elif fila.get("exception_type") == "2" and fecha in fechas_por_servicio[service_id]:
            fechas_por_servicio[service_id].remove(fecha)
    return fechas_por_servicio


# Último día lectivo del primer trimestre del curso 2026-2027 en
# Aragón: a partir del 2026-12-23 empiezan las vacaciones de Navidad.
# Un servicio de días laborables es «lectivo» si todas sus fechas son
# anteriores o iguales a este día, «no lectivo» si todas son
# posteriores, y «ambos» si abarca los dos periodos (sábados y DF,
# que no dependen del calendario escolar).
FIN_LECTIVO = date(2026, 12, 22)
# Vacaciones de Navidad 2026-2027: no lectivo del 23/12 al 06/01;
# el 07/01/2027 vuelve a ser lectivo.
NO_LECTIVO_DESDE = date(2026, 12, 23)
NO_LECTIVO_HASTA = date(2027, 1, 6)


def _es_lectivo(dia):
    return not (NO_LECTIVO_DESDE <= dia <= NO_LECTIVO_HASTA)


def clasificacion_lectivo_servicio(fechas: list[date]) -> str:
    """Clasifica un servicio por periodo lectivo: lectivo, no_lectivo o ambos."""
    if not fechas:
        return "ambos"
    if all(_es_lectivo(fecha) for fecha in fechas):
        return "lectivo"
    if all(not _es_lectivo(fecha) for fecha in fechas):
        return "no_lectivo"
    return "ambos"


def clasificacion_verano_servicio(fechas: list[date]) -> str:
    """Clasifica un servicio por temporada: verano, no_verano o ambos.

    «Verano» es julio y agosto (columnas «Julio y Agosto» del PDF de
    la T02). Un viaje con ``verano: true`` solo se crea en servicios
    cuyas fechas caen todas en julio/agosto: si el GTFS vigente no
    cubre el verano (p. ej. el de diciembre de 2026), el viaje queda
    registrado en las correcciones pero no se crea, en vez de
    aparecer en invierno contra lo que dice el PDF.
    """
    if not fechas:
        return "ambos"
    if all(fecha.month in (7, 8) for fecha in fechas):
        return "verano"
    if all(fecha.month not in (7, 8) for fecha in fechas):
        return "no_verano"
    return "ambos"


def etiquetas_de_servicio(
    calendario_csv: list[dict[str, str]], excepciones_csv: list[dict[str, str]]
) -> dict[str, str]:
    """Etiqueta de días (L/M/X/J/V/S/DF) de cada service_id del GTFS.

    Cada servicio del feed cubre un único día de la semana (o DF:
    domingos y festivos); las excepciones de tipo 1 añaden fechas.
    """
    etiquetas_dia = ("L", "M", "X", "J", "V", "S", "D")
    fechas_por_servicio = _fechas_por_servicio(calendario_csv, excepciones_csv)
    etiquetas: dict[str, str] = {}
    for service_id, fechas in fechas_por_servicio.items():
        if not fechas:
            continue
        if len(fechas) == 1:
            etiquetas[service_id] = etiquetas_dia[fechas[0].weekday()]
        else:
            dias = {fecha.weekday() for fecha in fechas}
            etiquetas[service_id] = (
                etiquetas_dia[dias.pop()] if len(dias) == 1 else "DF"
            )
    return etiquetas


def _hora_gtfs(hora: Any) -> str | None:
    """Normaliza una hora HH:MM del PDF a HH:MM:SS (permite 24:xx)."""
    partes = str(hora or "").split(":")
    if len(partes) != 2:
        return None
    try:
        horas, minutos = int(partes[0]), int(partes[1])
    except ValueError:
        return None
    if not 0 <= horas < 48 or not 0 <= minutos < 60:
        return None
    return f"{horas:02d}:{minutos:02d}:00"


def aplicar_correcciones_gtfs(
    codigo: str,
    correcciones: dict[str, Any],
    rutas: dict[str, dict[str, Any]],
    paradas: dict[str, dict[str, Any]],
    viajes: dict[str, dict[str, str]],
    stop_times: list[dict[str, str]],
    calendario_csv: list[dict[str, str]],
    excepciones_csv: list[dict[str, str]],
    servicios_concesion: set[str],
    festivos_conocidos: set[date] | None = None,
) -> dict[str, int]:
    """Aplica data/correcciones_gtfs.json sobre los datos del GTFS.

    Las correcciones proceden de los horarios oficiales en PDF y mandan
    sobre el GTFS: sustituyen todos los viajes de cada ruta corregida
    (paradas, horas y días de circulación), añaden las rutas y paradas
    que faltan en el GTFS, eliminan las rutas que no están en el PDF
    oficial (``eliminadas``) y marcan las líneas de servicio a la demanda
    (por línea en ``a_demanda`` o por parada en ``a_demanda_paradas``),
    y la nota exacta de reserva cuando el PDF no usa el aviso genérico
    de 24 h (``notas_reserva``, p. ej. la T12-53). Los renombres de
    ``renombres_paradas`` corrigen nombres de parada del GTFS que no
    existen (p. ej. "Vía Hispanidad, 80", que el PDF oficial llama
    "Zaragoza. Vía Hispanidad (NII - CEIP Hispanidad)"): cambia el
    nombre y, si el renombre trae coordenadas, también la ubicación;
    los horarios no se tocan. Un viaje puede llevar ``lectivo``:
    true/false para crearlo solo en los servicios del periodo lectivo
    o solo en los no lectivos (T04: las variantes no lectivas de
    T04-21, T04-25 y T04-26 no existen en el GTFS y se añaden así).
    Un viaje con ``verano: true`` (columna «Julio y Agosto» de la
    T02) solo se crea en servicios cuyas fechas caen todas en
    julio/agosto; con un GTFS de invierno no se crea. En
    ``a_demanda_paradas`` una entrada puede ser un objeto
    {stop_id, direccion} si el PDF marca la parada a la demanda solo
    en un sentido (T02-22 Parzán).
    Las rutas que no están en el PDF no se tocan, salvo las listadas en
    ``eliminadas``. Devuelve un resumen.
    """
    vacio = {
        "rutas_corregidas": 0,
        "viajes_corregidos": 0,
        "paradas_nuevas": 0,
        "rutas_eliminadas": 0,
        "viajes_eliminados": 0,
        "paradas_renombradas": 0,
    }
    horarios_corr = (correcciones.get("horarios") or {}).get(codigo, {})
    telefono = (correcciones.get("telefonos_demanda") or {}).get(codigo)
    a_demanda = set((correcciones.get("a_demanda") or {}).get(codigo, []))
    a_demanda_paradas = (correcciones.get("a_demanda_paradas") or {}).get(codigo, {})
    notas_reserva = (correcciones.get("notas_reserva") or {}).get(codigo, {})
    eliminadas = set((correcciones.get("eliminadas") or {}).get(codigo, []))

    # Rutas eliminadas: están en el GTFS pero no aparecen en el PDF oficial,
    # así que ya no existen. Se borran la ruta, sus viajes y sus pasos
    # horarios, para que no resuciten en futuras reimportaciones.
    rutas_eliminadas = 0
    viajes_eliminados = 0
    for short in sorted(eliminadas):
        for route_id in [
            rid for rid, info in rutas.items() if info["short_name"] == short
        ]:
            rutas.pop(route_id, None)
            for trip_id in [
                tid for tid, v in viajes.items() if v.get("route_id") == route_id
            ]:
                viajes.pop(trip_id, None)
                viajes_eliminados += 1
            stop_times[:] = [r for r in stop_times if r.get("route_id") != route_id]
            rutas_eliminadas += 1
    if rutas_eliminadas or viajes_eliminados:
        vacio["rutas_eliminadas"] = rutas_eliminadas
        vacio["viajes_eliminados"] = viajes_eliminados

    # Renombres de paradas: el nombre del GTFS no existe como nombre de
    # parada y el PDF oficial usa otro. Solo cambia el nombre visible
    # (mapa, listado, horarios y popup); las coordenadas y los viajes
    # no se tocan, salvo que el renombre traiga stop_lat/stop_lon
    # (p. ej. la parada de Vía Hispanidad, cuyas coordenadas GTFS
    # tampoco son correctas). Se aplica a cualquier concesión que
    # use la parada.
    renombradas = 0
    for renombre in correcciones.get("renombres_paradas") or []:
        stop_id = renombre.get("stop_id")
        nombre = str(renombre.get("nombre") or "").strip()
        if stop_id in paradas and nombre:
            paradas[stop_id]["name"] = nombre
            lat = numero(str(renombre.get("stop_lat", "")))
            lon = numero(str(renombre.get("stop_lon", "")))
            if lat is not None and lon is not None:
                paradas[stop_id]["lat"] = lat
                paradas[stop_id]["lon"] = lon
            renombradas += 1
    if renombradas:
        vacio["paradas_renombradas"] = renombradas

    renombres = correcciones.get("renombres_paradas") or []
    if not horarios_corr and not eliminadas and not a_demanda and not a_demanda_paradas and not notas_reserva and not renombres:
        return vacio

    # Paradas nuevas (no existen en el GTFS): se añaden con sus coordenadas.
    # Solo las de esta concesión (los ids son corr-t01-... / corr-t13-...,
    # o la entrada trae "concesion" explícita: paradas del GTFS original
    # recuperadas con su stop_id real, p. ej. Alhambras/Olmos en la T09,
    # que se perdieron al regenerar desde el dataset porque su único
    # paso es a la demanda sin hora impresa).
    nuevas = 0
    prefijo_parada = f"corr-{codigo.lower()}-"
    for parada in correcciones.get("paradas_nuevas", []):
        stop_id = parada.get("stop_id")
        if not stop_id or not (
                stop_id.startswith(prefijo_parada)
                or parada.get("concesion") == codigo):
            continue
        if stop_id in paradas:
            continue
        lat = numero(str(parada.get("stop_lat", "")))
        lon = numero(str(parada.get("stop_lon", "")))
        if lat is None or lon is None:
            continue
        paradas[stop_id] = {
            "id": stop_id,
            "name": parada.get("stop_name") or stop_id,
            "lat": lat,
            "lon": lon,
        }
        nuevas += 1

    # Rutas nuevas (p. ej. T01-12, que no existe en el GTFS) y
    # long_name corregido desde el PDF en rutas existentes cuyo
    # nombre GTFS quedó desactualizado (p. ej. T10-21).
    ruta_por_short = {info["short_name"]: rid for rid, info in rutas.items()}
    for short, datos in horarios_corr.items():
        if short in ruta_por_short:
            if datos.get("long_name"):
                rutas[ruta_por_short[short]]["long_name"] = datos["long_name"]
            continue
        route_id = f"corr-{codigo}-{short}"
        rutas[route_id] = {
            "short_name": short,
            "long_name": datos.get("long_name") or short,
            "color": color_gtfs(datos.get("color", "")),
        }
        ruta_por_short[short] = route_id

    # Servicio a la demanda: flag y teléfono de reserva en la ruta.
    for info in rutas.values():
        if info["short_name"] in a_demanda:
            info["a_demanda"] = True
            if telefono:
                info["telefono_reserva"] = telefono

    # Servicio a la demanda por parada (T13): solo son a la demanda las
    # paradas con punto rojo en el esquema del PDF. La línea NO se marca
    # entera: se guarda la lista de stop_id a la demanda y el teléfono,
    # y el backend decide por línea y parada. Una entrada puede ser un
    # objeto {stop_id, direccion} cuando el PDF marca la parada a la
    # demanda solo en un sentido (T02-22 Parzán: roja en la ida,
    # amarilla en la vuelta): la lista sigue siendo la unión (para los
    # consumidores sin sentido) y el detalle por sentido va en
    # ``a_demanda_paradas_sentido``.
    for short, entradas in a_demanda_paradas.items():
        stop_ids: set[str] = set()
        por_sentido: dict[str, list[int]] = {}
        for entrada in entradas or []:
            if isinstance(entrada, dict):
                stop_id = str(entrada.get("stop_id") or "")
                try:
                    direccion = int(entrada.get("direccion"))
                except (TypeError, ValueError):
                    continue
                if not stop_id:
                    continue
                stop_ids.add(stop_id)
                por_sentido.setdefault(stop_id, [])
                if direccion not in por_sentido[stop_id]:
                    por_sentido[stop_id].append(direccion)
            elif entrada:
                stop_ids.add(str(entrada))
        for info in rutas.values():
            if info["short_name"] != short:
                continue
            info["a_demanda_paradas"] = sorted(stop_ids)
            if por_sentido:
                info["a_demanda_paradas_sentido"] = {
                    sid: sorted(direcciones)
                    for sid, direcciones in sorted(por_sentido.items())
                }
            if telefono:
                info["telefono_reserva"] = telefono

    # Nota exacta de reserva por línea: solo las líneas cuya leyenda del
    # PDF no es el aviso genérico de 24 h (p. ej. la T12-53, que exige
    # reservar hasta las 13:00 h del miércoles anterior). Las demás líneas
    # no llevan nota y la web muestra el aviso genérico con su teléfono.
    for short, nota in notas_reserva.items():
        for info in rutas.values():
            if info["short_name"] != short:
                continue
            if str(nota or "").strip():
                info["nota_reserva"] = str(nota).strip()

    # Asignación de servicios por fechas exactas. Los servicios del
    # GTFS no siempre cubren un único día de la semana: algunos
    # fusionan patrones (LX, LXV, DF solo festivos sin domingos), y
    # etiquetarlos por un día dejaba expediciones sin instancia
    # (T07-61/62) o circulando en fechas que no tocan (T06/T07).
    # Para cada viaje se calculan sus fechas ideales en el horizonte
    # del GTFS según dias + lectivo + verano; se usan los servicios
    # de la concesión cuyas fechas son subconjunto disjunto de las
    # ideales si su unión las cubre exactamente, y si no, se
    # sintetiza un servicio con esas fechas exactas (calendar a cero
    # + excepciones de tipo 1), que el runtime ya sabe aplicar.
    fechas_por_servicio = _fechas_por_servicio(calendario_csv, excepciones_csv)
    fechas_concesion = {
        sid: set(fechas) for sid, fechas in fechas_por_servicio.items()
        if sid in servicios_concesion and fechas
    }
    todas_fechas = sorted(
        set().union(*fechas_concesion.values())) if fechas_concesion else []
    # Festivos entre semana: los que revelan los servicios DF del
    # calendario completo (fechas laborables en un servicio que
    # también cubre domingos). No basta mirar la concesión: la T06
    # no tiene servicio de domingos y su servicio de solo festivos
    # parecería laborable. Si el llamador conoce los festivos por
    # otra vía (regeneración desde datasets), los pasa explícitos.
    if festivos_conocidos is not None:
        festivos = set(festivos_conocidos)
    else:
        festivos = set()
        for fechas in fechas_por_servicio.values():
            if any(f.weekday() == 6 for f in fechas):
                festivos |= {f for f in fechas if f.weekday() < 5}
    indice_dia = {"L": 0, "M": 1, "X": 2, "J": 3, "V": 4, "S": 5, "D": 6}
    servicios_sinteticos: dict[tuple, str] = {}

    def fechas_ideales(viaje: dict[str, Any]) -> set[date]:
        if not todas_fechas:
            return set()
        dias = viaje.get("dias", [])
        ideales: set[date] = set()
        dia = todas_fechas[0]
        while dia <= todas_fechas[-1]:
            encaja = False
            for etiqueta in dias:
                if etiqueta == "DF":
                    encaja = dia.weekday() == 6 or dia in festivos
                elif etiqueta in indice_dia:
                    encaja = (dia.weekday() == indice_dia[etiqueta]
                              and dia not in festivos)
                if encaja:
                    break
            if encaja:
                lectivo = viaje.get("lectivo")
                if lectivo is True and not _es_lectivo(dia):
                    encaja = False
                elif lectivo is False and _es_lectivo(dia):
                    encaja = False
                # «Julio y Agosto» (T02): con un GTFS de invierno no
                # hay fechas ideales y el viaje no se crea, en vez de
                # circular en invierno contra lo que dice el PDF.
                if viaje.get("verano") is True and dia.month not in (7, 8):
                    encaja = False
            if encaja:
                ideales.add(dia)
            dia += timedelta(days=1)
        return ideales

    def servicios_para(viaje: dict[str, Any]) -> list[str]:
        ideales = fechas_ideales(viaje)
        if not ideales:
            return []
        candidatos = [
            sid for sid, fechas in fechas_concesion.items()
            if fechas <= ideales
        ]
        union: set[date] = set()
        for sid in candidatos:
            union |= fechas_concesion[sid]
        if union == ideales and sum(
                len(fechas_concesion[sid]) for sid in candidatos) == len(union):
            return sorted(candidatos)
        clave = (tuple(sorted(viaje.get("dias", []))),
                 viaje.get("lectivo"), viaje.get("verano") is True)
        if clave not in servicios_sinteticos:
            sufijo = "-".join(clave[0]) or "sin-dias"
            if clave[1] is True:
                sufijo += "-lectivo"
            elif clave[1] is False:
                sufijo += "-nolectivo"
            if clave[2]:
                sufijo += "-verano"
            service_id = f"corr-{codigo}-svc-{sufijo}"
            if service_id not in {f.get("service_id")
                                  for f in calendario_csv}:
                calendario_csv.append({
                    "service_id": service_id,
                    "monday": "0", "tuesday": "0", "wednesday": "0",
                    "thursday": "0", "friday": "0", "saturday": "0",
                    "sunday": "0",
                    "start_date": todas_fechas[0].strftime("%Y%m%d"),
                    "end_date": todas_fechas[-1].strftime("%Y%m%d"),
                })
                for fecha in sorted(ideales):
                    excepciones_csv.append({
                        "service_id": service_id,
                        "date": fecha.strftime("%Y%m%d"),
                        "exception_type": "1",
                    })
            fechas_concesion[service_id] = set(ideales)
            servicios_concesion.add(service_id)
            servicios_sinteticos[clave] = service_id
        return [servicios_sinteticos[clave]]

    rutas_corregidas = 0
    viajes_corregidos = 0
    for short, datos in horarios_corr.items():
        route_id = ruta_por_short.get(short)
        if not route_id:
            continue
        # Eliminar los viajes y pasos horarios antiguos de la ruta.
        for trip_id in [tid for tid, v in viajes.items() if v.get("route_id") == route_id]:
            viajes.pop(trip_id, None)
        stop_times[:] = [r for r in stop_times if r.get("route_id") != route_id]
        rutas_corregidas += 1
        for indice, viaje in enumerate(datos.get("viajes", [])):
            direccion = str(viaje.get("direccion", 0))
            servicios = servicios_para(viaje)
            if not servicios:
                continue
            pasos: list[tuple[int, str, str]] = []
            for secuencia, paso in enumerate(viaje.get("paradas", []), start=1):
                if not paso.get("stop_id"):
                    continue
                # Parada a la demanda sin hora impresa en el PDF
                # (hora null: Alhambras/Olmos en la T09-22,
                # Valdelinares en la T09-03): el paso se conserva
                # con la hora vacía, sin inventar ninguna. Antes se
                # descartaba y la parada desaparecía del recorrido,
                # del mapa y del buscador, y su demanda con ella.
                hora = _hora_gtfs(paso.get("hora")) or ""
                pasos.append((secuencia, str(paso["stop_id"]), hora))
            if not any(hora for _, _, hora in pasos):
                continue
            nombre_largo = rutas[route_id]["long_name"]
            for servicio in sorted(set(servicios)):
                # Un viaje por servicio: si el patrón se cubre con
                # varios servicios (p. ej. lectivo + no lectivo), el
                # viaje se crea en cada uno. El sufijo es un hash del
                # service_id: con servicios sintéticos
                # (corr-T07-svc-*) el último tramo no distingue.
                sufijo = hashlib.sha1(
                    servicio.encode("utf-8")).hexdigest()[:8]
                trip_id = f"corr-{codigo}-{short}-{direccion}-{indice:03d}-{sufijo}"
                viajes[trip_id] = {
                    "trip_id": trip_id,
                    "route_id": route_id,
                    "service_id": servicio,
                    "direction_id": direccion,
                    "trip_headsign": nombre_largo,
                }
                for secuencia, stop_id, hora in pasos:
                    stop_times.append({
                        "stop_id": stop_id,
                        "route_id": route_id,
                        "service_id": servicio,
                        "trip_id": trip_id,
                        "direction_id": direccion,
                        "headsign": nombre_largo,
                        "arrival_time": hora,
                        "departure_time": hora,
                        "stop_sequence": str(secuencia),
                    })
                viajes_corregidos += 1
    return {
        "rutas_corregidas": rutas_corregidas,
        "viajes_corregidos": viajes_corregidos,
        "paradas_nuevas": nuevas,
        "paradas_renombradas": renombradas,
        "rutas_eliminadas": rutas_eliminadas,
        "viajes_eliminados": viajes_eliminados,
    }


def convertir_gtfs(codigo: str, zip_path: Path, data_dir: Path) -> dict[str, int]:
    codigo = codigo.upper()
    if not re.fullmatch(r"T[0-9]{2}", codigo):
        raise ValueError("El código de la concesión debe tener formato T01, T02, ...")

    with zipfile.ZipFile(zip_path) as archivo:
        rutas_csv = leer_csv(archivo, "routes.txt", obligatorio=True)
        paradas_csv = leer_csv(archivo, "stops.txt", obligatorio=True)
        viajes_csv = leer_csv(archivo, "trips.txt", obligatorio=True)
        tiempos_csv = leer_csv(archivo, "stop_times.txt", obligatorio=True)
        calendario_csv = leer_csv(archivo, "calendar.txt")
        excepciones_csv = leer_csv(archivo, "calendar_dates.txt")

    agencias_de_rutas = {
        fila.get("agency_id", "").upper()
        for fila in rutas_csv if fila.get("agency_id")
    }
    if agencias_de_rutas:
        if codigo not in agencias_de_rutas:
            disponibles = ", ".join(sorted(agencias_de_rutas))
            raise ValueError(
                f"El ZIP no contiene rutas para {codigo}. Agencias disponibles: {disponibles}"
            )
        rutas_seleccionadas = [
            fila for fila in rutas_csv if fila.get("agency_id", "").upper() == codigo
        ]
    else:
        # Compatibilidad con GTFS de una sola agencia que omiten agency_id.
        rutas_seleccionadas = rutas_csv

    rutas: dict[str, dict[str, str]] = {}
    for fila in rutas_seleccionadas:
        route_id = fila.get("route_id")
        if not route_id:
            continue
        rutas[route_id] = {
            "short_name": fila.get("route_short_name") or f"{codigo}-{route_id}",
            "long_name": fila.get("route_long_name") or fila.get("route_short_name") or codigo,
            "color": color_gtfs(fila.get("route_color", "")),
        }
    if not rutas:
        raise ValueError(f"No hay rutas válidas para la concesión {codigo}.")

    paradas: dict[str, dict[str, Any]] = {}
    for fila in paradas_csv:
        stop_id = fila.get("stop_id")
        lat = numero(fila.get("stop_lat", ""))
        lon = numero(fila.get("stop_lon", ""))
        if stop_id and lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180:
            paradas[stop_id] = {
                "id": stop_id,
                "name": fila.get("stop_name") or stop_id,
                "lat": lat,
                "lon": lon,
            }

    viajes: dict[str, dict[str, str]] = {}
    for fila in viajes_csv:
        trip_id = fila.get("trip_id")
        if trip_id and fila.get("route_id") in rutas:
            viajes[trip_id] = fila

    paradas_por_linea: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    lookup_trips: dict[str, dict[str, str]] = defaultdict(dict)
    stop_times: list[dict[str, str]] = []
    servicios_usados: set[str] = set()
    paradas_usadas: set[str] = set()

    for fila in tiempos_csv:
        trip_id = fila.get("trip_id")
        stop_id = fila.get("stop_id")
        viaje = viajes.get(trip_id or "")
        if not viaje or not stop_id:
            continue

        route_id = viaje.get("route_id", "")
        ruta = rutas.get(route_id)
        if not ruta:
            continue

        paradas_usadas.add(stop_id)
        if stop_id in paradas:
            paradas_por_linea[ruta["short_name"]][stop_id] = paradas[stop_id]

        secuencia = fila.get("stop_sequence", "")
        if secuencia:
            lookup_trips[trip_id][secuencia] = stop_id

        service_id = viaje.get("service_id", "")
        if service_id:
            servicios_usados.add(service_id)

        salida = fila.get("departure_time") or fila.get("arrival_time") or ""
        llegada = fila.get("arrival_time") or salida
        stop_times.append({
            "stop_id": stop_id,
            "route_id": route_id,
            "service_id": service_id,
            "trip_id": trip_id,
            "direction_id": viaje.get("direction_id", ""),
            "headsign": viaje.get("trip_headsign") or ruta["long_name"],
            "arrival_time": llegada,
            "departure_time": salida,
            "stop_sequence": secuencia,
        })

    # Correcciones duraderas desde los horarios oficiales en PDF
    # (data/correcciones_gtfs.json): sustituyen los viajes de las rutas
    # corregidas y añaden rutas/paradas que faltan en el GTFS.
    correcciones = cargar_correcciones(data_dir)
    resumen_corr = aplicar_correcciones_gtfs(
        codigo, correcciones, rutas, paradas, viajes, stop_times,
        calendario_csv, excepciones_csv, servicios_usados,
    )

    # Reconstruir las estructuras derivadas desde los stop_times finales,
    # para que las rutas corregidas (viajes eliminados/añadidos y paradas
    # nuevas) queden reflejadas en el mapa, el lookup y los horarios.
    paradas_por_linea = defaultdict(dict)
    lookup_trips = defaultdict(dict)
    servicios_usados = set()
    paradas_usadas = set()
    for registro in stop_times:
        stop_id = registro.get("stop_id", "")
        route_id = registro.get("route_id", "")
        ruta = rutas.get(route_id)
        if not ruta or not stop_id:
            continue
        paradas_usadas.add(stop_id)
        if stop_id in paradas:
            paradas_por_linea[ruta["short_name"]][stop_id] = paradas[stop_id]
        secuencia = registro.get("stop_sequence", "")
        if secuencia:
            lookup_trips[registro.get("trip_id", "")][secuencia] = stop_id
        service_id = registro.get("service_id", "")
        if service_id:
            servicios_usados.add(service_id)

    mapa = {
        "routes": rutas,
        "shapes": {},
        "stops": {
            nombre: sorted(lista.values(), key=lambda parada: parada["name"].casefold())
            for nombre, lista in paradas_por_linea.items()
        },
    }
    lookup = {
        "stops": {
            stop_id: paradas[stop_id]["name"]
            for stop_id in paradas_usadas if stop_id in paradas
        },
        "trips": dict(lookup_trips),
    }
    horarios = {
        "routes": rutas,
        "services": {
            fila["service_id"]: {
                clave: fila.get(clave, "0")
                for clave in (
                    "monday", "tuesday", "wednesday", "thursday",
                    "friday", "saturday", "sunday", "start_date", "end_date"
                )
            }
            for fila in calendario_csv
            if fila.get("service_id") in servicios_usados
        },
        "exceptions": [
            {
                "service_id": fila.get("service_id", ""),
                "date": fila.get("date", ""),
                "exception_type": fila.get("exception_type", ""),
            }
            for fila in excepciones_csv
            if fila.get("service_id") in servicios_usados
        ],
        "stop_times": stop_times,
    }

    if not viajes:
        raise ValueError(f"No hay viajes válidos para la concesión {codigo}; no se sobrescriben los datos.")
    if not stop_times:
        raise ValueError(f"No hay pasos horarios válidos para la concesión {codigo}; no se sobrescriben los datos.")

    data_dir.mkdir(parents=True, exist_ok=True)
    prefijo = f"gtfs_{codigo.lower()}"
    escribir_json_comprimido(data_dir / f"{prefijo}_map.json.gz.b64", mapa)
    escribir_json_comprimido(data_dir / f"{prefijo}_lookup.json.gz.b64", lookup)
    escribir_json_comprimido(data_dir / f"{prefijo}_timetable.json.gz.b64", horarios)
    return {
        "rutas": len(rutas),
        "paradas": len({stop_id for rutas_paradas in paradas_por_linea.values() for stop_id in rutas_paradas}),
        "viajes": len(viajes),
        "paradas_en_horarios": len(stop_times),
        "servicios": len(horarios["services"]),
        "excepciones": len(horarios["exceptions"]),
        "rutas_corregidas": resumen_corr["rutas_corregidas"],
        "viajes_corregidos": resumen_corr["viajes_corregidos"],
        "paradas_nuevas": resumen_corr["paradas_nuevas"],
        "paradas_renombradas": resumen_corr.get("paradas_renombradas", 0),
        "rutas_eliminadas": resumen_corr["rutas_eliminadas"],
        "viajes_eliminados": resumen_corr["viajes_eliminados"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("concesion", help="Código, por ejemplo T02 o T13")
    parser.add_argument("zip_gtfs", type=Path, help="ZIP GTFS estático descargado")
    parser.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parents[1] / "data")
    args = parser.parse_args()

    if not args.zip_gtfs.is_file():
        parser.error(f"No existe el ZIP indicado: {args.zip_gtfs}")
    try:
        resumen = convertir_gtfs(args.concesion, args.zip_gtfs, args.data_dir)
    except (OSError, ValueError, zipfile.BadZipFile, KeyError, csv.Error) as exc:
        print(f"Error al importar GTFS: {exc}", file=sys.stderr)
        return 1

    print(f"GTFS {args.concesion.upper()} importado correctamente:")
    for clave, valor in resumen.items():
        print(f"  {clave}: {valor}")
    print(f"Ficheros generados en: {args.data_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
