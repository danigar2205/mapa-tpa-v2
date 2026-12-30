"""Rutas urbanas con transbordo (Daniel, Santa Isabel)."""
from app.rutas_urbanas import rutas_urbanas

ORIGEN = (41.6445, -0.8985)  # junto a Antonio Leyva
SANTA_ISABEL = (41.6640, -0.8320)
PLAZA_ESPANA = (41.6517, -0.8825)


def test_santa_isabel_con_transbordo_pasos_claros():
    rutas = rutas_urbanas(*ORIGEN, *SANTA_ISABEL)
    assert rutas
    primera = rutas[0]
    assert primera["transbordos"] >= 1
    assert len(primera["tramos"]) == primera["transbordos"] + 1
    for tramo in primera["tramos"]:
        assert tramo["linea"] and tramo["destino"]
        assert tramo["subida"]["nombre"]
        assert tramo["bajada"]["nombre"]
        assert tramo["paradas"] >= 1
    assert "Santa Isabel" in primera["bajada"]["nombre"]
    assert primera["duracion_estimada_min"] > 0


def test_directo_sin_transbordo():
    rutas = rutas_urbanas(*ORIGEN, *PLAZA_ESPANA)
    assert rutas and rutas[0]["transbordos"] == 0


def test_sin_lineas_nocturnas_de_dia():
    for ruta in rutas_urbanas(*ORIGEN, *SANTA_ISABEL):
        assert not any(l.startswith("N") for l in ruta["lineas"])


def test_santa_isabel_centroide_administrativo():
    # Coordenadas que devolvía /lugares para «Santa Isabel»
    # (boundary OSM, centroide en el campo): sin paradas a
    # 1 km, el grafo devolvía vacío (captura Daniel 2026-12-30).
    rutas = rutas_urbanas(*ORIGEN, 41.6608509, -0.8019975,
                          nombre_destino="Santa Isabel")
    assert rutas
    assert "Santa Isabel" in rutas[0]["bajada"]["nombre"]
    assert rutas[0]["caminar_destino_m"] <= 1000


def test_base_urbana_disponible_sin_consultas_de_tiempo_real():
    from datetime import datetime
    from app import config
    from app.api import planificador_api as api

    ahora = datetime.now(config.ZONA_HORARIA)
    origen = {
        "lat": 41.6517, "lon": -0.8825,
        "nombre": "Plaza España",
    }
    destino = {
        "lat": 41.6608509, "lon": -0.8019975,
        "nombre": "Santa Isabel",
    }
    base = api._alternativas_urbanas_base(
        origen, destino, ahora.date(), ahora)

    assert base is not None
    assert base["es_trayecto_urbano_zgz"] is True
    assert base["alternativas_parciales"] is True
    assert base["rutas_urbanas"]
    assert any("32" in ruta["lineas"] for ruta in base["rutas_urbanas"])
    assert "minutos" in base["rutas_urbanas"][0]
    assert base["rutas_urbanas"][0]["minutos"] is None


def test_base_urbana_no_clasifica_trayecto_que_sale_de_zaragoza():
    from datetime import datetime
    from app import config
    from app.api import planificador_api as api

    ahora = datetime.now(config.ZONA_HORARIA)
    origen = {"lat": 41.6517, "lon": -0.8825, "nombre": "Zaragoza"}
    destino = {"lat": 41.353, "lon": -1.643, "nombre": "Calatayud"}

    assert api._alternativas_urbanas_base(
        origen, destino, ahora.date(), ahora) is None
