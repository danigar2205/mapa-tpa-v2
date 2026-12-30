from app.tarjeta_panel import _LINEAS_POR_CODIGO, _resolver_lineas


def test_correspondencias_tarjeta_verificadas():
    assert _LINEAS_POR_CODIGO[0] == "T05"
    assert _LINEAS_POR_CODIGO[150] == "211"
    assert _LINEAS_POR_CODIGO[176] == "613"


def test_panel_resuelve_codigos_0_y_150_en_escaneos_viejos():
    escaneos = [{
        "movimientos": [
            {"codigo": 0, "linea": ""},
            {"codigo": 150, "linea": "no identificada"},
            {"codigo": 176, "linea": ""},
        ]
    }]

    resueltos = _resolver_lineas(escaneos)

    assert [m["linea"] for m in resueltos[0]["movimientos"]] == [
        "T05", "211", "613"]
