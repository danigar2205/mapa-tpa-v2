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

from . import datasets as datasets


def construir_indice_viajes_gtfs(dataset):
    """Índice trip_id -> (headsign, direction_id) desde los stop_times GTFS."""
    indice = {}
    for registro in dataset.get("schedule", {}).get("stop_times", []):
        trip_id = str(registro.get("trip_id") or "")
        if not trip_id or trip_id in indice:
            continue
        headsign = str(registro.get("headsign") or "").strip() or None
        direction_id = registro.get("direction_id")
        try:
            direction_id = (
                int(direction_id)
                if direction_id is not None and str(direction_id).strip() != ""
                else None
            )
        except (TypeError, ValueError):
            direction_id = None
        if direction_id not in (0, 1):
            direction_id = None
        indice[trip_id] = (headsign, direction_id)
    return indice
