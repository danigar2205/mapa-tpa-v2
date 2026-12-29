from app import urbanos_zaragoza as u


def test_lineas_publicas_sin_24_ni_internos():
    ids = [l["id"] for l in u._cargar_lineas()]
    assert "24" not in ids
    assert not any("_" in i or i in ("ES1", "TR1", "TUM") for i in ids)
    assert ids[:3] == ["21", "22", "23"]
    assert "Ci3" in ids and "N7" in ids
    assert all(l["destino"] for l in u._cargar_lineas())


def test_poste_filtra_lineas_no_publicas():
    p = u._normalizar_poste({
        "id": "tuzsa-651",
        "title": "(651) P. Echegaray Líneas: 24, Ci3",
        "geometry": {"coordinates": [-0.87, 41.65]}})
    assert p["lineas"] == ["Ci3"]


def test_linea_24_no_valida():
    assert u.payload_linea("24")["disponible"] is False


def test_tiempos_pasobus_sin_estimacion(monkeypatch):
    class R:
        text = "<tr><td colspan=3>Sin estimacion</td></tr>"
        def raise_for_status(self): pass
    monkeypatch.setattr(u.requests, "get", lambda *a, **k: R())
    assert u._tiempos_pasobus("14") == []


def test_tiempos_pasobus_parsea_y_filtra(monkeypatch):
    html = """<table>
    <tr class="titDigital"><td>Línea</td><td>Destino</td><td>Tiempo</td></tr>
    <tr class="digital"><td>53</td><td>Miralbueno</td><td>4 min</td></tr>
    <tr class="digital"><td>53</td><td>Miralbueno</td><td>12 min</td></tr>
    <tr class="digital"><td>24</td><td>Inventada</td><td>2 min</td></tr>
    </table>"""
    class R:
        text = html
        def raise_for_status(self): pass
    monkeypatch.setattr(u.requests, "get", lambda *a, **k: R())
    d = u._tiempos_pasobus("14")
    assert d == [{"linea": "53", "destino": "Miralbueno",
                  "primero": 4, "segundo": 12}]


def test_tranvia_tiempos_destinos():
    from app.urbanos_zaragoza import _tiempos_tranvia
    t = _tiempos_tranvia([
        {"linea": "L1", "destino": "AVENIDA ACADEMIA", "minutos": 4},
        {"linea": "L1", "destino": "AVENIDA ACADEMIA", "minutos": 10}])
    assert t == [{"linea": "L1", "destino": "Avenida Academia",
                  "primero": 4, "minutos": 4, "segundo": 10}]
    assert _tiempos_tranvia(None) == []


def test_tranvia_payload_minutos_con_todos_los_nombres(monkeypatch):
    # Captura de Daniel 2026-12-29 18:49: «sin minutos» en la app
    # con dato de las 18:48. El servidor sí traía minutos (48/50
    # paradas), pero solo como tiempos[].primero/segundo, sin
    # linea ni minutos ni alias destinos.
    monkeypatch.setattr(u, "_get", lambda *a, **k: {"result": [{
        "id": "1301", "title": "PLAZA ESPANA",
        "geometry": {"coordinates": [-0.88, 41.65]},
        "destinos": [
            {"linea": "L1", "destino": "MAGO DE OZ", "minutos": 2},
            {"linea": "L1", "destino": "MAGO DE OZ", "minutos": 7}],
        "mensajes": []}]})
    u._cache.clear()
    d = u.payload_tranvia()
    parada = d["paradas"][0]
    esperado = [{"linea": "L1", "destino": "Mago De Oz",
                 "primero": 2, "minutos": 2, "segundo": 7}]
    assert parada["tiempos"] == esperado
    assert parada["destinos"] == esperado
    assert d["con_tiempos"] is True


def test_tranvia_hora_dato_es_la_de_la_fuente(monkeypatch):
    # 2026-12-29: hora_dato se regeneraba al responder, así que
    # la copia de respaldo (hasta 300 s si la API cae) enseñaba
    # minutos viejos con hora de ahora. Debe ser lastUpdated.
    monkeypatch.setattr(u, "_get", lambda *a, **k: {"result": [{
        "id": "1301", "title": "PLAZA ESPANA",
        "geometry": {"coordinates": [-0.88, 41.65]},
        "lastUpdated": "2020-01-01T08:15:01",
        "destinos": [
            {"linea": "L1", "destino": "MAGO DE OZ", "minutos": 2}],
        "mensajes": []}]})
    u._cache.clear()
    d = u.payload_tranvia()
    assert d["hora_dato"] == "08:15"
    assert d["actualizado"].startswith("2020-01-01T08:15:01")
    assert "último dato" in d["nota"]


def test_tranvia_sin_fuente_error_honesto(monkeypatch):
    def caer(*a, **k):
        raise RuntimeError("api caída")
    monkeypatch.setattr(u, "_get", caer)
    u._cache.clear()
    d = u.payload_tranvia()
    assert d["disponible"] is False
    assert d["paradas"] == []
    assert "Sin dato ahora" in d["mensaje"]


def _item_parada(pid, nombre, lon, lat):
    return {"title": f"Parada {nombre}",
            "description": f"Poste {pid}",
            "about": f"http://www.zaragoza.es/api/recurso/"
                     f"urbanismo-infraestructuras/"
                     f"transporte-urbano/poste/tuzsa-{pid}",
            "geometry": {"type": "Point",
                         "coordinates": [lon, lat]}}


def test_linea_urbana_sentidos_en_orden_de_recorrido():
    # Daniel, 2026-12-30: las paradas de cada línea urbana
    # salían desordenadas, sin sentido. La lista municipal
    # mezcla ida y vuelta; el orden sale del trazado oficial.
    ida = [[-0.90, 41.65], [-0.88, 41.65], [-0.86, 41.65]]
    vuelta = [[-0.86, 41.651], [-0.88, 41.651], [-0.90, 41.651]]
    resultados = [
        {"geometry": {"type": "MultiLineString",
                      "coordinates": [ida]}},
        _item_parada(1, "Inicio ida", -0.90, 41.65),
        _item_parada(2, "Mitad ida", -0.88, 41.65),
        _item_parada(3, "Final ida", -0.86, 41.65),
        {"geometry": {"type": "MultiLineString",
                      "coordinates": [vuelta]}},
        _item_parada(6, "Inicio vuelta", -0.86, 41.651),
        _item_parada(4, "Mitad vuelta", -0.88, 41.651),
        _item_parada(5, "Final vuelta", -0.90, 41.651),
    ]
    sentidos = u._sentidos_linea_urbana(resultados, "21")
    assert [[p["nombre"] for p in s["paradas"]]
            for s in sentidos] == [
        ["Inicio ida", "Mitad ida", "Final ida"],
        ["Inicio vuelta", "Mitad vuelta", "Final vuelta"]]
    assert sentidos[0]["destino"] == "Final ida"
    assert sentidos[1]["destino"] == "Final vuelta"
