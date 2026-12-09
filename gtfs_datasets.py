"""Compatibilidad: reexporta app.data.datasets.

La v1 importaba este modulo directamente (``from gtfs_datasets import ...``);
la implementacion vive ahora en el paquete ``app.data.datasets``.
"""
from app.data.datasets import *  # noqa: F401,F403
from app.data.datasets import (  # noqa: F401
    CATALOGO_CONCESIONES,
    CONCESIONES_CON_TIEMPO_REAL,
    CONCESIONES_REVISADAS,
    COORDENADAS_CORREGIDAS_T05,
    COORDENADAS_CORREGIDAS_T11,
    GRUPOS_PARADAS_FUSIONADAS,
    cargar_datasets_gtfs,
    construir_catalogo_publico,
)
