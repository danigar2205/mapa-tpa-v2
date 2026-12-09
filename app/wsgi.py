"""Entrypoint WSGI para gunicorn: ``gunicorn app.wsgi:app``."""
from __future__ import annotations

import os

from app import create_app

app = create_app()

if __name__ == "__main__":
    # El modo debug solo se activa explícitamente en desarrollo local.
    app.run(host="0.0.0.0", port=5000, debug=os.environ.get("FLASK_DEBUG") == "1")
