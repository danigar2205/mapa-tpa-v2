"""Suite nueva de la API v2 y la capa de datos (Fase 2, nucleo).

Cubre los endpoints de DESIGN.md §3.2 con datos reales, los casos de
referencia de la fase (22:00 Zaragoza->Calatayud, T13-08 por sentido,
T12-53 nota exacta, Hispanidad, T13-25/59 eliminadas), el catch-all SPA
(rutas profundas sirven la shell) y la compatibilidad con la v1 y el
mapa en vivo (/api/buses con timestamp, /api/viaje).

Estilo unittest (lo ejecutan tanto `pytest` como `unittest discover`).
"""
import unittest
from datetime import date
from pathlib import Path

from app import app
from app.data import catalogo as catalogo_mod
from app.data import correcciones as correcciones_mod
from app.dominio import horarios as horarios_mod
from app import state as state_mod

RAIZ = Path(__file__).resolve().parent.parent

DELICIAS_T13 = "0b291231-f435-4bf6-8cf5-1ba10cab0e78"  # Zaragoza Delicias (T13)
CALATAYUD_EST = "2e9df172-3660-40db-83fa-a03da770073c"  # Calatayud. Estacion
HISPANIDAD = "e57975a6-1f9f-429c-a6b0-e998dc9608da"
BLESA = "7b38f4ef-3681-46bb-b54f-cfa6259869e2"  # Blesa (T12-20 y T12-53)
TIERMAS = "corr-t01-tiermas"  # Tiermas (T01-12, solo domingos D)
NOTA_T12_53 = (
    "Reserva hasta las 13:00 h del miércoles anterior · Tels. 976 43 43 04 / "
    "976 43 43 91 · tad@autobusescampodebelchite.es · Atención: L–V 09:00–13:00 "
    "y 15:30–19:30"
)


class CapaDatosTests(unittest.TestCase):
    def test_datasets_cargan_las_15_concesiones(self):
        self.assertEqual(len(state_mod.GTFS_DATASETS), 15)
        for codigo in ("T01", "T05", "T12", "T13", "T14"):
            self.assertTrue(state_mod.GTFS_DATASETS[codigo]["has_map"])
            self.assertTrue(state_mod.GTFS_DATASETS[codigo]["has_schedules"])

    def test_conteos_de_rutas_revisadas(self):
        mapa = state_mod.GTFS_DATASETS
        self.assertEqual(len(mapa["T01"]["map"]["routes"]), 55)
        self.assertEqual(len(mapa["T13"]["map"]["routes"]), 34)
        self.assertEqual(len(mapa["T12"]["map"]["routes"]), 7)
        self.assertEqual(len(mapa["T14"]["map"]["routes"]), 16)
        self.assertEqual(len(mapa["T05"]["map"]["routes"]), 3)

    def test_rutas_eliminadas_no_existen(self):
        rutas_t13 = {
            info.get("short_name")
            for info in state_mod.GTFS_DATASETS["T13"]["map"]["routes"].values()
        }
        self.assertNotIn("T13-25", rutas_t13)
        self.assertNotIn("T13-59", rutas_t13)
        rutas_t12 = {
            info.get("short_name")
            for info in state_mod.GTFS_DATASETS["T12"]["map"]["routes"].values()
        }
        for eliminada in ("T12-04", "T12-21", "T12-22", "T12-52", "T12-54", "T12-55"):
            self.assertNotIn(eliminada, rutas_t12)
        self.assertIn("T12-56", rutas_t12)

    def test_hispanidad_nombre_y_coordenadas_del_pdf(self):
        paradas = []
        for lista in state_mod.GTFS_DATASETS["T13"]["map"]["stops"].values():
            paradas.extend(lista)
        hispanidad = {p["id"]: p for p in paradas if p["id"] == HISPANIDAD}
        self.assertEqual(len(hispanidad), 1)
        hispanidad = list(hispanidad.values())
        self.assertEqual(
            hispanidad[0]["name"],
            "Zaragoza. Vía Hispanidad (NII - CEIP Hispanidad)")
        self.assertAlmostEqual(hispanidad[0]["lat"], 41.646449, places=5)
        self.assertAlmostEqual(hispanidad[0]["lon"], -0.922940, places=5)
        self.assertFalse(any(p["name"] == "Vía Hispanidad, 80" for p in paradas))

    def test_correcciones_resumen_sin_reescribir_horarios(self):
        correc = correcciones_mod.cargar_correcciones()
        resumen = correcciones_mod.resumen_correcciones(correc)
        self.assertEqual(resumen["rutas_reconstruidas"]["T01"], 55)
        self.assertEqual(resumen["rutas_reconstruidas"]["T13"], 34)
        self.assertEqual(resumen["eliminadas"]["T13"], 2)
        self.assertEqual(resumen["lineas_a_demanda"]["T01"], 28)
        self.assertEqual(resumen["lineas_con_paradas_a_demanda"]["T13"], 21)
        self.assertEqual(resumen["telefonos_demanda"]["T13"], "976 21 93 20")
        self.assertEqual(resumen["renombres_paradas"], 1)

    def test_catalogo_v2_con_operador_y_logo(self):
        catalogo = catalogo_mod.construir_catalogo_publico_v2(
            state_mod.GTFS_DATASETS)
        self.assertEqual(len(catalogo), 15)
        por_codigo = {c["codigo"]: c for c in catalogo}
        disponibles = {c for c, v in por_codigo.items() if v["disponible"]}
        self.assertEqual(
            disponibles, {"T01", "T05", "T12", "T13", "T14"})
        self.assertEqual(por_codigo["T13"]["operador"], "Monbus")
        self.assertEqual(por_codigo["T05"]["operador"], "Ágreda Bus / ALSA")
        self.assertEqual(por_codigo["T05"]["logo"], "/static/agreda-bus.svg")
        self.assertEqual(por_codigo["T12"]["logo"], "/static/la-veloz.svg")
        self.assertFalse(por_codigo["T02"]["disponible"])
        self.assertEqual(por_codigo["T02"]["estado"], "En preparación")
        self.assertIsNone(por_codigo["T02"]["logo"])

class ApiV2EstadoConcesionesTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_estado(self):
        r = self.client.get("/api/v2/estado")
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertEqual(d["app"], "mapa-tpa-v2")
        self.assertEqual(d["concesiones_revisadas"],
                         ["T01", "T05", "T12", "T13", "T14"])
        self.assertEqual(d["tiempo_real_concesiones"], ["T05"])
        self.assertEqual(d["vigencia_gtfs_hasta"], "2027-01-03")
        self.assertIn("T05", d["feeds_rt"])
        self.assertIn("version_datos", d)

    def test_concesiones(self):
        r = self.client.get("/api/v2/concesiones")
        self.assertEqual(r.status_code, 200)
        concesiones = r.get_json()["concesiones"]
        self.assertEqual(len(concesiones), 15)
        t13 = next(c for c in concesiones if c["codigo"] == "T13")
        self.assertTrue(t13["disponible"])
        self.assertEqual(t13["operador"], "Monbus")
        self.assertTrue(t13["funciones"]["horarios"])
        self.assertFalse(t13["funciones"]["tiempo_real"])
        t05 = next(c for c in concesiones if c["codigo"] == "T05")
        self.assertTrue(t05["funciones"]["tiempo_real"])

    def test_concesion_detalle_y_404(self):
        r = self.client.get("/api/v2/concesiones/T13")
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertEqual(d["lineas"], 34)
        self.assertGreater(d["paradas"], 50)
        self.assertEqual(self.client.get("/api/v2/concesiones/T99").status_code, 404)

    def test_lineas_de_concesion(self):
        r = self.client.get("/api/v2/concesiones/T12/lineas")
        self.assertEqual(r.status_code, 200)
        lineas = r.get_json()["lineas"]
        self.assertEqual(len(lineas), 7)
        t12_53 = next(x for x in lineas if x["short_name"] == "T12-53")
        self.assertEqual(t12_53["telefono_reserva"], "976 43 43 04")
        self.assertEqual(t12_53["nota_reserva"], NOTA_T12_53)
        self.assertEqual(self.client.get("/api/v2/concesiones/T99/lineas").status_code, 404)


class ApiV2MapaRecorridoTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_mapa_t13_con_hispanidad_y_rojo_exclusivo(self):
        r = self.client.get("/api/v2/concesiones/T13/mapa")
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertEqual(d["concesion"], "T13")
        self.assertEqual(len(d["routes"]), 34)
        hispanidad = next(p for p in d["stops"] if p["id"] == HISPANIDAD)
        self.assertEqual(
            hispanidad["name"], "Zaragoza. Vía Hispanidad (NII - CEIP Hispanidad)")
        self.assertAlmostEqual(hispanidad["lat"], 41.646449, places=5)
        self.assertAlmostEqual(hispanidad["lon"], -0.92294, places=5)
        # Calatayud Estacion es mixta (T13-68 a la demanda, resto no): no va en rojo.
        calatayud = next(p for p in d["stops"] if p["id"] == CALATAYUD_EST)
        self.assertFalse(calatayud["a_demanda_exclusiva"])
        # Purujosa solo tiene servicio a la demanda: va en rojo.
        purujosa = next(p for p in d["stops"]
                        if "Purujosa" in p["name"])
        self.assertTrue(purujosa["a_demanda_exclusiva"])
        self.assertEqual(
            self.client.get("/api/v2/concesiones/T99/mapa").status_code, 404)

    def test_mapa_t05_tres_lineas(self):
        d = self.client.get("/api/v2/concesiones/T05/mapa").get_json()
        self.assertEqual(len(d["routes"]), 3)
        self.assertTrue(d["funciones"]["tiempo_real"])

    def test_recorrido_t13_08_tramo_por_sentido_completo(self):
        d = self.client.get("/api/v2/lineas/T13/T13-08/recorrido").get_json()
        self.assertEqual(d["linea"], "T13-08")
        self.assertEqual(d["telefono_reserva"], "976 21 93 20")
        sentido_purujosa = next(
            s for s in d["sentidos"] if s["destino"] == "Purujosa")
        self.assertEqual(len(sentido_purujosa["tramos_a_demanda"]), 1)
        tramo = sentido_purujosa["tramos_a_demanda"][0]
        # Todas las paradas del tramo, solo el nombre del pueblo.
        self.assertEqual(tramo["paradas_cortas"],
                         ["Tierga", "Trasobares", "Calcena", "Purujosa"])
        # Cada parada del recorrido lleva coordenadas y localidad.
        parada = sentido_purujosa["paradas"][0]
        self.assertIn("lat", parada)
        self.assertIn("localidad", parada)

    def test_recorrido_t12_53_nota_exacta_y_fecha(self):
        d = self.client.get(
            "/api/v2/lineas/T12/T12-53/recorrido?fecha=2026-12-10").get_json()
        self.assertEqual(d["nota_reserva"], NOTA_T12_53)
        self.assertEqual(d["fecha"], "2026-12-10")
        self.assertIn("hora_proxima", d["sentidos"][0]["paradas"][0])
        self.assertEqual(
            self.client.get("/api/v2/lineas/T13/T13-99/recorrido").status_code,
            404)
        self.assertEqual(
            self.client.get("/api/v2/lineas/T99/T13-01/recorrido").status_code,
            404)


class ApiV2ParadasTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_busqueda_por_texto(self):
        d = self.client.get("/api/v2/paradas?q=Hispanidad").get_json()
        self.assertEqual(len(d["paradas"]), 1)
        self.assertEqual(d["paradas"][0]["stop_id"], HISPANIDAD)
        self.assertEqual(d["paradas"][0]["concesion"], "T13")
        d = self.client.get("/api/v2/paradas?q=calatayud&limite=5").get_json()
        self.assertLessEqual(len(d["paradas"]), 5)
        self.assertGreater(len(d["paradas"]), 0)
        self.assertTrue(all("calatayud" in p["name"].lower()
                            or "calatayud" in p["localidad"].lower()
                            for p in d["paradas"]))

    def test_busqueda_cercana(self):
        d = self.client.get(
            "/api/v2/paradas?cerca=41.646449,-0.92294&radio_m=500").get_json()
        self.assertTrue(any(p["stop_id"] == HISPANIDAD for p in d["paradas"]))
        hispanidad = next(p for p in d["paradas"] if p["stop_id"] == HISPANIDAD)
        self.assertLess(hispanidad["distancia_m"], 50)
        self.assertEqual(
            self.client.get("/api/v2/paradas").status_code, 400)
        self.assertEqual(
            self.client.get("/api/v2/paradas?cerca=mal").status_code, 400)

    def test_detalle_parada(self):
        d = self.client.get(f"/api/v2/paradas/{HISPANIDAD}").get_json()
        self.assertEqual(
            d["name"], "Zaragoza. Vía Hispanidad (NII - CEIP Hispanidad)")
        self.assertEqual(d["concesion"], "T13")
        self.assertIn("T13-01", d["lineas"])
        self.assertEqual(d["localidad"], "Zaragoza")
        demanda = {x["linea"]: x for x in d["demanda_por_linea"]}
        self.assertEqual(demanda["T13-05"]["telefono"], "976 21 93 20")
        self.assertFalse(demanda["T13-01"]["a_demanda"])
        self.assertEqual(
            self.client.get("/api/v2/paradas/no-existe").status_code, 404)


class ApiV2HorariosSalidasTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_zaragoza_calatayud_22h_miercoles_si_sabado_no(self):
        # Miercoles 2026-12-09: la 22:00 Zaragoza -> Calatayud existe.
        d = self.client.get(
            f"/api/v2/paradas/{DELICIAS_T13}/horarios"
            "?concesion=T13&fecha=2026-12-09").get_json()
        h22 = [h for h in d["horarios"] if h["hora"] == "22:00"]
        self.assertEqual(len(h22), 1)
        self.assertEqual(h22[0]["linea"], "T13-01")
        self.assertEqual(h22[0]["destino"], "Calatayud")
        self.assertEqual(h22[0]["fuente"], "Horario oficial")
        # Sabado futuro 2026-12-12: no hay 22:00 (era solo LMXJV).
        d = self.client.get(
            f"/api/v2/paradas/{DELICIAS_T13}/horarios"
            "?concesion=T13&fecha=2026-12-12").get_json()
        self.assertEqual(
            [h for h in d["horarios"] if h["hora"] == "22:00"], [])

    def test_dias_de_servicio_a_nivel_de_dominio(self):
        # El viaje de las 22:00 que sirve el miercoles: activo el
        # miercoles 2026-12-09 (LMXJV) e inactivo el sabado 2026-12-05.
        d = self.client.get(
            f"/api/v2/paradas/{DELICIAS_T13}/horarios"
            "?concesion=T13&fecha=2026-12-09").get_json()
        trip_id = [h for h in d["horarios"] if h["hora"] == "22:00"][0]["trip_id"]
        dataset = state_mod.obtener_dataset_gtfs("T13")
        horario = dataset["schedule"]
        service_id = next(
            r["service_id"] for r in horario["stop_times"]
            if r["trip_id"] == trip_id)
        self.assertTrue(horarios_mod.servicio_activo_gtfs(
            service_id, date(2026, 12, 9), horario))
        self.assertFalse(horarios_mod.servicio_activo_gtfs(
            service_id, date(2026, 12, 5), horario))

    def test_calatayud_zaragoza_2030_jueves_si_sabado_no(self):
        d = self.client.get(
            f"/api/v2/paradas/{CALATAYUD_EST}/horarios"
            "?concesion=T13&fecha=2026-12-10").get_json()
        h = [x for x in d["horarios"] if x["hora"] == "20:30"]
        self.assertEqual(len(h), 1)
        self.assertEqual(h[0]["destino"], "Zaragoza")
        d = self.client.get(
            f"/api/v2/paradas/{CALATAYUD_EST}/horarios"
            "?concesion=T13&fecha=2026-12-12").get_json()
        self.assertEqual(
            [x for x in d["horarios"] if x["hora"] == "20:30"], [])

    def test_horarios_t13_08_desde_calatayud_lleva_tramo(self):
        d = self.client.get(
            f"/api/v2/paradas/{CALATAYUD_EST}/horarios"
            "?concesion=T13&fecha=2026-12-10").get_json()
        salidas = [h for h in d["horarios"] if h["linea"] == "T13-08"]
        self.assertTrue(salidas)
        con_tramo = [h for h in salidas if h["tramo_a_demanda"]]
        self.assertTrue(con_tramo)
        tramo = con_tramo[0]["tramo_a_demanda"][0]
        self.assertEqual(tramo["paradas_cortas"],
                         ["Tierga", "Trasobares", "Calcena", "Purujosa"])

    def test_horarios_rechazan_fecha_fuera_de_vigencia(self):
        r = self.client.get(
            f"/api/v2/paradas/{CALATAYUD_EST}/horarios"
            "?concesion=T13&fecha=2027-06-01")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(
            r.get_json()["vigencia_gtfs_hasta"], "2027-01-03")

    def test_salidas_unificadas_sin_tiempo_real_en_t13(self):
        d = self.client.get(
            f"/api/v2/paradas/{DELICIAS_T13}/salidas"
            "?concesion=T13&fecha=2026-12-09").get_json()
        self.assertEqual(d["fecha"], "2026-12-09")
        self.assertFalse(d["tiempo_real_disponible"])
        h22 = [s for s in d["salidas"] if s["hora"] == "22:00"]
        self.assertEqual(len(h22), 1)
        self.assertEqual(h22[0]["fuente"], "Horario oficial")

    def test_salidas_blesa_t12_53_nota_exacta_y_tramo_de_una_parada(self):
        # Blesa, jueves 2026-12-10 (vista Parada): la T12-53 es a la
        # demanda y lleva la nota exacta del PDF; su tramo es solo
        # Blesa. La T12-20, en la misma parada, no es a la demanda.
        d = self.client.get(
            f"/api/v2/paradas/{BLESA}/salidas"
            "?concesion=T12&fecha=2026-12-10").get_json()
        demanda = [s for s in d["salidas"] if s["linea"] == "T12-53"]
        self.assertTrue(demanda)
        for salida in demanda:
            self.assertTrue(salida["a_demanda"])
            self.assertEqual(salida["nota_reserva"], NOTA_T12_53)
            self.assertEqual(salida["telefono_reserva"], "976 43 43 04")
            self.assertEqual(
                [t["paradas_cortas"] for t in salida["tramo_a_demanda"]],
                [["Blesa"]])
        normal = [s for s in d["salidas"] if s["linea"] == "T12-20"]
        self.assertTrue(normal)
        for salida in normal:
            self.assertFalse(salida["a_demanda"])
            self.assertEqual(salida["nota_reserva"], "")
            self.assertEqual(salida["tramo_a_demanda"], [])

    def test_salidas_calatayud_t13_08_tramo_completo(self):
        # Calatayud, jueves 2026-12-10 (vista Parada): la T13-08 desde
        # Calatayud no es a la demanda en origen, pero su tramo hacia
        # Purujosa enumera las cuatro paradas (no solo los extremos).
        d = self.client.get(
            f"/api/v2/paradas/{CALATAYUD_EST}/salidas"
            "?concesion=T13&fecha=2026-12-10").get_json()
        salidas = [s for s in d["salidas"] if s["linea"] == "T13-08"]
        self.assertTrue(salidas)
        con_tramo = [s for s in salidas if s["tramo_a_demanda"]]
        self.assertTrue(con_tramo)
        self.assertEqual(
            con_tramo[0]["tramo_a_demanda"][0]["paradas_cortas"],
            ["Tierga", "Trasobares", "Calcena", "Purujosa"])
        self.assertEqual(
            con_tramo[0]["telefono_reserva"], "976 21 93 20")

    def test_salidas_sin_servicio_devuelven_proxima_fecha(self):
        # Tiermas (T01-12) un miércoles: sin salidas, con próxima
        # fecha disponible (el botón «Ver próximo servicio» de la
        # vista Parada usa este campo).
        d = self.client.get(
            f"/api/v2/paradas/{TIERMAS}/salidas"
            "?concesion=T01&fecha=2026-12-09").get_json()
        self.assertEqual(d["salidas"], [])
        self.assertEqual(d["proxima_fecha_disponible"], "2026-12-10")

    def test_salidas_rechazan_fecha_fuera_de_vigencia(self):
        r = self.client.get(
            f"/api/v2/paradas/{DELICIAS_T13}/salidas"
            "?concesion=T13&fecha=2027-06-01")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(
            r.get_json()["vigencia_gtfs_hasta"], "2027-01-03")

    def test_salidas_fusionan_tiempo_real_y_deduplican(self):
        from unittest.mock import patch
        from datetime import datetime
        from zoneinfo import ZoneInfo

        hoy = datetime.now(ZoneInfo("Europe/Madrid")).date().isoformat()
        programada = {
            "linea": "T05-01", "destino": "Fraga", "sentido": "Fraga",
            "headsign": "Fraga - Zaragoza por Pueblos", "hora": "18:31",
            "timestamp": 1765305060, "a_demanda": False,
            "telefono_reserva": "", "nota_reserva": "",
            "tramo_a_demanda": [], "direccion": "1", "direction_id": 1,
            "trip_id": "trip-fusion", "fuente": "Horario oficial",
        }
        llegada_rt = dict(programada)
        llegada_rt.update({
            "minutos": 3, "timestamp": 1765305240,
            "retraso_segundos": 180, "fuente": "Tiempo real",
            "vehicle_id": "999",
        })
        llegada_solo_rt = {
            "linea": "T05-01", "destino": "Zaragoza", "sentido": "Zaragoza",
            "headsign": "Fraga - Zaragoza por Pueblos", "hora": "19:42",
            "minutos": 60, "timestamp": 1765309320,
            "retraso_segundos": None, "fuente": "Tiempo real",
            "trip_id": "trip-solo-rt", "direccion": "0", "direction_id": 0,
            "vehicle_id": "888",
        }
        payload_horarios = {
            "fecha": hoy, "horarios": [dict(programada)],
            "vigencia_gtfs_hasta": "2027-01-03",
            "proxima_fecha_disponible": None,
        }
        with patch("app.api.v2.obtener_horarios_parada",
                   return_value=(200, payload_horarios)), patch(
            "app.gtfsrt.llegadas.obtener_llegadas_en_tiempo_real",
            return_value={
                "llegadas": [llegada_rt, llegada_solo_rt],
                "tiempo_real_disponible": True,
                "actualizado": "20:00:00",
            },
        ):
            d = self.client.get(
                "/api/v2/paradas/8ddaeb32-d3d4-4d85-85b9-b553093d0507/salidas"
                "?concesion=T05").get_json()
        self.assertEqual(d["fecha"], hoy)
        self.assertTrue(d["tiempo_real_disponible"])
        self.assertEqual(d["actualizado"], "20:00:00")
        # El viaje programado aparece una sola vez, con los datos RT.
        fusionadas = [s for s in d["salidas"]
                      if s["trip_id"] == "trip-fusion"]
        self.assertEqual(len(fusionadas), 1)
        self.assertEqual(fusionadas[0]["fuente"], "Tiempo real")
        self.assertEqual(fusionadas[0]["minutos"], 3)
        self.assertEqual(fusionadas[0]["retraso_segundos"], 180)
        self.assertEqual(fusionadas[0]["vehicle_id"], "999")
        self.assertEqual(fusionadas[0]["hora"], "18:31")
        # La llegada solo-RT se anade como salida nueva.
        solo_rt = [s for s in d["salidas"]
                   if s["trip_id"] == "trip-solo-rt"]
        self.assertEqual(len(solo_rt), 1)
        self.assertEqual(solo_rt[0]["fuente"], "Tiempo real")
        self.assertEqual(len(d["salidas"]), 2)


class ApiV2VehiculosViajeTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_vehiculos_concesion_desconocida_404_y_sin_feed_200_vacio(self):
        self.assertEqual(
            self.client.get("/api/v2/vehiculos?concesion=T99").status_code,
            404)
        r = self.client.get("/api/v2/vehiculos?concesion=T01")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), [])

    def test_vehiculos_t05_con_feed_simulado(self):
        from unittest.mock import patch
        from types import SimpleNamespace

        from google.transit import gtfs_realtime_pb2

        dataset = state_mod.obtener_dataset_gtfs("T05")
        route_id = next(iter(dataset["map"]["routes"]))
        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        entidad = feed.entity.add()
        entidad.id = "ent-1"
        entidad.vehicle.trip.trip_id = "trip-prueba"
        entidad.vehicle.trip.route_id = route_id
        entidad.vehicle.vehicle.id = "veh-1"
        entidad.vehicle.vehicle.label = "Coche 7"
        entidad.vehicle.position.latitude = 41.6
        entidad.vehicle.position.longitude = -0.9
        contenido = feed.SerializeToString()

        def fake_cache(url, familia, ttl, headers, timeout):
            return SimpleNamespace(status_code=200, content=contenido)

        with patch("app.gtfsrt.cliente.obtener_respuesta_cacheada",
                   side_effect=fake_cache), \
                patch("app.gtfsrt.llegadas.obtener_estimaciones_tripupdates",
                      return_value={}):
            r = self.client.get("/api/v2/vehiculos?concesion=T05")
        self.assertEqual(r.status_code, 200)
        buses = r.get_json()
        self.assertEqual(len(buses), 1)
        bus = buses[0]
        self.assertEqual(bus["coche"], "Coche 7")
        self.assertEqual(bus["linea"], "T05-01")
        self.assertEqual(bus["retraso"], "Sin datos")
        self.assertEqual(bus["proxima_parada"], "En trayecto")
        self.assertAlmostEqual(bus["lat"], 41.6, places=4)
        # Filtro por linea.
        with patch("app.gtfsrt.cliente.obtener_respuesta_cacheada",
                   side_effect=fake_cache), \
                patch("app.gtfsrt.llegadas.obtener_estimaciones_tripupdates",
                      return_value={}):
            r = self.client.get(
                "/api/v2/vehiculos?concesion=T05&linea=T05-20")
        self.assertEqual(r.get_json(), [])

    def test_vehiculos_t05_feed_caido_503(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        with patch("app.gtfsrt.cliente.obtener_respuesta_cacheada",
                   return_value=SimpleNamespace(status_code=0, content=b"")):
            r = self.client.get("/api/v2/vehiculos?concesion=T05")
        self.assertEqual(r.status_code, 503)

    def test_viaje_404_y_sin_datos_en_vivo(self):
        self.assertEqual(
            self.client.get("/api/v2/viaje/T05/no-existe").status_code, 404)
        from unittest.mock import patch
        from types import SimpleNamespace
        dataset = state_mod.obtener_dataset_gtfs("T05")
        trip_id = dataset["schedule"]["stop_times"][0]["trip_id"]
        with patch("app.gtfsrt.cliente.obtener_respuesta_cacheada",
                   return_value=SimpleNamespace(status_code=0, content=b"")):
            r = self.client.get(f"/api/v2/viaje/T05/{trip_id}")
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertTrue(d["paradas"])
        self.assertTrue(all(p["estimada"] is None for p in d["paradas"]))
        self.assertEqual(d["retraso"], "Sin datos")


class ApiV2BuzonTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_buzon_estado_sin_configuracion(self):
        from unittest.mock import patch
        with patch.dict("os.environ", {}, clear=True):
            r = self.client.get("/api/v2/buzon/estado")
        self.assertEqual(r.get_json(), {"disponible": False})

    def test_buzon_honeypot_no_envia(self):
        r = self.client.post("/api/v2/buzon", json={
            "tipo": "sugerencia", "asunto": "Asunto de prueba",
            "mensaje": "Mensaje de prueba con mas de veinte caracteres.",
            "website": "http://spam.example",
        })
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["ok"])

    def test_buzon_valida_asunto_corto(self):
        from unittest.mock import patch
        with patch.dict("os.environ",
                        {"BUZON_RESEND_API_KEY": "re_clave_de_prueba"},
                        clear=True):
            r = self.client.post("/api/v2/buzon", json={
                "tipo": "sugerencia", "asunto": "x",
                "mensaje": "Mensaje de prueba con mas de veinte caracteres.",
            })
        self.assertEqual(r.status_code, 400)


class CompatV1YMapaEnVivoTests(unittest.TestCase):
    """La v2 convive con los endpoints del mapa en vivo (no se renombran)."""
    def setUp(self):
        self.client = app.test_client()

    def test_api_mapa_v1_igual_que_v2(self):
        v1 = self.client.get("/api/mapa/T13").get_json()
        v2 = self.client.get("/api/v2/concesiones/T13/mapa").get_json()
        self.assertEqual(len(v1["routes"]), len(v2["routes"]))
        self.assertEqual(len(v1["stops"]), len(v2["stops"]))
        self.assertEqual(v1["concesion"], v2["concesion"])

    def test_api_v1_shim(self):
        self.assertEqual(
            self.client.get("/api/v1/concesiones").status_code, 200)
        self.assertEqual(
            self.client.get("/api/v1/mapa/T05").status_code, 200)

    def test_buses_v1_con_timestamp(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        from google.transit import gtfs_realtime_pb2
        dataset = state_mod.obtener_dataset_gtfs("T05")
        route_id = next(iter(dataset["map"]["routes"]))
        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        entidad = feed.entity.add()
        entidad.id = "ent-1"
        entidad.vehicle.trip.trip_id = "trip-prueba"
        entidad.vehicle.trip.route_id = route_id
        entidad.vehicle.vehicle.label = "Coche 7"
        entidad.vehicle.position.latitude = 41.6
        entidad.vehicle.position.longitude = -0.9
        entidad.vehicle.timestamp = 1765300000
        contenido = feed.SerializeToString()
        with patch("app.gtfsrt.cliente.obtener_respuesta_cacheada",
                   return_value=SimpleNamespace(status_code=200, content=contenido)), \
                patch("app.gtfsrt.llegadas.obtener_estimaciones_tripupdates",
                      return_value={}):
            buses = self.client.get("/api/buses/T05").get_json()
        self.assertEqual(len(buses), 1)
        self.assertIn("timestamp", buses[0])
        self.assertEqual(buses[0]["timestamp"], 1765300000)

    def test_viaje_v1_sigue(self):
        self.assertEqual(
            self.client.get("/api/viaje/T05/no-existe").status_code, 404)


class CatchAllSpaTests(unittest.TestCase):
    """Rutas profundas sirven la shell (recarga / enlace compartido)."""
    def setUp(self):
        self.client = app.test_client()

    def test_rutas_de_vista_devuelven_la_shell(self):
        for ruta in ("/", "/mapa/T05", "/mapa/T13",
                     "/linea/T13/T13-01", "/linea/T12/T12-53",
                     f"/parada/T05/8ddaeb32-d3d4-4d85-85b9-b553093d0507",
                     f"/parada/T13/{CALATAYUD_EST}",
                     "/bus/T05/trip-de-ejemplo",
                     "/planificar", "/favoritos", "/buzon", "/avanza"):
            r = self.client.get(ruta)
            self.assertEqual(r.status_code, 200, ruta)
            self.assertIn("Mapa TPA", r.get_data(as_text=True))

    def test_router_spa_navega_sin_recargar_y_escucha_atras(self):
        # Fase 3: el router está cableado en la shell (History API,
        # evento mapatpa:navegar, popstate para el botón Atrás) y los
        # marcadores navegan a su vista en vez de abrir popups.
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn('<script src="/static/js/router.js"></script>', html)
        self.assertIn('addEventListener("mapatpa:navegar"', html)
        self.assertIn("MapaTPARouter.navegar", html)
        self.assertIn('MapaTPARouter.navegar("/parada/"', html)
        self.assertIn('MapaTPARouter.navegar("/bus/"', html)
        self.assertIn('MapaTPARouter.navegar("/linea/"', html)
        self.assertIn('MapaTPARouter.navegar("/buzon")', html)
        self.assertNotIn("bindPopup", html)
        texto_router = (RAIZ / "static" / "js" / "router.js").read_text(
            encoding="utf-8")
        self.assertIn("pushState", texto_router)
        self.assertIn("popstate", texto_router)
        self.assertIn("mapatpa:navegar", texto_router)
        self.assertIn("replaceState", texto_router)

    def test_vistas_horarios_y_buzon_en_la_shell(self):
        # Fase 3: la vista Parada (selector de fecha + próximo
        # servicio + demanda por sentido), la vista Línea (recorrido
        # con tramo completo) y el formulario del buzón viven en la
        # misma zona de contenido, sin popups ni paneles apilados.
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn('id="selectorFecha"', html)
        self.assertIn("stop-next-service-button", html)
        self.assertIn("/api/v2/paradas/", html)
        self.assertIn("/salidas", html)
        self.assertIn('id="recorrido-linea"', html)
        self.assertIn("mostrarRecorridoLinea", html)
        self.assertIn("actualizarRecorridoLinea", html)
        self.assertIn("textoTramoDemanda(tramo)", html)
        self.assertIn("Tramo a la demanda", html)
        self.assertIn('id="form-buzon"', html)
        self.assertIn('id="btn-abrir-buzon"', html)
        self.assertIn("Buzón de sugerencias y quejas", html)

    def test_rutas_desconocidas_son_404(self):
        self.assertEqual(self.client.get("/ruta-inexistente").status_code, 404)
        self.assertEqual(self.client.get("/api/inexistente").status_code, 404)
        self.assertEqual(
            self.client.get("/api/v2/inexistente").status_code, 404)

    def test_router_js_define_todas_las_vistas(self):
        texto = (RAIZ / "static" / "js" / "router.js").read_text(encoding="utf-8")
        for vista in ("inicio", "mapa", "parada", "linea", "bus",
                      "planificar", "favoritos", "buzon", "avanza"):
            self.assertIn(f'"{vista}"', texto)
        for ruta in ("/mapa/", "/parada/", "/linea/", "/bus/",
                     "/planificar", "/favoritos", "/buzon", "/avanza"):
            self.assertIn(ruta, texto)
        self.assertIn("pushState", texto)
        self.assertIn("popstate", texto)


if __name__ == "__main__":
    unittest.main()
