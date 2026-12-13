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

# Calentamiento ligero en segundo plano, RETRASADO y mínimo: solo
# shell y estado, 90 s después de arrancar. Antes calentaba además
# los mapas de las 15 concesiones (decodificar datasets + gzip en
# la CPU gratuita) compitiendo con el primer tick del registrador
# y las primeras descargas GMV en el worker sync único; en vivo
# (2026-12-13) las descargas se colgaban 50-170 s mientras la v1,
# sin calentamiento, descargaba en 1,6 s. Los mapas se cachean
# bajo demanda al primer uso, como en la v1.
if os.environ.get("MAPA_TPA_SIN_CALENTAR") != "1":
    def _calentar():
        try:
            import time as _time

            _time.sleep(90)
            cliente = app.test_client()
            cabeceras = {"Accept-Encoding": "gzip"}
            for ruta in ("/", "/api/v2/estado"):
                cliente.get(ruta, headers=cabeceras)
        except Exception:
            pass

    import threading as _threading
    _threading.Thread(target=_calentar, name="calentar-caches",
                      daemon=True).start()



if __name__ == "__main__":
    # El modo debug solo se activa explícitamente en desarrollo local.
    app.run(host="0.0.0.0", port=5000, debug=os.environ.get("FLASK_DEBUG") == "1")
