from pathlib import Path

from app import urbanos_zaragoza as urbanos


def test_qr_poster_873_resuelve_tiempos_de_su_parada(monkeypatch):
    # QR fotografiado por Daniel:
    # http://zaragoza.avanzagrupo.com/
    # frm_esquemaparadatime.php?poste=873
    monkeypatch.setattr(
        urbanos, "_tiempos_pasobus",
        lambda numero: [{
            "linea": "43", "destino": "Actur-Rey Fernando",
            "primero": 7, "segundo": 19,
        }] if numero == "873" else [])
    monkeypatch.setattr(urbanos, "_lineas_catalogo_municipal", lambda numero: [])
    urbanos._cache.clear()

    payload = urbanos.payload_tiempos("tuzsa-873")

    assert payload["disponible"] is True
    assert payload["poste"] == "tuzsa-873"
    assert payload["destinos"][0]["linea"] == "43"
    assert payload["destinos"][0]["primero"] == 7


def test_app_acepta_qr_oficial_y_abre_poste_directo():
    raiz = Path(__file__).resolve().parents[2] / "aramobi"
    parser = (raiz / "app/src/main/java/es/aramobi/app" /
              "QrParada.kt").read_text(encoding="utf-8")
    manifest = (raiz / "app/src/main/AndroidManifest.xml").read_text(
        encoding="utf-8")
    main = (raiz / "app/src/main/java/es/aramobi/app" /
            "MainActivity.kt").read_text(encoding="utf-8")

    assert "zaragoza.avanzagrupo.com" in parser
    assert "frm_esquemaparadatime.php" in parser
    assert 'android:host="zaragoza.avanzagrupo.com"' in manifest
    assert ".QrEscanerActivity" in manifest
    assert "Escanear QR de la parada" in main
    assert "pantallaPosteUrbano(id, nombre, numero, lineas)" in main
