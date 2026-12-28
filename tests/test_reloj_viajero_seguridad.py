"""Seguridad reloj + viajero compartiendo (informe 2026-12-28)."""
import os
import time

os.environ.setdefault("ARAMOBI_SIN_HILO_PASOS", "1")

import json
import pytest
from app import create_app
from app.api import v2
from app import gestion


def test_reloj_sin_credencial_401_en_todo(monkeypatch):
    monkeypatch.setenv("RELOJ_RUTA_SECRETA", "x" * 48)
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


def test_reloj_con_credencial_pagina_200(monkeypatch):
    secreto = "ruta-de-prueba-" + "x" * 40
    monkeypatch.setenv("RELOJ_RUTA_SECRETA", secreto)
    c = create_app().test_client()
    r = c.get("/api/v2/reloj/" + secreto + "/")
    assert r.status_code == 200
    assert secreto.encode() not in r.data


def test_reloj_sin_variable_configurada_deniega_acceso(monkeypatch):
    monkeypatch.delenv("RELOJ_RUTA_SECRETA", raising=False)
    c = create_app().test_client()
    assert c.get("/api/v2/reloj/" + "x" * 48 + "/").status_code == 401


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


def test_viajero_limitador_poda_ips_antiguas(monkeypatch):
    ahora = time.time()
    v2._viajero_inicios.clear()
    v2._viajero_inicios.update({
        "ip-antigua-" + str(i): [ahora - 7200]
        for i in range(v2._VIAJERO_MAX_IPS_TRACKED)
    })
    assert v2._viajero_inicio_permitido("ip-nueva")
    assert len(v2._viajero_inicios) == 1
    v2._viajero_inicios.clear()


class RedisFalso:
    def __init__(self, valores):
        self.valores = valores

    def get(self, clave):
        return self.valores.get(clave)

    def delete(self, clave):
        self.valores.pop(clave, None)


def test_viajero_token_malformado_no_consulta_redis(monkeypatch):
    class RedisQueFalla:
        def get(self, _clave):
            raise AssertionError("No debería consultarse Redis")

    monkeypatch.setattr(v2.registro_rt, "_obtener_cliente_redis",
                        lambda: RedisQueFalla())
    assert v2._viajero_leer("token-inventado") is None


def test_viajero_parar_token_malformado_no_toca_redis(monkeypatch):
    class RedisQueFalla:
        def delete(self, _clave):
            raise AssertionError("No debería consultarse Redis")

    monkeypatch.setattr(v2.registro_rt, "_obtener_cliente_redis",
                        lambda: RedisQueFalla())
    respuesta = create_app().test_client().post(
        "/api/v2/viajero/parar", json={"token": "token-inventado"})
    assert respuesta.status_code == 200


def test_viajero_redis_caducado_se_borra(monkeypatch):
    token = "tok-redis-caducado"
    clave = "mapa-tpa:viajero:" + token
    almacen = RedisFalso({clave: json.dumps({
        "epoch": time.time() - v2._VIAJERO_TTL_SEG - 10,
        "concesion": "T13", "trip_id": "1"})})
    v2._viajeros.pop(token, None)
    monkeypatch.setattr(v2.registro_rt, "_obtener_cliente_redis",
                        lambda: almacen)
    assert v2._viajero_leer(token) is None
    assert clave not in almacen.valores


def test_viajero_redis_corrupto_no_rompe_lectura(monkeypatch):
    token = "tok-redis-corrupto"
    clave = "mapa-tpa:viajero:" + token
    almacen = RedisFalso({clave: "{no-json"})
    v2._viajeros.pop(token, None)
    monkeypatch.setattr(v2.registro_rt, "_obtener_cliente_redis",
                        lambda: almacen)
    assert v2._viajero_leer(token) is None
    assert clave not in almacen.valores


def test_viajero_recomprueba_cupo_antes_del_alta(monkeypatch):
    monkeypatch.setattr(v2, "_viajero_inicio_permitido", lambda _ip: True)
    monkeypatch.setattr(v2, "_viaje_y_paradas", lambda *_args: (
        {"short_name": "T13-01"},
        [("Origen", 41.0, -1.0, 0), ("Destino", 41.1, -1.1, 60)]))
    respuestas = iter([[], [{}] * v2._VIAJERO_MAX_SESIONES])
    monkeypatch.setattr(v2, "_viajeros_vivos", lambda: next(respuestas))
    respuesta = create_app().test_client().post(
        "/api/v2/viajero/empezar",
        json={"concesion": "T13", "trip_id": "viaje-test"})
    assert respuesta.status_code == 429


def test_produccion_rechaza_clave_flask_ausente_o_debil(monkeypatch):
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.delenv("FLASK_SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError, match="FLASK_SECRET_KEY"):
        create_app()
    monkeypatch.setenv("FLASK_SECRET_KEY", "corta")
    with pytest.raises(RuntimeError, match="FLASK_SECRET_KEY"):
        create_app()



def test_centro_gestion_rechaza_secreto_debil(monkeypatch):
    monkeypatch.setenv("CENTRO_GESTION_RUTA", "corta")
    assert gestion.ruta_secreta() is None
    cliente = create_app().test_client()
    assert cliente.get("/corta/").status_code == 404
    assert cliente.get("/corta/datos").status_code == 404
    assert cliente.post("/corta/guardar", json={}).status_code == 404


def test_centro_gestion_acepta_token_urlsafe_largo(monkeypatch):
    secreto = "centro-privado-" + "x" * 40
    monkeypatch.setenv("CENTRO_GESTION_RUTA", secreto)
    assert gestion.ruta_secreta() == secreto
    cliente = create_app().test_client()
    respuesta = cliente.get("/" + secreto + "/")
    assert respuesta.status_code == 200
    assert secreto.encode() not in respuesta.data
