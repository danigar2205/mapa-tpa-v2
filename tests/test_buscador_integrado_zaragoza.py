"""Buscador principal integrado con Zaragoza ciudad (2026-12-29).

«Coso», «Avenida Academia» y «Plaza España» no encontraban el
urbano/tranvía/Bizi en /api/v2/paradas?q=: solo pueblos o nada.
Ahora la misma respuesta trae la clave ``zaragoza`` con el dato
real de cada modo, sin sección aparte y sin inventar minutos.
"""
from app import buscador_lugar as b
from app import urbanos_zaragoza as u


def _simular_fuentes(monkeypatch):
    monkeypatch.setattr(u, "payload_urbanos", lambda: {
        "disponible": True,
        "postes": [
            {"id": "tuzsa-719", "numero": "719",
             "nombre": "Plaza De España",
             "lineas": ["22", "35"], "lat": 41.65, "lon": -0.88},
            {"id": "tuzsa-334", "numero": "334",
             "nombre": "Coso N.º 55 / Teatro Principal",
             "lineas": ["38", "21"], "lat": 41.65, "lon": -0.87},
        ]})
    monkeypatch.setattr(u, "payload_tranvia", lambda: {
        "disponible": True,
        "destino": "Avenida de la Academia – Mago de Oz",
        "paradas": [
            {"id": "1301", "nombre": "Plaza Espana",
             "lat": 41.65, "lon": -0.88,
             "tiempos": [{"destino": "Avenida Academia",
                          "primero": 4, "segundo": 9}]},
            {"id": "101", "nombre": "Avenida De La Academia",
             "lat": 41.68, "lon": -0.87,
             "tiempos": [{"destino": "Mago De Oz",
                          "primero": 0, "segundo": 6}]},
        ]})
    monkeypatch.setattr(u, "payload_bizi", lambda: {
        "disponible": True,
        "estaciones": [
            {"id": "58", "nombre": "16-Pza. España",
             "lat": 41.65, "lon": -0.88, "bicis": 31,
             "anclajes_libres": 0, "operativa": True},
        ]})


def test_plaza_espana_mezcla_los_tres_modos(monkeypatch):
    _simular_fuentes(monkeypatch)
    resultados, sin_dato = u.buscar_zaragoza(["plaza", "espana"])
    assert sin_dato == []
    modos = [r["modo"] for r in resultados]
    assert modos == ["urbano", "tranvia", "bizi"]
    tranvia = resultados[1]
    assert "L1 en 4 min" in tranvia["detalle"]
    assert "luego 9 min" in tranvia["detalle"]
    assert resultados[2]["detalle"] == "31 bicis · 0 anclajes libres"


def test_coso_y_avenida_academia(monkeypatch):
    _simular_fuentes(monkeypatch)
    coso, _ = u.buscar_zaragoza(["coso"])
    assert [r["id"] for r in coso] == ["tuzsa-334"]
    academia, _ = u.buscar_zaragoza(["avenida", "academia"])
    assert [r["modo"] for r in academia] == ["tranvia"]


def test_linea_urbana_y_tranvia_por_codigo(monkeypatch):
    _simular_fuentes(monkeypatch)
    linea21, _ = u.buscar_zaragoza(["21"])
    assert linea21[0]["tipo"] == "linea"
    assert linea21[0]["nombre"] == "Línea 21"
    tranvia, _ = u.buscar_zaragoza(["tranvia"])
    assert tranvia[0]["nombre"] == "Tranvía L1"


def test_zaragoza_a_secas_no_trae_todos_los_postes(monkeypatch):
    _simular_fuentes(monkeypatch)
    assert u.buscar_zaragoza(["zaragoza"]) == ([], [])


def test_fuente_caida_no_tumba_el_resto(monkeypatch):
    _simular_fuentes(monkeypatch)
    monkeypatch.setattr(u, "payload_bizi",
                        lambda: {"disponible": False})
    resultados, sin_dato = u.buscar_zaragoza(["plaza", "espana"])
    assert sin_dato == ["bizi"]
    assert [r["modo"] for r in resultados] == ["urbano", "tranvia"]


def test_pasobus_pagina_sin_tabla_es_sin_dato(monkeypatch):
    class R:
        status_code = 200
        text = "<html><body>Mantenimiento</body></html>"

        def raise_for_status(self):
            pass
    monkeypatch.setattr(u.requests, "get", lambda *a, **k: R())
    try:
        u._tiempos_pasobus("719")
        raise AssertionError("debía fallar como sin dato")
    except ValueError:
        pass


def test_pasobus_reintenta_tras_403(monkeypatch):
    respuestas = []

    class R403:
        status_code = 403
        text = "Forbidden"

        def raise_for_status(self):
            pass

    class R200:
        status_code = 200
        text = ("<table><tr><td>Línea</td><td>Destino</td>"
                "<td>Tiempo</td></tr><tr><td>22</td>"
                "<td>Bombarda</td><td>3 minutos.</td></tr>"
                "</table>")

        def raise_for_status(self):
            pass

    def get(*a, **k):
        respuestas.append(1)
        return R403() if len(respuestas) == 1 else R200()
    monkeypatch.setattr(u.requests, "get", get)
    monkeypatch.setattr(u.time, "sleep", lambda s: None)
    d = u._tiempos_pasobus("719")
    assert d == [{"linea": "22", "destino": "Bombarda",
                  "primero": 3, "segundo": None}]


def _item_osm(nombre, display, lat, lon, tipo="square",
              ciudad="Zaragoza"):
    return {"display_name": display, "lat": str(lat),
            "lon": str(lon), "type": tipo, "category": "place",
            "osm_type": "way", "osm_id": abs(hash(display)) % 99999,
            "address": {"state": "Aragón", "city": ciudad},
            "name": nombre}


def test_lugares_capital_manda_sobre_provincia(monkeypatch):
    morata = _item_osm(
        "Plaza España",
        "Plaza España, Morata de Jalón, Zaragoza, Aragón, España",
        41.47, -1.47, ciudad="Morata de Jalón")
    zaragoza = _item_osm(
        "Plaza España",
        "Plaza España, Zaragoza, Aragón, España",
        41.65, -0.88, ciudad="Zaragoza")
    monkeypatch.setattr(b, "_nominatim",
                        lambda *a, **k: [morata, zaragoza])
    lugares = b.sugerir_lugares("Plaza España Zaragoza")["lugares"]
    assert lugares[0]["lat"] == 41.65
    assert "_ciudad" not in lugares[0]


def test_lugares_mismo_sitio_se_queda_tipo_principal(monkeypatch):
    taxi = _item_osm(
        "Hospital Miguel Servet",
        "Hospital Miguel Servet, Zaragoza, Aragón, España",
        41.6353, -0.9008, tipo="taxi")
    hospital = _item_osm(
        "Hospital Miguel Servet",
        "Hospital Miguel Servet, Zaragoza, Aragón, España",
        41.6350, -0.9010, tipo="hospital")
    monkeypatch.setattr(b, "_nominatim",
                        lambda *a, **k: [taxi, hospital])
    lugares = b.sugerir_lugares("Hospital Miguel Servet")["lugares"]
    assert len(lugares) == 1
    assert lugares[0]["tipo"] == "hospital"


def test_lugares_capital_busca_centro_y_demota_distrito_rural(monkeypatch):
    central = _item_osm(
        "Plaza España", "Plaza España, Zaragoza, Aragón, España",
        41.6488, -0.8891, ciudad="Zaragoza")
    san_juan = _item_osm(
        "Plaza España",
        "Plaza España, San Juan de Mozarrifar, Zaragoza, Aragón, España",
        41.723, -0.822, ciudad="Zaragoza")
    san_juan["address"]["suburb"] = "San Juan de Mozarrifar"
    llamadas = []
    def falso(params, **_kw):
        llamadas.append(dict(params))
        if params.get("bounded") == 1:
            return [central]
        return [san_juan]
    monkeypatch.setattr(b, "_nominatim", falso)
    lugares = b.sugerir_lugares("plaza España Zaragoza")["lugares"]
    assert lugares[0]["lat"] == 41.6488
    assert lugares[0]["tipo_es"] == "plaza"
    assert llamadas[0]["q"] == "plaza España"
    assert llamadas[0]["bounded"] == 1


def test_paradas_plaza_espana_zaragoza_no_pone_pueblos(monkeypatch):
    _simular_fuentes(monkeypatch)
    from app import app
    cliente = app.test_client()
    respuesta = cliente.get(
        "/api/v2/paradas",
        query_string={"q": "plaza España Zaragoza", "limite": 12})
    assert respuesta.status_code == 200
    datos = respuesta.get_json()
    assert [r["modo"] for r in datos["zaragoza"]] == [
        "urbano", "tranvia", "bizi"]
    assert all((p.get("localidad") or "") == "Zaragoza"
               for p in datos["paradas"])
