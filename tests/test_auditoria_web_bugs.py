"""Auditoría web pedida por Daniel el 2026-12-28: «hay Bugs de
cosas q no van o no cargan».

Regresiones cubiertas:
- Las rutas SPA de un segmento devolvían JSON 404 al recargar
  porque el centro de gestión registraba ``/<ruta>``.
- Datos móvil enseñaba cifras fijas del 17 y 18 de diciembre.
- Todo tren se rotulaba Cercanías C1, también los Regional.
- El aviso de gestión tapaba la cabecera y no aparecía en
  pestañas ya abiertas.
"""
import os
from pathlib import Path

os.environ.setdefault("ARAMOBI_SIN_HILO_PASOS", "1")
os.environ["CENTRO_GESTION_RUTA"] = "gestion-prueba-test"

from app import create_app, gestion

RAIZ = Path(__file__).resolve().parent.parent
HTML = (RAIZ / "templates" / "index.html").read_text(encoding="utf-8")


def _cliente():
    gestion.guardar_estado({"mantenimiento_web": False,
                            "mantenimiento_app": False, "aviso": ""})
    return create_app().test_client()


def test_rutas_spa_un_segmento_cargan_al_recargar():
    c = _cliente()
    for ruta in ("/inicio", "/paradas", "/en-vivo", "/planificar",
                 "/datos", "/favoritos", "/buzon"):
        r = c.get(ruta)
        assert r.status_code == 200, ruta
        assert r.mimetype == "text/html", ruta


def test_gestion_solo_en_su_ruta_secreta():
    c = _cliente()
    assert c.get("/gestion-prueba-test/").status_code == 200
    assert c.get("/gestion-prueba-test/datos").status_code == 200
    otra = c.get("/gestion-otra/")
    assert b"Centro de gesti" not in otra.data
    assert c.post("/gestion-otra/guardar",
                  json={"aviso": "x"}).status_code != 200
    assert gestion.leer_estado()["aviso"] == ""


def test_aviso_en_flujo_sin_tapar_cabecera():
    c = _cliente()
    gestion.guardar_estado({"aviso": "Aviso de prueba"})
    try:
        html = c.get("/").data.decode("utf-8")
    finally:
        gestion.guardar_estado({"aviso": ""})
    assert 'id="banda-aviso-gestion"' in html
    assert "position:fixed" not in html.split(
        'id="banda-aviso-gestion"')[1][:200]
    assert html.index("banda-aviso-gestion") < html.index("<header")
    # La pestaña ya abierta sondea el estado público.
    assert '"/api/v2/gestion/estado"' in HTML
    assert "comprobarGestion" in HTML


def test_datos_sin_cifras_fijas_caducadas():
    assert "/api/v2/datos/puntualidad-autobus" in HTML
    assert "pintarPuntualidadDatos" in HTML
    for caducado in ("datos en recogida", "La recogida sigue",
                     "29,7 %", "158 pasos registrados"):
        assert caducado not in HTML


def test_regional_no_se_rotula_c1():
    assert 'l === "C1" || l === "Regional"' in HTML
    assert "function tiposTrenDe" in HTML
    assert "function chapaTrenHTML" in HTML
    assert "chapaC1HTML()" not in HTML
    assert '"Tren C1"' not in HTML
    assert 'l !== "C1" && l !== "Regional"' in HTML
