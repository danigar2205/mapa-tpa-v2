#!/usr/bin/env python3
"""Volcado canonico de los datos servidos por la app v1 o la v2.

Auditoria de paridad (fase 6): extrae de CADA app, con su propio codigo de
carga y sus propios endpoints, todo lo que sirve sobre las concesiones
revisadas (T01, T02, T03, T04, T05, T12, T13, T14; la T02, la T03
  y la T04 solo en la v2):

- rutas (mapa y horario), servicios y excepciones (dias de circulacion),
- expediciones completas (viajes: ruta, sentido, servicio, paradas en
  orden con horas de llegada/salida),
- paradas (nombres del lookup y coordenadas servidas en el mapa),
- recorridos HTTP (``/api/recorrido`` en v1, ``/api/v2/lineas/.../recorrido``
  en v2) y catalogo de concesiones (menu),
- constantes de tiempo real y concesiones revisadas, y resumen de
  ``data/correcciones_gtfs.json``.

Uso::

    python scripts/volcar_canonico.py --app v1 --salida /tmp/canonico-v1.json
    python scripts/volcar_canonico.py --app v2 --salida /tmp/canonico-v2.json

Solo lectura: no modifica ni la v1 ni la v2 ni sus datos. La v1 se importa
desde ~/workspace/mapa-tpa (solo lectura, es la referencia).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

V2_ROOT = Path(__file__).resolve().parent.parent
V1_ROOT = Path("/home/hatch/workspace/mapa-tpa")
CONCESIONES = ("T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15")
# Menú de la v1 EN VIVO (PR #65; verificado en vivo 2026-12-10). El
# árbol local de la v1 está en PR #63 y su catálogo sirve las 15
# concesiones como disponibles, así que no refleja el menú real: las
# revisadas de la v1 no se derivan de su catálogo local.
REVISADAS_V1_EN_VIVO = ["T01", "T05", "T12", "T13", "T14"]
# Vigencia del GTFS 2026-12-03 (misma que sirve /api/v2/estado).
VIGENCIA_GTFS_HASTA = date(2027, 1, 3)


def _fecha_recorrido() -> str:
    """Próximo miércoles en Europe/Madrid dentro de la vigencia GTFS.

    La auditoría pide los recorridos con ``?fecha=`` y una fecha
    pasada devuelve 400 (I12), así que el volcado salía sin
    "sentidos" (la fecha fija 2026-12-09 ya pasó). El miércoles
    conserva el patrón de servicio LMXJV de esa fecha fija.
    """
    hoy = datetime.now(ZoneInfo("Europe/Madrid")).date()
    dias = (2 - hoy.weekday()) % 7  # 2 = miércoles; hoy si es miércoles
    fecha = hoy + timedelta(days=dias)
    if fecha > VIGENCIA_GTFS_HASTA:
        # Ya no queda ningún miércoles en la vigencia: último día
        # válido (el patrón LMXJV se pierde, pero el recorrido sigue
        # respondiendo 200).
        fecha = VIGENCIA_GTFS_HASTA
    return fecha.isoformat()


FECHA_RECORRIDO = _fecha_recorrido()


def _viajes_canonicos(horario: dict) -> dict:
    """Expediciones canonicas desde los stop_times del horario."""
    viajes: dict[str, dict] = {}
    for registro in horario.get("stop_times", []):
        trip_id = str(registro.get("trip_id") or "")
        if not trip_id:
            continue
        viaje = viajes.setdefault(trip_id, {
            "route_id": str(registro.get("route_id") or ""),
            "service_id": str(registro.get("service_id") or ""),
            "direction_id": str(registro.get("direction_id") or ""),
            "headsign": str(registro.get("headsign") or ""),
            "paradas": [],
        })
        try:
            secuencia = int(registro.get("stop_sequence") or 0)
        except (TypeError, ValueError):
            secuencia = 0
        viaje["paradas"].append([
            secuencia,
            str(registro.get("stop_id") or ""),
            str(registro.get("arrival_time") or ""),
            str(registro.get("departure_time") or ""),
        ])
    for viaje in viajes.values():
        viaje["paradas"].sort(key=lambda paso: paso[0])
    return viajes


def _paradas_mapa(mapa: dict) -> dict:
    """Paradas servidas en el mapa: id -> nombre, coords, lineas, grupo."""
    paradas: dict[str, dict] = {}
    for nombre_linea, lista in (mapa.get("stops") or {}).items():
        if not isinstance(lista, list):
            continue
        for parada in lista:
            if not isinstance(parada, dict):
                continue
            sid = str(parada.get("id") or parada.get("stop_id") or "")
            if not sid:
                continue
            entrada = paradas.setdefault(sid, {
                "name": parada.get("name", ""),
                "lat": parada.get("lat"),
                "lon": parada.get("lon"),
                "lineas": [],
                "stop_ids": None,
            })
            if nombre_linea not in entrada["lineas"]:
                entrada["lineas"].append(nombre_linea)
            grupo = parada.get("stop_ids")
            if grupo:
                entrada["stop_ids"] = sorted(str(v) for v in grupo)
    for entrada in paradas.values():
        entrada["lineas"] = sorted(entrada["lineas"])
    return paradas


def _normalizar_recorrido(datos: dict) -> dict:
    """Subconjunto comun de /api/recorrido (v1) y /api/v2/.../recorrido."""
    return {
        "concesion": datos.get("concesion"),
        "linea": datos.get("linea"),
        "long_name": datos.get("long_name"),
        "a_demanda": bool(datos.get("a_demanda")),
        "telefono_reserva": datos.get("telefono_reserva") or "",
        "nota_reserva": datos.get("nota_reserva") or "",
        "paradas_a_demanda": sorted(
            str(v) for v in (datos.get("paradas_a_demanda") or [])),
        "sentidos": [
            {
                "direccion": sentido.get("direccion"),
                "destino": sentido.get("destino"),
                "paradas": [
                    {"id": str(p.get("id") or ""),
                     "name": p.get("name", ""),
                     "a_demanda": bool(p.get("a_demanda"))}
                    for p in (sentido.get("paradas") or [])
                ],
                "tramos_a_demanda": sentido.get("tramos_a_demanda") or [],
            }
            for sentido in (datos.get("sentidos") or [])
        ],
    }


def _resumen_correcciones(data_dir: Path) -> dict:
    ruta = data_dir / "correcciones_gtfs.json"
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"error": "no legible"}
    return {
        "version": datos.get("version"),
        "horarios": {cod: sorted(rutas)
                     for cod, rutas in (datos.get("horarios") or {}).items()},
        "eliminadas": {cod: sorted(rutas)
                       for cod, rutas in (datos.get("eliminadas") or {}).items()},
        "a_demanda": {cod: sorted(lineas)
                      for cod, lineas in (datos.get("a_demanda") or {}).items()},
        "a_demanda_paradas": {
            cod: {linea: sorted(
                      f"{p.get('stop_id')}@{p.get('direccion')}"
                      if isinstance(p, dict) else str(p) for p in paradas)
                  for linea, paradas in lineas.items()}
            for cod, lineas in (datos.get("a_demanda_paradas") or {}).items()},
        "telefonos_demanda": datos.get("telefonos_demanda") or {},
        "notas_reserva": {
            cod: {linea: nota for linea, nota in notas.items()}
            for cod, notas in (datos.get("notas_reserva") or {}).items()},
        "renombres_paradas": datos.get("renombres_paradas") or [],
        "paradas_nuevas": datos.get("paradas_nuevas") or [],
    }


def volcar_v1() -> dict:
    sys.path.insert(0, str(V1_ROOT))
    import app as v1  # noqa: PLC0415  (modulo v1, solo lectura)
    import gtfs_datasets as gtfs_v1  # noqa: PLC0415

    cliente = v1.app.test_client()
    concesiones: dict[str, dict] = {}
    recorridos: dict[str, dict] = {}
    for codigo in CONCESIONES:
        dataset = v1.obtener_dataset_gtfs(codigo)
        horario = dataset.get("schedule") or {}
        mapa = dataset.get("map") or {}
        rutas = {}
        for rid, info in (mapa.get("routes") or {}).items():
            rutas[str(info.get("short_name") or rid)] = {
                "route_id": rid,
                "long_name": info.get("long_name", ""),
                "a_demanda": bool(info.get("a_demanda")),
                "telefono_reserva": info.get("telefono_reserva") or "",
                "nota_reserva": info.get("nota_reserva") or "",
                "a_demanda_paradas": sorted(
                    str(v) for v in (info.get("a_demanda_paradas") or [])),
            }
        recorridos[codigo] = {}
        for nombre in sorted(rutas):
            resp = cliente.get(f"/api/recorrido/{codigo}/{nombre}")
            if resp.status_code != 200:
                recorridos[codigo][nombre] = {"error_http": resp.status_code}
                continue
            recorridos[codigo][nombre] = _normalizar_recorrido(resp.get_json())
        concesiones[codigo] = {
            "rutas": rutas,
            "rutas_horario": sorted(
                str(info.get("short_name") or rid)
                for rid, info in ((horario.get("routes") or {}).items())),
            "servicios": horario.get("services") or {},
            "excepciones": sorted(
                (str(e.get("service_id") or ""), str(e.get("date") or ""),
                 str(e.get("exception_type") or ""))
                for e in (horario.get("exceptions") or [])),
            "viajes": _viajes_canonicos(horario),
            "viajes_lookup": {
                str(tid): {str(k): str(v) for k, v in pasos.items()}
                for tid, pasos in
                ((dataset.get("lookup") or {}).get("trips") or {}).items()},
            "paradas_lookup": {
                str(k): str(v)
                for k, v in ((dataset.get("lookup") or {}).get("stops") or {}).items()},
            "paradas_mapa": _paradas_mapa(mapa),
        }
    catalogo = cliente.get("/api/concesiones").get_json() or {}
    eliminadas_http = {}
    for codigo, lineas in (("T13", ("T13-25", "T13-59")),
                           ("T12", ("T12-04", "T12-21", "T12-22",
                                    "T12-52", "T12-54", "T12-55")),
                           ("T03", ("T03-11",)),
                           ("T06", ("T06-23", "T06-62"))):
        eliminadas_http[codigo] = {
            linea: cliente.get(f"/api/recorrido/{codigo}/{linea}").status_code
            for linea in lineas}
    return {
        "app": "v1",
        "concesiones": concesiones,
        "recorridos_http": recorridos,
        "eliminadas_http": eliminadas_http,
        "catalogo": {
            str(c.get("codigo")): {
                "disponible": bool(c.get("disponible")),
                "estado": c.get("estado"),
                "funciones": c.get("funciones") or {},
            } for c in (catalogo.get("concesiones") or [])},
        # Revisadas de la v1 EN VIVO (ver REVISADAS_V1_EN_VIVO): el
        # árbol local no define CONCESIONES_REVISADAS en
        # gtfs_datasets.py (HEAD, PR #63) y su catálogo sirve las 15
        # como disponibles, así que no se deriva de él.
        "revisadas": list(REVISADAS_V1_EN_VIVO),
        "tiempo_real": sorted(str(c) for c in gtfs_v1.CONCESIONES_CON_TIEMPO_REAL),
        "fuentes_rt": sorted(v1.FUENTES_GTFSRT_POR_CONCESION.keys()),
        "correcciones": _resumen_correcciones(V1_ROOT / "data"),
    }


def volcar_v2() -> dict:
    sys.path.insert(0, str(V2_ROOT))
    from app import app as flask_app  # noqa: PLC0415
    from app import state  # noqa: PLC0415
    from app.data import datasets as ds_mod  # noqa: PLC0415
    from app import config as cfg  # noqa: PLC0415

    cliente = flask_app.test_client()
    concesiones: dict[str, dict] = {}
    recorridos: dict[str, dict] = {}
    for codigo in CONCESIONES:
        dataset = state.obtener_dataset_gtfs(codigo)
        horario = dataset.get("schedule") or {}
        mapa = dataset.get("map") or {}
        rutas = {}
        for rid, info in (mapa.get("routes") or {}).items():
            rutas[str(info.get("short_name") or rid)] = {
                "route_id": rid,
                "long_name": info.get("long_name", ""),
                "a_demanda": bool(info.get("a_demanda")),
                "telefono_reserva": info.get("telefono_reserva") or "",
                "nota_reserva": info.get("nota_reserva") or "",
                "a_demanda_paradas": sorted(
                    str(v) for v in (info.get("a_demanda_paradas") or [])),
            }
        recorridos[codigo] = {}
        for nombre in sorted(rutas):
            resp = cliente.get(
                f"/api/v2/lineas/{codigo}/{nombre}/recorrido"
                f"?fecha={FECHA_RECORRIDO}")
            if resp.status_code != 200:
                recorridos[codigo][nombre] = {"error_http": resp.status_code}
                continue
            recorridos[codigo][nombre] = _normalizar_recorrido(resp.get_json())
        concesiones[codigo] = {
            "rutas": rutas,
            "rutas_horario": sorted(
                str(info.get("short_name") or rid)
                for rid, info in ((horario.get("routes") or {}).items())),
            "servicios": horario.get("services") or {},
            "excepciones": sorted(
                (str(e.get("service_id") or ""), str(e.get("date") or ""),
                 str(e.get("exception_type") or ""))
                for e in (horario.get("exceptions") or [])),
            "viajes": _viajes_canonicos(horario),
            "viajes_lookup": {
                str(tid): {str(k): str(v) for k, v in pasos.items()}
                for tid, pasos in
                ((dataset.get("lookup") or {}).get("trips") or {}).items()},
            "paradas_lookup": {
                str(k): str(v)
                for k, v in ((dataset.get("lookup") or {}).get("stops") or {}).items()},
            "paradas_mapa": _paradas_mapa(mapa),
        }
    catalogo = cliente.get("/api/v2/concesiones").get_json() or {}
    estado = cliente.get("/api/v2/estado").get_json() or {}
    eliminadas_http = {}
    for codigo, lineas in (("T13", ("T13-25", "T13-59")),
                           ("T12", ("T12-04", "T12-21", "T12-22",
                                    "T12-52", "T12-54", "T12-55")),
                           ("T03", ("T03-11",)),
                           ("T06", ("T06-23", "T06-62"))):
        eliminadas_http[codigo] = {
            linea: cliente.get(
                f"/api/v2/lineas/{codigo}/{linea}/recorrido").status_code
            for linea in lineas}
    return {
        "app": "v2",
        "concesiones": concesiones,
        "recorridos_http": recorridos,
        "eliminadas_http": eliminadas_http,
        "catalogo": {
            str(c.get("codigo")): {
                "disponible": bool(c.get("disponible")),
                "estado": c.get("estado"),
                "funciones": c.get("funciones") or {},
            } for c in (catalogo.get("concesiones") or [])},
        "revisadas": sorted(str(c) for c in ds_mod.CONCESIONES_REVISADAS),
        "tiempo_real": sorted(str(c) for c in ds_mod.CONCESIONES_CON_TIEMPO_REAL),
        "fuentes_rt": sorted(cfg.FUENTES_GTFSRT_POR_CONCESION.keys()),
        "estado_tiempo_real": estado.get("tiempo_real_concesiones"),
        "correcciones": _resumen_correcciones(Path(state.DATA_DIR)),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", choices=("v1", "v2"), required=True)
    parser.add_argument("--salida", required=True)
    args = parser.parse_args()
    datos = volcar_v1() if args.app == "v1" else volcar_v2()
    ruta = Path(args.salida)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(json.dumps(datos, ensure_ascii=False, sort_keys=True),
                    encoding="utf-8")
    viajes = sum(len(c["viajes"]) for c in datos["concesiones"].values())
    print(f"{args.app}: {viajes} expediciones volcadas -> {ruta}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
