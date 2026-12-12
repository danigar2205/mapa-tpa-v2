"""Caza de errores datos/API tras publicar las 15 concesiones.

Regresiones de los arreglos de esta auditoría:

- Circulares T15-50/T11-58: el recorrido incluye el final (vuelve
  al origen) y el destino del sentido es la última parada real.
- Paradas repetidas no consecutivas (Mora de Rubielos en la T09-02):
  cada pasada en su sitio con su hora, también en salidas de parada.
- Sin duplicados exactos en salidas (Almonacid de la Cuba, T12-51).
- Paradas a la demanda sin hora impresa (T09-22 Alhambras/Olmos,
  T09-03 Valdelinares): aparecen en recorrido, mapa/buscador y
  salidas como a la demanda sin hora publicada, con teléfono, sin
  inventar una hora. El importador conserva los pasos con hora null.
- Planificador: pasar por una parada a la demanda intermedia no
  marca el tramo a la demanda (Concud en la T11-01); subir o bajar
  en ella sí. La demanda por sentido se respeta (Parzán, T02-22).
- Selector de expedición: si la elegida no circula en un sentido,
  el otro sentido conserva la fecha pedida.
"""
import unittest

from app import app
from scripts.importar_gtfs import aplicar_correcciones_gtfs

ALHAMBRAS = "4c5b00bc-1ff9-4b0a-b51b-9bb9e56d8918"
OLMOS = "7615503f-7930-49aa-9037-18c3e7a48616"
VALDELINARES = "04e3b811-7d0c-4161-bc84-808e4135b150"


class DatosApiTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def recorrido(self, concesion, linea, fecha, **extra):
        consulta = {"fecha": fecha}
        consulta.update(extra)
        respuesta = self.client.get(
            f"/api/v2/lineas/{concesion}/{linea}/recorrido",
            query_string=consulta)
        self.assertEqual(respuesta.status_code, 200)
        return respuesta.get_json()

    def buscar(self, texto):
        respuesta = self.client.get(
            "/api/v2/paradas",
            query_string={"q": texto, "limite": 30})
        self.assertEqual(respuesta.status_code, 200)
        return respuesta.get_json()["paradas"]

    def salidas(self, stop_id, concesion, fecha):
        respuesta = self.client.get(
            f"/api/v2/paradas/{stop_id}/salidas",
            query_string={"concesion": concesion, "fecha": fecha})
        self.assertEqual(respuesta.status_code, 200)
        return respuesta.get_json()

    def planificar(self, origen, destino, fecha="2026-12-14", **extra):
        cuerpo = {"origen": {"stop_id": origen["stop_id"]},
                  "destino": {"stop_id": destino["stop_id"]},
                  "fecha": fecha}
        cuerpo.update(extra)
        respuesta = self.client.post("/api/v2/rutas/planificar",
                                     json=cuerpo)
        self.assertEqual(respuesta.status_code, 200)
        return respuesta.get_json()

    # -- Circulares -------------------------------------------------
    def test_circular_t15_50_recorrido_completo(self):
        datos = self.recorrido("T15", "T15-50", "2026-12-14")
        for sentido in datos["sentidos"]:
            paradas = sentido["paradas"]
            self.assertEqual(paradas[0]["id"], paradas[-1]["id"])
            self.assertEqual(sentido["destino"], paradas[-1]["name"])
            self.assertIsNotNone(paradas[-1]["hora_paso"])
            self.assertNotEqual(paradas[0]["id"], paradas[1]["id"])
        ida = datos["sentidos"][0]["paradas"]
        self.assertEqual((ida[0]["hora_paso"], ida[-1]["hora_paso"]),
                         ("12:00", "13:00"))

    def test_circular_t11_58_recorrido_completo(self):
        datos = self.recorrido("T11", "T11-58", "2026-12-15")
        sentido = datos["sentidos"][0]
        paradas = sentido["paradas"]
        self.assertEqual(paradas[0]["name"], "Daroca.")
        self.assertEqual(paradas[-1]["name"], "Daroca.")
        self.assertEqual(sentido["destino"], "Daroca.")
        self.assertEqual(paradas[-1]["hora_paso"], "07:53")
        self.assertEqual(paradas[-2]["name"],
                         "Retascón. Carretera N-330 P.K. 420+400")

    # -- Paradas repetidas y salidas --------------------------------
    def test_mora_repetida_en_recorrido_con_su_hora(self):
        datos = self.recorrido("T09", "T09-02", "2026-12-14")
        ida = [(p["name"], p["hora_paso"])
               for p in datos["sentidos"][0]["paradas"]]
        mora = [hora for nombre, hora in ida
                if nombre == "Mora de Rubielos"]
        self.assertEqual(mora, ["06:55", "07:19"])
        indice = ida.index(("Mora de Rubielos", "06:55"))
        self.assertEqual(ida[indice + 1][0], "Valbona")
        vuelta = [(p["name"], p["hora_paso"])
                  for p in datos["sentidos"][1]["paradas"]]
        self.assertEqual(
            [hora for nombre, hora in vuelta
             if nombre == "Mora de Rubielos"],
            ["15:11", "15:38"])

    def test_salidas_mora_segunda_pasada(self):
        mora = [p for p in self.buscar("Mora de Rubielos")
                if p["name"] == "Mora de Rubielos"][0]
        datos = self.salidas(mora["stop_id"], "T09", "2026-12-14")
        t09_02 = [(s["hora"], s["destino"]) for s in datos["salidas"]
                  if s["linea"] == "T09-02"]
        self.assertEqual(t09_02, [("06:55", "Teruel"),
                                  ("07:19", "Teruel"),
                                  ("15:11", "Gúdar"),
                                  ("15:38", "Gúdar")])

    def test_salidas_sin_duplicados_exactos_almonacid(self):
        almonacid = [p for p in self.buscar("Almonacid de la Cuba")
                     if p["name"] == "Almonacid de la Cuba"][0]
        datos = self.salidas(almonacid["stop_id"], "T12", "2026-12-14")
        claves = [(s["linea"], s["hora"], s["destino"])
                  for s in datos["salidas"]]
        self.assertEqual(len(claves), len(set(claves)))
        self.assertEqual(claves, [("T12-51", "08:00", "Zaragoza"),
                                  ("T12-51", "14:32", "Fuendetodos"),
                                  ("T12-51", "16:25", "Zaragoza"),
                                  ("T12-51", "19:48", "Fuendetodos")])

    # -- Demanda sin hora publicada (T09) ---------------------------
    def test_t09_22_alhambras_olmos_en_recorrido_sin_hora(self):
        datos = self.recorrido("T09", "T09-22", "2026-12-23")
        for sentido in datos["sentidos"]:
            sin_hora = [p for p in sentido["paradas"]
                        if p["id"] in (ALHAMBRAS, OLMOS)]
            self.assertEqual([p["name"] for p in sin_hora],
                             ["Alhambras (Las)",
                              "Olmos de Manzanera (Los)",
                              "Alhambras (Las)"])
            for parada in sin_hora:
                self.assertIsNone(parada["hora_paso"])
                self.assertTrue(parada["a_demanda"])
                self.assertTrue(parada["para_en_expedicion"])
                self.assertEqual(parada["motivo_sin_hora"],
                                 "hora_no_publicada")
            expedicion = sentido["expedicion_mostrada"]
            self.assertEqual(set(expedicion["a_demanda_paradas"]),
                             {ALHAMBRAS, OLMOS})
            self.assertEqual(expedicion["telefono_reserva"],
                             "976 21 93 20")

    def test_t09_03_valdelinares_sin_hora(self):
        datos = self.recorrido("T09", "T09-03", "2026-12-15")
        for sentido in datos["sentidos"]:
            valdelinares = [p for p in sentido["paradas"]
                            if p["id"] == VALDELINARES]
            self.assertEqual(len(valdelinares), 1)
            self.assertIsNone(valdelinares[0]["hora_paso"])
            self.assertTrue(valdelinares[0]["a_demanda"])
            self.assertEqual(valdelinares[0]["motivo_sin_hora"],
                             "hora_no_publicada")

    def test_buscador_encuentra_paradas_sin_hora(self):
        alhambras = self.buscar("Alhambras")
        self.assertEqual([(p["name"], p["lineas"]) for p in alhambras],
                         [("Alhambras (Las)", ["T09-22"])])
        olmos = self.buscar("Olmos de Manzanera")
        self.assertEqual(olmos[0]["name"], "Olmos de Manzanera (Los)")
        self.assertEqual(olmos[0]["lineas"], ["T09-22"])
        valdelinares = self.buscar("Valdelinares")
        self.assertIn("T09-03", valdelinares[0]["lineas"])

    def test_salidas_alhambras_sin_hora_publicada(self):
        datos = self.salidas(ALHAMBRAS, "T09", "2026-12-23")
        self.assertEqual(datos["estado_servicio"], "sin_hora_publicada")
        self.assertTrue(datos["servicio_en_fecha"])
        self.assertEqual(datos["salidas"], [])
        self.assertIn("976 21 93 20", datos["mensaje"])
        self.assertEqual(
            {(s["linea"], s["destino"], s["telefono_reserva"])
             for s in datos["sin_hora_publicada"]},
            {("T09-22", "Teruel", "976 21 93 20"),
             ("T09-22", "Arcos de las Salinas", "976 21 93 20")})
        # Miércoles lectivo: no circula, y la próxima fecha es el
        # miércoles no lectivo.
        lectivo = self.salidas(ALHAMBRAS, "T09", "2026-12-16")
        self.assertEqual(lectivo["estado_servicio"],
                         "sin_servicio_en_fecha")
        self.assertEqual(lectivo["proxima_fecha_servicio"],
                         "2026-12-23")

    def test_salidas_valdelinares_mezcla_con_y_sin_hora(self):
        datos = self.salidas(VALDELINARES, "T09", "2026-12-15")
        self.assertEqual(datos["estado_servicio"], "con_salidas")
        self.assertTrue(datos["salidas"])
        self.assertEqual(
            [(s["linea"], s["destino"], s["telefono_reserva"])
             for s in datos["sin_hora_publicada"]],
            [("T09-03", "Sarrión", "976 21 93 20")])

    def test_importador_conserva_pasos_sin_hora(self):
        correcciones = {
            "paradas_nuevas": [{
                "stop_id": "parada-recuperada",
                "stop_name": "Recuperada",
                "stop_lat": 40.0,
                "stop_lon": -1.0,
                "concesion": "T09",
            }],
            "horarios": {"T09": {"T09-99": {
                "long_name": "Ejemplo",
                "viajes": [{
                    "direccion": 0,
                    "dias": ["L", "M", "X", "J", "V"],
                    "paradas": [
                        {"stop_id": "parada-1", "hora": "08:00"},
                        {"stop_id": "parada-recuperada", "hora": None},
                        {"stop_id": "parada-2", "hora": "08:30"},
                    ],
                }],
            }}},
        }
        rutas = {}
        paradas = {
            "parada-1": {"id": "parada-1", "name": "Una",
                         "lat": 40.0, "lon": -1.0},
            "parada-2": {"id": "parada-2", "name": "Dos",
                         "lat": 40.1, "lon": -1.0},
        }
        viajes = {}
        stop_times = []
        calendario = [{
            "service_id": "servicio-1",
            "monday": "1", "tuesday": "1", "wednesday": "1",
            "thursday": "1", "friday": "1", "saturday": "0",
            "sunday": "0",
            "start_date": "20261201", "end_date": "20270131",
        }]
        aplicar_correcciones_gtfs(
            "T09", correcciones, rutas, paradas, viajes, stop_times,
            calendario, [], {"servicio-1"})
        self.assertIn("parada-recuperada", paradas)
        pasos = sorted(stop_times,
                       key=lambda r: int(r["stop_sequence"]))
        self.assertEqual(
            [(p["stop_id"], p["departure_time"]) for p in pasos],
            [("parada-1", "08:00:00"), ("parada-recuperada", ""),
             ("parada-2", "08:30:00")])

    # -- Planificador: demanda intermedia y por sentido -------------
    def _teruel_zaragoza(self):
        teruel = [p for p in self.buscar("Teruel estacion autobuses")
                  if p["name"] == "Teruel. Estación de autobuses"][0]
        zaragoza = self.buscar("Zaragoza Intermodal")[0]
        return teruel, zaragoza

    def test_planificador_intermedia_a_demanda_no_marca_tramo(self):
        teruel, zaragoza = self._teruel_zaragoza()
        for extra in ({}, {"evitar_a_demanda": True}):
            datos = self.planificar(teruel, zaragoza, **extra)
            tramos = [t for opcion in datos["opciones"]
                      for t in opcion["tramos"]
                      if t.get("tipo") == "bus"
                      and t.get("linea") == "T11-01"]
            self.assertTrue(tramos)
            for tramo in tramos:
                self.assertFalse(tramo["a_demanda"])
                self.assertFalse(tramo.get("telefono"))

    def test_planificador_subir_en_parada_a_demanda(self):
        teruel, _ = self._teruel_zaragoza()
        concud = self.buscar("Concud")[0]
        datos = self.planificar(concud, teruel)
        tramos = [t for opcion in datos["opciones"]
                  for t in opcion["tramos"]
                  if t.get("tipo") == "bus"
                  and t.get("linea") == "T11-01"]
        self.assertTrue(tramos)
        for tramo in tramos:
            self.assertTrue(tramo["a_demanda"])
            self.assertEqual(tramo["telefono"], "976 505 032")

    def test_planificador_demanda_por_sentido_parzan(self):
        parzan = self.buscar("Parzan")[0]
        ainsa = [p for p in self.buscar("Ainsa")
                 if "Rotonda" in p["name"]][0]
        ida = self.planificar(parzan, ainsa, fecha="2026-12-16")
        tramo_ida = ida["opciones"][0]["tramos"][0]
        self.assertEqual(tramo_ida["linea"], "T02-22")
        self.assertTrue(tramo_ida["a_demanda"])
        self.assertEqual(tramo_ida["telefono"], "619 35 85 17")
        vuelta = self.planificar(ainsa, parzan, fecha="2026-12-16")
        tramo_vuelta = vuelta["opciones"][0]["tramos"][0]
        self.assertEqual(tramo_vuelta["linea"], "T02-22")
        self.assertFalse(tramo_vuelta["a_demanda"])
        detalle = [p for p in tramo_vuelta["paradas_detalle"]
                   if p["name"] == "Parzán"]
        self.assertEqual([p["a_demanda"] for p in detalle], [False])

    # -- Selector de expedición -------------------------------------
    def test_selector_otro_sentido_conserva_fecha(self):
        datos = self.recorrido(
            "T06", "T06-51", "2026-12-20",
            expedicion="corr-T06-T06-51-0-000-035c9933")
        self.assertFalse(
            datos["expedicion_elegida"]["circula_en_fecha"])
        por_sentido = {s["direccion"]: s["expedicion_mostrada"]
                       for s in datos["sentidos"]}
        self.assertIsNone(por_sentido[0]["fecha"])
        self.assertEqual(por_sentido[1]["fecha"], "2026-12-20")


if __name__ == "__main__":
    unittest.main()
