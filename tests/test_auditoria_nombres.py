"""Regresión auditoría 2026-12-12 grupo 15: nombres sucios seguros.

Solo renombres inequívocos, registrados en correcciones
(renombres_paradas / paradas_nuevas) y aplicados a los datasets T01:
«Loarre (vuelt)» truncado, «(vulelta)» errata, «N-33» por N-330 y
«Sabiñanigo» sin tilde. Otros nombres dudosos (Bujaraloz
«(original)», La Muela R.2) no se inventan: quedan para Daniel.
"""
import json
import unittest
from pathlib import Path

from app import state

RAIZ = Path(__file__).resolve().parent.parent
ESPERADOS = {
    "Loarre (vuelta)",
    "Linás de Broto. Marquesina N-260 (vuelta)",
    "Villanúa. Marquesina Ctra. Nacional N-330 (vuelta)",
    "Sabiñánigo. Avenida del Ejército, 35",
}
PROHIBIDOS = ("(vuelt)", "(vulelta)", "N-33 (vuelta)",
              "Sabiñanigo. Avenida del Ejército")


class NombresSuciosTests(unittest.TestCase):
    def test_dataset_t01_sin_nombres_sucios(self):
        ds = state.obtener_dataset_gtfs("T01")
        nombres = set()
        for lista in ds.get("map", {}).get("stops", {}).values():
            for parada in lista:
                nombres.add(parada["name"])
        self.assertTrue(ESPERADOS.issubset(nombres), ESPERADOS - nombres)
        for nombre in nombres:
            for prohibido in PROHIBIDOS:
                self.assertNotIn(prohibido, nombre)

    def test_renombres_registrados_en_correcciones(self):
        correcciones = json.loads(
            (RAIZ / "data" / "correcciones_gtfs.json").read_text(
                encoding="utf-8"))
        renombrados = {r["nombre"]
                       for r in correcciones.get("renombres_paradas") or []}
        self.assertTrue(
            {"Loarre (vuelta)",
             "Linás de Broto. Marquesina N-260 (vuelta)",
             "Villanúa. Marquesina Ctra. Nacional N-330 (vuelta)"
             }.issubset(renombrados))
        nuevas = {p["stop_id"]: p["stop_name"]
                  for p in correcciones.get("paradas_nuevas") or []}
        self.assertEqual(nuevas["corr-t01-av-ejercito"],
                         "Sabiñánigo. Avenida del Ejército, 35")


if __name__ == "__main__":
    unittest.main()
