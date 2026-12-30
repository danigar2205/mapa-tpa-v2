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
    assert d == [{"linea": "53", "color": "#DC0F66",
                  "destino": "Miralbueno",
                  "primero": 4, "minutos": 4, "segundo": 12}]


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
    # Sin API: catálogo guardado de paradas, sin minutos inventados.
    assert d["disponible"] is True
    assert len(d["paradas"]) == 50
    assert d["con_tiempos"] is False
    assert "sin minutos" in d["nota"]


def test_todas_las_lineas_urbanas_con_sentidos_en_orden():
    # Daniel, 2026-12-30: solo la 53 salía bien; el resto
    # desordenado. La API municipal de línea es de 2013 y
    # mezcla sentidos y líneas (la 35 traía la 36). El orden
    # sale del GTFS oficial de Avanza (urbanos_orden.py).
    for linea in u._cargar_lineas():
        d = u.payload_linea(linea["id"])
        assert d["disponible"], linea["id"]
        assert d["sentidos"], linea["id"]
        for sentido in d["sentidos"]:
            assert len(sentido["paradas"]) >= 4, linea["id"]
            assert sentido["destino"], linea["id"]
            numeros = [p["numero"] for p in sentido["paradas"]]
            # Sin repetidas salvo terminal de vuelta completa.
            assert len(set(numeros)) >= len(numeros) - 1, linea["id"]


def test_orden_conocido_lineas_que_estaban_mal():
    def nombres(linea, destino):
        d = u.payload_linea(linea)
        s = next(x for x in d["sentidos"]
                 if x["destino"] == destino)
        return [p["nombre"] for p in s["paradas"]]
    # 22: Vicente Blanco es terminal, no mitad de recorrido.
    assert nombres("22", "Las Fuentes")[0].startswith(
        "Vicente Blanco")
    assert nombres("22", "Las Fuentes")[-1].startswith(
        "Rodrigo Rebolledo")
    assert nombres("22", "Bombarda")[0].startswith(
        "Rodrigo Rebolledo")
    # 35 hacia Seminario: La Fragua -> Sainz de Varanda,
    # sin paradas de la 36 (Rodríguez Ayuso, Tulipán).
    seminario = nombres("35", "Seminario")
    assert seminario[0].startswith("La Fragua")
    assert "Sainz De Varanda" in seminario[-1]
    assert not any("Rodriguez Ayuso" in n or "Tulipán" in n
                   for n in seminario)
    # 53 hacia Miralbueno empieza en Carlos V, no en Pilón.
    assert nombres("53", "Miralbueno")[0].startswith(
        "Plaza Emperador")
    # Ci3/Ci4 tienen recorrido aunque la API municipal falle.
    assert len(nombres("Ci3", "Circular 3 · vuelta completa")) == 44
    assert len(nombres("Ci4", "Circular 4 · vuelta completa")) == 43
    # N5/N7 vuelta completa desde Plaza Aragón.
    assert nombres("N5", "Plaza Aragón · vuelta completa")[0] \
        .startswith("Plaza Aragón")
    assert nombres("N7", "Plaza Aragón · vuelta completa")[-1] \
        .startswith("Plaza Aragón")


def test_poste_186_todas_las_lineas_no_solo_la_de_entrada(monkeypatch):
    # Captura Daniel 2026-12-30: Av. de Navarra 71 enseñaba solo
    # la 51 arriba porque se entró desde su recorrido, aunque
    # también paran 36, 42 y 52.
    monkeypatch.setattr(u, "_tiempos_pasobus", lambda numero: [
        {"linea": "36", "destino": "PICARRAL", "primero": 0, "segundo": 0},
        {"linea": "51", "destino": "PABELLÓN PRÍNCIPE FELIPE",
         "primero": 0, "segundo": 12},
        {"linea": "42", "destino": "ACTUR-REY FERNANDO",
         "primero": 0, "segundo": 3},
        {"linea": "52", "destino": "PUERTA DEL CARMEN",
         "primero": 7, "segundo": 18},
    ])
    monkeypatch.setattr(u, "_lineas_catalogo_municipal",
                        lambda numero: [])
    u._cache.clear()
    d = u.payload_tiempos("tuzsa-186")
    assert d["nombre"] == "Av. De Navarra N.º 71"
    assert d["lineas"] == ["36", "42", "51", "52"]
    # Ordenados por llegada: 36/42/51 en parada (catálogo) y 52.
    assert [x["linea"] for x in d["destinos"]] == ["36", "42", "51", "52"]
    assert [x["segundo"] for x in d["destinos"]] == [0, 3, 12, 18]
    assert all(x["minutos"] == x["primero"] for x in d["destinos"])


def test_poste_multilinea_union_orden_y_catalogo_municipal():
    # Auditoría red 2026-12-30: 559 postes con varias líneas.
    # El patrón principal y el catálogo municipal no coinciden en
    # todos; la ficha debe unirlos para no ocultar líneas reales.
    u._cache["postes"] = (9999999999, [{
        "numero": "679", "nombre": "P. María Agustín N.º 67",
        "lineas": ["21", "23", "31", "32", "33", "34", "51", "52"]}])
    try:
        assert u.lineas_de_poste("679") == [
            "21", "23", "31", "32", "33", "34", "51", "52"]
    finally:
        u._cache.clear()


def test_poste_3036_33_ahora_y_n3_sin_estimacion(monkeypatch):
    # Capturas Daniel 2026-12-30 17:28: cabecera 6 líneas, la 33
    # sin tiempo visible y N3 ausente de la lista.
    monkeypatch.setattr(u, "_tiempos_pasobus", lambda numero: [
        {"linea": "51", "destino": "ESTACION DELICIAS",
         "primero": 7, "segundo": 18},
        {"linea": "33", "color": "#C5CD01",
        "destino": "DELICIAS",
         "primero": 0, "segundo": 4},
        {"linea": "52", "destino": "MIRALBUENO",
         "primero": 2, "segundo": 10},
        {"linea": "32", "destino": "BOMBARDA",
         "primero": 3, "segundo": 11},
        {"linea": "21", "destino": "MIRALBUENO",
         "primero": 7, "segundo": 11},
    ])
    monkeypatch.setattr(u, "_lineas_catalogo_municipal",
                        lambda numero: ["21", "32", "33", "51", "52", "N3"])
    u._cache.clear()
    d = u.payload_tiempos("tuzsa-3036")
    assert d["lineas"] == ["21", "32", "33", "51", "52", "N3"]
    assert [x["linea"] for x in d["destinos"]] == [
        "33", "52", "32", "21", "51", "N3"]
    assert d["destinos"][0]["primero"] == 0
    assert d["destinos"][0]["minutos"] == 0
    assert d["destinos"][-1]["sin_estimacion"] is True
    assert d["destinos"][-1]["primero"] is None


def test_pasobus_promueve_minuto_real_y_ordena(monkeypatch):
    html = """<table>
    <tr><td>33</td><td>DELICIAS</td><td>Sin estimación</td></tr>
    <tr><td>33</td><td>DELICIAS</td><td>12 min</td></tr>
    <tr><td>33</td><td>DELICIAS</td><td>4 min</td></tr>
    </table>"""
    class R:
        text = html
        def raise_for_status(self): pass
    monkeypatch.setattr(u.requests, "get", lambda *a, **k: R())
    assert u._tiempos_pasobus("3036") == [{
        "linea": "33", "color": "#C5CD01",
        "destino": "DELICIAS",
        "primero": 4, "minutos": 4, "segundo": 12}]


def test_ficha_poste_chapas_y_ahora_ancho_fijo():
    # Capturas 3036: margen() imponía MATCH_PARENT a la segunda
    # chapa (32/N3 estiradas, 33/51 fuera) y AHORA se colapsaba.
    from pathlib import Path
    raiz = Path(__file__).resolve().parents[2]
    main = (raiz / "aramobi/app/src/main/java/es/aramobi/app" /
            "MainActivity.kt").read_text(encoding="utf-8")
    web = (raiz / "mapa-tpa-v2/templates/index.html").read_text(
        encoding="utf-8")
    assert "dp(64), dp(42)" in main
    assert "chapa.margen" not in main
    assert "dp(96)" in main and "dp(88), dp(40)" in main
    assert "lineasConfirmadas" in main
    assert "flex:0 0 64px" in web
    assert "flex:0 0 96px" in web


def test_colores_oficiales_y_c1_c4_cortas_no_circulares():
    # Daniel, 2026-12-30: color por línea del sistema de 2019;
    # C1/C4 son cortas, las circulares son Ci1-Ci4.
    lineas = {l["id"]: l for l in u._cargar_lineas()}
    assert len(lineas) == 44
    assert set(u.COLORES_LINEAS_URBANAS) == set(lineas)
    assert all(l["color"] == u.COLORES_LINEAS_URBANAS[l["id"]]
               for l in lineas.values())
    assert lineas["32"]["color"] == "#E6659F"
    assert lineas["33"]["color"] == "#C5CD01"
    assert lineas["34"]["color"] == "#7A1142"
    assert lineas["52"]["color"] == "#0F6255"
    assert lineas["C1"]["grupo"] == "Cortas"
    assert lineas["C4"]["grupo"] == "Cortas"
    assert [lineas[c]["grupo"] for c in ("Ci1", "Ci2", "Ci3", "Ci4")] == ["Circulares"] * 4
    assert u.payload_linea("C1")["grupo"] == "Cortas"
    assert u.payload_linea("C4")["color"] == "#8B4896"


def test_expedicion_urbana_hora_estimada_por_parada():
    d = u.payload_expedicion_urbana("33", "Delicias", "3036", "0")
    assert d["disponible"] is True
    assert d["destino"] == "Delicias"
    assert len(d["paradas"]) == 26
    tocada = [p for p in d["paradas"] if p["es_poste_tocado"]]
    assert len(tocada) == 1 and tocada[0]["numero"] == "3036"
    assert tocada[0]["hora_estimada"] == d["hora_dato"]
    assert all(p["hora_estimada"] for p in d["paradas"])
    assert "No es el horario oficial vigente" in d["nota"]


def test_expedicion_urbana_sin_minutos_no_inventa_hora():
    d = u.payload_expedicion_urbana("51", "Estacion Delicias", "3036", "")
    assert d["disponible"] is True
    assert d["con_horas_estimadas"] is False
    assert all(p["hora_estimada"] is None for p in d["paradas"])
    assert d["paradas"][-1]["minutos_desde_salida"] > 0


def test_expedicion_urbana_todas_las_lineas_tienen_patron():
    from app.urbanos_orden import ORDEN
    from app.urbanos_horarios import DESPLAZAMIENTOS
    assert set(DESPLAZAMIENTOS) == set(ORDEN)
    for linea, sentidos in ORDEN.items():
        assert len(DESPLAZAMIENTOS[linea]) == len(sentidos)
        for sentido, desplazamientos in zip(sentidos, DESPLAZAMIENTOS[linea]):
            assert len(desplazamientos) == len(sentido["postes"])
            assert desplazamientos == sorted(desplazamientos)


def test_pasobus_ci_mayusculas_y_43_sin_destino_no_duplica(monkeypatch):
    # Captura Daniel 2026-12-30 19:01, María Zambrano: la 43
    # salía dos veces (Juslibol 10 min y «Sin estimación») y la
    # Ci2 sin destino. Pasobus escribe CI2 y añade una fila 43
    # con destino vacío y «Sin estimacion».
    html = """<table>
    <tr><td>CI2</td><td>ESTACION DELICIAS</td><td>4 minutos.</td></tr>
    <tr><td>CI2</td><td>ESTACION DELICIAS</td><td>10 minutos.</td></tr>
    <tr><td>50</td><td>SAN GREGORIO</td><td>8 minutos.</td></tr>
    <tr><td>43</td><td>JUSLIBOL</td><td>10 minutos.</td></tr>
    <tr><td>43</td><td></td><td>Sin estimacion.</td></tr>
    </table>"""
    class R:
        text = html
        def raise_for_status(self): pass
    monkeypatch.setattr(u.requests, "get", lambda *a, **k: R())
    d = u._tiempos_pasobus("561")
    assert [(x["linea"], x["destino"], x["primero"]) for x in d] == [
        ("Ci2", "ESTACION DELICIAS", 4),
        ("50", "SAN GREGORIO", 8),
        ("43", "JUSLIBOL", 10),
        ("43", "", None)]


def test_poste_561_sin_duplicado_43_ni_destino_sin_estimacion(monkeypatch):
    monkeypatch.setattr(u, "_tiempos_pasobus", lambda numero: [
        {"linea": "CI2", "destino": "ESTACION DELICIAS",
         "primero": 4, "segundo": 10},
        {"linea": "50", "destino": "SAN GREGORIO",
         "primero": 8, "segundo": 40},
        {"linea": "43", "destino": "JUSLIBOL",
         "primero": 10, "segundo": None},
        {"linea": "43", "destino": "",
         "primero": None, "segundo": None},
    ])
    monkeypatch.setattr(u, "_lineas_catalogo_municipal",
                        lambda numero: ["43", "50", "Ci2", "N2"])
    u._cache.clear()
    d = u.payload_tiempos("tuzsa-561")
    assert [x["linea"] for x in d["destinos"]] == [
        "Ci2", "50", "43", "N2"]
    assert d["destinos"][0]["destino"] == "ESTACION DELICIAS"
    assert d["destinos"][2]["primero"] == 10
    # N2 sin estimación lleva su destino real, no el hueco.
    assert d["destinos"][3]["destino"] == "Parque Goya"
    assert d["destinos"][3]["sin_estimacion"] is True
    assert all(x["destino"] for x in d["destinos"])


def test_auditoria_red_destino_sin_estimacion_siempre_real():
    # Toda línea en todo poste tiene destino real para la fila
    # sin estimación: nunca vacío ni «Sin estimación».
    from app.urbanos_orden import ORDEN
    postes = {}
    for linea, sentidos in ORDEN.items():
        for sentido in sentidos:
            for poste in sentido["postes"]:
                postes.setdefault(poste, set()).add(linea)
    assert len(postes) >= 900
    for poste, lineas in postes.items():
        for linea in lineas:
            destino = u._destino_de_linea_en_poste(linea, poste)
            assert destino, (linea, poste)
            assert "sin estimaci" not in destino.lower()
    # Y el código en mayúsculas de pasobus normaliza siempre.
    for linea in ORDEN:
        assert u._linea_publica(linea.upper()) == linea
