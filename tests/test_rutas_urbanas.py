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


def test_sentido_directo_linea_32_entre_plaza_espana_y_santa_isabel():
    from app.rutas_urbanas import sentido_linea_entre_postes

    sentido = sentido_linea_entre_postes("32", "tuzsa-719", "tuzsa-243")
    assert sentido is not None
    assert sentido["destino"] == "Santa Isabel"
    assert sentido["paradas"] == 16

    # El poste 720 pertenece al otro sentido de Plaza España:
    # la coincidencia del número 32 no autoriza este trayecto.
    assert sentido_linea_entre_postes("32", "tuzsa-720", "tuzsa-243") is None


def test_rutas_completas_no_mezclan_patrones_sin_transbordo():
    pares = [
        ((41.6517, -0.8825), (41.6608509, -0.8019975),
         "Plaza España", "Santa Isabel"),
        ((41.6586576, -0.9112693), (41.6720, -0.8893),
         "Delicias", "Actur"),
        ((41.6587, -0.9404), (41.6407, -0.8668),
         "Miralbueno", "San José"),
        ((41.6130, -0.8605), (41.6517, -0.8825),
         "Puerto Venecia", "Plaza España"),
        ((41.6270, -0.9100), (41.6607, -0.8620),
         "Casablanca", "La Jota"),
    ]
    from app.rutas_urbanas import rutas_urbanas, sentido_linea_entre_postes

    for origen, destino, nombre_origen, nombre_destino in pares:
        rutas = rutas_urbanas(
            *origen, *destino,
            nombre_origen=nombre_origen,
            nombre_destino=nombre_destino)
        assert rutas, (nombre_origen, nombre_destino)
        for ruta in rutas:
            assert len(ruta["tramos"]) == ruta["transbordos"] + 1
            for tramo in ruta["tramos"]:
                sentido = sentido_linea_entre_postes(
                    tramo["linea"], tramo["subida"]["id"],
                    tramo["bajada"]["id"])
                assert sentido is not None, (
                    nombre_origen, nombre_destino, tramo)
                assert sentido["destino"] == tramo["destino"]
                assert sentido["paradas"] == tramo["paradas"]


def test_catalogo_completo_44_lineas_78_patrones_sin_postes_huerfanos():
    from app.urbanos_orden import ORDEN, PARADAS

    assert len(ORDEN) == 44
    total_patrones = sum(len(patrones) for patrones in ORDEN.values())
    assert total_patrones == 78

    for linea, patrones in ORDEN.items():
        assert patrones, linea
        for indice, patron in enumerate(patrones):
            postes = patron.get("postes") or []
            assert patron.get("destino"), (linea, indice)
            assert patron.get("direccion") in (0, 1), (linea, indice)
            assert len(postes) >= 2, (linea, indice)
            assert all(poste in PARADAS for poste in postes), (linea, indice)
            assert all(a != b for a, b in zip(postes, postes[1:])), (
                linea, indice, "postes consecutivos repetidos")
            # Las circulares pueden repetir el primer poste al final,
            # pero no introducir repeticiones intermedias ocultas.
            secuencia = postes[:-1] if postes[0] == postes[-1] else postes
            assert len(secuencia) == len(set(secuencia)), (linea, indice)


def test_rutas_directas_solo_ofrece_el_sentido_real_de_la_linea():
    from app.api import planificador_api as api

    subida_correcta = {
        "modo": "urbano", "id": "tuzsa-719", "numero": "719",
        "nombre": "Plaza De España", "lineas": ["32"],
        "distancia_m": 80, "detalle": "",
    }
    bajada = {
        "modo": "urbano", "id": "tuzsa-243", "numero": "243",
        "nombre": "Av. Santa Isabel N.º 52", "lineas": ["32"],
        "distancia_m": 120, "detalle": "",
    }
    rutas = api._rutas_directas(
        [subida_correcta], [bajada], es_hoy=False)
    assert len(rutas) == 1
    assert rutas[0]["linea"] == "32"
    assert rutas[0]["destino"] == "Santa Isabel"
    assert rutas[0]["paradas"] == 16
    assert rutas[0]["duracion_estimada_min"] > 0
    assert rutas[0]["distancia_vehiculo_estimada_m"] > 0

    # El poste 720 es el sentido opuesto de la línea 32.
    subida_contraria = {
        **subida_correcta, "id": "tuzsa-720", "numero": "720",
    }
    assert api._rutas_directas(
        [subida_contraria], [bajada], es_hoy=False) == []


def test_sentido_directo_se_guarda_en_cada_alternativa():
    from app.api import planificador_api as api

    subida = {
        "modo": "urbano", "id": "tuzsa-719", "numero": "719",
        "nombre": "Plaza De España", "lineas": ["32"],
        "distancia_m": 80, "detalle": "",
    }
    bajada = {
        "modo": "urbano", "id": "tuzsa-243", "numero": "243",
        "nombre": "Av. Santa Isabel N.º 52", "lineas": ["32"],
        "distancia_m": 120, "detalle": "",
    }
    rutas = api._rutas_directas(
        [subida], [bajada], es_hoy=False)
    assert len(rutas) == 1
    assert rutas[0]["destino"] == "Santa Isabel"
    assert rutas[0]["duracion_estimada_min"] > 0
