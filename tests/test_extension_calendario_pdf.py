"""Extensión de calendario por reglas de los PDF oficiales.

El fin del calendario GTFS cargado (31/12, 02/01 o 03/01) no es la
vigencia de los horarios: los PDF no caducan, definen días de
circulación. La extensión llega al 18/06/2027 (fin de curso); el
verano queda fuera.
"""
import base64
import gzip
import json
from datetime import date
from pathlib import Path

from scripts.extender_calendario_pdf import (
    HORIZONTE, es_lectivo, fechas_ideales)

DATA = Path(__file__).resolve().parent.parent / "data"


def _horario(codigo):
    nombre = f"gtfs_{codigo.lower()}_timetable.json.gz.b64"
    return json.loads(gzip.decompress(
        base64.b64decode((DATA / nombre).read_text(encoding="utf-8"))))


def test_vigencia_extendida_en_las_15_concesiones():
    for numero in range(1, 16):
        horario = _horario(f"T{numero:02d}")
        fines = [e["date"] for e in horario["exceptions"]]
        assert max(fines) == HORIZONTE.strftime("%Y%m%d")
        assert any(sid.startswith("pdf-") for sid in horario["services"])


def test_df_es_domingos_y_festivos_autonomicos():
    fechas = fechas_ideales("T01", ["DF"], None, False,
                            date(2027, 1, 4), date(2027, 1, 31))
    assert date(2027, 1, 6) in fechas       # Reyes, festivo
    assert date(2027, 1, 10) in fechas      # domingo
    assert date(2027, 1, 29) not in fechas  # San Valero es local


def test_laborable_no_circula_en_festivo():
    fechas = fechas_ideales("T01", ["L", "M", "X", "J", "V"], None,
                            False, date(2027, 1, 4), date(2027, 1, 31))
    assert date(2027, 1, 6) not in fechas
    assert date(2027, 1, 7) in fechas


def test_lectivo_navidad_semana_santa_y_provincial():
    assert not es_lectivo("T04", date(2027, 1, 4))   # Navidad
    assert es_lectivo("T04", date(2027, 1, 7))       # vuelta a clase
    assert not es_lectivo("T07", date(2027, 3, 29))  # Semana Santa
    assert not es_lectivo("T07", date(2027, 2, 18))  # Teruel
    assert es_lectivo("T15", date(2027, 2, 18))      # Zaragoza no
    assert not es_lectivo("T15", date(2027, 5, 3))   # Zaragoza


def test_variante_no_lectiva_de_viernes_existe():
    # En la ventana cargada no hubo viernes no lectivo no festivo;
    # el 02/04/2027 (Semana Santa) la variante no lectiva debe salir
    # y la lectiva no.
    dias = ["L", "M", "X", "J", "V"]
    no_lectivas = fechas_ideales("T04", dias, False, False,
                                 date(2027, 3, 22), date(2027, 4, 9))
    lectivas = fechas_ideales("T04", dias, True, False,
                              date(2027, 3, 22), date(2027, 4, 9))
    assert date(2027, 4, 2) in no_lectivas
    assert date(2027, 4, 2) not in lectivas
    assert date(2027, 4, 5) in lectivas
