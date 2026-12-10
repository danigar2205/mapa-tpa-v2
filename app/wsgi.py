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

if __name__ == "__main__":
    # El modo debug solo se activa explícitamente en desarrollo local.
    app.run(host="0.0.0.0", port=5000, debug=os.environ.get("FLASK_DEBUG") == "1")
