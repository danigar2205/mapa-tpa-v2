"""Seguridad reloj + viajero compartiendo (informe 2026-12-28)."""
import os
import time

os.environ.setdefault("ARAMOBI_SIN_HILO_PASOS", "1")
os.environ["RELOJ_RUTA_SECRETA"] = "ruta-de-prueba-test"

from app import create_app
from app.api import v2


def test_reloj_sin_credencial_401_en_todo():
    c = create_app().test_client()
    base = "/api/v2/reloj/ruta-mala"
    assert c.get(base + "/").status_code == 401
    assert c.get(base + "/recordatorios").status_code == 401
    assert c.post(base + "/recordatorios",
                  json={"fecha": "2099-01-01",
                        "texto": "x"}).status_code == 401
    assert c.post(base + "/recordatorios/borrar",
                  json={}).status_code == 401
    assert c.post(base + "/ajustes", json={}).status_code == 401
    assert c.post(base + "/aviso",
                  json={"texto": "x"}).status_code == 401


def test_reloj_con_credencial_pagina_200():
    c = create_app().test_client()
    r = c.get("/api/v2/reloj/ruta-de-prueba-test/")
    assert r.status_code == 200
    assert b"ruta-de-prueba-test" not in r.data


def test_viajero_ttl_al_leer_y_borrado():
    v2._viajeros["tok-viejo"] = {"epoch": time.time() - 999,
                                 "concesion": "T13", "trip_id": "1"}
    assert v2._viajero_leer("tok-viejo") is None
    assert "tok-viejo" not in v2._viajeros


def test_viajero_filtro_concesion_y_dedupe():
    ahora = time.time()
    v2._viajeros.clear()
    for token, concesion in (("a", "T13"), ("b", "T05")):
        v2._viajeros[token] = {
            "concesion": concesion, "trip_id": "mismo",
            "linea": "X", "destino": "Y", "lat": 41.6, "lon": -0.9,
            "epoch": ahora, "proxima_parada": "Z"}
    solo_t13 = v2._vehiculos_viajero([], "T13")
    assert len(solo_t13) == 1
    assert solo_t13[0]["concesion"] == "T13"
    # Mismo trip_id en dos concesiones: no se colapsan.
    assert len(v2._vehiculos_viajero([])) == 2
    # GPS oficial de la misma concesión+viaje manda.
    oficiales = [{"concesion": "T13", "trip_id": "mismo"}]
    assert len(v2._vehiculos_viajero(oficiales)) == 1
    v2._viajeros.clear()


def test_viajero_limite_inicios_por_ip():
    v2._viajero_inicios.clear()
    for _ in range(v2._VIAJERO_MAX_INICIOS_IP_HORA):
        assert v2._viajero_inicio_permitido("1.2.3.4")
    assert not v2._viajero_inicio_permitido("1.2.3.4")
    v2._viajero_inicios.clear()
