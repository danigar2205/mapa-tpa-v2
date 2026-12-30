"""Pendientes servidor araMobi 0.76 (2026-12-29).

Rutas directas urbano/tranvía por línea común a ≤800 m con
minutos reales completados en paralelo, es_trayecto_urbano_zgz,
ranking de lugares sin que el parking tape la plaza, plurales
Bizi (1 bici / 1 anclaje libre), timeline web con Bizi a ancho
completo, interurbano oculto en trayecto urbano sin opciones y
teselas v4 sin blancos cacheados.
"""
from pathlib import Path

from app import buscador_lugar as b
from app import urbanos_zaragoza as u
from app.api import planificador_api as plan

HTML = (Path(__file__).resolve().parent.parent
        / "templates" / "index.html").read_text(encoding="utf-8")
APP_PY = (Path(__file__).resolve().parent.parent
          / "app" / "__init__.py").read_text(encoding="utf-8")


def _acceso(modo, nombre, distancia, lineas, detalle="", id_=None):
    return {"modo": modo, "nombre": nombre,
            "distancia_m": distancia, "lat": 41.65, "lon": -0.88,
            "lineas": lineas, "detalle": detalle, "id": id_}


def test_ruta_directa_linea_comun_800m_y_minutos(monkeypatch):
    # Actualizada tras la PR #2: compartir línea entre dos postes de
    # autobús ya no declara una ruta directa; esa continuidad la decide
    # el grafo por patrón/sentido. El atajo directo que queda es el
    # tranvía, y debe seguir respetando 800 m y minutos reales.
    monkeypatch.setattr(u, "payload_tiempos",
                        lambda poste: {"disponible": False})
    origen = [
        _acceso("urbano", "Antonio Leyva N.º 33", 145,
                ["21"], "21 en 6 min", "tuzsa-14"),
        _acceso("tranvia", "Plaza España", 125,
                ["L1"], "L1 en 8 min", "1301"),
        _acceso("tranvia", "Lejos", 900, ["L1"], "", "1302"),
    ]
    destino = [
        _acceso("urbano", "Coso N.º 54", 71, ["21"], "", "tuzsa-333"),
        _acceso("tranvia", "Gran Vía", 71, ["L1"], "", "1303"),
    ]
    rutas = plan._rutas_directas(origen, destino, es_hoy=True)
    assert len(rutas) == 1
    ruta = rutas[0]
    assert ruta["modo"] == "tranvia"
    assert ruta["linea"] == "L1"
    assert ruta["subida"]["nombre"] == "Plaza España"
    assert ruta["bajada"]["nombre"] == "Gran Vía"
    assert ruta["minutos"] == 8
    assert ruta["detalle"] == "L1 en 8 min"
    assert ruta["distancia_a_pie_m"] == 196


def _ruta_grafo(linea, subida_id, bajada_id):
    subida = {"modo": "urbano", "id": subida_id,
              "nombre": "Subida " + subida_id}
    bajada = {"modo": "urbano", "id": bajada_id,
              "nombre": "Bajada " + bajada_id}
    return {
        "modo": "urbano", "linea": linea, "lineas": [linea],
        "subida": subida, "bajada": bajada,
        "tramos": [{"linea": linea, "subida": subida,
                    "bajada": bajada}],
        "transbordos": 0, "minutos": None,
        "detalle": "Sin dato de minutos ahora",
    }


def test_ruta_directa_completa_minutos_en_paralelo(monkeypatch):
    # La ruta directa de autobús ahora nace en el grafo; completar
    # minutos debe consultar en paralelo subida y bajada del primer
    # tramo para verificar línea, sentido y siguiente salida.
    rutas = [
        _ruta_grafo("21", "tuzsa-1", "tuzsa-3"),
        _ruta_grafo("53", "tuzsa-2", "tuzsa-4"),
    ]
    llamadas = []

    def tiempos(poste_id):
        llamadas.append(poste_id)
        linea = "21" if poste_id in ("tuzsa-1", "tuzsa-3") else "53"
        return {"disponible": True, "destinos": [
            {"linea": linea, "destino": "BARRIO JESÚS",
             "primero": 5, "segundo": 20}]}

    monkeypatch.setattr(u, "payload_tiempos", tiempos)
    completadas = plan._completar_minutos_subida(rutas, es_hoy=True)
    assert sorted(llamadas) == ["tuzsa-1", "tuzsa-2",
                                 "tuzsa-3", "tuzsa-4"]
    assert [r["minutos"] for r in completadas] == [5, 5]
    assert "hacia Barrio Jesús" in completadas[0]["detalle"]
    assert "luego 20 min" in completadas[0]["detalle"]


def test_ruta_directa_sentido_contrario_se_retira(monkeypatch):
    # En el grafo, una ruta cuya subida anuncia el sentido contrario
    # al constatado en la bajada del primer tramo no debe enseñarse;
    # la alternativa con sentido compatible sí permanece.
    correcta = _ruta_grafo("21", "tuzsa-14", "tuzsa-333")
    correcta["subida"]["nombre"] = "Antonio Leyva N.º 33"
    contraria = _ruta_grafo("21", "tuzsa-625", "tuzsa-333")
    contraria["subida"]["nombre"] = "Pedro Porter N.º 5"
    destinos = {
        "tuzsa-14": "BARRIO JESÚS",
        "tuzsa-625": "MIRALBUENO",
        "tuzsa-333": "BARRIO JESÚS",
    }
    monkeypatch.setattr(u, "payload_tiempos", lambda poste: {
        "disponible": True, "destinos": [
            {"linea": "21", "destino": destinos[poste],
             "primero": 4, "segundo": 15}]})
    rutas = plan._completar_minutos_subida(
        [correcta, contraria], es_hoy=True)
    assert [r["subida"]["nombre"] for r in rutas] == [
        "Antonio Leyva N.º 33"]
    assert rutas[0]["destino"] == "Barrio Jesús"


def test_ruta_directa_futura_sin_minutos_inventados():
    origen = [_acceso("tranvia", "A", 100, ["L1"],
                      "L1 en 3 min", "1")]
    destino = [_acceso("tranvia", "B", 100, ["L1"], "", "2")]
    rutas = plan._rutas_directas(origen, destino, es_hoy=False)
    assert rutas[0]["minutos"] is None
    assert rutas[0]["detalle"] == "Minutos solo el día del viaje"


def test_es_trayecto_urbano_zgz(monkeypatch):
    def accesos(lat, lon, radio, **kwargs):
        if lon < -0.9:
            return ([_acceso("urbano", "Antonio Leyva N.º 33", 145,
                             ["21"], "21 en 6 min", "tuzsa-14")],
                    [])
        return ([_acceso("urbano", "Coso N.º 54", 71, ["21"],
                         "", "tuzsa-333")], [])

    monkeypatch.setattr(b, "candidatos_todos_modos", accesos)
    monkeypatch.setattr(u, "payload_tiempos",
                        lambda poste: {"disponible": False})
    monkeypatch.setattr(plan.rutas_urbanas_mod,
                        "_consultar_pares_peatonales",
                        lambda pares: {})
    from datetime import datetime
    from app import config
    ahora = datetime.now(config.ZONA_HORARIA)
    resultado = {
        "origen": {"lat": 41.6526, "lon": -0.9249},
        "destino": {"lat": 41.6523, "lon": -0.8807},
        "opciones": [],
    }
    alt = plan._alternativas_viaje(resultado, ahora.date(), ahora)
    assert alt["es_trayecto_urbano_zgz"] is True
    # El autobús directo ya no sale del atajo por línea común: debe
    # venir como ruta completa del grafo direccional.
    assert alt["rutas_urbanas"]
    assert alt["urbano_tranvia"]["rutas_urbanas"]


def _item_osm(nombre, display, lat, lon, tipo, clase="place"):
    return {"display_name": display, "lat": str(lat),
            "lon": str(lon), "type": tipo, "category": clase,
            "osm_type": "way", "osm_id": abs(hash(display)) % 99999,
            "address": {"state": "Aragón", "city": "Zaragoza"},
            "name": nombre}


def test_lugares_plaza_espana_primero_la_plaza_no_el_parking(
        monkeypatch):
    parking = _item_osm(
        "Plaza España",
        "Plaza España, Centro, Zaragoza, Aragón, 50001, España",
        41.6523103, -0.880707, "parking", "amenity")
    plaza = _item_osm(
        "Plaza de España",
        "Plaza de España, Centro, Zaragoza, Aragón, 50001, España",
        41.6522319, -0.8810654, "pedestrian", "highway")
    san_juan = _item_osm(
        "Plaza España",
        "Plaza España, San Juan de Mozarrifar, Zaragoza, Aragón, "
        "España",
        41.7175163, -0.8412902, "square")
    san_juan["address"]["suburb"] = "San Juan de Mozarrifar"
    consultas = []

    def falso(params, **_kw):
        consultas.append(params["q"])
        if params["q"].casefold() == "plaza de españa":
            return [plaza]
        if params.get("bounded") == 1:
            return [parking]
        return [san_juan]

    monkeypatch.setattr(b, "_nominatim", falso)
    lugares = b.sugerir_lugares("Plaza España Zaragoza")["lugares"]
    assert "Plaza de España" in consultas
    assert lugares[0]["nombre"] == "Plaza de España"
    assert lugares[0]["tipo_es"] == "plaza"
    assert all(l["tipo"] != "parking" for l in lugares[:1])


def test_es_auxiliar_antes_que_distancia_y_consulta_explicita():
    assert b._es_auxiliar("parking", "Plaza España Zaragoza")
    assert not b._es_auxiliar("parking", "parking Plaza España")
    assert not b._es_auxiliar("square", "Plaza España")


def test_plurales_bizi():
    assert u.texto_bicis(1) == "1 bici"
    assert u.texto_bicis(0) == "0 bicis"
    assert u.texto_bicis(3) == "3 bicis"
    assert u.texto_anclajes(1) == "1 anclaje libre"
    assert u.texto_anclajes(2) == "2 anclajes libres"


def test_web_timeline_bizi_ancho_e_interurbano_oculto():
    assert "rutas_directas" in HTML
    assert "ruta-timeline" in HTML
    assert "Camina hasta " in HTML
    assert '"ancho-completo"' in HTML
    assert "ocultarInterurbano" in HTML
    assert "es_trayecto_urbano_zgz" in HTML
    assert "Otras formas de ir" in HTML
    assert "Paradas cercanas a cada extremo" in HTML


def test_teselas_v4_y_blanco_no_cacheado():
    assert "/teselas/v4/<int:z>/<int:x>/<int:y>.png" in APP_PY
    assert "_tesela_en_blanco" in APP_PY
    assert '"/teselas/v4/{z}/{x}/{y}.png"' in HTML
    assert "teselas/v3/{z}" not in HTML
