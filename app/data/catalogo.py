"""Catálogo público de concesiones para la API v2.

Añade a ``datasets.construir_catalogo_publico`` el operador y el logo
(DESIGN.md §3.2, F53). Los operadores son los verificados en el diseño;
los logos son ficheros locales de ``static/`` cuando existen (si no hay
logo local, ``logo`` es None y el frontend usa texto).
"""
from __future__ import annotations

from pathlib import Path

from . import datasets as _datasets

# Operadores verificados (DESIGN.md §1.11 F53).
OPERADORES: dict[str, str] = {
    "T01": "Avanza",
    "T02": "Monbus",
    "T03": "Avanza",
    "T04": "Therpasa",
    "T05": "Ágreda Bus / ALSA",
    "T06": "HIFE",
    "T07": "HIFE",
    "T08": "Aragón Sur",
    "T09": "Monbus",
    "T10": "Samar",
    "T11": "Jiménez",
    "T12": "La Veloz / Samar",
    "T13": "Monbus",
    "T14": "Aragón Movilidad (Monbus–LINEcar)",
    "T15": "Therpasa",
}

# Logos locales en static/ (nombre de fichero). Solo los que existen hoy.
LOGOS: dict[str, str] = {
    "T05": "agreda-bus.svg",
    "T12": "la-veloz.svg",
}


def _url_logo(codigo: str) -> str | None:
    fichero = LOGOS.get(codigo)
    if not fichero:
        return None
    ruta = Path(__file__).resolve().parent.parent.parent / "static" / fichero
    if not ruta.is_file():
        return None
    return f"/static/{fichero}"


def construir_catalogo_publico_v2(datasets: dict) -> list[dict]:
    """Catálogo v1 + operador y logo por concesión."""
    catalogo = _datasets.construir_catalogo_publico(datasets)
    for entrada in catalogo:
        codigo = entrada["codigo"]
        entrada["operador"] = OPERADORES.get(codigo, "")
        entrada["logo"] = _url_logo(codigo)
    return catalogo
