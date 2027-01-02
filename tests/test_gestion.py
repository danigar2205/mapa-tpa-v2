"""Centro de gestión y tren fuera de Aragón (2026-12-28)."""
import os

os.environ.setdefault("ARAMOBI_SIN_HILO_PASOS", "1")
os.environ["CENTRO_GESTION_RUTA"] = "gestion-prueba-test"

from app import create_app
from app import gestion
from app.cercanias import _posicion_en_aragon


def _cliente():
    gestion.guardar_estado({"mantenimiento_web": False,
                            "mantenimiento_app": False, "aviso": ""})
    return create_app().test_client()


def test_posicion_en_aragon():
    assert _posicion_en_aragon(41.65, -0.89)        # Zaragoza
    assert _posicion_en_aragon(41.52, 0.35)         # Fraga
    assert not _posicion_en_aragon(41.3597, 1.7162)  # AVE en Cataluña
    assert not _posicion_en_aragon(41.61, 0.62)     # Lleida
    assert not _posicion_en_aragon(40.42, -3.70)    # Madrid


def test_centro_gestion_y_mantenimiento_web():
    c = _cliente()
    assert c.get("/gestion-prueba-test/").status_code == 200
    # Una ruta inventada ya no la intercepta gestión: sirve la SPA,
    # que enseña «Esta dirección no existe» sin dar datos privados.
    otra = c.get("/gestion-otra/")
    assert otra.status_code == 200
    assert b"Centro de gesti" not in otra.data
    # Recargar o compartir pantallas SPA de un segmento funciona.
    for ruta in ("/inicio", "/paradas", "/en-vivo", "/planificar",
                 "/datos", "/favoritos", "/buzon"):
        assert c.get(ruta).status_code == 200, ruta
    publico = c.get("/api/v2/gestion/estado").get_json()
    assert publico["mantenimiento_web"] is False

    c.post("/gestion-prueba-test/guardar",
           json={"aviso": "Aviso de prueba"})
    assert b"Aviso de prueba" in c.get("/").data

    c.post("/gestion-prueba-test/guardar",
           json={"mantenimiento_web": True,
                 "mensaje": "Cerrado de prueba",
                 "vuelta": "hoy a las 18:00"})
    r = c.get("/")
    assert r.status_code == 503
    assert b"Cerrado de prueba" in r.data
    # El centro de gestión y la API nunca se cierran.
    assert c.get("/gestion-prueba-test/").status_code == 200
    assert c.get("/api/v2/gestion/estado").status_code == 200

    c.post("/gestion-prueba-test/guardar",
           json={"mantenimiento_web": False, "aviso": ""})
    assert c.get("/").status_code == 200


def test_sin_ajustes_de_compartir_posicion():
    c = _cliente()
    ajustes = c.get("/api/v2/configuracion").get_json()["ajustes"]
    for clave in ("compartir_activo", "consentimiento_viajero",
                  "viajero_intervalo_s", "viajero_distancia_m",
                  "viajero_sin_moverse_min", "viajero_max_horas",
                  "viajero_destino_m"):
        assert clave not in ajustes, clave
    pagina = c.get("/gestion-prueba-test/").data
    assert b"aj-compartir" not in pagina
    assert b"aj-viajero" not in pagina
    assert b"aj-consentimiento" not in pagina
    # Aunque lleguen campos antiguos guardados, se descartan.
    limpios = gestion._limpiar_ajustes(
        {"compartir_activo": True, "viajero_intervalo_s": 10})
    assert "compartir_activo" not in limpios
    assert "viajero_intervalo_s" not in limpios


def test_aviso_cerrable_autoexpira_y_no_es_permanente():
    import time as _time
    c = _cliente()
    c.post("/gestion-prueba-test/guardar",
           json={"aviso": "🎆 ¡Feliz Año Nuevo!", "aviso_segundos": 20})
    publico = c.get("/api/v2/gestion/estado").get_json()
    assert publico["aviso"] == "🎆 ¡Feliz Año Nuevo!"
    assert publico["aviso_id"]
    assert 0 < publico["aviso_segundos_restantes"] <= 20
    # La web lo pinta cerrable (✕) y con autoexpiración.
    web = c.get("/").data.decode("utf-8", "ignore")
    assert "banda-aviso-gestion" in web
    assert "Cerrar aviso" in web and "setTimeout" in web
    # Mismo texto otra vez = notificación nueva, id distinto.
    id1 = publico["aviso_id"]
    c.post("/gestion-prueba-test/guardar",
           json={"aviso": "🎆 ¡Feliz Año Nuevo!", "aviso_segundos": 20})
    publico2 = c.get("/api/v2/gestion/estado").get_json()
    assert publico2["aviso_id"] and publico2["aviso_id"] != id1
    # Caducado: ya no se sirve, aunque nadie lo quitara a mano.
    estado = gestion.leer_estado()
    estado["aviso_hasta"] = _time.time() - 1
    gestion._cache = (_time.time(), estado)
    caducado = c.get("/api/v2/gestion/estado").get_json()
    assert caducado["aviso"] == ""
    assert caducado["aviso_segundos_restantes"] == 0
    assert b"banda-aviso-gestion" not in c.get("/").data
    c.post("/gestion-prueba-test/guardar", json={"aviso": ""})


def test_ajustes_remotos_pequenos_sin_apk():
    c = _cliente()
    c.post("/gestion-prueba-test/guardar", json={"ajustes": {
        "saludo_inicio": "Hola", "copos_activos": False,
        "copos_cantidad": 500, "copos_velocidad_pct": 1,
        "mostrar_avisos_inicio": False, "animaciones_activas": False,
        "refresco_pantallas_s": 45, "texto_buscador_inicio": "Busca"}})
    aj = c.get("/api/v2/configuracion").get_json()["ajustes"]
    assert aj["saludo_inicio"] == "Hola"
    assert aj["copos_activos"] is False
    assert aj["copos_cantidad"] == 100
    assert aj["copos_velocidad_pct"] == 10
    assert aj["mostrar_avisos_inicio"] is False
    assert aj["animaciones_activas"] is False
    assert aj["refresco_pantallas_s"] == 45
    pagina = c.get("/gestion-prueba-test/").data
    for marca in (b"aj-copos-activos", b"aj-saludo-inicio",
                  b"aj-animaciones", b"aj-refresco-pantallas"):
        assert marca in pagina
