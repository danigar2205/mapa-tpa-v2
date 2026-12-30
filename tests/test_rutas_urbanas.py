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
