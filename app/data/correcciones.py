"""Lectura de ``data/correcciones_gtfs.json`` (referencia, solo lectura).

Las correcciones (horarios reconstruidos desde los PDF oficiales, rutas
eliminadas, demanda, notas de reserva, renombres) ya vienen aplicadas
(*baked*) en los datasets por el importador; en runtime NO se reescriben
horarios. Este módulo solo expone el contenido del fichero para
información (versión de los datos, teléfonos, notas) y validación.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger(__name__)


def ruta_correcciones(data_dir: str | Path | None = None) -> Path:
    if data_dir is not None:
        return Path(data_dir) / "correcciones_gtfs.json"
    return Path(__file__).resolve().parent.parent.parent / "data" / "correcciones_gtfs.json"


def cargar_correcciones(data_dir: str | Path | None = None) -> dict[str, Any]:
    """Lee data/correcciones_gtfs.json; si falta o es inválido, {} + aviso."""
    ruta = ruta_correcciones(data_dir)
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        LOGGER.warning("No se pudo leer %s: %s", ruta, exc)
        return {}
    if not isinstance(datos, dict):
        LOGGER.warning("%s no contiene un objeto.", ruta)
        return {}
    return datos


def resumen_correcciones(correcciones: dict[str, Any]) -> dict[str, Any]:
    """Resumen verificable del contenido (conteos, sin horarios)."""
    horarios = correcciones.get("horarios") or {}
    eliminadas = correcciones.get("eliminadas") or {}
    a_demanda = correcciones.get("a_demanda") or {}
    a_demanda_paradas = correcciones.get("a_demanda_paradas") or {}
    return {
        "version": correcciones.get("version"),
        "fuentes": list((correcciones.get("fuentes") or {}).keys()),
        "rutas_reconstruidas": {
            codigo: len(rutas) for codigo, rutas in horarios.items()
        },
        "eliminadas": {
            codigo: len(rutas) for codigo, rutas in eliminadas.items()
        },
        "lineas_a_demanda": {
            codigo: len(lineas) for codigo, lineas in a_demanda.items()
        },
        "lineas_con_paradas_a_demanda": {
            codigo: len(lineas)
            for codigo, lineas in a_demanda_paradas.items()
        },
        "paradas_nuevas": len(correcciones.get("paradas_nuevas") or []),
        "renombres_paradas": len(correcciones.get("renombres_paradas") or []),
        "telefonos_demanda": correcciones.get("telefonos_demanda") or {},
        "notas_reserva": {
            codigo: list(notas.keys())
            for codigo, notas in (correcciones.get("notas_reserva") or {}).items()
        },
    }


def version_correcciones(data_dir: str | Path | None = None):
    """Solo la ``version`` del fichero, sin parsear los 2,5 MB.

    /api/v2/estado solo necesita la versión y leer+parsear el JSON
    entero costaba ~200 ms en local (segundos en la CPU gratuita)
    en la primera petición tras cada arranque. La versión va al
    principio del fichero; si no se encuentra ahí se cae a la
    lectura completa, así un cambio de formato no rompe nada.
    """
    ruta = ruta_correcciones(data_dir)
    try:
        with ruta.open("rb") as fichero:
            cabeza = fichero.read(4096).decode("utf-8", "ignore")
    except OSError:
        return None
    coincidencia = re.search(r'"version"\s*:\s*(\d+)', cabeza)
    if coincidencia:
        return int(coincidencia.group(1))
    return cargar_correcciones(data_dir).get("version")
