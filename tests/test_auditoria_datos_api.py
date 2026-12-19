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
        self.assertEqual(paradas[0]["name"], "Daroca")
        self.assertEqual(paradas[-1]["name"], "Daroca")
        self.assertEqual(sentido["destino"], "Daroca")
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


class Auditoria20261213Tests(unittest.TestCase):
    """Segunda pasada 2026-12-13: Zaragoza ciudad, buscador AND y
    estación principal, nocturnas 00:xx, demanda coherente, T05
    paso real/previsión y transbordo con nombre."""

    def setUp(self):
        self.client = app.test_client()

    def buscar(self, texto, limite=50):
        respuesta = self.client.get(
            "/api/v2/paradas",
            query_string={"q": texto, "limite": limite})
        self.assertEqual(respuesta.status_code, 200)
        return respuesta.get_json()

    def parada(self, texto, contiene=None):
        paradas = self.buscar(texto)["paradas"]
        if contiene:
            paradas = [p for p in paradas
                       if contiene.lower() in p["name"].lower()]
        return paradas[0]

    def planificar(self, origen, destino, fecha="2026-12-14", **extra):
        cuerpo = {"origen": {"stop_id": origen["stop_id"]},
                  "destino": {"stop_id": destino["stop_id"]},
                  "fecha": fecha}
        cuerpo.update(extra)
        respuesta = self.client.post("/api/v2/rutas/planificar",
                                     json=cuerpo)
        self.assertEqual(respuesta.status_code, 200)
        return respuesta.get_json()

    # -- Zaragoza ciudad -------------------------------------------
    def test_clinico_intermodal_no_permitido(self):
        clinico = self.parada("Hospital Clinico")
        intermodal = self.parada("Zaragoza Intermodal")
        datos = self.planificar(clinico, intermodal)
        self.assertEqual(datos["opciones"], [])
        self.assertIn("Dentro de Zaragoza no se puede viajar",
                      datos["motivo"])
        self.assertIn("autobuses urbanos", datos["motivo"])

    def test_zaragoza_pueblo_y_pueblo_zaragoza_ok(self):
        intermodal = self.parada("Zaragoza Intermodal")
        calatayud = self.parada("Calatayud estacion",
                                "Estación de autobuses")
        self.assertTrue(self.planificar(intermodal, calatayud)
                        ["opciones"])
        self.assertTrue(self.planificar(calatayud, intermodal)
                        ["opciones"])

    def test_transbordo_en_zaragoza_pueblo_a_pueblo_ok(self):
        calatayud = self.parada("Calatayud estacion",
                                "Estación de autobuses")
        fraga = self.parada("Fraga estacion", "Estación")
        datos = self.planificar(calatayud, fraga)
        self.assertTrue(datos["opciones"])
        self.assertTrue(any(
            td["parada_nombre"] == "Zaragoza. Estación Intermodal"
            for opcion in datos["opciones"]
            for td in opcion["transbordos_detalle"]))

    def test_casetas_localidad_propia_fuera_de_la_prohibicion(self):
        # Daniel confirmó el 2026-12-13: Casetas y Cartuja Baja
        # quedan fuera de Zaragoza para la prohibición de
        # trayectos internos; se permiten.
        casetas = self.parada("Casetas")
        self.assertEqual(casetas["localidad"], "Casetas")
        intermodal = self.parada("Zaragoza Intermodal")
        self.assertTrue(self.planificar(casetas, intermodal)
                        ["opciones"])

    def test_cartuja_baja_fuera_de_la_prohibicion(self):
        cartuja = self.parada("Cartuja Baja")
        self.assertEqual(cartuja["localidad"], "Cartuja Baja")
        intermodal = self.parada("Zaragoza Intermodal")
        self.assertTrue(self.planificar(cartuja, intermodal)
                        ["opciones"])

    # -- Grande Covián T04 = T15 (Daniel, 2026-12-13) --------------
    def test_grande_covian_una_sola_parada_t04_t15(self):
        filas = [p for p in self.buscar("Grande Covian")["paradas"]
                 if p["name"].endswith("115 - Grande Covián")]
        self.assertEqual(len(filas), 1)
        self.assertEqual(filas[0]["concesiones"], ["T04", "T15"])
        self.assertEqual(sorted(filas[0]["lineas"]),
                         ["T04-50", "T15-20"])
        # Salidas agrupadas (grupo=1): ambas concesiones y sus
        # líneas en la misma lista.
        respuesta = self.client.get(
            f"/api/v2/paradas/{filas[0]['stop_id']}/salidas",
            query_string={"concesion": "T04", "grupo": "1",
                          "fecha": "2026-12-14"})
        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.get_json()
        self.assertEqual(datos["concesiones"], ["T04", "T15"])
        self.assertEqual(
            sorted((s["concesion"], s["linea"])
                   for s in datos["salidas"]),
            [("T04", "T04-50"), ("T15", "T15-20")])
        # Planificador: el registro T04 y el corr-* T15 son la
        # misma parada física.
        datos = self.planificar(
            {"stop_id": "c627e5ee-1ac3-4895-a33d-dd20fbfb9275"},
            {"stop_id": "corr-t15-zaragoza-avd-cataluna-grande-covian"})
        self.assertEqual(datos["opciones"], [])
        self.assertIn("misma parada", datos["motivo"])

    # -- Buscador: estación principal, AND, total ------------------
    def test_buscar_zaragoza_intermodal_primera(self):
        datos = self.buscar("Zaragoza")
        primera = datos["paradas"][0]
        self.assertEqual(primera["name"],
                         "Zaragoza. Estación Intermodal")
        self.assertEqual(datos["localidades"][0]["localidad"],
                         "Zaragoza")
        self.assertEqual(
            datos["localidades"][0]["parada_principal"]["name"],
            "Zaragoza. Estación Intermodal")
        self.assertIn("total", datos)
        self.assertIn("truncado", datos)

    def test_buscar_huesca_y_teruel_estacion_primera(self):
        self.assertEqual(self.buscar("Huesca")["paradas"][0]["name"],
                         "Huesca. Estación de autobuses")
        self.assertEqual(self.buscar("Teruel")["paradas"][0]["name"],
                         "Teruel. Estación de autobuses")
        self.assertEqual(
            self.buscar("Ejea")["paradas"][0]["name"],
            "Ejea de los Caballeros. Estación de Autobuses")

    def test_buscar_avenida_zaragoza_calles_exactas(self):
        datos = self.buscar("Avenida Zaragoza")
        nombres = [p["name"] for p in datos["paradas"]]
        self.assertTrue(all("zaragoza" in n.lower()
                            for n in nombres))
        self.assertTrue(any("Zuera" in n for n in nombres))
        self.assertNotIn("Zaragoza. Estación Intermodal", nombres)

    def test_buscar_and_multipalabra(self):
        datos = self.buscar("Alagón Marquesina")
        self.assertEqual([p["localidad"] for p in datos["paradas"]],
                         ["Alagón"])
        datos = self.buscar("Ejea de los Caballeros")
        self.assertTrue(all(
            p["localidad"] == "Ejea de los Caballeros"
            for p in datos["paradas"]))
        datos = self.buscar("Mora de Rubielos")
        self.assertEqual(datos["paradas"][0]["name"],
                         "Mora de Rubielos")
        # 3 de autobús + las estaciones Regional de Mora de
        # Rubielos y Rubielos de Mora.
        self.assertEqual(datos["total"], 5)
        self.assertEqual(
            {p["name"] for p in datos["paradas"]
             if p.get("modo") == "tren"},
            {"Mora de Rubielos. Estación de tren",
             "Rubielos de Mora. Estación de tren"})

    def test_buscar_zuera_av_zaragoza(self):
        nombres = [p["name"] for p in self.buscar("Zuera")["paradas"]]
        self.assertTrue(any("Av. Zaragoza, 20" in n
                            for n in nombres))
        self.assertTrue(any("Av. Zaragoza, 21" in n
                            for n in nombres))

    def test_buscar_truncado_visible(self):
        datos = self.buscar("Zaragoza", limite=5)
        self.assertEqual(len(datos["paradas"]), 5)
        self.assertGreater(datos["total"], 5)
        self.assertTrue(datos["truncado"])

    # -- Nocturnas 00:xx -------------------------------------------
    def test_t11_05_nocturna_en_planificador(self):
        intermodal = self.parada("Zaragoza Intermodal")
        teruel = self.parada("Teruel estacion autobuses",
                             "Estación de autobuses")
        datos = self.planificar(intermodal, teruel)
        nocturna = [o for o in datos["opciones"]
                    if o["salida"] == "22:45"]
        self.assertEqual(len(nocturna), 1)
        self.assertEqual(nocturna[0]["llegada"], "01:00")
        self.assertTrue(nocturna[0]["llegada_dia_siguiente"])
        self.assertEqual(nocturna[0]["duracion_min"], 135)

    def test_t11_05_carinenna_0003_es_de_madrugada(self):
        carinena = self.parada("Cariñena", "Arrabal")
        teruel = self.parada("Teruel estacion autobuses",
                             "Estación de autobuses")
        datos = self.planificar(carinena, teruel)
        madrugada = [o for o in datos["opciones"]
                     if o["salida"] == "00:03"]
        self.assertEqual(len(madrugada), 1)
        self.assertTrue(madrugada[0]["salida_dia_siguiente"])
        # Es la última salida del día de servicio, no la primera.
        self.assertEqual(datos["opciones"][-1]["salida"], "00:03")
        salidas = self.client.get(
            f"/api/v2/paradas/{carinena['stop_id']}/salidas",
            query_string={"concesion": "T11",
                          "fecha": "2026-12-14"}).get_json()
        ultima = salidas["salidas"][-1]
        self.assertEqual((ultima["linea"], ultima["hora"]),
                         ("T11-05", "00:03"))
        self.assertTrue(ultima["dia_siguiente"])
        self.assertEqual(ultima["fecha_salida"], "2026-12-15")

    def test_recorrido_t11_05_llegada_dia_siguiente(self):
        datos = self.client.get(
            "/api/v2/lineas/T11/T11-05/recorrido",
            query_string={"fecha": "2026-12-14"}).get_json()
        sentido = datos["sentidos"][1]
        expedicion = sentido["expediciones"][0]
        self.assertEqual(expedicion["hora_llegada"], "01:00")
        self.assertTrue(expedicion["hora_llegada_dia_siguiente"])
        self.assertTrue(sentido["paradas"][-1]["dia_siguiente"])

    # -- Demanda coherente -----------------------------------------
    def test_demanda_detalle_parada_por_sentido(self):
        parzan = self.parada("Parzan")
        self.assertFalse(parzan["a_demanda_exclusiva"])
        detalle = self.client.get(
            f"/api/v2/paradas/{parzan['stop_id']}",
            query_string={"concesion": "T02"}).get_json()
        entrada = detalle["demanda_por_linea"][0]
        self.assertTrue(entrada["a_demanda"])
        self.assertEqual(entrada["a_demanda_por_sentido"],
                         {"0": True, "1": False})
        self.assertEqual(entrada["telefono"], "619 35 85 17")

    def test_demanda_detalle_blesa_y_alhambras(self):
        for texto, linea in (("Blesa", "T12-53"),
                             ("Alhambras", "T09-22")):
            parada = self.parada(texto)
            detalle = self.client.get(
                f"/api/v2/paradas/{parada['stop_id']}",
                query_string={
                    "concesion": parada["concesion"]}).get_json()
            entrada = [e for e in detalle["demanda_por_linea"]
                       if e["linea"] == linea][0]
            self.assertTrue(entrada["a_demanda"], texto)
            self.assertTrue(entrada["telefono"], texto)

    def test_linea_t14_53_demanda_por_expedicion_visible(self):
        lineas = self.client.get(
            "/api/v2/concesiones/T14/lineas").get_json()["lineas"]
        t14_53 = [l for l in lineas
                  if l["short_name"] == "T14-53"][0]
        self.assertTrue(t14_53["a_demanda_expediciones"])
        self.assertEqual(
            t14_53["a_demanda_expediciones"][0]["telefono"],
            "976 909 147")

    def test_planificador_alhambras_motivo_sin_hora(self):
        alhambras = self.parada("Alhambras")
        teruel = self.parada("Teruel estacion autobuses",
                             "Estación de autobuses")
        datos = self.planificar(alhambras, teruel,
                                fecha="2026-12-23")
        self.assertEqual(datos["opciones"], [])
        self.assertIn("sin hora publicada", datos["motivo"])
        self.assertIn("976 21 93 20", datos["motivo"])

    # -- Grupo físico con id representante --------------------------
    def test_salidas_grupo_id_representante_otra_concesion(self):
        intermodal = self.parada("Zaragoza Intermodal")
        # El id representante es de la T01; con concesion=T05 antes
        # daba 404 aunque la T05 para en la misma estación.
        respuesta = self.client.get(
            f"/api/v2/paradas/{intermodal['stop_id']}/salidas",
            query_string={"concesion": "T05",
                          "fecha": "2026-12-14"})
        self.assertEqual(respuesta.status_code, 200)
        self.assertTrue(respuesta.get_json()["salidas"])
        respuesta = self.client.get(
            f"/api/v2/paradas/{intermodal['stop_id']}/salidas",
            query_string={"concesion": "T05", "fecha": "2026-12-14",
                          "grupo": 1})
        self.assertEqual(respuesta.status_code, 200)
        self.assertIn("T05", respuesta.get_json()["concesiones"])

    # -- Días de circulación y vigencia de línea --------------------
    def test_t09_22_fechas_concretas(self):
        datos = self.client.get(
            "/api/v2/lineas/T09/T09-22/recorrido",
            query_string={"fecha": "2026-12-23"}).get_json()
        self.assertEqual(datos["dias_circulacion"]["texto"],
                         "Solo el 23 y 30 de diciembre")
        self.assertEqual(datos["servicio_hasta"], "2026-12-30")

    def test_t10_01_servicio_hasta_frente_a_vigencia(self):
        datos = self.client.get(
            "/api/v2/lineas/T10/T10-01/recorrido",
            query_string={"fecha": "2026-12-14"}).get_json()
        self.assertEqual(datos["servicio_hasta"], "2026-12-22")
        self.assertEqual(datos["vigencia"]["hasta"], "2027-01-02")
        self.assertEqual(datos["vigencia_concesion"]["hasta"],
                         "2027-01-02")

    # -- Transbordo con nombre y estado temporal --------------------
    def test_transbordo_detalle_con_nombre(self):
        zuera = self.parada("Zuera", "Av. Zaragoza, 20")
        teruel = self.parada("Teruel estacion autobuses",
                             "Estación de autobuses")
        datos = self.planificar(zuera, teruel)
        detalles = [td for o in datos["opciones"]
                    for td in o["transbordos_detalle"]]
        self.assertTrue(detalles)
        for td in detalles:
            self.assertIsInstance(td["parada_nombre"], str)
            self.assertEqual(td["parada_nombre"],
                             td["parada"]["name"])
            self.assertTrue(td["llega"] and td["sale"])
            self.assertIsNotNone(td["espera_min"])
        self.assertTrue(any(o["es_mejor"] and o["motivo_mejor"]
                            for o in datos["opciones"]))
        self.assertTrue(all(o["estado_temporal"]
                            for o in datos["opciones"]))

    # -- T05 hoy: paso real y previsión -----------------------------
    def test_t05_hoy_paso_real_y_prevision(self):
        from datetime import datetime
        from unittest import mock

        from app import config
        from app.api import v2 as api_v2

        hoy = datetime.now(config.ZONA_HORARIA).date().isoformat()
        datos = self.client.get(
            "/api/v2/lineas/T05/T05-01/recorrido",
            query_string={"fecha": hoy}).get_json()
        sentido = next(s for s in datos["sentidos"]
                       if s["expediciones"])
        trip_id = sentido["expediciones"][0]["trip_id"]
        paradas = [p for p in sentido["paradas"]
                   if p["para_en_expedicion"] and p["hora_paso"]]
        self.assertGreaterEqual(len(paradas), 3)
        ahora_epoch = int(datetime.now(
            config.ZONA_HORARIA).timestamp())
        id_real = paradas[0]["id"]
        id_prevista = paradas[-1]["id"]

        def paso_falso(trip, stop):
            return ahora_epoch - 300 if stop == id_real else None

        api_v2._CACHE_RECORRIDO_HOY.clear()
        with mock.patch.object(api_v2.registro_rt, "hora_real_paso",
                               paso_falso), \
                mock.patch.object(
                    api_v2.vehiculos,
                    "obtener_actualizaciones_viaje_tripupdates",
                    lambda cod, trip: {
                        id_prevista: (ahora_epoch + 900, 600)}), \
                mock.patch.object(
                    api_v2.vehiculos,
                    "obtener_vehiculo_viaje_gtfsrt",
                    lambda cod, trip: None):
            datos = self.client.get(
                "/api/v2/lineas/T05/T05-01/recorrido",
                query_string={"fecha": hoy,
                              "expedicion": trip_id}).get_json()
        sentido = next(s for s in datos["sentidos"]
                       if s["expedicion_mostrada"]
                       and s["expedicion_mostrada"]["trip_id"]
                       == trip_id)
        por_id = {p["id"]: p for p in sentido["paradas"]}
        self.assertIn("hora_real_paso", por_id[id_real])
        self.assertTrue(por_id[id_real]["ya_paso"])
        self.assertIn("diferencia_real_segundos", por_id[id_real])
        self.assertNotIn("hora_prevista_rt", por_id[id_real])
        self.assertIn("hora_prevista_rt", por_id[id_prevista])
        self.assertIn("diferencia_prevista_segundos",
                      por_id[id_prevista])
        self.assertNotIn("hora_real_paso", por_id[id_prevista])
        sin_datos = [p for p in sentido["paradas"]
                     if p["id"] not in (id_real, id_prevista)]
        self.assertTrue(all("hora_real_paso" not in p
                            and "hora_prevista_rt" not in p
                            for p in sin_datos))

        # Sin registro y con el feed publicando solo una parada
        # posterior, las anteriores ya pasaron aunque su hora
        # programada sea futura (expedición adelantada). La caché
        # de hoy se limpia: en real la invalidan la foto nueva del
        # feed o un paso registrado nuevo, que el mock no produce.
        api_v2._CACHE_RECORRIDO_HOY.clear()
        with mock.patch.object(api_v2.registro_rt, "hora_real_paso",
                               return_value=None), \
                mock.patch.object(
                    api_v2.vehiculos,
                    "obtener_actualizaciones_viaje_tripupdates",
                    lambda cod, trip: {
                        id_prevista: (ahora_epoch + 900, -600)}), \
                mock.patch.object(
                    api_v2.vehiculos,
                    "obtener_vehiculo_viaje_gtfsrt",
                    lambda cod, trip: None):
            datos = self.client.get(
                "/api/v2/lineas/T05/T05-01/recorrido",
                query_string={"fecha": hoy,
                              "expedicion": trip_id}).get_json()
        sentido = next(s for s in datos["sentidos"]
                       if s["expedicion_mostrada"]
                       and s["expedicion_mostrada"]["trip_id"]
                       == trip_id)
        por_id = {p["id"]: p for p in sentido["paradas"]}
        self.assertTrue(por_id[id_real]["ya_paso"])
        self.assertTrue(por_id[id_real].get("paso_detectado_rt"))
        self.assertNotIn("hora_real_paso", por_id[id_real])
        self.assertIn("hora_prevista_rt", por_id[id_prevista])

    def test_t05_hoy_vehiculo_en_destino_todo_pasado_sin_reloj(self):
        # Corte del feed y reaparición ya en destino (2026-12-13
        # 19:43): sin previsiones, la posición GPS marca pasadas
        # todas las paradas de la expedición, sin inventar horas
        # ni dejar una «próxima» que avance por el horario.
        from datetime import datetime
        from unittest import mock

        from app import config
        from app.api import v2 as api_v2

        hoy = datetime.now(config.ZONA_HORARIA).date().isoformat()
        datos = self.client.get(
            "/api/v2/lineas/T05/T05-01/recorrido",
            query_string={"fecha": hoy}).get_json()
        sentido = next(s for s in datos["sentidos"]
                       if s["expediciones"])
        trip_id = sentido["expediciones"][0]["trip_id"]
        paradas = [p for p in sentido["paradas"]
                   if p["para_en_expedicion"] and p["hora_paso"]]
        self.assertGreaterEqual(len(paradas), 3)
        destino = paradas[-1]
        ahora_epoch = int(datetime.now(
            config.ZONA_HORARIA).timestamp())
        vehiculo = {
            "lat": destino["lat"], "lon": destino["lon"],
            "timestamp": ahora_epoch - 20,
        }
        api_v2._CACHE_RECORRIDO_HOY.clear()
        with mock.patch.object(api_v2.registro_rt, "hora_real_paso",
                               return_value=None), \
                mock.patch.object(api_v2.registro_rt,
                                  "paso_registrado",
                                  return_value=None), \
                mock.patch.object(
                    api_v2.vehiculos,
                    "obtener_actualizaciones_viaje_tripupdates",
                    lambda cod, trip: {}), \
                mock.patch.object(
                    api_v2.vehiculos,
                    "obtener_vehiculo_viaje_gtfsrt",
                    lambda cod, trip: vehiculo):
            datos = self.client.get(
                "/api/v2/lineas/T05/T05-01/recorrido",
                query_string={"fecha": hoy,
                              "expedicion": trip_id}).get_json()
        sentido = next(s for s in datos["sentidos"]
                       if s["expedicion_mostrada"]
                       and s["expedicion_mostrada"]["trip_id"]
                       == trip_id)
        servidas = [p for p in sentido["paradas"]
                    if p["para_en_expedicion"]]
        self.assertTrue(servidas)
        self.assertTrue(all(p["ya_paso"] for p in servidas))
        self.assertFalse(any(p.get("es_proxima") for p in servidas))
        self.assertTrue(all(
            "hora_real_paso" not in p
            and "hora_prevista_rt" not in p for p in servidas))

    def test_t05_otro_dia_y_otra_concesion_sin_campos_rt(self):
        datos = self.client.get(
            "/api/v2/lineas/T05/T05-01/recorrido",
            query_string={"fecha": "2026-12-14"}).get_json()
        for sentido in datos["sentidos"]:
            for parada in sentido["paradas"]:
                self.assertNotIn("hora_real_paso", parada)
                self.assertNotIn("hora_prevista_rt", parada)
        datos = self.client.get(
            "/api/v2/lineas/T06/T06-01/recorrido",
            query_string={"fecha": "2026-12-14"}).get_json()
        for sentido in datos["sentidos"]:
            for parada in sentido["paradas"]:
                self.assertNotIn("hora_real_paso", parada)
