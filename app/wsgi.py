"""Entrypoint WSGI para gunicorn: ``gunicorn app.wsgi:app``."""
from __future__ import annotations

import os

from app import create_app
from app.gtfsrt.registro import programar_arranque_registrador

app = create_app()

# Arranque como la v1, que funciona incluso reiniciada: al arrancar
# el proceso NO se descarga nada del feed, sin tick inicial del
# registrador, sin calentamiento que compita y sin auto-ping
# inmediato. La v1 al reiniciar no hace nada hasta que alguien pide
# los autobuses; la v2 lanzaba registrador + calentamiento +
# auto-ping a la vez y esa tormenta de arranque dejaba la primera
# descarga GMV colgada en frío (2026-12-13). La primera descarga
# ocurre solo cuando un usuario pide vehículos/llegadas/recorrido,
# con conexión fresca como la v1; el registrador empieza después,
# con calma (30 s tras la primera descarga buena de un usuario o a
# los 3 min de arrancar el proceso). El temporizador mientras
# duerme no descarga nada. Con MAPA_TPA_REGISTRO_VIVO=0 no se
# programa (tests que importen este módulo).
try:
    programar_arranque_registrador()
except Exception as exc:  # que quede en estado, no tragado
    try:
        from app.gtfsrt import registro as _registro

        _registro._registrar_error_hilo(exc)
    except Exception:
        pass


@app.before_request
def _tick_registro_vivo():
    """Asegura el registro con el tráfico normal de la API.

    Pasada la espera de arranque (ver arriba), si el hilo
    registrador murió lo revive; en los primeros minutos del
    proceso no hace nada, para que la primera descarga del feed sea
    solo la que pida el usuario, como en la v1."""
    if os.environ.get("MAPA_TPA_REGISTRO_VIVO") == "0":
        return
    from flask import request

    if not request.path.startswith("/api/"):
        return
    try:
        from app.gtfsrt import registro as registro_mod

        registro_mod.asegurar_tick()
    except Exception as exc:
        try:
            from app.gtfsrt import registro as registro_mod

            registro_mod._registrar_error_hilo(exc)
        except Exception:
            pass


if __name__ == "__main__":
    # El modo debug solo se activa explícitamente en desarrollo local.
    app.run(host="0.0.0.0", port=5000, debug=os.environ.get("FLASK_DEBUG") == "1")
