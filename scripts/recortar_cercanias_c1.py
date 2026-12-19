#!/usr/bin/env python3
"""Recorta el GTFS de Cercanías de Renfe a la C1 de Zaragoza.

Uso:
    python3 scripts/recortar_cercanias_c1.py <zip_gtfs> [salida.json]

Lee el zip completo de Renfe Cercanías (p. ej.
20261218_050013_RENFE_CERCA_0_0dse.zip, 15 MB con stop_times de
274 MB) en streaming y deja solo la línea C1 del núcleo de Zaragoza
(rutas 70T0001C1, 70T0002C1, 70T0005C1 y 70T0006C1) en
data/cercanias_c1.json: las 6 estaciones, el calendario por fecha,
los viajes con parada útil en esas estaciones (origen y destino
reales según stop_times: muchos son parciales Delicias-Miraflores,
no Casetas-Miraflores) y los trazados simplificados.

Solo se conservan viajes con al menos 2 paradas en las 6 estaciones;
los viajes sin stop_times o con una sola parada no son expediciones
utilizables y se descartan (se cuentan en el resumen impreso).
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import zipfile
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

# Orden canónico Casetas -> Miraflores: decide el sentido de cada
# viaje (0 hacia Miraflores, 1 hacia Casetas) por su primera y su
# última parada real, no por la ruta (la 70T0001C1 también trae
# parciales Miraflores-Delicias).
ESTACIONES_ORDEN = ["70800", "70801", "04040", "70806", "70807", "71100"]

# Nombre para enseñar en la web (convención «Localidad. Detalle» de
# las paradas de autobús), localidad y nombre corto de destino. El
# nombre oficial de Renfe se guarda aparte, tal cual viene en el GTFS.
NOMBRES = {
    "70800": ("Casetas. Estación de tren", "Casetas", "Casetas"),
    "70801": ("Utebo. Estación de tren", "Utebo", "Utebo"),
    "04040": ("Zaragoza. Delicias (tren C1)", "Zaragoza",
              "Zaragoza Delicias"),
    "70806": ("Zaragoza. Portillo (tren C1)", "Zaragoza",
              "Zaragoza-Portillo"),
    "70807": ("Zaragoza. Goya (tren C1)", "Zaragoza", "Zaragoza-Goya"),
    "71100": ("Zaragoza. Miraflores (tren C1)", "Zaragoza",
              "Zaragoza-Miraflores"),
}

ATRIBUCION = "Datos: Renfe Operadora, CC BY 4.0"


def _filas(zf, nombre):
    """Filas CSV de un fichero del zip, con claves y valores sin
    los espacios de relleno que trae el GTFS de Renfe."""
    with zf.open(nombre) as fichero:
        texto = io.TextIOWrapper(fichero, encoding="utf-8-sig",
                                 newline="")
        for fila in csv.DictReader(texto):
            yield {
                (clave or "").strip(): (valor.strip()
                                        if isinstance(valor, str)
                                        else valor)
                for clave, valor in fila.items() if clave
            }


def _segundos(hora):
    """Segundos desde medianoche de una hora GTFS (puede pasar de 24)."""
    try:
        horas, minutos, segundos = (int(p) for p in hora.split(":"))
    except (AttributeError, ValueError):
        return None
    return horas * 3600 + minutos * 60 + segundos


def _fechas_servicio(fila):
    """Fechas concretas en las que circula un service_id.

    En este GTFS cada service_id es un único día (start=end), pero se
    expande el rango general por si Renfe cambia el formato.
    """
    try:
        desde = date(int(fila["start_date"][:4]),
                     int(fila["start_date"][4:6]),
                     int(fila["start_date"][6:8]))
        hasta = date(int(fila["end_date"][:4]),
                     int(fila["end_date"][4:6]),
                     int(fila["end_date"][6:8]))
    except (KeyError, ValueError, IndexError):
        return []
    dias = [fila.get(dia) == "1" for dia in (
        "monday", "tuesday", "wednesday", "thursday", "friday",
        "saturday", "sunday")]
    fechas = []
    actual = desde
    while actual <= hasta:
        if dias[actual.weekday()]:
            fechas.append(actual)
        actual += timedelta(days=1)
    return fechas


def _simplificar(puntos, tolerancia=0.00007):
    """Douglas-Peucker sobre (lat, lon): ~7 m de tolerancia, de sobra
    para dibujar el trazado y mucho más ligero que los 188 puntos."""
    if len(puntos) <= 2:
        return list(puntos)

    def distancia(punto, a, b):
        ax, ay = a[1], a[0]
        bx, by = b[1], b[0]
        px, py = punto[1], punto[0]
        dx, dy = bx - ax, by - ay
        if dx == 0 and dy == 0:
            return ((px - ax) ** 2 + (py - ay) ** 2) ** 0.5
        t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy)
                         / (dx * dx + dy * dy)))
        return ((px - (ax + t * dx)) ** 2
                + (py - (ay + t * dy)) ** 2) ** 0.5

    def recortar(segmento):
        if len(segmento) <= 2:
            return list(segmento)
        a, b = segmento[0], segmento[-1]
        distancias = [distancia(p, a, b) for p in segmento[1:-1]]
        mayor = max(distancias)
        if mayor <= tolerancia:
            return [a, b]
        corte = distancias.index(mayor) + 1
        return (recortar(segmento[:corte + 1])[:-1]
                + recortar(segmento[corte:]))

    return recortar(puntos)


def recortar(ruta_zip):
    with zipfile.ZipFile(ruta_zip) as zf:
        rutas = {}
        for fila in _filas(zf, "routes.txt"):
            # Núcleo 70 (Zaragoza), línea C1: 70T0001C1, 70T0002C1,
            # 70T0005C1 y 70T0006C1 en el zip de 2026-12-18.
            if (fila.get("route_id", "").startswith("70T")
                    and fila.get("route_short_name") == "C1"):
                rutas[fila["route_id"]] = {
                    "route_id": fila["route_id"],
                    "linea": "C1",
                    "nombre_largo": " ".join(
                        (fila.get("route_long_name") or "").split()),
                    "color": "#" + (fila.get("route_color")
                                    or "D90724").lstrip("#"),
                }
        if not rutas:
            raise SystemExit("No hay rutas C1 del núcleo 70 en el zip")

        estaciones = {}
        for fila in _filas(zf, "stops.txt"):
            if fila.get("stop_id") in NOMBRES:
                nombre, localidad, corto = NOMBRES[fila["stop_id"]]
                estaciones[fila["stop_id"]] = {
                    "id": fila["stop_id"],
                    "stop_id": "renfe:" + fila["stop_id"],
                    "nombre": nombre,
                    "nombre_oficial": fila.get("stop_name") or corto,
                    "nombre_corto": corto,
                    "localidad": localidad,
                    "lat": float(fila["stop_lat"]),
                    "lon": float(fila["stop_lon"]),
                    "orden": ESTACIONES_ORDEN.index(fila["stop_id"]),
                }
        faltan = [e for e in ESTACIONES_ORDEN if e not in estaciones]
        if faltan:
            raise SystemExit("Faltan estaciones en stops.txt: "
                             + ", ".join(faltan))

        viajes_base = {}
        servicios = set()
        for fila in _filas(zf, "trips.txt"):
            if fila.get("route_id") in rutas:
                viajes_base[fila["trip_id"]] = fila
                servicios.add(fila.get("service_id"))

        calendario = {}
        fecha_por_servicio = {}
        for fila in _filas(zf, "calendar.txt"):
            if fila.get("service_id") not in servicios:
                continue
            for fecha in _fechas_servicio(fila):
                calendario[fecha.isoformat()] = fila["service_id"]
                fecha_por_servicio.setdefault(
                    fila["service_id"], []).append(fecha)

        paradas_por_viaje = defaultdict(list)
        for fila in _filas(zf, "stop_times.txt"):
            if (fila.get("trip_id") in viajes_base
                    and fila.get("stop_id") in estaciones):
                paradas_por_viaje[fila["trip_id"]].append(fila)

        trazados_crudos = defaultdict(list)
        for fila in _filas(zf, "shapes.txt"):
            if fila.get("shape_id") in ("70_C1", "70_C1_INV"):
                trazados_crudos[fila["shape_id"]].append((
                    int(fila.get("shape_pt_sequence") or 0),
                    float(fila["shape_pt_lat"]),
                    float(fila["shape_pt_lon"]),
                ))

    viajes = []
    descartados = Counter()
    for trip_id, base in viajes_base.items():
        paradas = sorted(
            paradas_por_viaje.get(trip_id, []),
            key=lambda f: int(f.get("stop_sequence") or 0))
        if len(paradas) < 2:
            descartados["sin_paradas_utiles"] += 1
            continue
        origen = paradas[0]["stop_id"]
        destino = paradas[-1]["stop_id"]
        if origen == destino:
            descartados["origen_igual_destino"] += 1
            continue
        direccion = (0 if ESTACIONES_ORDEN.index(origen)
                     < ESTACIONES_ORDEN.index(destino) else 1)
        fechas = fecha_por_servicio.get(base.get("service_id"), [])
        if not fechas:
            descartados["sin_fecha"] += 1
            continue
        # Un viaje por fecha de su service_id (en este GTFS, una).
        for fecha in fechas:
            viajes.append({
                "trip_id": trip_id,
                "route_id": base["route_id"],
                "service_id": base.get("service_id"),
                "fecha": fecha.isoformat(),
                "direccion": direccion,
                "origen": origen,
                "destino": destino,
                "shape_id": base.get("shape_id") or None,
                "accesible": base.get("wheelchair_accessible") == "1",
                # [estación, llegada_seg, salida_seg] desde medianoche
                # del día de servicio (puede pasar de 86400).
                "paradas": [
                    [p["stop_id"], _segundos(p.get("arrival_time")),
                     _segundos(p.get("departure_time"))]
                    for p in paradas
                ],
            })
    viajes.sort(key=lambda v: (
        v["fecha"],
        v["paradas"][0][2] if v["paradas"][0][2] is not None else 0,
        v["trip_id"]))

    trazados = {}
    for shape_id, puntos in sorted(trazados_crudos.items()):
        ordenados = [(lat, lon) for _, lat, lon in sorted(puntos)]
        simplificados = _simplificar(ordenados)
        trazados[shape_id] = [
            [round(lat, 6), round(lon, 6)] for lat, lon in simplificados]

    fechas = sorted(calendario)
    datos = {
        "version": 1,
        "linea": "C1",
        "concesion": "RENFE",
        "operador": "Renfe Cercanías",
        "color": "#D90724",
        "atribucion": ATRIBUCION,
        "fuente": Path(ruta_zip).name,
        "vigencia": {
            "desde": fechas[0] if fechas else None,
            "hasta": fechas[-1] if fechas else None,
        },
        "estaciones": [estaciones[e] for e in ESTACIONES_ORDEN],
        "rutas": [rutas[r] for r in sorted(rutas)],
        "calendario": {f: calendario[f] for f in fechas},
        "viajes": viajes,
        "trazados": trazados,
    }
    resumen = {
        "rutas": sorted(rutas),
        "viajes_en_zip": len(viajes_base),
        "viajes_guardados": len(viajes),
        "descartados": dict(descartados),
        "fechas": (fechas[0], fechas[-1]) if fechas else None,
        "trazados": {k: len(v) for k, v in trazados.items()},
    }
    return datos, resumen


def escribir(datos, ruta_salida):
    """JSON compacto y legible: cabecera y estaciones con sangría,
    un viaje por línea y un trazado por línea."""
    cabecera = {k: v for k, v in datos.items()
                if k not in ("viajes", "trazados")}
    texto_cabecera = json.dumps(cabecera, ensure_ascii=False, indent=1)
    # Quitar la llave final para seguir escribiendo el objeto.
    lineas = [texto_cabecera.rstrip()[:-1].rstrip() + ","]
    lineas.append(' "viajes": [')
    viajes = datos["viajes"]
    for i, viaje in enumerate(viajes):
        coma = "," if i < len(viajes) - 1 else ""
        lineas.append("  " + json.dumps(
            viaje, ensure_ascii=False, separators=(",", ": ")) + coma)
    lineas.append(" ],")
    lineas.append(' "trazados": {')
    trazados = list(datos["trazados"].items())
    for i, (shape_id, puntos) in enumerate(trazados):
        coma = "," if i < len(trazados) - 1 else ""
        lineas.append("  " + json.dumps(shape_id) + ": " + json.dumps(
            puntos, separators=(",", ":")) + coma)
    lineas.append(" }")
    lineas.append("}")
    ruta_salida.parent.mkdir(parents=True, exist_ok=True)
    ruta_salida.write_text("\n".join(lineas) + "\n", encoding="utf-8")


def main(argv=None):
    raiz = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", help="zip GTFS de Renfe Cercanías")
    parser.add_argument(
        "salida", nargs="?",
        default=str(raiz / "data" / "cercanias_c1.json"),
        help="JSON de salida (por defecto data/cercanias_c1.json)")
    args = parser.parse_args(argv)
    datos, resumen = recortar(args.zip)
    escribir(datos, Path(args.salida))
    print(json.dumps(resumen, ensure_ascii=False, indent=1))
    print("Escrito", args.salida)
    return 0


if __name__ == "__main__":
    sys.exit(main())
