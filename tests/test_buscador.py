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
        self.assertIn("línea urbana, tranvía, Bizi", html)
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
        self.assertNotIn("Zuera. Av. Zaragoza, 20 (sentido Zaragoza)", nombres)
        self.assertNotIn("Zuera. Av. Zaragoza, 21 (sentido Huesca)", nombres)

    def test_calle_zaragoza_de_pueblo_no_es_localidad_zaragoza(self):
        # Las paradas de la Av. Zaragoza de Zuera llevaban solo la
        # calle, sin pueblo (como el Consorcio): renombradas con la
        # localidad delante (2026-12-12), ya se encuentran y su
        # localidad es Zuera, no Zaragoza ni vacía.
        d = self.client.get("/api/v2/paradas?q=Av. Zaragoza").get_json()
        nombres = [p["name"] for p in d["paradas"]]
        self.assertIn("Zuera. Av. Zaragoza, 20 (sentido Zaragoza)", nombres)
        self.assertIn("Zuera. Av. Zaragoza, 21 (sentido Huesca)", nombres)
        for p in d["paradas"]:
            if p["name"] in ("Zuera. Av. Zaragoza, 20 (sentido Zaragoza)",
                             "Zuera. Av. Zaragoza, 21 (sentido Huesca)"):
                self.assertEqual(p["localidad"], "Zuera")


class ParadasCalleSinLocalidadTests(unittest.TestCase):
    """Paradas nombradas solo con la calle (2026-12-12).

    Daniel: hay pueblos con paradas que se llaman «Avenida Zaragoza»
    sin el pueblo delante y el buscador no las encontraba. Renombradas
    con la localidad (correcciones_gtfs.json) y el buscador entiende
    las abreviaturas de vía y pone primero la frase entera.
    """

    def setUp(self):
        self.client = app.test_client()

    def _nombres(self, q, limite=20):
        d = self.client.get(
            f"/api/v2/paradas?q={q}&limite={limite}").get_json()
        return d["paradas"]

    def test_avenida_zaragoza_devuelve_primero_esa_calle(self):
        paradas = self._nombres("Avenida Zaragoza")
        # Con las 15 concesiones revisadas, las dos paradas de
        # Alcañiz (T06/T07, misma parada física fusionada) también
        # son «Avenida Zaragoza» y van entre las primeras.
        primeras = [p["name"] for p in paradas[:9]]
        self.assertEqual(set(primeras), {
            "Alcañiz. Avda. Zaragoza, 15 (Senante)",
            "Alcañiz. Avda. Zaragoza, 32 (Senante)",
            "Bardallur. Marquesina bus Avda Zaragoza",
            "Nuez de Ebro. Avenida Zaragoza, 1",
            "Plasencia de Jalón. Avenida Zaragoza 11",
            "Urrea de Jalón. Avenida Zaragoza 23",
            "Villafranca de Ebro. Avenida Zaragoza Nº 1",
            "Zuera. Av. Zaragoza, 20 (sentido Zaragoza)",
            "Zuera. Av. Zaragoza, 21 (sentido Huesca)",
        })
        alcaniz = [p for p in paradas[:9]
                   if p["localidad"] == "Alcañiz"]
        self.assertEqual(len(alcaniz), 2)
        for parada in alcaniz:
            self.assertEqual(sorted(parada["concesiones"]),
                             ["T06", "T07"])
        # Ninguna de las primeras es una avenida de Zaragoza ciudad.
        self.assertTrue(all(p["localidad"] != "Zaragoza"
                            for p in paradas[:9]))

    def test_av_zaragoza_abreviado_tambien_las_encuentra(self):
        nombres = [p["name"] for p in self._nombres("Av. Zaragoza", 9)]
        self.assertIn("Zuera. Av. Zaragoza, 20 (sentido Zaragoza)", nombres)
        self.assertIn("Zuera. Av. Zaragoza, 21 (sentido Huesca)", nombres)
        self.assertIn("Alcañiz. Avda. Zaragoza, 15 (Senante)", nombres)

    def test_buscar_zuera_incluye_sus_paradas_de_calle(self):
        paradas = self._nombres("Zuera")
        nombres = [p["name"] for p in paradas]
        for esperado in ("Zuera. Av. Zaragoza, 20 (sentido Zaragoza)",
                         "Zuera. Av. Zaragoza, 21 (sentido Huesca)",
                         "Zuera. Avda. Pirineos, 13",
                         "Zuera. Avda. Pirineos, 13 (vuelta)"):
            self.assertIn(esperado, nombres)
        self.assertTrue(all(p["localidad"] == "Zuera" for p in paradas))

    def test_ninguna_parada_revisada_sin_localidad(self):
        # Las paradas-calle renombradas ya traen pueblo; en las 15
        # concesiones revisadas no queda ninguna con localidad
        # vacía. Las últimas, al revisar T06/T09/T11: «Zaragoza.
        # Av. Cesáreo Alierta» x4, «Sarrión. Camino de la
        # Escaleruela S/N» y «Zaragoza. C/ Violante De Hungría
        # (Escuela de Idiomas)» (renombres_paradas).
        from app import state
        from app.data import datasets
        from app.dominio import horarios
        for codigo in sorted(datasets.CONCESIONES_REVISADAS):
            dataset = state.obtener_dataset_gtfs(codigo)
            for paradas in dataset["map"].get("stops", {}).values():
                for parada in paradas:
                    self.assertIsNotNone(
                        horarios.extraer_localidad_parada_gtfs(
                            parada["name"]),
                        f"{codigo}: {parada['name']!r} sin localidad")

    def test_abreviaturas_de_via_en_consulta_y_nombre(self):
        # «Paseo» encuentra «Pso.» y «Calle» encuentra «C/».
        nombres = [p["name"] for p in self._nombres("Paseo Isabel")]
        self.assertIn("Zaragoza. Pso. Isabel la Católica, 2", nombres)
        nombres = [p["name"] for p in self._nombres("Calle Mayor Belchite")]
        self.assertIn("Belchite C/Mayor 78", nombres)
        nombres = [p["name"] for p in self._nombres("Avenida Jurançon")]
        self.assertEqual(nombres[0], "Borja. Avda Jurançon")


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
    decimales es la misma parada fisica. Desde la reconstrucción
    de la T15 (2026-12-12) también para ahí la T15
    (c7535fb1-…): una sola fila con T13, T14 y T15.
    """

    def setUp(self):
        self.client = app.test_client()

    def test_busqueda_alagon_marquesina_una_sola_fila_con_todas_las_lineas(self):
        d = self.client.get("/api/v2/paradas?q=Alagón&limite=20").get_json()
        filas = [p for p in d["paradas"]
                 if p["name"].startswith("Alagón. Marquesina Esq.")]
        self.assertEqual(len(filas), 1)
        fila = filas[0]
        self.assertEqual(sorted(fila["concesiones"]),
                         ["T13", "T14", "T15"])
        for linea in ("T13-09", "T13-58", "T14-03", "T14-04", "T14-05",
                      "T15-01", "T15-02", "T15-03", "T15-04", "T15-05",
                      "T15-06", "T15-07"):
            self.assertIn(linea, fila["lineas"])
        self.assertIn(ALAGON_MARQUESINA_T13, fila["stop_ids"])
        self.assertIn(ALAGON_MARQUESINA_T14, fila["stop_ids"])
        self.assertIn("c7535fb1-a0e5-49ee-82d0-60197036212c",
                      fila["stop_ids"])

    def test_busqueda_alagon_plaza_sigue_en_una_fila(self):
        d = self.client.get("/api/v2/paradas?q=Alagón&limite=20").get_json()
        filas = [p for p in d["paradas"]
                 if p["name"] == "Alagón. Plaza Fueros de Aragón"]
        self.assertEqual(len(filas), 1)
        self.assertEqual(sorted(filas[0]["concesiones"]),
                         ["T13", "T14", "T15"])
        self.assertIn("f76a5d6f-4f13-4d90-b263-0e8a589a6c9c",
                      filas[0]["stop_ids"])

    def test_busqueda_huesca_estacion_una_sola_fila(self):
        # Huesca. Estación de autobuses: T01 («autobuses» en
        # minúscula, 42.1333632, -0.4102138), T04 («Autobuses» en
        # mayúscula, nombre del PDF, 42.1337222, -0.4096834) y
        # desde 2026-12-12 también T02 y T03 (PDF oficiales) están
        # a <=100 m; con nombre normalizado y fusión a <=100 m es
        # una sola fila. La parada «Huesca. P. Bus
        # / frente estación de autobuses» (mismas coordenadas que
        # la T04, otro nombre) sigue en su propia fila.
        d = self.client.get(
            "/api/v2/paradas?q=Huesca%20Estación&limite=20").get_json()
        filas = [p for p in d["paradas"]
                 if p["name"].casefold().startswith(
                     "huesca. estación de autobuses")]
        self.assertEqual(len(filas), 1)
        fila = filas[0]
        self.assertEqual(sorted(fila["concesiones"]),
                         ["T01", "T02", "T03", "T04"])
        self.assertIn("b752ad5b-ef42-4fb4-a40a-06b750975e7c",
                      fila["stop_ids"])
        self.assertIn("daaf50c8-4c5c-4667-955d-9f0fe0e26ade",
                      fila["stop_ids"])
        pbus = [p for p in d["paradas"]
                if p["name"]
                == "Huesca. P. Bus / frente estación de autobuses"]
        self.assertEqual(len(pbus), 1)
        self.assertEqual(pbus[0]["concesiones"], ["T04"])

    def test_detalle_huesca_estacion_devuelve_el_grupo(self):
        # El detalle de la parada usa el mismo grupo físico: T01,
        # T02, T03 y T04 son la misma estación; el P. Bus no forma
        # parte.
        d = self.client.get(
            "/api/v2/paradas/b752ad5b-ef42-4fb4-a40a-06b750975e7c"
            "?concesion=T01").get_json()
        self.assertEqual(sorted(set(d["concesiones"])),
                         ["T01", "T02", "T03", "T04"])
        self.assertEqual(len(d["paradas_fisicas"]), 5)
        ids = {p["stop_id"] for p in d["paradas_fisicas"]}
        self.assertIn("b752ad5b-ef42-4fb4-a40a-06b750975e7c", ids)
        self.assertIn("daaf50c8-4c5c-4667-955d-9f0fe0e26ade", ids)

    def test_nombres_distintos_no_se_fusionan(self):
        d = self.client.get("/api/v2/paradas?q=Alagón&limite=20").get_json()
        nombres = {p["name"] for p in d["paradas"]}
        self.assertIn("Alagón. Marquesina Esq. C/ Mayor con C/ Fernando el Católico",
                      nombres)
        self.assertIn("Alagón. Plaza Fueros de Aragón", nombres)

    def test_detalle_parada_fusionada_devuelve_el_grupo(self):
        d = self.client.get(
            f"/api/v2/paradas/{ALAGON_MARQUESINA_T13}?concesion=T13"
        ).get_json()
        self.assertEqual(sorted(d["concesiones"]),
                         ["T13", "T14", "T15"])
        self.assertEqual(d["linea_concesion"]["T13-09"], "T13")
        self.assertEqual(d["linea_concesion"]["T14-03"], "T14")
        self.assertEqual(d["linea_concesion"]["T15-01"], "T15")
        self.assertEqual(len(d["paradas_fisicas"]), 3)
        for linea in ("T13-09", "T13-58", "T14-03", "T14-04", "T14-05",
                      "T15-01", "T15-02", "T15-03", "T15-04", "T15-05",
                      "T15-06", "T15-07"):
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

    def test_salidas_grupo_incluyen_las_tres_concesiones_ordenadas(self):
        fecha, d = self._fecha_con_salidas_de_ambas()
        self.assertEqual(sorted(d["concesiones"]),
                         ["T13", "T14", "T15"])
        lineas = {s["linea"] for s in d["salidas"]}
        self.assertTrue(lineas & {"T13-09", "T13-58"})
        self.assertTrue(lineas & {"T14-03", "T14-04", "T14-05"})
        self.assertTrue(lineas & {"T15-01", "T15-02", "T15-03",
                                  "T15-04", "T15-05", "T15-06",
                                  "T15-07"})
        horas = [s["hora"] for s in d["salidas"]]
        self.assertEqual(horas, sorted(horas))
        self.assertTrue(all(s.get("linea") for s in d["salidas"]))
        self.assertTrue(all(s.get("concesion") in ("T13", "T14", "T15")
                            for s in d["salidas"]))

    def test_salidas_sin_grupo_siguen_siendo_de_una_concesion(self):
        fecha, _ = self._fecha_con_salidas_de_ambas()
        d = self.client.get(
            f"/api/v2/paradas/{ALAGON_MARQUESINA_T13}/salidas"
            f"?concesion=T13&fecha={fecha}").get_json()
        self.assertEqual(d["concesiones"], ["T13"])
        self.assertTrue(all(s["linea"].startswith("T13-")
                            for s in d["salidas"]))


class BusquedaLineasPorRelevanciaTests(unittest.TestCase):
    """I4: buscar «Zaragoza» reparte por concesión (antes solo T01)."""

    def setUp(self):
        self.client = app.test_client()

    def test_buscar_zaragoza_reparte_por_concesion(self):
        d = self.client.get("/api/v2/lineas/buscar",
                            query_string={"q": "Zaragoza",
                                          "limite": 10}).get_json()
        self.assertEqual(len(d["lineas"]), 10)
        concesiones = {l["concesion"] for l in d["lineas"]}
        self.assertGreaterEqual(len(concesiones), 2)
        for codigo in ("T01", "T04", "T05", "T12", "T13", "T14"):
            self.assertIn(codigo, concesiones)
        # T02/T03 no van a Zaragoza: no aparecen buscando «Zaragoza».

    def test_buscar_zaragoza_sigue_ordenada_por_codigo_en_cada_concesion(self):
        d = self.client.get("/api/v2/lineas/buscar",
                            query_string={"q": "Zaragoza",
                                          "limite": 10}).get_json()
        por_concesion = {}
        for linea in d["lineas"]:
            por_concesion.setdefault(linea["concesion"], []).append(
                linea["short_name"])
        for nombres in por_concesion.values():
            self.assertEqual(nombres, sorted(nombres))


class BusquedaAliasYTokenizacionTests(unittest.TestCase):
    """I5: alias Delicias y consulta tokenizada."""

    def setUp(self):
        self.client = app.test_client()

    def test_delicias_es_la_estacion_intermodal(self):
        d = self.client.get("/api/v2/paradas",
                            query_string={"q": "Delicias",
                                          "limite": 5}).get_json()
        self.assertTrue(d["paradas"])
        self.assertEqual(d["paradas"][0]["name"],
                         "Zaragoza. Estación Intermodal")

    def test_codigo_con_espacio_guion_o_sin_nada(self):
        for q in ("T13 01", "T13-01", "t13 01", "T1301"):
            d = self.client.get("/api/v2/lineas/buscar",
                                query_string={"q": q}).get_json()
            self.assertEqual([l["short_name"] for l in d["lineas"]],
                             ["T13-01"], q)

    def test_dos_palabras_en_cualquier_orden_lineas(self):
        for q in ("Zaragoza Calatayud", "Calatayud Zaragoza"):
            d = self.client.get("/api/v2/lineas/buscar",
                                query_string={"q": q}).get_json()
            nombres = [l["short_name"] for l in d["lineas"]]
            self.assertIn("T13-01", nombres, q)

    def test_dos_palabras_en_cualquier_orden_paradas(self):
        d = self.client.get("/api/v2/paradas",
                            query_string={"q": "Zaragoza Calatayud",
                                          "limite": 5}).get_json()
        nombres = [p["name"] for p in d["paradas"]]
        self.assertIn("Zaragoza. Estación Intermodal", nombres)
        self.assertIn("Calatayud. Estación de autobuses", nombres)


class BusquedaValidacionTests(unittest.TestCase):
    """M12: mínimo 2 caracteres, limite válido y concesión revisada."""

    def setUp(self):
        self.client = app.test_client()

    def test_consulta_de_un_caracter_400(self):
        self.assertEqual(
            self.client.get("/api/v2/paradas",
                            query_string={"q": "a"}).status_code, 400)
        self.assertEqual(
            self.client.get("/api/v2/lineas/buscar",
                            query_string={"q": "a"}).status_code, 400)

    def test_limite_cero_400_y_limite_grande_recorta(self):
        self.assertEqual(
            self.client.get("/api/v2/paradas",
                            query_string={"q": "zaragoza",
                                          "limite": 0}).status_code, 400)
        self.assertEqual(
            self.client.get("/api/v2/lineas/buscar",
                            query_string={"q": "T13",
                                          "limite": 0}).status_code, 400)
        d = self.client.get("/api/v2/paradas",
                            query_string={"q": "zaragoza",
                                          "limite": 200}).get_json()
        self.assertLessEqual(len(d["paradas"]), 50)

    def test_concesion_revisada_200_y_desconocida_404(self):
        # Ya no hay concesiones no revisadas (las 15 están
        # revisadas): filtrar por T06 sirve resultados y solo un
        # código desconocido da 404.
        for ruta, q in (("/api/v2/paradas", "zaragoza"),
                        ("/api/v2/lineas/buscar", "T06")):
            r = self.client.get(ruta, query_string={"q": q,
                                                    "concesion": "T06"})
            self.assertEqual(r.status_code, 200, ruta)
            r = self.client.get(ruta, query_string={"q": q,
                                                    "concesion": "T99"})
            self.assertEqual(r.status_code, 404, ruta)
            self.assertIn("no reconocida", r.get_json()["error"])


FIGUERUELAS_T13 = "23e01865-4125-40df-8af6-339b5347af43"
FIGUERUELAS_T14 = "796c53fa-9388-422a-8dbf-6c88f72ad191"


class FigueruelasFusionadaTests(unittest.TestCase):
    """I6: «Figueruelas. Casa Beltrán» (T13 y T14, 22,5 m) es una
    sola parada por grupo explícito en correcciones_runtime.json."""

    def setUp(self):
        self.client = app.test_client()

    def test_busqueda_figueruelas_una_sola_fila(self):
        d = self.client.get("/api/v2/paradas",
                            query_string={"q": "Figueruelas",
                                          "limite": 10}).get_json()
        filas = [p for p in d["paradas"]
                 if p["name"] == "Figueruelas. Casa Beltrán"]
        self.assertEqual(len(filas), 1)
        fila = filas[0]
        self.assertEqual(sorted(fila["concesiones"]), ["T13", "T14"])
        for linea in ("T13-09", "T13-58", "T14-03", "T14-04"):
            self.assertIn(linea, fila["lineas"])
        self.assertIn(FIGUERUELAS_T13, fila["stop_ids"])
        self.assertIn(FIGUERUELAS_T14, fila["stop_ids"])

    def test_detalle_figueruelas_devuelve_el_grupo(self):
        d = self.client.get(
            f"/api/v2/paradas/{FIGUERUELAS_T13}?concesion=T13").get_json()
        self.assertEqual(sorted(d["concesiones"]), ["T13", "T14"])
        self.assertEqual(d["linea_concesion"]["T13-09"], "T13")
        self.assertEqual(d["linea_concesion"]["T14-03"], "T14")
        self.assertEqual(len(d["paradas_fisicas"]), 2)

    def test_salidas_grupo_figueruelas_con_las_dos_concesiones(self):
        from datetime import date, timedelta
        hoy = date.today()
        fecha = None
        d = None
        for delta in range(1, 8):
            candidata = (hoy + timedelta(days=delta)).isoformat()
            r = self.client.get(
                f"/api/v2/paradas/{FIGUERUELAS_T13}/salidas"
                f"?concesion=T13&fecha={candidata}&grupo=1")
            if r.status_code != 200:
                continue
            dd = r.get_json()
            lineas = {s["linea"] for s in dd.get("salidas", [])}
            if (lineas & {"T13-09", "T13-58"}
                    and lineas & {"T14-03", "T14-04"}):
                fecha, d = candidata, dd
                break
        self.assertIsNotNone(
            fecha, "sin fecha con salidas de T13 y T14 en 7 días")
        self.assertEqual(sorted(d["concesiones"]), ["T13", "T14"])
        lineas = {s["linea"] for s in d["salidas"]}
        self.assertTrue(lineas & {"T13-09", "T13-58"})
        self.assertTrue(lineas & {"T14-03", "T14-04"})
        horas = [s["hora"] for s in d["salidas"]]
        self.assertEqual(horas, sorted(horas))

    def test_opel_ya_fusiona(self):
        # Auditoría 2026-12-12: «Opel» T13/T14 es la misma parada
        # física en la A-122 (Figueruelas); las coordenadas T13
        # caían fuera de la carretera (125 m) y se corrigieron de
        # forma duradera en correcciones. Una sola fila T13+T14.
        d = self.client.get("/api/v2/paradas",
                            query_string={"q": "Opel",
                                          "limite": 10}).get_json()
        filas = [p for p in d["paradas"] if p["name"] == "Opel"]
        self.assertEqual(len(filas), 1)
        self.assertEqual(sorted(filas[0]["concesiones"]), ["T13", "T14"])


if __name__ == "__main__":
    unittest.main()
