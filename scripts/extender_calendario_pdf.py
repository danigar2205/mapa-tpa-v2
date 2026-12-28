"""Extiende el calendario de autobuses aplicando las reglas de los PDF.

El GTFS cargado es una foto de calendario (2026-12-03 a 2026-12-31 /
2027-01-02 / 2027-01-03 según concesión): su fin NO es la vigencia de
los horarios. Los PDF oficiales del Gobierno de Aragón
(https://www.aragon.es/transportes/infraestructuras-y-concesiones/
mapa-de-las-concesiones) no llevan fecha de caducidad: definen días de
circulación (L/M/X/J/V/S/DF), variantes lectivas/no lectivas y, en la
T02, columnas de julio y agosto.

Este script genera, para cada viaje reconstruido desde el PDF en
data/correcciones_gtfs.json, un servicio sintético «pdf-<concesión>-
svc-<patrón>» con excepciones de tipo 1 en las fechas futuras que
cumplen su regla, y clona el viaje sobre ese servicio. Los servicios
cargados no se tocan, así que las fechas ya cubiertas no cambian ni se
duplican expediciones. La T05 no está en correcciones: sus cuatro
servicios (J, LMXV, S, DF) se extienden con la misma regla.

Horizonte: 2027-06-18, fin del curso 2026-2027 en Aragón. Más allá
empieza el verano (la T02 tiene columnas «Julio y Agosto» propias y
las variantes lectivas dejan de aplicar), así que no se extiende sin
revisar los PDF.

Reglas de día:
- Etiqueta L/M/X/J/V/S: ese día de la semana, salvo festivo autonómico.
- DF: domingos y festivos autonómicos.
- Festivos autonómicos 2027: Decreto 163/2026 del Gobierno de Aragón
  (BOA 16/09/2026). Las fiestas locales no se aplican: el DF del PDF
  es autonómico (en la ventana cargada, 7/8/25-12 y 1-01).
- Lectivo: curso 2026-2027 (Resolución de 29/04/2025): Navidad
  23/12/2026-06/01/2027 y Semana Santa 25/03-02/04/2027 no lectivos,
  más los días no lectivos provinciales de la provincia de la
  concesión (Huesca 18/19-02 y 03/05; Teruel 18/19-02 y 26/04;
  Zaragoza 03/05). Un sábado lectivo es un sábado dentro del periodo
  lectivo (variantes de sábado de la T07).
- Verano (julio/agosto, T02): fuera del horizonte, no se crea.

Es idempotente: retira antes los servicios «pdf-» y sus viajes.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
from datetime import date, timedelta
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
DATA = RAIZ / "data"
HORIZONTE = date(2027, 6, 18)

FESTIVOS = {
    date(2026, 12, 7), date(2026, 12, 8), date(2026, 12, 25),
    date(2027, 1, 1), date(2027, 1, 6), date(2027, 3, 25),
    date(2027, 3, 26), date(2027, 4, 23), date(2027, 5, 1),
    date(2027, 8, 16), date(2027, 10, 12), date(2027, 11, 1),
    date(2027, 12, 6), date(2027, 12, 8), date(2027, 12, 25),
}
NO_LECTIVO_COMUN = [
    (date(2026, 12, 23), date(2027, 1, 6)),   # Navidad
    (date(2027, 3, 25), date(2027, 4, 2)),    # Semana Santa
]
NO_LECTIVO_PROVINCIAL = {
    "Huesca": {date(2027, 2, 18), date(2027, 2, 19), date(2027, 5, 3)},
    "Teruel": {date(2027, 2, 18), date(2027, 2, 19), date(2027, 4, 26)},
    "Zaragoza": {date(2027, 5, 3)},
}
# Provincia escolar de cada concesión con variantes lectivas (las
# demás no tienen variantes y la provincia no les afecta).
PROVINCIA = {
    "T03": "Huesca", "T04": "Huesca", "T06": "Teruel",
    "T07": "Teruel", "T09": "Teruel", "T10": "Teruel",
    "T11": "Teruel", "T15": "Zaragoza",
}
INDICE_DIA = {"L": 0, "M": 1, "X": 2, "J": 3, "V": 4, "S": 5, "D": 6}
ORDEN_DIAS = ["L", "M", "X", "J", "V", "S", "D", "DF"]


def es_lectivo(codigo: str, dia: date) -> bool:
    if any(desde <= dia <= hasta for desde, hasta in NO_LECTIVO_COMUN):
        return False
    provincia = PROVINCIA.get(codigo)
    if provincia and dia in NO_LECTIVO_PROVINCIAL[provincia]:
        return False
    return True


def fechas_ideales(codigo, dias, lectivo, verano, desde, hasta=HORIZONTE):
    """Fechas en [desde, hasta] que cumplen la regla del PDF."""
    ideales = []
    dia = desde
    while dia <= hasta:
        encaja = False
        for etiqueta in dias:
            if etiqueta == "DF":
                encaja = dia.weekday() == 6 or dia in FESTIVOS
            elif etiqueta in INDICE_DIA:
                encaja = (dia.weekday() == INDICE_DIA[etiqueta]
                          and dia not in FESTIVOS)
            if encaja:
                break
        if encaja:
            if lectivo is True and not es_lectivo(codigo, dia):
                encaja = False
            elif lectivo is False and es_lectivo(codigo, dia):
                encaja = False
            if verano is True and dia.month not in (7, 8):
                encaja = False
        if encaja:
            ideales.append(dia)
        dia += timedelta(days=1)
    return ideales


def _leer(nombre):
    return json.loads(gzip.decompress(
        base64.b64decode((DATA / nombre).read_text(encoding="utf-8"))))


def _escribir(nombre, datos):
    crudo = json.dumps(datos, ensure_ascii=False,
                       separators=(",", ":")).encode("utf-8")
    (DATA / nombre).write_text(
        base64.b64encode(gzip.compress(crudo, mtime=0)).decode("ascii"),
        encoding="utf-8")


def _hora(hora):
    partes = str(hora or "").split(":")
    if len(partes) != 2:
        return ""
    try:
        horas, minutos = int(partes[0]), int(partes[1])
    except ValueError:
        return ""
    if not 0 <= horas < 48 or not 0 <= minutos < 60:
        return ""
    return f"{horas:02d}:{minutos:02d}:00"


def _vigencia(horario):
    fines = []
    for servicio in horario.get("services", {}).values():
        texto = servicio.get("end_date", "")
        if len(texto) == 8:
            fines.append(date(int(texto[:4]), int(texto[4:6]),
                              int(texto[6:])))
    for excepcion in horario.get("exceptions", []):
        texto = excepcion.get("date", "")
        if len(texto) == 8:
            fines.append(date(int(texto[:4]), int(texto[4:6]),
                              int(texto[6:])))
    return max(fines) if fines else None


def _retirar_extension(horario, lookup):
    """Quita servicios pdf- previos y sus viajes (idempotencia)."""
    viejos = {sid for sid in horario.get("services", {})
              if sid.startswith("pdf-")}
    if not viejos:
        return
    for sid in viejos:
        del horario["services"][sid]
    horario["exceptions"] = [
        e for e in horario.get("exceptions", [])
        if e.get("service_id") not in viejos]
    viajes_viejos = {st["trip_id"] for st in horario.get("stop_times", [])
                     if st.get("service_id") in viejos}
    horario["stop_times"] = [
        st for st in horario.get("stop_times", [])
        if st.get("service_id") not in viejos]
    for trip_id in viajes_viejos:
        lookup.get("trips", {}).pop(trip_id, None)


def _servicio_sintetico(horario, codigo, dias, lectivo, verano, fechas):
    ordenados = [d for d in ORDEN_DIAS if d in dias]
    sufijo = "-".join(ordenados) or "sin-dias"
    if lectivo is True:
        sufijo += "-lectivo"
    elif lectivo is False:
        sufijo += "-nolectivo"
    if verano is True:
        sufijo += "-verano"
    service_id = f"pdf-{codigo}-svc-{sufijo}"
    if service_id not in horario["services"]:
        horario["services"][service_id] = {
            "monday": "0", "tuesday": "0", "wednesday": "0",
            "thursday": "0", "friday": "0", "saturday": "0",
            "sunday": "0",
            "start_date": fechas[0].strftime("%Y%m%d"),
            "end_date": HORIZONTE.strftime("%Y%m%d"),
        }
        for fecha in fechas:
            horario["exceptions"].append({
                "service_id": service_id,
                "date": fecha.strftime("%Y%m%d"),
                "exception_type": "1",
            })
    return service_id


def extender_concesion(codigo, correcciones):
    nombre_horario = f"gtfs_{codigo.lower()}_timetable.json.gz.b64"
    nombre_lookup = f"gtfs_{codigo.lower()}_lookup.json.gz.b64"
    horario = _leer(nombre_horario)
    lookup = _leer(nombre_lookup)
    _retirar_extension(horario, lookup)
    vigencia = _vigencia(horario)
    desde = vigencia + timedelta(days=1)
    ruta_por_short = {info["short_name"]: rid
                      for rid, info in horario["routes"].items()}
    viajes_nuevos = 0
    horarios_corr = (correcciones.get("horarios") or {}).get(codigo) or {}
    for short, datos in horarios_corr.items():
        route_id = ruta_por_short.get(short)
        if not route_id:
            continue
        for indice, viaje in enumerate(datos.get("viajes", [])):
            fechas = fechas_ideales(
                codigo, viaje.get("dias", []), viaje.get("lectivo"),
                viaje.get("verano") is True, desde)
            if not fechas:
                continue
            pasos = [(secuencia, str(paso["stop_id"]),
                      _hora(paso.get("hora")))
                     for secuencia, paso in
                     enumerate(viaje.get("paradas", []), start=1)
                     if paso.get("stop_id")]
            if not any(hora for _, _, hora in pasos):
                continue
            servicio = _servicio_sintetico(
                horario, codigo, viaje.get("dias", []),
                viaje.get("lectivo"), viaje.get("verano") is True,
                fechas)
            direccion = str(viaje.get("direccion", 0))
            trip_id = f"corr-{codigo}-{short}-{direccion}-{indice:03d}-pdfext"
            nombre_largo = horario["routes"][route_id]["long_name"]
            for secuencia, stop_id, hora in pasos:
                horario["stop_times"].append({
                    "stop_id": stop_id, "route_id": route_id,
                    "service_id": servicio, "trip_id": trip_id,
                    "direction_id": direccion, "headsign": nombre_largo,
                    "arrival_time": hora, "departure_time": hora,
                    "stop_sequence": str(secuencia),
                })
            lookup.setdefault("trips", {})[trip_id] = {
                str(secuencia): stop_id
                for secuencia, stop_id, _ in pasos}
            viajes_nuevos += 1
    _escribir(nombre_horario, horario)
    _escribir(nombre_lookup, lookup)
    return vigencia, viajes_nuevos


def extender_t05():
    """La T05 no está en correcciones: se extienden sus 4 servicios."""
    codigo = "T05"
    nombre_horario = "gtfs_t05_timetable.json.gz.b64"
    nombre_lookup = "gtfs_t05_lookup.json.gz.b64"
    horario = _leer(nombre_horario)
    lookup = _leer(nombre_lookup)
    _retirar_extension(horario, lookup)
    vigencia = _vigencia(horario)
    desde = vigencia + timedelta(days=1)
    # Regla de cada servicio cargado, leída de sus fechas en ventana:
    # jueves, LMXV, sábado y DF, todos sin variante lectiva.
    reglas = {}
    for st in horario["stop_times"]:
        reglas.setdefault(st["service_id"], set()).add(st["trip_id"])
    activos = {}
    for sid, servicio in horario["services"].items():
        fechas = set()
        inicio = servicio["start_date"]
        fin = servicio["end_date"]
        dia = date(int(inicio[:4]), int(inicio[4:6]), int(inicio[6:]))
        ultimo = date(int(fin[:4]), int(fin[4:6]), int(fin[6:]))
        while dia <= ultimo:
            fechas.add(dia)
            dia += timedelta(days=1)
        activos[sid] = fechas
    for excepcion in horario["exceptions"]:
        texto = excepcion["date"]
        fecha = date(int(texto[:4]), int(texto[4:6]), int(texto[6:]))
        if excepcion["exception_type"] == "1":
            activos.setdefault(excepcion["service_id"], set()).add(fecha)
    viajes_nuevos = 0
    for sid, fechas in activos.items():
        if any(f in FESTIVOS and f.weekday() < 5 for f in fechas):
            dias = ["DF"]
        else:
            dias = [d for d, i in INDICE_DIA.items()
                    if any(f.weekday() == i for f in fechas)]
        futuras = fechas_ideales(codigo, dias, None, False, desde)
        if not futuras:
            continue
        servicio = _servicio_sintetico(
            horario, codigo, dias, None, False, futuras)
        # Clonar cada viaje del servicio sobre el servicio futuro.
        por_viaje = {}
        for st in horario["stop_times"]:
            if st["service_id"] == sid:
                por_viaje.setdefault(st["trip_id"], []).append(st)
        for trip_id, pasos in por_viaje.items():
            nuevo_id = trip_id + "-pdfext"
            for st in pasos:
                clon = dict(st)
                clon["service_id"] = servicio
                clon["trip_id"] = nuevo_id
                horario["stop_times"].append(clon)
            lookup.setdefault("trips", {})[nuevo_id] = dict(
                lookup.get("trips", {}).get(trip_id, {}))
            viajes_nuevos += 1
    _escribir(nombre_horario, horario)
    _escribir(nombre_lookup, lookup)
    return vigencia, viajes_nuevos


def main():
    correcciones = json.loads(
        (DATA / "correcciones_gtfs.json").read_text(encoding="utf-8"))
    for numero in range(1, 16):
        codigo = f"T{numero:02d}"
        if codigo == "T05":
            vigencia, viajes = extender_t05()
        else:
            vigencia, viajes = extender_concesion(codigo, correcciones)
        print(f"{codigo}: vigencia cargada {vigencia} -> "
              f"{HORIZONTE} ({viajes} viajes futuros)")


if __name__ == "__main__":
    main()
