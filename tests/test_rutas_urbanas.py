"""Regresiones del planificador urbano de Zaragoza."""
from datetime import datetime
import app.rutas_urbanas as RU
from app import app as flask_app, buscador_lugar, config
from app.rutas_urbanas import rutas_urbanas
from app.urbanos_orden import ORDEN, PARADAS
from app.urbanos_zaragoza import LINEAS_PUBLICAS
from app.api import planificador_api as PLAN

ORIGEN = (41.6445, -0.8985)  # junto a Antonio Leyva
SANTA_ISABEL = (41.6640, -0.8320)
PLAZA_ESPANA = (41.6517, -0.8825)


def test_santa_isabel_con_transbordo_pasos_claros(monkeypatch):
    # La prueba del grafo no depende de la disponibilidad de FOSSGIS.
    monkeypatch.setattr(RU, "_consultar_pares_peatonales", lambda pares: {})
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
    assert primera["transbordos_peatonales_osm"] == 0
    assert "estimaciones en línea recta" in primera["nota"]


def test_directo_sin_transbordo():
    rutas = rutas_urbanas(*ORIGEN, *PLAZA_ESPANA)
    assert rutas and rutas[0]["transbordos"] == 0


def test_sin_lineas_nocturnas_de_dia(monkeypatch):
    monkeypatch.setattr(RU, "_consultar_pares_peatonales", lambda pares: {})
    for ruta in rutas_urbanas(*ORIGEN, *SANTA_ISABEL):
        assert not any(l.startswith("N") for l in ruta["lineas"])


def test_santa_isabel_centroide_administrativo(monkeypatch):
    monkeypatch.setattr(RU, "_consultar_pares_peatonales", lambda pares: {})
    # Coordenadas que devolvía /lugares para «Santa Isabel»
    # (boundary OSM, centroide en el campo): sin paradas a
    # 1 km, el grafo devolvía vacío (captura Daniel 2026-12-30).
    rutas = rutas_urbanas(*ORIGEN, 41.6608509, -0.8019975,
                          nombre_destino="Santa Isabel")
    assert rutas
    assert "Santa Isabel" in rutas[0]["bajada"]["nombre"]
    assert rutas[0]["caminar_destino_m"] <= 1000



def test_no_mezcla_dos_patrones_de_la_misma_linea(monkeypatch):
    # La parada 2 es terminal/compartida, pero los patrones son
    # distintos. No se puede viajar 1->2->3 como si fuese el mismo bus.
    monkeypatch.setattr(RU, "ORDEN", {
        "21": [
            {"destino": "Centro", "postes": ["1", "2"]},
            {"destino": "Santa Isabel", "postes": ["2", "3"]},
        ]
    })
    monkeypatch.setattr(RU, "PARADAS", {
        "1": ("Parada 1", 41.6000, -0.9000),
        "2": ("Parada 2", 41.6200, -0.9000),
        "3": ("Parada 3", 41.6400, -0.9000),
    })
    monkeypatch.setattr(RU, "_ARISTAS", None)
    monkeypatch.setattr(RU, "_CERCANOS", None)
    monkeypatch.setattr(RU, "_consultar_pares_peatonales", lambda pares: {})
    rutas = RU.rutas_urbanas(41.6000, -0.9000, 41.6400, -0.9000,
                             maximo=1)
    assert rutas == []


def test_transbordo_explicito_entre_lineas_en_parada_comun(monkeypatch):
    monkeypatch.setattr(RU, "ORDEN", {
        "21": [{"destino": "Centro", "postes": ["1", "2"]}],
        "32": [{"destino": "Santa Isabel", "postes": ["2", "3"]}],
    })
    monkeypatch.setattr(RU, "PARADAS", {
        "1": ("Parada 1", 41.6000, -0.9000),
        "2": ("Parada común", 41.6200, -0.9000),
        "3": ("Parada 3", 41.6400, -0.9000),
    })
    monkeypatch.setattr(RU, "_ARISTAS", None)
    monkeypatch.setattr(RU, "_CERCANOS", None)
    monkeypatch.setattr(RU, "_consultar_pares_peatonales", lambda pares: {})
    rutas = RU.rutas_urbanas(41.6000, -0.9000, 41.6400, -0.9000,
                             maximo=1)
    assert rutas
    assert rutas[0]["lineas"] == ["21", "32"]
    assert rutas[0]["transbordos"] == 1
    assert len(rutas[0]["tramos"]) == 2
    assert rutas[0]["tramos"][0]["bajada"]["numero"] == "2"
    assert rutas[0]["tramos"][1]["subida"]["numero"] == "2"


def test_consulta_peatonal_usa_matriz_peatonal_y_cache(monkeypatch):
    RU._OSM_CACHE.clear()
    monkeypatch.setattr(RU, "_OSM_ULTIMA_PETICION", 0.0)
    monkeypatch.setattr(RU, "_OSM_BACKOFF_HASTA", 0.0)
    llamadas = []

    class Respuesta:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "code": "Ok",
                "distances": [[412.0]],
                "durations": [[318.0]],
            }

    def get(url, **kwargs):
        llamadas.append((url, kwargs))
        return Respuesta()

    monkeypatch.setattr(RU.requests, "get", get)
    par = (
        {"id": "tuzsa-101", "lat": 41.6000, "lon": -0.9000},
        {"id": "tuzsa-102", "lat": 41.6010, "lon": -0.9000},
    )
    resultado = RU._consultar_pares_peatonales([par])
    clave = RU._clave_par_peatonal(par)
    assert resultado[clave] == (412.0, 318.0)
    assert len(llamadas) == 1
    assert "routed-foot/table" in llamadas[0][0]
    assert llamadas[0][1]["headers"]["User-Agent"]
    # Repetir el mismo par debe salir de caché, sin otra petición.
    assert RU._consultar_pares_peatonales([par])[clave] == (412.0, 318.0)
    assert len(llamadas) == 1


def test_completa_distancia_de_transbordo_sin_enviar_origen_usuario(monkeypatch):
    RU._OSM_CACHE.clear()
    par = (
        {"id": "tuzsa-101", "lat": 41.6000, "lon": -0.9000},
        {"id": "tuzsa-102", "lat": 41.6010, "lon": -0.9000},
    )
    clave = RU._clave_par_peatonal(par)
    monkeypatch.setattr(RU, "_consultar_pares_peatonales",
                        lambda pares: {clave: (412.0, 318.0)})
    ruta = {
        "tramos": [
            {"bajada": par[0]},
            {"subida": dict(par[1]), "caminar_antes_m": 111},
        ],
        "distancia_a_pie_m": 111,
        "duracion_estimada_min": 20,
        "nota": "Duración estimada.",
    }
    resultado = RU._completar_transbordos_peatonales([ruta])[0]
    assert resultado["tramos"][1]["caminar_antes_m"] == 412
    assert resultado["tramos"][1]["caminar_antes_min"] == 5
    assert resultado["distancia_a_pie_m"] == 412
    assert resultado["duracion_estimada_min"] >= 23
    assert resultado["transbordos_peatonales_osm"] == 1
    assert "OpenStreetMap" in resultado["nota"]
    assert resultado["atribucion_peatonal"].startswith(
        "© OpenStreetMap contributors")
    assert resultado["atribucion_peatonal_url"] == (
        "https://www.openstreetmap.org/copyright")
    assert "No se pudo consultar la red peatonal" not in resultado["nota"]



def test_linea_comun_no_basta_para_declarar_bus_directo():
    origen = [{
        "modo": "urbano", "lineas": ["32"], "distancia_m": 100,
        "id": "tuzsa-1", "nombre": "Parada origen",
    }]
    destino = [{
        "modo": "urbano", "lineas": ["32"], "distancia_m": 100,
        "id": "tuzsa-3", "nombre": "Parada destino",
    }]
    # La continuidad se decide en el grafo por patrón y sentido, no
    # por encontrar el mismo número de línea en dos paradas cercanas.
    assert PLAN._rutas_directas(origen, destino, es_hoy=False) == []


def test_limite_de_una_peticion_por_segundo_no_bloquea_la_busqueda(monkeypatch):
    RU._OSM_CACHE.clear()
    monkeypatch.setattr(RU, "_OSM_ULTIMA_PETICION", RU.time.monotonic())
    monkeypatch.setattr(
        RU.requests, "get",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("No debe consultar FOSSGIS antes de 1 segundo")))
    par = (
        {"lat": 41.6000, "lon": -0.9000},
        {"lat": 41.6010, "lon": -0.9000},
    )
    assert RU._consultar_pares_peatonales([par]) == {}



def test_las_44_lineas_publicas_tienen_patrones_direccionales_validos():
    publicas = {codigo for codigo, _, _ in LINEAS_PUBLICAS}
    assert len(publicas) == 44
    assert publicas == set(ORDEN)
    for linea, patrones in ORDEN.items():
        assert patrones, linea
        for patron in patrones:
            postes = patron["postes"]
            assert len(postes) >= 2, (linea, patron["destino"])
            assert all(p in PARADAS for p in postes), (
                linea, patron["destino"],
                [p for p in postes if p not in PARADAS])



def test_router_externo_rechaza_coordenadas_sin_id_de_parada_publica(monkeypatch):
    RU._OSM_CACHE.clear()
    monkeypatch.setattr(RU, "_OSM_ULTIMA_PETICION", 0.0)
    llamadas = []
    monkeypatch.setattr(
        RU.requests, "get",
        lambda *a, **k: llamadas.append((a, k)))
    par = (
        {"id": "origen-privado", "lat": 41.6000, "lon": -0.9000},
        {"id": "destino-privado", "lat": 41.6010, "lon": -0.9000},
    )
    assert RU._consultar_pares_peatonales([par]) == {}
    assert llamadas == []



def test_endpoint_de_alternativas_incluye_ruta_urbana_completa(monkeypatch):
    # Simula solo las fuentes de paradas cercanas: el motor urbano
    # debe añadir por sí mismo la ruta completa con transbordos.
    monkeypatch.setattr(
        buscador_lugar, "candidatos_todos_modos",
        lambda *args, **kwargs: ([], []))
    monkeypatch.setattr(PLAN, "_completar_minutos_subida",
                        lambda rutas, es_hoy: rutas)
    monkeypatch.setattr(RU, "_consultar_pares_peatonales",
                        lambda pares: {})
    ahora = datetime.now(config.ZONA_HORARIA)
    origen = {
        "lat": ORIGEN[0], "lon": ORIGEN[1],
        "nombre": "Antonio Leyva",
    }
    destino = {
        "lat": SANTA_ISABEL[0], "lon": SANTA_ISABEL[1],
        "nombre": "Santa Isabel",
    }
    with flask_app.app_context():
        alternativas = PLAN._alternativas_viaje(
            {"origen": origen, "destino": destino},
            ahora.date(), ahora)
    assert alternativas["es_trayecto_urbano_zgz"]
    assert alternativas["rutas_urbanas"]
    ruta = alternativas["rutas_urbanas"][0]
    assert ruta["transbordos"] >= 1
    assert len(ruta["tramos"]) == ruta["transbordos"] + 1
    assert ruta["tramos"][0]["subida"]["id"].startswith("tuzsa-")
    assert ruta["tramos"][-1]["bajada"]["nombre"]



def test_endpoint_de_alternativas_incluye_ruta_urbana_directa_sin_transbordo(monkeypatch):
    # La retirada del atajo por número de línea no debe hacer
    # desaparecer las rutas directas reales: ahora deben salir del
    # mismo grafo direccional que calcula los trayectos con cambios.
    monkeypatch.setattr(
        buscador_lugar, "candidatos_todos_modos",
        lambda *args, **kwargs: ([], []))
    monkeypatch.setattr(PLAN, "_completar_minutos_subida",
                        lambda rutas, es_hoy: rutas)
    monkeypatch.setattr(RU, "_consultar_pares_peatonales",
                        lambda pares: {})
    ahora = datetime.now(config.ZONA_HORARIA)
    origen = {
        "lat": ORIGEN[0], "lon": ORIGEN[1],
        "nombre": "Antonio Leyva",
    }
    destino = {
        "lat": PLAZA_ESPANA[0], "lon": PLAZA_ESPANA[1],
        "nombre": "Plaza España",
    }
    with flask_app.app_context():
        alternativas = PLAN._alternativas_viaje(
            {"origen": origen, "destino": destino},
            ahora.date(), ahora)
    assert alternativas["es_trayecto_urbano_zgz"]
    assert alternativas["rutas_urbanas"]
    assert any(
        ruta["transbordos"] == 0 and len(ruta["tramos"]) == 1
        for ruta in alternativas["rutas_urbanas"]
    )


def test_router_externo_usa_perfil_peatonal(monkeypatch):
    RU._OSM_CACHE.clear()
    monkeypatch.setattr(RU, "_OSM_ULTIMA_PETICION", 0.0)
    monkeypatch.setattr(RU, "_OSM_BACKOFF_HASTA", 0.0)
    llamadas = []

    class Respuesta:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "code": "Ok",
                "distances": [[210.0]],
                "durations": [[180.0]],
            }

    def get(url, **kwargs):
        llamadas.append((url, kwargs))
        return Respuesta()

    monkeypatch.setattr(RU.requests, "get", get)
    par = (
        {"id": "tuzsa-101", "lat": 41.6000, "lon": -0.9000},
        {"id": "tuzsa-102", "lat": 41.6010, "lon": -0.9000},
    )
    resultado = RU._consultar_pares_peatonales([par])
    assert llamadas
    assert "/routed-foot/table/v1/driving/" in llamadas[0][0]
    assert len(resultado) == 1


def test_grafo_plazo_cooperativo_no_quema_cpu():
    import pytest
    from app import rutas_urbanas as ru
    with pytest.raises(TimeoutError):
        ru.rutas_urbanas(41.6488, -0.8891, 41.70, -0.80,
                         presupuesto_s=0.0)
