"""Buscador por lugar: geocodificación y fuentes simuladas, sin red."""
import os

os.environ.setdefault("ARAMOBI_SIN_HILO_PASOS", "1")

import pytest

from app import buscador_lugar as b

LAT, LON = 41.6488, -0.8891  # Zaragoza, solo como punto de prueba


@pytest.fixture(autouse=True)
def _limpiar_caches():
    b._cache_nominatim.clear()
    b._ultima_peticion_nominatim = 0.0
    b._cache_tranvia.update({"cuando": 0.0, "paradas": None})
    b._cache_cerca_de.clear()
    yield
    b._cache_nominatim.clear()
    b._cache_tranvia.update({"cuando": 0.0, "paradas": None})
    b._cache_cerca_de.clear()


def _item_osm(nombre, display, lat, lon, tipo="hospital",
              clase="amenity", osm_id=1):
    return {"name": nombre, "display_name": display, "lat": str(lat),
            "lon": str(lon), "type": tipo, "category": clase,
            "osm_type": "way", "osm_id": osm_id}


def _simular_nominatim(monkeypatch, respuesta):
    llamadas = []

    def falso(url, params, cabeceras, **_kw):
        llamadas.append((url, dict(params), dict(cabeceras)))
        if isinstance(respuesta, Exception):
            raise respuesta
        return respuesta

    monkeypatch.setattr(b, "_peticion_http", falso)
    return llamadas


# ---------- geocodificación y sugerencias ----------

def test_geocodificar_hospital_parametros_y_nombre_corto(monkeypatch):
    llamadas = _simular_nominatim(monkeypatch, [_item_osm(
        "Hospital Miguel Servet",
        "Hospital Miguel Servet, Paseo Isabel la Católica, "
        "Zaragoza, Aragón, España", 41.638, -0.899)])
    lugar = b.geocodificar("hospital miguel servet")
    assert lugar["nombre"] == "Hospital Miguel Servet"
    assert lugar["detalle"] == \
        "Paseo Isabel la Católica, Zaragoza, Aragón"
    assert lugar["lat"] == 41.638 and lugar["lon"] == -0.899
    url, params, cabeceras = llamadas[0]
    assert url == b.NOMINATIM_URL
    assert params["limit"] == 8 and params["countrycodes"] == "es"
    assert params["viewbox"] == "-2.2,43.0,0.9,39.8"
    assert params["bounded"] == 0
    assert "araMobi" in cabeceras["User-Agent"]


def test_geocodificar_direccion_con_numero(monkeypatch):
    _simular_nominatim(monkeypatch, [_item_osm(
        "", "Calle del Coso, 12, Zaragoza, Aragón, España",
        41.65, -0.88, tipo="house", clase="building")])
    lugar = b.geocodificar("calle del coso 12 zaragoza")
    assert lugar["nombre"] == "Calle del Coso, 12"
    assert lugar["detalle"] == "Zaragoza, Aragón"


def test_geocodificar_cache_24h_no_repite_peticion(monkeypatch):
    llamadas = _simular_nominatim(monkeypatch, [_item_osm(
        "Plaza del Pilar", "Plaza del Pilar, Zaragoza, España",
        41.656, -0.878, tipo="square", clase="place")])
    b.geocodificar("plaza del pilar")
    b.geocodificar("plaza del pilar")
    assert len(llamadas) == 1


def test_nominatim_maximo_una_peticion_por_segundo(monkeypatch):
    reloj = [1000.0]
    esperas = []
    monkeypatch.setattr(b, "_monotonico", lambda: reloj[0])
    monkeypatch.setattr(
        b, "_dormir",
        lambda s: (esperas.append(s), reloj.__setitem__(0, reloj[0] + s)))
    b._ultima_peticion_nominatim = 0.0

    def falso(url, params, cabeceras, **_kw):
        reloj[0] += 0.1  # la petición tarda 0,1 s
        return [_item_osm("X", "X, Zaragoza, España", 41.65, -0.88)]

    monkeypatch.setattr(b, "_peticion_http", falso)
    b.geocodificar("hospital uno")
    b.geocodificar("hospital dos")  # distinta: no vale la caché
    assert len(esperas) == 1 and esperas[0] == pytest.approx(0.9)


def test_geocodificar_no_encontrado_y_fallo(monkeypatch):
    _simular_nominatim(monkeypatch, [])
    with pytest.raises(b.ErrorBuscador) as e:
        b.geocodificar("sitio que no existe xyz")
    assert e.value.codigo_http == 404
    b._cache_nominatim.clear()
    _simular_nominatim(monkeypatch, RuntimeError("red caída"))
    with pytest.raises(b.ErrorBuscador) as e:
        b.geocodificar("hospital miguel servet")
    assert e.value.codigo_http == 502


def test_sugerir_lugares_hasta_6_solo_aragon(monkeypatch):
    items = [_item_osm(f"Hospital {i}", f"Hospital {i}, Zaragoza, España",
                       41.64 + i / 1000, -0.89, osm_id=i)
             for i in range(8)]
    items.append(_item_osm("Hospital de Madrid",
                           "Hospital de Madrid, Madrid, España",
                           40.41, -3.70, osm_id=99))  # fuera del bbox
    items.append(items[0])  # duplicado
    llamadas = _simular_nominatim(monkeypatch, items)
    payload = b.sugerir_lugares("hospital")
    assert len(payload["lugares"]) == 6
    assert all("Madrid" not in l["nombre"] for l in payload["lugares"])
    primero = payload["lugares"][0]
    assert primero["nombre"] == "Hospital 0"
    assert primero["detalle"] == "Zaragoza"
    assert primero["tipo"] == "hospital" and primero["id"] == "way/0"
    assert payload["atribuciones"] == ["© OpenStreetMap contributors"]
    assert llamadas[0][1]["bounded"] == 1


def test_sugerir_lugares_filtra_fuera_de_aragon_y_sesga(monkeypatch):
    lleida = _item_osm("Hospital de Lleida",
                       "Hospital de Lleida, Lleida, Catalunya, España",
                       41.61, 0.62, osm_id=50)  # dentro del bbox
    lleida["address"] = {"state": "Catalunya"}
    zaragoza = _item_osm("Hospital de Zaragoza",
                         "Hospital de Zaragoza, Zaragoza, España",
                         LAT, LON, osm_id=51)
    zaragoza["address"] = {"state": "Aragón"}
    llamadas = _simular_nominatim(monkeypatch, [lleida, zaragoza])
    payload = b.sugerir_lugares("hospital", lat=str(LAT), lon=str(LON))
    assert [l["nombre"] for l in payload["lugares"]] == \
        ["Hospital de Zaragoza"]
    assert payload["lugares"][0]["distancia_m"] == 0
    params = llamadas[0][1]
    assert params["bounded"] == 0  # preferencia cerca del usuario
    assert params["viewbox"] != b.VIEWBOX_ARAGON

    # Con ubicación, lo cercano primero aunque OSM lo dé después.
    lejos = _item_osm("Hospital Lejos", "Hospital Lejos, Huesca, España",
                      LAT + 0.5, LON, osm_id=52)
    cerca = _item_osm("Hospital Cerca", "Hospital Cerca, Zaragoza, España",
                      LAT + 0.01, LON, osm_id=53)
    _simular_nominatim(monkeypatch, [lejos, cerca])
    b._cache_nominatim.clear()
    payload = b.sugerir_lugares("hospital", lat=LAT, lon=LON)
    assert [l["nombre"] for l in payload["lugares"]] == \
        ["Hospital Cerca", "Hospital Lejos"]


def test_sugerir_lugares_texto_corto_no_pregunta(monkeypatch):
    llamadas = _simular_nominatim(monkeypatch, [])
    assert b.sugerir_lugares("ho")["lugares"] == []
    assert llamadas == []


# ---------- fuentes simuladas ----------

def _candidato(modo, nombre, distancia, id_="x1", detalle=""):
    return b._candidato(modo, nombre, LAT, LON, distancia, ["L1"],
                        detalle, id_)


def _simular_fuentes(monkeypatch, tpa=(), urbano=(), tranvia=(),
                     bizi=()):
    monkeypatch.setattr(b, "_candidatos_tpa_tren",
                        lambda *a: list(tpa))
    monkeypatch.setattr(b, "_candidatos_urbanos",
                        lambda *a: list(urbano))
    monkeypatch.setattr(b, "_candidatos_tranvia",
                        lambda *a: list(tranvia))
    monkeypatch.setattr(b, "_candidatos_bizi", lambda *a: list(bizi))


def test_cerca_de_ordenado_por_distancia_y_tiempos_solo_3_postes(
        monkeypatch):
    postes = [_candidato("urbano", f"Poste {i}", 100 + i * 50,
                         id_=f"tuzsa-{i}") for i in range(5)]
    _simular_fuentes(
        monkeypatch,
        tpa=[_candidato("tpa", "Zaragoza. Estación Intermodal", 400),
             _candidato("tren", "Zaragoza-Delicias", 450)],
        urbano=postes,
        tranvia=[_candidato("tranvia", "Plaza España", 200)],
        bizi=[_candidato("bizi", "Estación Bizi 1", 150,
                         detalle="7 bicis · 9 anclajes libres")])
    pedidos = []

    def tiempos(poste_id):
        pedidos.append(poste_id)
        return {"disponible": True, "destinos": [
            {"linea": "58", "primero": 4, "segundo": 14},
            {"linea": "38", "primero": None, "segundo": 9}]}

    monkeypatch.setattr(b.urbanos, "payload_tiempos", tiempos)
    payload = b.buscar_cerca_de(LAT, LON, "Hospital Miguel Servet")
    distancias = [r["distancia_m"] for r in payload["resultados"]]
    assert distancias == sorted(distancias)
    assert payload["radio_m"] == 1500  # hay de sobra, no amplía
    assert sorted(pedidos) == ["tuzsa-0", "tuzsa-1", "tuzsa-2"]
    urbano0 = next(r for r in payload["resultados"]
                   if r["id"] == "tuzsa-0")
    assert urbano0["detalle"] == "58 en 4 min · 38 en 9 min"
    urbano4 = next(r for r in payload["resultados"]
                   if r["id"] == "tuzsa-4")
    assert urbano4["detalle"] == "Minutos en su parada"  # sin inventar tiempos
    assert payload["fuentes_sin_dato"] == []
    assert "© OpenStreetMap contributors" not in \
        payload["atribuciones"]  # lat/lon: OSM no ha intervenido
    assert any("Ayuntamiento" in a for a in payload["atribuciones"])
    assert any("Renfe" in a for a in payload["atribuciones"])


def test_cerca_de_amplia_radio_si_hay_poco(monkeypatch):
    _simular_fuentes(monkeypatch, tpa=[
        _candidato("tpa", "Parada del pueblo", 2000),
        _candidato("tpa", "Parada del pueblo vecino", 4200)])
    payload = b.buscar_cerca_de(LAT, LON)
    assert payload["radio_m"] == 5000
    assert len(payload["resultados"]) == 2
    # Con radio explícito se respeta aunque haya poco.
    payload = b.buscar_cerca_de(LAT, LON, radio_m=1500)
    assert payload["radio_m"] == 1500 and payload["resultados"] == []


def test_cerca_de_fuente_que_falla_no_tumba_el_resto(monkeypatch):
    _simular_fuentes(
        monkeypatch,
        tpa=[_candidato("tpa", "Parada TPA", 300)],
        bizi=[_candidato("bizi", "Bizi", 100)])
    monkeypatch.setattr(
        b, "_candidatos_urbanos",
        lambda *a: (_ for _ in ()).throw(RuntimeError("API caída")))
    monkeypatch.setattr(
        b, "_candidatos_tranvia",
        lambda *a: (_ for _ in ()).throw(b._FuenteSinDato()))
    payload = b.buscar_cerca_de(LAT, LON)
    assert [r["modo"] for r in payload["resultados"]] == ["bizi", "tpa"]
    assert payload["fuentes_sin_dato"] == ["urbano", "tranvia"]


def test_fuente_lenta_no_bloquea_la_respuesta(monkeypatch):
    import time as _time

    _simular_fuentes(
        monkeypatch,
        tpa=[_candidato("tpa", "Parada TPA", 300)],
        urbano=[_candidato("urbano", "Poste lento", 100,
                           id_="tuzsa-9")])

    def urbano_lento(*a):
        _time.sleep(0.4)
        return [_candidato("urbano", "Poste lento", 100, id_="tuzsa-9")]

    monkeypatch.setattr(b, "_candidatos_urbanos", urbano_lento)
    monkeypatch.setattr(b, "ESPERA_FUENTE",
                        {"tpa_tren": 5, "urbano": 0.05,
                         "tranvia": 5, "bizi": 5})
    inicio = _time.monotonic()
    payload = b.buscar_cerca_de(LAT, LON)
    assert _time.monotonic() - inicio < 0.4
    assert [r["modo"] for r in payload["resultados"]] == ["tpa"]
    assert payload["fuentes_sin_dato"] == ["urbano"]


def test_tiempos_lentos_no_bloquean(monkeypatch):
    import time as _time

    _simular_fuentes(monkeypatch, urbano=[
        _candidato("urbano", "Poste", 100, id_="tuzsa-9"),
        _candidato("urbano", "Poste 2", 200, id_="tuzsa-10"),
        _candidato("urbano", "Poste 3", 300, id_="tuzsa-11"),
        _candidato("urbano", "Poste 4", 400, id_="tuzsa-12"),
        _candidato("urbano", "Poste 5", 500, id_="tuzsa-13")])

    def tiempos_lentos(poste_id):
        _time.sleep(0.4)
        return {"disponible": True, "destinos": []}

    monkeypatch.setattr(b.urbanos, "payload_tiempos", tiempos_lentos)
    monkeypatch.setattr(b, "ESPERA_TIEMPOS_URBANOS", 0.05)
    inicio = _time.monotonic()
    payload = b.buscar_cerca_de(LAT, LON)
    # 3 esperas de 0,05 en serie tras el paralelismo, no 0,4+.
    assert _time.monotonic() - inicio < 0.4
    assert payload["fuentes_sin_dato"] == ["tiempos_urbanos"]
    assert payload["resultados"][0]["detalle"] == \
        "Sin dato de tiempos ahora"


def test_candidatos_urbanos_y_bizi_desde_payloads(monkeypatch):
    monkeypatch.setattr(b.urbanos, "payload_urbanos", lambda **_kw: {
        "disponible": True, "postes": [
            {"id": "tuzsa-688", "numero": "688",
             "nombre": "P. Reyes de Aragón 24", "lineas": ["58"],
             "lat": LAT + 0.001, "lon": LON},
            {"id": "tuzsa-1", "numero": "1", "nombre": "Lejos",
             "lineas": ["38"], "lat": LAT + 1, "lon": LON}]})
    urbanos = b._candidatos_urbanos(LAT, LON, 1500)
    assert len(urbanos) == 1 and urbanos[0]["lineas"] == ["58"]
    assert 100 < urbanos[0]["distancia_m"] < 130

    monkeypatch.setattr(b.urbanos, "payload_bizi", lambda **_kw: {
        "disponible": True, "estaciones": [
            {"id": "238", "nombre": "Tomás y Valiente",
             "lat": LAT, "lon": LON + 0.001, "bicis": 3,
             "anclajes_libres": 12, "operativa": True}]})
    bizi = b._candidatos_bizi(LAT, LON, 1500)
    assert bizi[0]["detalle"] == "3 bicis · 12 anclajes libres"
    assert bizi[0]["bicis"] == 3

    monkeypatch.setattr(b.urbanos, "payload_bizi",
                        lambda **_kw: {"disponible": False, "estaciones": []})
    with pytest.raises(b._FuenteSinDato):
        b._candidatos_bizi(LAT, LON, 1500)


def test_candidatos_tranvia_desde_payload_municipal(monkeypatch):
    monkeypatch.setattr(b.urbanos, "payload_tranvia", lambda **_kw: {
        "disponible": True, "paradas": [{
            "id": "tranvia-2102", "nombre": "Plaza España",
            "lat": LAT + 0.001, "lon": LON, "lineas": ["L1"],
            "destinos": [{"linea": "L1", "primero": 3,
                          "segundo": 8}]}]})
    tranvia = b._candidatos_tranvia(LAT, LON, 1500)
    assert tranvia[0]["nombre"] == "Plaza España"
    assert tranvia[0]["lineas"] == ["L1"]
    assert tranvia[0]["detalle"] == "L1 en 3 min"


def test_cerca_de_en_curso_no_encola_reintentos():
    import threading
    import time as _time

    clave = (round(LAT, 4), round(LON, 4), None, 30, False, ())
    candado = threading.Lock()
    candado.acquire()
    b._candados_cerca_de[clave] = candado
    try:
        inicio = _time.monotonic()
        with pytest.raises(b.ErrorBuscador) as error:
            b.buscar_cerca_de(LAT, LON)
        assert error.value.codigo_http == 503
        assert _time.monotonic() - inicio < 0.2
    finally:
        candado.release()
        b._candados_cerca_de.pop(clave, None)


def test_candidatos_tpa_tren_reutiliza_busqueda_cercana(monkeypatch):
    from flask import jsonify

    from app import app as flask_app
    from app.api import paradas as paradas_mod

    vistos = {}

    def buscar_falso():
        from flask import request
        vistos.update(request.args)
        return jsonify({"paradas": [
            {"stop_id": "tpa1", "name": "Zuera. Av. Zaragoza, 21",
             "localidad": "Zuera", "lat": LAT, "lon": LON,
             "concesion": "T13", "concesiones": ["T13", "T14"],
             "lineas": ["T13-01"], "modo": "autobus",
             "a_demanda_exclusiva": False, "distancia_m": 120},
            {"stop_id": "renfe:04040", "name": "Zaragoza-Delicias",
             "localidad": "Zaragoza", "lat": LAT, "lon": LON,
             "concesion": "RENFE", "concesiones": ["RENFE"],
             "lineas": ["C1", "Regional"], "modo": "tren",
             "a_demanda_exclusiva": False, "distancia_m": 300}]})

    monkeypatch.setattr(paradas_mod, "buscar_paradas", buscar_falso)
    with flask_app.app_context():
        candidatos = b._candidatos_tpa_tren(LAT, LON, 5000)
    assert vistos["cerca"] == f"{LAT},{LON}"
    assert vistos["radio_m"] == "5000"
    assert [c["modo"] for c in candidatos] == ["tpa", "tren"]
    assert candidatos[0]["id"] == "tpa1"
    assert candidatos[0]["concesiones"] == ["T13", "T14"]
    assert candidatos[1]["detalle"] == "Estación de tren"


# ---------- parámetros y rutas ----------

def test_payload_cerca_de_validacion():
    for kwargs in ({}, {"lat": "41.6"}, {"lat": "x", "lon": "0"},
                   {"lat": "91", "lon": "0"},
                   {"lat": "41.6", "lon": "-0.9", "radio_m": "-5"},
                   {"lat": "41.6", "lon": "-0.9", "limite": "0"}):
        with pytest.raises(b.ErrorBuscador) as e:
            b.payload_cerca_de(**kwargs)
        assert e.value.codigo_http == 400


def test_rutas_lugares_y_cerca_de(monkeypatch):
    from app import app as flask_app

    _simular_nominatim(monkeypatch, [_item_osm(
        "IES Félix de Azara",
        "IES Félix de Azara, Calle de Ramiro I de Aragón, "
        "Zaragoza, España", 41.64, -0.90, tipo="school")])
    _simular_fuentes(
        monkeypatch,
        tpa=[_candidato("tpa", "Parada junto al instituto", 180)],
        bizi=[_candidato("bizi", "Bizi instituto", 90,
                         detalle="5 bicis · 7 anclajes libres")])
    cliente = flask_app.test_client()

    r = cliente.get("/api/v2/lugares", query_string={"q": "instituto"})
    assert r.status_code == 200
    lugares = r.get_json()["lugares"]
    assert lugares[0]["nombre"] == "IES Félix de Azara"
    assert lugares[0]["lat"] == 41.64

    # Cerca de la sugerencia elegida (lat/lon + nombre).
    r = cliente.get("/api/v2/cerca-de", query_string={
        "lat": lugares[0]["lat"], "lon": lugares[0]["lon"],
        "nombre": lugares[0]["nombre"]})
    assert r.status_code == 200
    payload = r.get_json()
    assert payload["lugar"]["nombre"] == "IES Félix de Azara"
    assert [x["modo"] for x in payload["resultados"]] == \
        ["bizi", "tpa"]
    assert payload["fuentes_sin_dato"] == []

    # Cerca de una dirección/lugar geocodificado.
    r = cliente.get("/api/v2/cerca-de", query_string={
        "direccion": "IES Félix de Azara Zaragoza"})
    assert r.status_code == 200
    payload = r.get_json()
    assert payload["lugar"]["nombre"] == "IES Félix de Azara"
    assert "© OpenStreetMap contributors" in payload["atribuciones"]

    r = cliente.get("/api/v2/cerca-de")
    assert r.status_code == 400 and "error" in r.get_json()


# ---------- planificador por lugar (2026-12-29) ----------

def test_sugerir_lugares_cola_ocupada_devuelve_parcial(monkeypatch):
    import time as _time

    _simular_nominatim(monkeypatch, [_item_osm(
        "Puerto Venecia", "Puerto Venecia, Zaragoza, España",
        41.608, -0.887)])
    monkeypatch.setattr(b, "ESPERA_COLA_SUGERENCIAS", 0.05)
    # Otra consulta ocupa la cola serie: la sugerencia no espera
    # detrás, devuelve parcial vacío al momento para reintentar.
    assert b._candado_nominatim.acquire(timeout=1)
    try:
        inicio = _time.monotonic()
        payload = b.sugerir_lugares("puerto venecia")
        assert _time.monotonic() - inicio < 1
    finally:
        b._candado_nominatim.release()
    assert payload["lugares"] == [] and payload["parcial"] is True
    # Liberada la cola, la misma consulta ya resuelve.
    payload = b.sugerir_lugares("puerto venecia")
    assert payload["lugares"][0]["nombre"] == "Puerto Venecia"


def test_nominatim_cache_normalizada_y_sin_esperar_cola(monkeypatch):
    llamadas = _simular_nominatim(monkeypatch, [_item_osm(
        "Puerto Venecia", "Puerto Venecia, Zaragoza, España",
        41.608, -0.887)])
    b.sugerir_lugares("Puerto Venecia")
    # Misma consulta con otra caja/espacios: caché, sin red y
    # sin esperar aunque la cola serie esté ocupada.
    assert b._candado_nominatim.acquire(timeout=1)
    try:
        payload = b.sugerir_lugares("  puerto   venecia ")
    finally:
        b._candado_nominatim.release()
    assert payload["lugares"][0]["nombre"] == "Puerto Venecia"
    assert len(llamadas) == 1


def test_cerca_de_planificador_solo_tpa_tren_radio_amplio(monkeypatch):
    radios = []

    def tpa_tren(lat, lon, radio_m, limite=50):
        radios.append((radio_m, limite))
        return [_candidato("tpa", "Zaragoza. Vía Ibérica", 2894,
                           id_="tpa-lejos"),
                _candidato("tren", "Zaragoza. Miraflores", 3166,
                           id_="renfe:71100")]

    monkeypatch.setattr(b, "_candidatos_tpa_tren", tpa_tren)
    # Urbano/tranvía/Bizi ni se preguntan en modo planificador.
    for nombre in ("_candidatos_urbanos", "_candidatos_tranvia",
                   "_candidatos_bizi"):
        monkeypatch.setattr(
            b, nombre,
            lambda *a: (_ for _ in ()).throw(
                AssertionError("fuente no planificable llamada")))
    payload = b.payload_cerca_de(
        lat=str(LAT), lon=str(LON), nombre="Puerto Venecia",
        modos="planificador", limite="6")
    assert radios == [(b.RADIO_PLANIFICADOR, 12)]
    assert payload["radio_m"] == b.RADIO_PLANIFICADOR
    assert [r["modo"] for r in payload["resultados"]] == \
        ["tpa", "tren"]
    assert payload["resultados"][0]["distancia_m"] == 2894
    assert payload["fuentes_sin_dato"] == []
    # modos no válido: 400 claro, no todos los modos en silencio.
    with pytest.raises(b.ErrorBuscador) as e:
        b.payload_cerca_de(lat=str(LAT), lon=str(LON),
                           modos="urbano")
    assert e.value.codigo_http == 400


def test_sugerir_santa_isabel_barrio_antes_que_boundary(monkeypatch):
    boundary = _item_osm(
        "Santa Isabel", "Santa Isabel, Zaragoza, Aragón, España",
        41.6608509, -0.8019975, tipo="administrative",
        clase="boundary", osm_id=16171378)
    boundary["address"] = {"city": "Zaragoza", "state": "Aragón"}
    barrio = _item_osm(
        "Santa Isabel",
        "Santa Isabel, Zaragoza, Aragón, 50016, España",
        41.6687414, -0.8283606, tipo="suburb", clase="place",
        osm_id=2608634468)
    barrio["address"] = {"city": "Zaragoza", "state": "Aragón"}
    _simular_nominatim(monkeypatch, [boundary, barrio])
    payload = b.sugerir_lugares("Santa Isabel", lat=41.6445,
                                lon=-0.8985)
    assert len(payload["lugares"]) == 1
    assert payload["lugares"][0]["tipo"] == "suburb"
    assert payload["lugares"][0]["lat"] == 41.6687414


def test_cerca_de_presupuesto_menor_que_corte_app():
    # Raíz 2026-12-30: servidor esperaba 18-20 s y la app cortaba
    # a 8 s diciendo «Sin conexión» con el favorito cargado.
    assert b.ESPERA_GLOBAL <= 6.5
    assert max(b.ESPERA_FUENTE.values()) <= 5
    assert b.ESPERA_GLOBAL + b.ESPERA_TIEMPOS_URBANOS <= 8


def test_cerca_de_cache_por_zona_no_repite_fuentes(monkeypatch):
    llamadas = []

    def tpa(*a):
        llamadas.append(a)
        return [_candidato("tpa", "Parada TPA", 300)]

    _simular_fuentes(monkeypatch)
    monkeypatch.setattr(b, "_candidatos_tpa_tren", tpa)
    uno = b.buscar_cerca_de(LAT, LON, "Tu ubicación")
    # GPS unos metros más allá: misma zona, sin repetir fuentes.
    dos = b.buscar_cerca_de(LAT + 0.00001, LON - 0.00001,
                            "Tu ubicación")
    assert len(llamadas) == 1
    assert uno["resultados"] == dos["resultados"]
    assert dos["lugar"]["lat"] == LAT + 0.00001


def test_pueblo_propio_sin_nominatim(monkeypatch):
    # «nuez» debe salir de nuestros datos aunque Nominatim
    # esté ocupado (2026-12-31).
    def explotar(*a, **k):
        raise b._ColaNominatimOcupada()
    monkeypatch.setattr(b, "_nominatim", explotar)
    lugares = b.sugerir_lugares("nuez")["lugares"]
    assert lugares[0]["nombre"] == "Nuez de Ebro"
