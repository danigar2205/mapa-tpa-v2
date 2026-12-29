#!/usr/bin/env python3
"""Regenera los datasets de una concesión desde sus datasets actuales
aplicando data/correcciones_gtfs.json (y, opcionalmente, un fragmento
de correcciones aún no fusionado), sin necesitar el ZIP GTFS.

Uso:
  python scripts/regenerar_concesion.py T06 [--fragmento frag.json]
      [--data-dir data] [--salida-dir DIR]

El fragmento tiene la misma estructura que correcciones_gtfs.json pero
solo con las claves de esa concesión; se fusiona sobre las
correcciones cargadas solo para regenerar (no se escribe el fichero
real). Sin --salida-dir escribe en --data-dir.
"""
from __future__ import annotations

import argparse
import base64
import copy
import gzip
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.importar_gtfs import (  # noqa: E402
    aplicar_correcciones_gtfs,
    cargar_correcciones,
    escribir_json_comprimido,
)


def _leer(ruta: Path) -> dict:
    return json.loads(gzip.decompress(base64.b64decode(ruta.read_bytes())))


def _festivos_desde_datasets(data_dir: Path) -> set:
    """Festivos entre semana según los servicios DF de todos los
    datasets (fechas laborables en un servicio que cubre domingos).
    Hace falta mirar todas las concesiones: la T06 no tiene servicio
    de domingos y su servicio de solo festivos parecería laborable."""
    from datetime import date, timedelta

    dias = ("monday", "tuesday", "wednesday", "thursday",
            "friday", "saturday", "sunday")
    # Festivos autonómicos 2027 (Decreto 163/2026), los mismos que
    # scripts/extender_calendario_pdf.py: sin ellos, regenerar tras la
    # extensión de calendario pondría laborables en festivo (p. ej.
    # 06/01/2027 en la T05).
    festivos = {
        date(2027, 1, 1), date(2027, 1, 6), date(2027, 3, 25),
        date(2027, 3, 26), date(2027, 4, 23), date(2027, 5, 1),
    }
    for ruta in sorted(data_dir.glob("gtfs_t*_timetable.json.gz.b64")):
        tt = _leer(ruta)
        fechas: dict[str, set] = {}
        for sid, valores in tt["services"].items():
            if sid.startswith(("corr-", "pdf-")):
                continue
            ini = date(int(valores["start_date"][:4]),
                       int(valores["start_date"][4:6]),
                       int(valores["start_date"][6:]))
            fin = date(int(valores["end_date"][:4]),
                       int(valores["end_date"][4:6]),
                       int(valores["end_date"][6:]))
            ds = set()
            dia = ini
            while dia <= fin:
                if valores[dias[dia.weekday()]] == "1":
                    ds.add(dia)
                dia += timedelta(days=1)
            fechas[sid] = ds
        for exc in tt["exceptions"]:
            if exc["service_id"].startswith(("corr-", "pdf-")):
                continue
            fecha = date(int(exc["date"][:4]), int(exc["date"][4:6]),
                         int(exc["date"][6:]))
            if exc["exception_type"] == "1":
                fechas.setdefault(exc["service_id"], set()).add(fecha)
            else:
                fechas.get(exc["service_id"], set()).discard(fecha)
        for ds in fechas.values():
            if any(d.weekday() == 6 for d in ds):
                festivos |= {d for d in ds if d.weekday() < 5}
    return festivos


def fusionar_fragmento(base: dict, fragmento: dict) -> dict:
    salida = copy.deepcopy(base)
    for clave, valor in fragmento.items():
        if clave in ("paradas_nuevas", "renombres_paradas"):
            existentes = {p.get("stop_id") for p in salida.get(clave, [])}
            salida.setdefault(clave, []).extend(
                p for p in valor if p.get("stop_id") not in existentes)
        elif isinstance(valor, dict):
            salida.setdefault(clave, {}).update(copy.deepcopy(valor))
        elif clave != "descripcion_fragmento":
            salida[clave] = copy.deepcopy(valor)
    return salida


def regenerar(codigo: str, data_dir: Path, salida_dir: Path,
              fragmento: dict | None = None) -> dict:
    codigo = codigo.upper()
    prefijo = f"gtfs_{codigo.lower()}"
    mapa0 = _leer(data_dir / f"{prefijo}_map.json.gz.b64")
    lookup0 = _leer(data_dir / f"{prefijo}_lookup.json.gz.b64")
    tt0 = _leer(data_dir / f"{prefijo}_timetable.json.gz.b64")

    rutas = copy.deepcopy(tt0["routes"])
    paradas: dict[str, dict] = {}
    for lista in mapa0["stops"].values():
        for parada in lista:
            paradas[parada["id"]] = copy.deepcopy(parada)
    # Secuencia por viaje desde el lookup (el timetable GTFS sin
    # corregir no guarda stop_sequence).
    secuencia_por_paso: dict[tuple[str, str], str] = {}
    for trip_id, pasos in lookup0["trips"].items():
        for secuencia, stop_id in pasos.items():
            secuencia_por_paso.setdefault((trip_id, stop_id), secuencia)

    viajes: dict[str, dict[str, str]] = {}
    stop_times: list[dict[str, str]] = []
    servicios: set[str] = set()
    for registro in tt0["stop_times"]:
        registro = dict(registro)
        if "stop_sequence" not in registro:
            registro["stop_sequence"] = secuencia_por_paso.get(
                (registro["trip_id"], registro["stop_id"]), "")
        stop_times.append(registro)
        servicios.add(registro["service_id"])
        viajes.setdefault(registro["trip_id"], {
            "trip_id": registro["trip_id"],
            "route_id": registro["route_id"],
            "service_id": registro["service_id"],
            "direction_id": registro.get("direction_id", ""),
            "trip_headsign": registro.get("headsign", ""),
        })

    calendario_csv = [
        {"service_id": sid, **valores}
        for sid, valores in tt0["services"].items()
    ]
    excepciones_csv = [dict(e) for e in tt0["exceptions"]]

    correcciones = cargar_correcciones(data_dir)
    if fragmento:
        correcciones = fusionar_fragmento(correcciones, fragmento)

    # Idempotencia: los servicios sintéticos de una regeneración
    # anterior (corr-TXX-svc-*) se retiran si solo los usan rutas
    # corregidas (sus viajes se sustituyen); si no, se duplicarían
    # excepciones y quedarían fechas viejas.
    corregidas = set((correcciones.get("horarios") or {}).get(codigo, {}))
    rutas_corregidas = {rid for rid, info in rutas.items()
                        if info["short_name"] in corregidas}
    sinteticos = {
        sid for sid in tt0["services"]
        if sid.startswith(f"corr-{codigo}-svc-")
        and all(r["route_id"] in rutas_corregidas
                for r in stop_times if r["service_id"] == sid)
    }
    if sinteticos:
        calendario_csv = [f for f in calendario_csv
                          if f["service_id"] not in sinteticos]
        excepciones_csv = [e for e in excepciones_csv
                           if e["service_id"] not in sinteticos]
        servicios -= sinteticos
    resumen_corr = aplicar_correcciones_gtfs(
        codigo, correcciones, rutas, paradas, viajes, stop_times,
        calendario_csv, excepciones_csv, servicios,
        festivos_conocidos=_festivos_desde_datasets(data_dir),
    )

    paradas_por_linea: dict[str, dict[str, dict]] = defaultdict(dict)
    lookup_trips: dict[str, dict[str, str]] = defaultdict(dict)
    servicios_usados: set[str] = set()
    paradas_usadas: set[str] = set()
    for registro in stop_times:
        stop_id = registro.get("stop_id", "")
        ruta = rutas.get(registro.get("route_id", ""))
        if not ruta or not stop_id:
            continue
        paradas_usadas.add(stop_id)
        if stop_id in paradas:
            paradas_por_linea[ruta["short_name"]][stop_id] = paradas[stop_id]
        if registro.get("stop_sequence"):
            lookup_trips[registro["trip_id"]][registro["stop_sequence"]] = stop_id
        if registro.get("service_id"):
            servicios_usados.add(registro["service_id"])

    mapa = {
        "routes": rutas,
        "shapes": {},
        "stops": {
            nombre: sorted(lista.values(),
                           key=lambda p: p["name"].casefold())
            for nombre, lista in paradas_por_linea.items()
        },
    }
    lookup = {
        "stops": {sid: paradas[sid]["name"]
                  for sid in paradas_usadas if sid in paradas},
        "trips": dict(lookup_trips),
    }
    horarios = {
        "routes": rutas,
        "services": {
            fila["service_id"]: {
                clave: fila.get(clave, "0")
                for clave in ("monday", "tuesday", "wednesday", "thursday",
                              "friday", "saturday", "sunday",
                              "start_date", "end_date")
            }
            for fila in calendario_csv
            if fila.get("service_id") in servicios_usados
        },
        "exceptions": [
            {"service_id": f.get("service_id", ""),
             "date": f.get("date", ""),
             "exception_type": f.get("exception_type", "")}
            for f in excepciones_csv
            if f.get("service_id") in servicios_usados
        ],
        "stop_times": stop_times,
    }
    if not viajes or not stop_times:
        raise ValueError(f"Sin viajes/pasos para {codigo}; no se escribe.")
    salida_dir.mkdir(parents=True, exist_ok=True)
    escribir_json_comprimido(salida_dir / f"{prefijo}_map.json.gz.b64", mapa)
    escribir_json_comprimido(salida_dir / f"{prefijo}_lookup.json.gz.b64", lookup)
    escribir_json_comprimido(
        salida_dir / f"{prefijo}_timetable.json.gz.b64", horarios)
    return {
        "rutas": len(rutas),
        "paradas": len({sid for lista in paradas_por_linea.values()
                        for sid in lista}),
        "viajes": len(viajes),
        "pasos": len(stop_times),
        **resumen_corr,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("concesion")
    parser.add_argument("--fragmento", type=Path)
    parser.add_argument("--data-dir", type=Path,
                        default=Path(__file__).resolve().parents[1] / "data")
    parser.add_argument("--salida-dir", type=Path)
    args = parser.parse_args()
    fragmento = (json.loads(args.fragmento.read_text(encoding="utf-8"))
                 if args.fragmento else None)
    resumen = regenerar(args.concesion, args.data_dir,
                        args.salida_dir or args.data_dir, fragmento)
    print(args.concesion.upper(), resumen)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
