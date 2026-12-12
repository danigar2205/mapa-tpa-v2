"""Regresión auditoría 2026-12-12 grupo 2: agregación de grupo en
/api/v2/paradas/<id>/salidas?grupo=1.

La parada física de Fraga mezcla T04 (sin servicio el fin de semana,
próximo lunes 14) y T05 (con servicio sábado y domingo 13). El grupo
debe decir «terminado hoy» el sábado por la noche y dar como próxima
fecha el domingo 13 (la menor), no el lunes 14 de la primera
concesión que respondiera.
"""
import unittest
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app import app

ZONA = ZoneInfo("Europe/Madrid")
FRAGA_T04 = "8ff8b5a8-160a-4dc5-aec1-7d72048fed14"


def _congelar(fija):
    class _Reloj(datetime):
        @classmethod
        def now(cls, tz=None):
            return fija

    return patch.multiple(
        "app.api.v2", datetime=_Reloj), patch(
        "app.api.paradas.datetime", _Reloj)


class GrupoFragaTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def get(self, url, fija):
        parche_v2, parche_paradas = _congelar(fija)
        with parche_v2, parche_paradas:
            return self.client.get(url)

    def test_sabado_noche_terminado_hoy_y_proxima_el_domingo(self):
        r = self.get(
            f"/api/v2/paradas/{FRAGA_T04}/salidas"
            "?concesion=T04&fecha=2026-12-12&grupo=1",
            datetime(2026, 12, 12, 22, 18, tzinfo=ZONA))
        self.assertEqual(r.status_code, 200)
        datos = r.get_json()
        self.assertEqual(datos["salidas"], [])
        self.assertEqual(datos["estado_servicio"], "terminado_hoy")
        self.assertTrue(datos["terminado_hoy"])
        self.assertEqual(datos["proxima_fecha_servicio"], "2026-12-13")
        self.assertEqual(datos["proxima_fecha_disponible"], "2026-12-13")
        self.assertIsNotNone(datos["proxima_salida"])
        self.assertEqual(datos["proxima_salida"]["fecha"], "2026-12-13")
        self.assertEqual(datos["proxima_salida"]["concesion"], "T05")
        self.assertNotIn("GTFS", datos["mensaje"] or "")

    def test_lunes_con_salidas_identidad_por_concesion(self):
        r = self.get(
            f"/api/v2/paradas/{FRAGA_T04}/salidas"
            "?concesion=T04&fecha=2026-12-14&grupo=1",
            datetime(2026, 12, 12, 22, 18, tzinfo=ZONA))
        self.assertEqual(r.status_code, 200)
        datos = r.get_json()
        self.assertEqual(datos["estado_servicio"], "con_salidas")
        por_hora = {(s["hora"], s["linea"]): s for s in datos["salidas"]}
        self.assertEqual(por_hora[("07:30", "T05-01")]["concesion"], "T05")
        self.assertEqual(por_hora[("08:00", "T04-01")]["concesion"], "T04")
        for salida in datos["salidas"]:
            self.assertEqual(salida["fecha"], "2026-12-14")
            self.assertTrue(salida["enlace_linea"].startswith(
                f"/linea/{salida['concesion']}/{salida['linea']}?"))


if __name__ == "__main__":
    unittest.main()
