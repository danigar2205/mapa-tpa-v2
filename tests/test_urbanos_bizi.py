from app import urbanos_zaragoza as u


def test_minutos_sin_inventar():
    assert u._minutos("5") == 5
    assert u._minutos("sin estimación") is None
    assert u._minutos(None) is None


def test_poste_titulo_lineas():
    p = u._normalizar_poste({
        "id": "tuzsa-688",
        "title": "(688) P. Reyes De Aragón N.º 24 Líneas: 58",
        "geometry": {"coordinates": [-0.9, 41.6]}})
    assert p["numero"] == "688" and p["lineas"] == ["58"]
    assert p["con_tiempos"] is True


def test_tiempos_fallo_honesto(monkeypatch):
    monkeypatch.setattr(u, "_get", lambda *a, **k: (_ for _ in ()).throw(RuntimeError()))
    # También la primera fuente (pasobus): sin esto el test salía a
    # la red real y pasaba/fallaba según respondiera el poste.
    monkeypatch.setattr(
        u, "_tiempos_pasobus",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError()))
    monkeypatch.setattr(u, "_lineas_catalogo_municipal", lambda numero: [])
    u._cache.clear()
    r = u.payload_tiempos("tuzsa-688")
    assert r["disponible"] is False and "Sin dato ahora" in r["mensaje"]
