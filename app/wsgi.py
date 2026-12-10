"""Entrypoint WSGI para gunicorn: ``gunicorn app.wsgi:app``."""
from __future__ import annotations

import os

from app import create_app
from app.gtfsrt.registro import iniciar_registrador

app = create_app()

# Hilo registrador del registro en vivo (GTFS-RT T05): registra el paso
# de los autobuses aunque nadie tenga la página abierta. No se arranca
# en tests que importen este módulo (MAPA_TPA_REGISTRO_VIVO=0).
if os.environ.get("MAPA_TPA_REGISTRO_VIVO") != "0":
    iniciar_registrador()


@app.before_request
def _tick_registro_vivo():
    """El hilo registrador puede no sobrevivir al arranque del worker
    en Render (se vio ``activo: false`` en vivo); cada petición a la
    API asegura un tick reciente, así el registro sigue con el
    tráfico normal aunque el hilo esté parado."""
    if os.environ.get("MAPA_TPA_REGISTRO_VIVO") == "0":
        return
    from flask import request

    if not request.path.startswith("/api/"):
        return
    try:
        from app.gtfsrt import registro as registro_mod

        registro_mod.asegurar_tick()
    except Exception:
        pass

if __name__ == "__main__":
    # El modo debug solo se activa explícitamente en desarrollo local.
    app.run(host="0.0.0.0", port=5000, debug=os.environ.get("FLASK_DEBUG") == "1")
