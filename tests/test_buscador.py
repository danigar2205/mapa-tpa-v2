"""Casos de aceptacion del buscador (Fase 4, P1) y de las vistas nuevas.

Escritos ANTES de programar (DESIGN.md §2.1 y §3.2): buscador unico
«Parada, linea o localidad» con resultados en lista en flujo (paradas,
lineas y localidades), paradas cercanas por geolocalizacion y navegacion
a la vista Parada o Linea. Los resultados vienen del backend:
GET /api/v2/paradas?q= / ?cerca= y GET /api/v2/lineas/buscar?q=.

Estilo unittest (lo ejecutan tanto `pytest` como `unittest discover`).
"""
import unittest

from app import app

DELICIAS_T13 = "0b291231-f435-4bf6-8cf5-1ba10cab0e78"  # Zaragoza Delicias (T13)
CALATAYUD_EST = "2e9df172-3660-40db-83fa-a03da770073c"  # Calatayud. Estacion
HISPANIDAD = "e57975a6-1f9f-429c-a6b0-e998dc9608da"
PURUJOSA = "95829155-cb7e-463e-b07e-c4fa628accce"


class BuscadorParadasTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_busqueda_paradas_por_texto_con_localidad(self):
        d = self.client.get("/api/v2/paradas?q=calatayud").get_json()
        nombres = [p["name"] for p in d["paradas"]]
        self.assertIn("Calatayud. Estación de autobuses", nombres)
        estacion = next(p for p in d["paradas"]
                        if p["stop_id"] == CALATAYUD_EST)
        self.assertEqual(estacion["localidad"], "Calatayud")
        self.assertEqual(estacion["concesion"], "T13")
        self.assertIn("T13-01", estacion["lineas"])

    def test_busqueda_parada_con_nombre_corregido_del_pdf(self):
        d = self.client.get("/api/v2/paradas?q=hispanidad").get_json()
        self.assertEqual(len(d["paradas"]), 1)
        self.assertEqual(
            d["paradas"][0]["name"],
            "Zaragoza. Vía Hispanidad (NII - CEIP Hispanidad)")

    def test_busqueda_paradas_por_linea(self):
        d = self.client.get("/api/v2/paradas?q=T13-08").get_json()
        self.assertTrue(d["paradas"])
        self.assertTrue(all("T13-08" in p["lineas"] for p in d["paradas"]))

    def test_busqueda_cercana_ordena_por_distancia(self):
        d = self.client.get(
            "/api/v2/paradas?cerca=41.659593,-0.910664&radio_m=500"
        ).get_json()
        self.assertTrue(d["paradas"])
        distancias = [p["distancia_m"] for p in d["paradas"]]
        self.assertEqual(distancias, sorted(distancias))
        # Delicias es un grupo fusionado: el id canónico es el primero
        # del grupo ordenado, pero el stop buscado está en stop_ids de
        # alguna de las paradas (una por concesión) que se devuelven.
        self.assertEqual(d["paradas"][0]["name"],
                         "Zaragoza. Estación Intermodal")
        self.assertTrue(any(DELICIAS_T13 in p["stop_ids"]
                            for p in d["paradas"]))
        self.assertLessEqual(d["paradas"][0]["distancia_m"], 5)

    def test_busqueda_sin_resultados(self):
        d = self.client.get("/api/v2/paradas?q=zzzznada").get_json()
        self.assertEqual(d["paradas"], [])

    def test_busqueda_respeta_limite(self):
        d = self.client.get("/api/v2/paradas?q=zaragoza&limite=2").get_json()
        self.assertLessEqual(len(d["paradas"]), 2)
        d = self.client.get("/api/v2/paradas?q=zaragoza&limite=200").get_json()
        self.assertLessEqual(len(d["paradas"]), 50)

    def test_busqueda_sin_q_ni_cerca_400(self):
        r = self.client.get("/api/v2/paradas")
        self.assertEqual(r.status_code, 400)


class BuscadorLineasTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_busqueda_linea_por_codigo(self):
        d = self.client.get("/api/v2/lineas/buscar?q=T13-08").get_json()
        self.assertEqual(len(d["lineas"]), 1)
        linea = d["lineas"][0]
        self.assertEqual(linea["short_name"], "T13-08")
        self.assertEqual(linea["concesion"], "T13")
        self.assertEqual(linea["telefono_reserva"], "976 21 93 20")
        self.assertIn(PURUJOSA, linea["paradas_a_demanda"])

    def test_busqueda_linea_por_nombre_del_recorrido(self):
        d = self.client.get("/api/v2/lineas/buscar?q=aranda").get_json()
        nombres = [l["short_name"] for l in d["lineas"]]
        self.assertIn("T13-05", nombres)

    def test_busqueda_linea_limitada_a_concesion(self):
        d = self.client.get(
            "/api/v2/lineas/buscar?q=T12-53&concesion=T12").get_json()
        self.assertEqual(len(d["lineas"]), 1)
        self.assertEqual(d["lineas"][0]["concesion"], "T12")
        self.assertEqual(d["lineas"][0]["short_name"], "T12-53")

    def test_busqueda_linea_sin_resultados(self):
        d = self.client.get("/api/v2/lineas/buscar?q=zzzznada").get_json()
        self.assertEqual(d["lineas"], [])

    def test_busqueda_linea_sin_q_400(self):
        r = self.client.get("/api/v2/lineas/buscar")
        self.assertEqual(r.status_code, 400)

    def test_busqueda_linea_respeta_limite(self):
        d = self.client.get("/api/v2/lineas/buscar?q=T13&limite=3").get_json()
        self.assertLessEqual(len(d["lineas"]), 3)


class VistasBuscadorPlanificadorTests(unittest.TestCase):
    """La shell SPA trae el buscador de Inicio y el formulario P5."""

    def setUp(self):
        self.client = app.test_client()

    def test_inicio_trae_buscador_unico(self):
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn('id="buscador-inicio"', html)
        self.assertIn("Parada, línea o localidad", html)
        self.assertIn('id="resultados-busqueda"', html)
        self.assertIn('id="paradas-cercanas"', html)
        self.assertIn('id="lista-concesiones"', html)

    def test_planificar_trae_formulario_y_detalle(self):
        html = self.client.get("/planificar").get_data(as_text=True)
        self.assertEqual(self.client.get("/planificar").status_code, 200)
        self.assertIn('id="form-planificador"', html)
        self.assertIn('id="campo-origen"', html)
        self.assertIn('id="campo-destino"', html)
        self.assertIn('id="opciones-ruta"', html)
        self.assertIn("renderRutaContenido", html)
        self.assertIn("mostrarDetalleRuta", html)
        self.assertIn("/planificar/ruta/", html)
        ruta_js = self.client.get("/static/js/router.js").get_data(as_text=True)
        self.assertIn("planificar\\/ruta", ruta_js)

    def test_ruta_detalle_sirve_la_shell(self):
        r = self.client.get("/planificar/ruta/0")
        self.assertEqual(r.status_code, 200)
        self.assertIn("form-planificador", r.get_data(as_text=True))


class BusquedaPorRelevanciaTests(unittest.TestCase):
    """Al buscar «Zaragoza», primero las paradas de Zaragoza ciudad.

    Antes se ordenaba por (localidad, nombre): las localidades «Av»,
    «Azuara», «Bardallur», ... iban antes que «Zaragoza» y con limite=6
    las paradas de la ciudad ni aparecían.
    """

    def setUp(self):
        self.client = app.test_client()

    def test_buscar_zaragoza_devuelve_primero_la_ciudad(self):
        d = self.client.get("/api/v2/paradas?q=Zaragoza&limite=6").get_json()
        self.assertEqual(len(d["paradas"]), 6)
        self.assertTrue(all(p["localidad"] == "Zaragoza"
                            for p in d["paradas"]))
        nombres = [p["name"] for p in d["paradas"]]
        self.assertNotIn("Av. Zaragoza, 20", nombres)
        self.assertNotIn("Av. Zaragoza, 21", nombres)

    def test_calle_zaragoza_de_pueblo_no_es_localidad_zaragoza(self):
        d = self.client.get("/api/v2/paradas?q=Av. Zaragoza").get_json()
        nombres = [p["name"] for p in d["paradas"]]
        self.assertIn("Av. Zaragoza, 20", nombres)
        self.assertIn("Av. Zaragoza, 21", nombres)
        for p in d["paradas"]:
            if p["name"] in ("Av. Zaragoza, 20", "Av. Zaragoza, 21"):
                self.assertIsNone(p["localidad"])


class LocalidadSinPrefijoDeViaTests(unittest.TestCase):
    """Un prefijo de tipo de vía al inicio no es una localidad."""

    def test_prefijos_de_via_no_son_localidad(self):
        from app.dominio.horarios import extraer_localidad_parada_gtfs
        self.assertIsNone(extraer_localidad_parada_gtfs("Av. Zaragoza, 20"))
        self.assertIsNone(extraer_localidad_parada_gtfs("Av. Zaragoza, 21"))
        self.assertIsNone(
            extraer_localidad_parada_gtfs("Pso. Isabel la Católica, 2"))
        self.assertIsNone(extraer_localidad_parada_gtfs("Plaza Europa"))
        self.assertIsNone(
            extraer_localidad_parada_gtfs("Avda. Pirineos, 13"))
        self.assertIsNone(
            extraer_localidad_parada_gtfs("Av. Cesáreo Alierta, 15"))

    def test_patron_localidad_punto_descripcion_sigue_igual(self):
        from app.dominio.horarios import extraer_localidad_parada_gtfs
        self.assertEqual(
            extraer_localidad_parada_gtfs("Zaragoza. Estación Intermodal"),
            "Zaragoza")
        self.assertEqual(
            extraer_localidad_parada_gtfs("Calatayud. Estación de autobuses"),
            "Calatayud")
        self.assertEqual(
            extraer_localidad_parada_gtfs("Osera de Ebro. C/ San Martín S/N"),
            "Osera de Ebro")
        # Sin punto, la parada es la localidad (comportamiento anterior).
        self.assertEqual(extraer_localidad_parada_gtfs("Abena"), "Abena")
        self.assertIsNone(extraer_localidad_parada_gtfs(""))
        self.assertIsNone(extraer_localidad_parada_gtfs(None))


if __name__ == "__main__":
    unittest.main()
