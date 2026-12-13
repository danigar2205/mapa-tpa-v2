"""Shim de compatibilidad con las rutas v1 (DESIGN.md §3.1).

La interfaz del mapa en vivo (templates/index.html) y clientes antiguos
usan las rutas ``/api/...`` de la v1. El shim las mantiene respondiendo
exactamente igual, delegando en los handlers de la API v2 (misma logica,
sin duplicarla). Tambien se registra bajo ``/api/v1/...``.

Es temporal: se retira cuando la v2 sustituya a la v1 en produccion
(decision D-12 del diseno: 30 dias tras el cutover). No anade funciones
nuevas salvo ``/paradas/<id>/salidas``, que la v1 no tenia.
"""
from __future__ import annotations

from flask import Blueprint, jsonify

from .. import state as state
from ..data import datasets as datasets
from ..gtfsrt import vehiculos as vehiculos
from . import buzon as buzon_api
from . import paradas as api_paradas
from . import v2 as api_v2


def crear_blueprint_compat(prefijo: str) -> Blueprint:
    """Crea el blueprint de compatibilidad para un prefijo dado."""
    nombre = "compat_" + (prefijo.strip("/").replace("/", "_") or "api")
    bp = Blueprint(nombre, __name__, url_prefix=prefijo)

    @bp.route("/concesiones", methods=["GET"])
    def concesiones():
        return api_v2.get_concesiones()

    @bp.route("/mapa/<linea>", methods=["GET"])
    def mapa(linea):
        return api_v2.get_mapa_lineas(linea)

    @bp.route("/recorrido/<concesion>/<linea>", methods=["GET"])
    def recorrido(concesion, linea):
        return api_v2.get_recorrido_linea(concesion, linea)

    @bp.route("/paradas/<stop_id>/llegadas", methods=["GET"])
    def llegadas(stop_id):
        return api_v2.get_llegadas_parada(stop_id)

    @bp.route("/paradas/<stop_id>/horarios", methods=["GET"])
    def horarios(stop_id):
        return api_v2.get_horarios_parada(stop_id)

    @bp.route("/paradas/<stop_id>/salidas", methods=["GET"])
    def salidas(stop_id):
        return api_paradas.get_salidas_parada(stop_id)

    @bp.route("/buses/<linea>", methods=["GET"])
    def buses(linea):
        estado, payload = api_v2._con_presupuesto(
            lambda: vehiculos.obtener_vehiculos(linea),
            12.0, (503, {"error": "Tiempo real no disponible"}))
        return jsonify(payload), estado

    @bp.route("/viaje/<concesion>/<trip_id>", methods=["GET"])
    def viaje(concesion, trip_id):
        return api_v2.get_viaje(concesion, trip_id)

    @bp.route("/buzon/estado", methods=["GET"])
    def buzon_estado():
        return buzon_api.get_estado_buzon()

    @bp.route("/buzon", methods=["POST"])
    def buzon():
        return buzon_api.post_buzon()

    return bp
