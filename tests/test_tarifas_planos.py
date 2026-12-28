"""Tarifas y planos (secciones tipo OK Transporte, 2026-12-29)."""
import json
from pathlib import Path

from app import create_app


def _cliente():
    return create_app().test_client()


def test_tarifas_estructura_y_fuentes():
    datos = json.loads(
        (Path(__file__).parent.parent / "app" / "data" / "tarifas.json")
        .read_text(encoding="utf-8"))
    assert datos["actualizado"]
    for bloque in datos["bloques"]:
        assert bloque["titulo"]
        # Ningún precio sin fuente oficial citada.
        assert bloque["fuente"] and bloque["url"].startswith("http")
        for precio in bloque["precios"]:
            assert precio["nombre"] and precio["precio"]


def test_tarifas_endpoint():
    r = _cliente().get("/api/v2/tarifas")
    assert r.status_code == 200
    assert "bloques" in r.get_json()


def test_planos_lineas_ordenadas():
    r = _cliente().get("/api/v2/planos")
    assert r.status_code == 200
    datos = r.get_json()
    assert len(datos["concesiones"]) == 15
    t05 = next(c for c in datos["concesiones"] if c["codigo"] == "T05")
    t0501 = next(l for l in t05["lineas"] if l["linea"] == "T05-01")
    destinos = {s["destino"] for s in t0501["sentidos"]}
    assert any("Fraga" in d for d in destinos)
    assert any("Zaragoza" in d for d in destinos)
    for sentido in t0501["sentidos"]:
        nombres = [p["nombre"] for p in sentido["paradas"]]
        assert len(nombres) >= 10
        assert nombres[-1] == sentido["destino"]
    c1 = datos["trenes"]["c1"]
    assert len(c1) == 6
    assert "Casetas" in c1[0]["nombre"]
    assert "Miraflores" in c1[-1]["nombre"]
