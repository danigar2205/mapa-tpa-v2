"""Seguridad reloj y retirada de la posición compartida (2026-12-28)."""
import os

os.environ.setdefault("ARAMOBI_SIN_HILO_PASOS", "1")
os.environ["RELOJ_RUTA_SECRETA"] = "ruta-de-prueba-test"

from app import create_app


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


def test_posicion_compartida_retirada():
    c = create_app().test_client()
    for ruta in ("/api/v2/viajero/empezar", "/api/v2/viajero/posicion",
                 "/api/v2/viajero/parar"):
        assert c.post(ruta, json={}).status_code == 404, ruta
