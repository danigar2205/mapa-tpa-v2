"""Entrypoint WSGI para gunicorn: ``gunicorn app.wsgi:app``."""
from __future__ import annotations

import os

from app import create_app
from app.gtfsrt.registro import iniciar_registrador

app = create_app()

# Hilo registrador del registro en vivo (GTFS-RT T05): registra el paso
# de los autobuses aunque nadie tenga la página abierta. No se arranca
# en tests que importen este módulo (MAPA_TPA_REGISTRO_VIVO=0).
# Va ANTES del calentamiento: su primer tick es inmediato y el
# calentamiento pide /api/v2/estado, cuyo before_request lanzaría
# un tick de emergencia compitiendo por los locks del feed con el
# tick inicial del hilo (en vivo el 2026-12-13 el primer tick nunca
# completaba y no quedaba ni error observable).
if os.environ.get("MAPA_TPA_REGISTRO_VIVO") != "0":
    try:
        iniciar_registrador()
    except Exception as exc:  # que quede en estado, no tragado
        try:
            from app.gtfsrt import registro as _registro

            _registro._registrar_error_hilo(exc)
        except Exception:
            pass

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
    except Exception as exc:
        try:
            from app.gtfsrt import registro as registro_mod

            registro_mod._registrar_error_hilo(exc)
        except Exception:
            pass

# Calentamiento ligero en segundo plano: shell de cada vista,
# catálogo, mapas de concesión y estado quedan cacheados como bytes
# antes de la primera visita, para que el primer usuario tras un
# despliegue o despertar no pague renderizar/comprimir/construir
# en la CPU gratuita de Render. No se calientan recorridos: son
# 352 líneas y competirían con las primeras peticiones.
if os.environ.get("MAPA_TPA_SIN_CALENTAR") != "1":
    def _calentar():
        try:
            from app import state as _state
            cliente = app.test_client()
            cabeceras = {"Accept-Encoding": "gzip"}
            for ruta in ("/", "/mapa/T05", "/linea/T05/T05-01",
                         "/api/concesiones", "/api/v2/estado"):
                cliente.get(ruta, headers=cabeceras)
            for codigo in sorted(_state.GTFS_DATASETS):
                cliente.get("/api/mapa/" + codigo, headers=cabeceras)
        except Exception:
            pass

    import threading as _threading
    _threading.Thread(target=_calentar, name="calentar-caches",
                      daemon=True).start()



if __name__ == "__main__":
    # El modo debug solo se activa explícitamente en desarrollo local.
    app.run(host="0.0.0.0", port=5000, debug=os.environ.get("FLASK_DEBUG") == "1")
