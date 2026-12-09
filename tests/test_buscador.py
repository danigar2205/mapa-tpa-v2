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


ALAGON_MARQUESINA_T13 = "a053b47a-6f69-474d-ad7c-cc02b838c788"
ALAGON_MARQUESINA_T14 = "530c250e-cfbd-49a9-a2f9-4b631527cdbb"
ALAGON_PLAZA_T13 = "5b9abec8-4cab-4963-a27d-f19c8b58a57b"


class ParadasFusionadasTests(unittest.TestCase):
    """Misma parada fisica en varias concesiones: una sola fila.

    «Alagón. Marquesina Esq. C/ Mayor con C/ Fernando el Católico.»
    esta en T13 (41.7691698, -1.1194558) y en T14 (41.7692272,
    -1.1194933): 7 m de diferencia, asi que con la clave exacta no
    fusionaba y salia duplicada. Con coordenadas redondeadas a 4
    decimales es la misma parada fisica.
    """

    def setUp(self):
        self.client = app.test_client()

    def test_busqueda_alagon_marquesina_una_sola_fila_con_todas_las_lineas(self):
        d = self.client.get("/api/v2/paradas?q=Alagón&limite=20").get_json()
        filas = [p for p in d["paradas"]
                 if p["name"].startswith("Alagón. Marquesina Esq.")]
        self.assertEqual(len(filas), 1)
        fila = filas[0]
        self.assertEqual(sorted(fila["concesiones"]), ["T13", "T14"])
        for linea in ("T13-09", "T13-58", "T14-03", "T14-04", "T14-05"):
            self.assertIn(linea, fila["lineas"])
        self.assertIn(ALAGON_MARQUESINA_T13, fila["stop_ids"])
        self.assertIn(ALAGON_MARQUESINA_T14, fila["stop_ids"])

    def test_busqueda_alagon_plaza_sigue_en_una_fila(self):
        d = self.client.get("/api/v2/paradas?q=Alagón&limite=20").get_json()
        filas = [p for p in d["paradas"]
                 if p["name"] == "Alagón. Plaza Fueros de Aragón"]
        self.assertEqual(len(filas), 1)
        self.assertEqual(sorted(filas[0]["concesiones"]), ["T13", "T14"])

    def test_nombres_distintos_no_se_fusionan(self):
        d = self.client.get("/api/v2/paradas?q=Alagón&limite=20").get_json()
        nombres = {p["name"] for p in d["paradas"]}
        self.assertIn("Alagón. Marquesina Esq. C/ Mayor  con C/ Fernando el Católico.",
                      nombres)
        self.assertIn("Alagón. Plaza Fueros de Aragón", nombres)

    def test_detalle_parada_fusionada_devuelve_el_grupo(self):
        d = self.client.get(
            f"/api/v2/paradas/{ALAGON_MARQUESINA_T13}?concesion=T13"
        ).get_json()
        self.assertEqual(sorted(d["concesiones"]), ["T13", "T14"])
        self.assertEqual(d["linea_concesion"]["T13-09"], "T13")
        self.assertEqual(d["linea_concesion"]["T14-03"], "T14")
        self.assertEqual(len(d["paradas_fisicas"]), 2)
        for linea in ("T13-09", "T13-58", "T14-03", "T14-04", "T14-05"):
            self.assertIn(linea, d["lineas"])

    def _fecha_con_salidas_de_ambas(self):
        """Primera fecha de los proximos 7 dias con salidas de T13 y T14."""
        from datetime import date, timedelta
        hoy = date.today()
        for delta in range(1, 8):
            fecha = (hoy + timedelta(days=delta)).isoformat()
            d = self.client.get(
                f"/api/v2/paradas/{ALAGON_MARQUESINA_T13}/salidas"
                f"?concesion=T13&fecha={fecha}&grupo=1").get_json()
            lineas = {s["linea"] for s in d.get("salidas", [])}
            if (lineas & {"T13-09", "T13-58"}
                    and lineas & {"T14-03", "T14-04", "T14-05"}):
                return fecha, d
        self.fail("sin fecha con salidas de T13 y T14 en los próximos 7 días")

    def test_salidas_grupo_incluyen_las_dos_concesiones_ordenadas(self):
        fecha, d = self._fecha_con_salidas_de_ambas()
        self.assertEqual(sorted(d["concesiones"]), ["T13", "T14"])
        lineas = {s["linea"] for s in d["salidas"]}
        self.assertTrue(lineas & {"T13-09", "T13-58"})
        self.assertTrue(lineas & {"T14-03", "T14-04", "T14-05"})
        horas = [s["hora"] for s in d["salidas"]]
        self.assertEqual(horas, sorted(horas))
        self.assertTrue(all(s.get("linea") for s in d["salidas"]))
        self.assertTrue(all(s.get("concesion") in ("T13", "T14")
                            for s in d["salidas"]))

    def test_salidas_sin_grupo_siguen_siendo_de_una_concesion(self):
        fecha, _ = self._fecha_con_salidas_de_ambas()
        d = self.client.get(
            f"/api/v2/paradas/{ALAGON_MARQUESINA_T13}/salidas"
            f"?concesion=T13&fecha={fecha}").get_json()
        self.assertEqual(d["concesiones"], ["T13"])
        self.assertTrue(all(s["linea"].startswith("T13-")
                            for s in d["salidas"]))


if __name__ == "__main__":
    unittest.main()
