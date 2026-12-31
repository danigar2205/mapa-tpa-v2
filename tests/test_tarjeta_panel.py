from app.tarjeta_panel import _LINEAS_POR_CODIGO, _resolver_lineas


def test_correspondencias_tarjeta_verificadas():
    assert _LINEAS_POR_CODIGO[0] == "T05"
    assert _LINEAS_POR_CODIGO[150] == "211"
    assert _LINEAS_POR_CODIGO[160] == "T12"
    assert _LINEAS_POR_CODIGO[165] == "312"
    assert _LINEAS_POR_CODIGO[176] == "613"
    assert _LINEAS_POR_CODIGO[253] == "604F"


def test_panel_resuelve_codigos_verificados_en_escaneos_viejos():
    escaneos = [{
        "movimientos": [
            {"codigo": 0, "linea": ""},
            {"codigo": 150, "linea": "no identificada"},
            {"codigo": 160, "linea": ""},
            {"codigo": 165, "linea": "no identificada"},
            {"codigo": 176, "linea": ""},
            {"codigo": 253, "linea": "no identificada"},
        ]
    }]

    resueltos = _resolver_lineas(escaneos)

    assert [m["linea"] for m in resueltos[0]["movimientos"]] == [
        "T05", "211", "T12", "312", "613", "604F"]
