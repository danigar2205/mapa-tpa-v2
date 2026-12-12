"""Regresión auditoría 2026-12-12: paradas duplicadas entre concesiones.

«Opel» (T13/T14, 125 m) y «Asín de Broto. Parada Bus» (T01/T02,
235 m) son la misma parada física con coordenadas erróneas en un
dataset; corregidas de forma duradera en correcciones
(renombres_paradas con stop_lat/stop_lon) y en los datasets. La
fusión nombre normalizado + ≤100 m ya las trata como una en
buscador, salidas de grupo y planificador, igual que Huesca
(T01+T02+T03+T04) y Alagón Marquesina (T13+T14).
"""
import unittest

from app import app

OPEL_T13 = "66a0e392-37d9-480a-928c-fca90cd6f7a5"
OPEL_T14 = "69cdb40d-6846-4cc0-a3c1-3effcac29298"
ASIN_T01 = "f339a5e8-8575-44a9-ba68-5f160530f70a"
ASIN_T02 = "1afad254-21fd-4168-a597-61b5374ea04d"


class DuplicadasTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def buscar(self, texto):
        r = self.client.get("/api/v2/paradas",
                            query_string={"q": texto, "limite": 10})
        self.assertEqual(r.status_code, 200)
        return r.get_json()["paradas"]

    def test_buscador_opel_una_sola_parada(self):
        resultados = [p for p in self.buscar("Opel") if p["name"] == "Opel"]
        self.assertEqual(len(resultados), 1)
        self.assertEqual(resultados[0]["concesiones"], ["T13", "T14"])
        self.assertEqual(sorted(resultados[0]["lineas"]),
                         ["T13-09", "T14-03"])

    def test_buscador_asin_una_sola_parada(self):
        resultados = [p for p in self.buscar("Asín de Broto")
                      if p["name"] == "Asín de Broto. Parada Bus"]
        self.assertEqual(len(resultados), 1)
        self.assertEqual(resultados[0]["concesiones"], ["T01", "T02"])

    def test_salidas_grupo_opel_y_asin(self):
        r = self.client.get(
            f"/api/v2/paradas/{OPEL_T13}/salidas"
            "?concesion=T13&fecha=2026-12-14&grupo=1")
        self.assertEqual(r.status_code, 200)
        datos = r.get_json()
        self.assertEqual(datos["concesiones"], ["T13", "T14"])
        self.assertEqual(
            {(s["linea"], s["concesion"]) for s in datos["salidas"]},
            {("T13-09", "T13"), ("T14-03", "T14")})
        r = self.client.get(
            f"/api/v2/paradas/{ASIN_T02}/salidas"
            "?concesion=T02&fecha=2026-12-15&grupo=1")
        self.assertEqual(r.status_code, 200)
        datos = r.get_json()
        self.assertEqual(datos["concesiones"], ["T01", "T02"])
        self.assertEqual(
            {(s["linea"], s["concesion"]) for s in datos["salidas"]},
            {("T01-76", "T01"), ("T02-01", "T02")})

    def test_planificador_misma_parada_fisica(self):
        for origen, destino in ((OPEL_T13, OPEL_T14), (ASIN_T01, ASIN_T02)):
            r = self.client.post("/api/v2/rutas/planificar", json={
                "origen": {"stop_id": origen},
                "destino": {"stop_id": destino},
                "fecha": "2026-12-14",
            })
            self.assertEqual(r.status_code, 200)
            datos = r.get_json()
            self.assertEqual(datos["opciones"], [])
            self.assertEqual(datos["motivo"],
                             "El origen y el destino son la misma parada.")


if __name__ == "__main__":
    unittest.main()
