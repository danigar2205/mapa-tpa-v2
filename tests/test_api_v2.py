"""Suite nueva de la API v2 y la capa de datos (Fase 2, nucleo).

Cubre los endpoints de DESIGN.md §3.2 con datos reales, los casos de
referencia de la fase (22:00 Zaragoza->Calatayud, T13-08 por sentido,
T12-53 nota exacta, Hispanidad, T13-25/59 eliminadas), el catch-all SPA
(rutas profundas sirven la shell) y la compatibilidad con la v1 y el
mapa en vivo (/api/buses con timestamp, /api/viaje).

Estilo unittest (lo ejecutan tanto `pytest` como `unittest discover`).
"""
import copy
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app import app
from app.data import catalogo as catalogo_mod
from app.data import correcciones as correcciones_mod
from app.dominio import horarios as horarios_mod
from app import state as state_mod

RAIZ = Path(__file__).resolve().parent.parent


def _congelar_hora(fija):
    """Congela app.api.v2.datetime.now() en `fija` (datetime con zona).

    Para simular una hora concreta (p. ej. las 21:00 para la
    expedición en camino, o las 23:51 para el servicio terminado)
    sin depender de la hora real de ejecución. Devuelve el patcher
    (usar como context manager o con start()/stop()).
    """
    class _Reloj(datetime):
        @classmethod
        def now(cls, tz=None):
            return fija

    return patch("app.api.v2.datetime", _Reloj)


# Hoy en los tests de recorrido: miércoles 2026-12-09 a las 12:00. Las
# fechas fijas de esos tests (2026-12-10, 2026-12-11) siguen siendo
# futuras y el recorrido no las rechaza como pasadas (I12).
HOY_MEDIODIA = datetime(2026, 12, 9, 12, 0, tzinfo=ZoneInfo("Europe/Madrid"))


def _proximo_jueves():
    """Próximo jueves estrictamente futuro (Europe/Madrid). La T12-53
    solo circula los jueves y su única salida desde Blesa es a las
    08:30: con fecha fija 2026-12-10 el test fallaba en cuanto pasaba
    esa hora. El servicio de los jueves es el mismo dentro de la
    vigencia del GTFS (hasta 2027-01-03)."""
    hoy = datetime.now(ZoneInfo("Europe/Madrid")).date()
    d = hoy + timedelta(days=1)
    while d.weekday() != 3:
        d += timedelta(days=1)
    return d.isoformat()


JUEVES = _proximo_jueves()


def _proximo_miercoles():
    """Próximo miércoles estrictamente futuro (Europe/Madrid). Las
    fechas fijas 2026-12-09/10 caducan: la API ya no devuelve salidas
    de días pasados (ni de hoy una vez pasada la hora), así que los
    tests de horarios usan el próximo miércoles/jueves. El servicio
    LMXJV es el mismo dentro de la vigencia del GTFS (2027-01-03)."""
    hoy = datetime.now(ZoneInfo("Europe/Madrid")).date()
    d = hoy + timedelta(days=1)
    while d.weekday() != 2:
        d += timedelta(days=1)
    return d.isoformat()


MIERCOLES = _proximo_miercoles()
SABADO_TRAS_MIERCOLES = (
    date.fromisoformat(MIERCOLES) + timedelta(days=3)).isoformat()
SABADO_TRAS_JUEVES = (
    date.fromisoformat(JUEVES) + timedelta(days=2)).isoformat()

DELICIAS_T13 = "0b291231-f435-4bf6-8cf5-1ba10cab0e78"  # Zaragoza Delicias (T13)
CALATAYUD_EST = "2e9df172-3660-40db-83fa-a03da770073c"  # Calatayud. Estacion
HISPANIDAD = "e57975a6-1f9f-429c-a6b0-e998dc9608da"
BLESA = "7b38f4ef-3681-46bb-b54f-cfa6259869e2"  # Blesa (T12-20 y T12-53)
TIERMAS = "corr-t01-tiermas"  # Tiermas (T01-12, solo domingos D)
TIERGA = "820f7ed5-8ef5-469e-8dbd-c21f28e6add2"  # Tierga (T13-07/08/57)
NOTA_T12_53 = (
    "Reserva hasta las 13:00 h del miércoles anterior · Tels. 976 43 43 04 / "
    "976 43 43 91 · tad@autobusescampodebelchite.es · Atención: L–V 09:00–13:00 "
    "y 15:30–19:30"
)


class CapaDatosTests(unittest.TestCase):
    def test_datasets_cargan_las_15_concesiones(self):
        self.assertEqual(len(state_mod.GTFS_DATASETS), 15)
        for codigo in ("T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15"):
            self.assertTrue(state_mod.GTFS_DATASETS[codigo]["has_map"])
            self.assertTrue(state_mod.GTFS_DATASETS[codigo]["has_schedules"])

    def test_conteos_de_rutas_revisadas(self):
        mapa = state_mod.GTFS_DATASETS
        self.assertEqual(len(mapa["T01"]["map"]["routes"]), 55)
        self.assertEqual(len(mapa["T13"]["map"]["routes"]), 34)
        self.assertEqual(len(mapa["T12"]["map"]["routes"]), 7)
        self.assertEqual(len(mapa["T14"]["map"]["routes"]), 16)
        self.assertEqual(len(mapa["T05"]["map"]["routes"]), 3)
        self.assertEqual(len(mapa["T02"]["map"]["routes"]), 45)
        self.assertEqual(len(mapa["T03"]["map"]["routes"]), 33)
        self.assertEqual(len(mapa["T04"]["map"]["routes"]), 19)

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
        rutas_t03 = {
            info.get("short_name")
            for info in state_mod.GTFS_DATASETS["T03"]["map"]["routes"].values()
        }
        self.assertNotIn("T03-11", rutas_t03)  # no está en el PDF oficial
        rutas_t02 = {
            info.get("short_name")
            for info in state_mod.GTFS_DATASETS["T02"]["map"]["routes"].values()
        }
        self.assertIn("T02-83", rutas_t02)  # nueva, solo en el PDF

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
        # 29 renombres hasta la T15 + 6 paradas-calle de las nuevas
        # concesiones sin localidad (Cesáreo Alierta x4 en T06,
        # Camino de la Escaleruela en T09, Violante de Hungría en T11).
        self.assertEqual(resumen["renombres_paradas"], 278)
        self.assertEqual(resumen["rutas_reconstruidas"]["T02"], 45)
        self.assertEqual(resumen["rutas_reconstruidas"]["T03"], 33)
        self.assertEqual(resumen["eliminadas"]["T03"], 1)
        self.assertEqual(resumen["lineas_a_demanda"]["T02"], 32)
        self.assertEqual(resumen["lineas_a_demanda"]["T03"], 2)
        self.assertEqual(resumen["telefonos_demanda"]["T02"], "619 35 85 17")
        self.assertEqual(resumen["telefonos_demanda"]["T03"], "607.361.730")
        # T06/T07/T08/T09/T10/T11/T15 reconstruidas desde sus PDF
        # (2026-12-12): rutas, eliminadas, demanda y teléfonos.
        for codigo, rutas in (("T06", 24), ("T07", 20), ("T08", 13),
                              ("T09", 15), ("T10", 16), ("T11", 33),
                              ("T15", 19)):
            self.assertEqual(
                resumen["rutas_reconstruidas"][codigo], rutas, codigo)
        self.assertEqual(resumen["eliminadas"]["T06"], 2)
        for codigo in ("T07", "T08", "T09", "T10", "T11", "T15"):
            self.assertEqual(resumen["eliminadas"][codigo], 0, codigo)
        for codigo, lineas in (("T06", 2), ("T07", 10), ("T08", 6),
                               ("T09", 7), ("T10", 4), ("T11", 6),
                               ("T15", 4)):
            self.assertEqual(
                resumen["lineas_a_demanda"][codigo], lineas, codigo)
        self.assertEqual(resumen["telefonos_demanda"]["T06"], "976 229 886")
        self.assertEqual(resumen["telefonos_demanda"]["T07"], "976 229 886")
        self.assertEqual(resumen["telefonos_demanda"]["T08"], "978 84 35 38")
        self.assertEqual(resumen["telefonos_demanda"]["T09"], "976 21 93 20")
        self.assertEqual(resumen["telefonos_demanda"]["T10"], "628 617 310")
        self.assertEqual(resumen["telefonos_demanda"]["T11"], "976 505 032")
        self.assertEqual(resumen["telefonos_demanda"]["T15"], "976660980")

    def test_catalogo_v2_con_operador_y_logo(self):
        catalogo = catalogo_mod.construir_catalogo_publico_v2(
            state_mod.GTFS_DATASETS)
        self.assertEqual(len(catalogo), 15)
        por_codigo = {c["codigo"]: c for c in catalogo}
        disponibles = {c for c, v in por_codigo.items() if v["disponible"]}
        self.assertEqual(
            disponibles,
            {"T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15"})
        self.assertEqual(por_codigo["T13"]["operador"], "Monbus")
        self.assertEqual(por_codigo["T05"]["operador"], "Ágreda Bus / ALSA")
        self.assertEqual(por_codigo["T05"]["logo"], "/static/agreda-bus.svg")
        self.assertEqual(por_codigo["T12"]["logo"], "/static/la-veloz.svg")
        # T02/T03 revisadas desde sus PDF (2026-12-12): disponibles,
        # sin logo propio.
        self.assertTrue(por_codigo["T02"]["disponible"])
        self.assertNotEqual(por_codigo["T02"]["estado"], "En preparación")
        self.assertIsNone(por_codigo["T02"]["logo"])
        self.assertTrue(por_codigo["T03"]["disponible"])

class ApiV2EstadoConcesionesTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_estado(self):
        r = self.client.get("/api/v2/estado")
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertEqual(d["app"], "mapa-tpa-v2")
        self.assertEqual(d["concesiones_revisadas"],
                         ["T01", "T02", "T03", "T04", "T05", "T06",
                          "T07", "T08", "T09", "T10", "T11", "T12",
                          "T13", "T14", "T15"])
        self.assertEqual(d["tiempo_real_concesiones"], ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15"])
        self.assertEqual(d["vigencia_gtfs_hasta"], "2027-01-03")
        self.assertIn("GMV", d["feeds_rt"])
        self.assertIn("concesiones_en_feed", d)
        self.assertIn("version_datos", d)

    def test_estado_nunca_500_aunque_falle_una_parte(self):
        """El 2026-12-12 la primera petición a /api/v2/estado en
        frío devolvió HTTP 500 en vivo. La causa raíz era el tick
        síncrono en before_request (ver test_registro_vivo), pero
        además el handler debe degradar por partes y responder
        siempre 200: es el endpoint de salud."""
        # Vigencia/versión se cachean por despliegue (2026-12-13):
        # limpiar la caché para simular el primer cálculo fallando.
        from app.api import v2 as v2_mod
        v2_mod._CACHE_ESTADO_DATOS = None
        with patch("app.api.v2.correcciones.cargar_correcciones",
                   side_effect=RuntimeError("boom")):
            r = self.client.get("/api/v2/estado")
        self.assertEqual(r.status_code, 200)
        self.assertIn("version_datos", r.get_json())

        v2_mod._CACHE_ESTADO_DATOS = None
        with patch("app.api.v2.horarios.obtener_vigencia_gtfs",
                   side_effect=RuntimeError("boom")):
            r = self.client.get("/api/v2/estado")
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.get_json()["vigencia_gtfs_hasta"])

        # Entrada rara en la caché de feeds (timestamp None): ese
        # feed sale como «error» y el resto responde igual.
        from app import config as config_mod
        url = (config_mod.FUENTES_GTFSRT_POR_CONCESION["T05"]
               ["vehiclepositions"][0])
        clave = ("vehiclepositions", url)
        anterior = state_mod.CACHE_RESPUESTAS_GTFSRT.get(clave)
        state_mod.CACHE_RESPUESTAS_GTFSRT[clave] = {
            "timestamp": None, "status_code": 200, "content": b"x"}
        try:
            r = self.client.get("/api/v2/estado")
        finally:
            if anterior is None:
                state_mod.CACHE_RESPUESTAS_GTFSRT.pop(clave, None)
            else:
                state_mod.CACHE_RESPUESTAS_GTFSRT[clave] = anterior
        self.assertEqual(r.status_code, 200)
        self.assertEqual(
            r.get_json()["feeds_rt"]["GMV"]["vehiclepositions"],
            "error")

    def test_concesiones(self):
        r = self.client.get("/api/v2/concesiones")
        self.assertEqual(r.status_code, 200)
        concesiones = r.get_json()["concesiones"]
        self.assertEqual(len(concesiones), 15)
        t13 = next(c for c in concesiones if c["codigo"] == "T13")
        self.assertTrue(t13["disponible"])
        self.assertEqual(t13["operador"], "Monbus")
        self.assertTrue(t13["funciones"]["horarios"])
        # Preparada para tiempo real: si GMV publica la T13,
        # aparece sin tocar código (hoy el feed solo trae T05).
        self.assertTrue(t13["funciones"]["tiempo_real"])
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
        self._parche_reloj = _congelar_hora(HOY_MEDIODIA)
        self._parche_reloj.start()
        self.addCleanup(self._parche_reloj.stop)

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
        # Miércoles (próximo, LMXJV): la 22:00 Zaragoza -> Calatayud
        # existe. Sábado siguiente: no hay 22:00 (era solo LMXJV).
        d = self.client.get(
            f"/api/v2/paradas/{DELICIAS_T13}/horarios"
            f"?concesion=T13&fecha={MIERCOLES}").get_json()
        h22 = [h for h in d["horarios"] if h["hora"] == "22:00"]
        self.assertEqual(len(h22), 1)
        self.assertEqual(h22[0]["linea"], "T13-01")
        self.assertEqual(h22[0]["destino"], "Calatayud")
        self.assertEqual(h22[0]["fuente"], "Horario oficial")
        d = self.client.get(
            f"/api/v2/paradas/{DELICIAS_T13}/horarios"
            f"?concesion=T13&fecha={SABADO_TRAS_MIERCOLES}").get_json()
        self.assertEqual(
            [h for h in d["horarios"] if h["hora"] == "22:00"], [])

    def test_dias_de_servicio_a_nivel_de_dominio(self):
        # El viaje de las 22:00 que sirve el miércoles: activo el
        # miércoles 2026-12-09 (LMXJV) e inactivo el sábado 2026-12-05.
        # La llamada a la API usa el próximo miércoles (la fecha fija
        # caduca: la API no devuelve salidas de días pasados).
        d = self.client.get(
            f"/api/v2/paradas/{DELICIAS_T13}/horarios"
            f"?concesion=T13&fecha={MIERCOLES}").get_json()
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
        # Jueves (próximo, LMXJV): la 20:30 Calatayud -> Zaragoza
        # existe. Sábado siguiente: no hay 20:30.
        d = self.client.get(
            f"/api/v2/paradas/{CALATAYUD_EST}/horarios"
            f"?concesion=T13&fecha={JUEVES}").get_json()
        h = [x for x in d["horarios"] if x["hora"] == "20:30"]
        self.assertEqual(len(h), 1)
        self.assertEqual(h[0]["destino"], "Zaragoza")
        d = self.client.get(
            f"/api/v2/paradas/{CALATAYUD_EST}/horarios"
            f"?concesion=T13&fecha={SABADO_TRAS_JUEVES}").get_json()
        self.assertEqual(
            [x for x in d["horarios"] if x["hora"] == "20:30"], [])

    def test_horarios_t13_08_desde_calatayud_lleva_tramo(self):
        # Jueves (próximo): la T13-08 desde Calatayud lleva su tramo
        # a la demanda hacia Purujosa.
        d = self.client.get(
            f"/api/v2/paradas/{CALATAYUD_EST}/horarios"
            f"?concesion=T13&fecha={JUEVES}").get_json()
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
            f"?concesion=T13&fecha={MIERCOLES}").get_json()
        self.assertEqual(d["fecha"], MIERCOLES)
        self.assertFalse(d["tiempo_real_disponible"])
        h22 = [s for s in d["salidas"] if s["hora"] == "22:00"]
        self.assertEqual(len(h22), 1)
        self.assertEqual(h22[0]["fuente"], "Horario oficial")

    def test_salidas_blesa_t12_53_nota_exacta_y_tramo_de_una_parada(self):
        # Blesa, un jueves (vista Parada): la T12-53 es a la
        # demanda y lleva la nota exacta del PDF; su tramo es solo
        # Blesa. La T12-20, en la misma parada, no es a la demanda.
        d = self.client.get(
            f"/api/v2/paradas/{BLESA}/salidas"
            f"?concesion=T12&fecha={JUEVES}").get_json()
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
        # Calatayud, jueves (próximo, vista Parada): la T13-08 desde
        # Calatayud no es a la demanda en origen, pero su tramo hacia
        # Purujosa enumera las cuatro paradas (no solo los extremos).
        d = self.client.get(
            f"/api/v2/paradas/{CALATAYUD_EST}/salidas"
            f"?concesion=T13&fecha={JUEVES}").get_json()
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
        # Tierga (T13-07/08/57, a la demanda): primer día futuro sin
        # salidas -> [] con próxima fecha disponible (el botón «Ver
        # próximo servicio» de la vista Parada usa este campo). La
        # fecha es dinámica: Tierga no tiene servicio los sábados.
        from datetime import timedelta
        hoy = date.today()
        fecha = None
        d = None
        for delta in range(1, 8):
            candidata = (hoy + timedelta(days=delta)).isoformat()
            r = self.client.get(
                f"/api/v2/paradas/{TIERGA}/salidas"
                f"?concesion=T13&fecha={candidata}")
            if r.status_code != 200:
                continue
            dd = r.get_json()
            if dd["salidas"] == []:
                fecha, d = candidata, dd
                break
        self.assertIsNotNone(fecha, "sin día sin servicio en 7 días")
        self.assertEqual(d["salidas"], [])
        self.assertIsNotNone(d["proxima_fecha_disponible"])
        self.assertGreater(d["proxima_fecha_disponible"], fecha)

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
        # El mock va en app.api.paradas: get_salidas_parada usa la
        # función importada en ese espacio de nombres, no la de
        # app.api.v2 (parchear ahí no aplicaba y el test solo pasaba
        # de noche, cuando no quedaban salidas reales).
        with patch("app.api.paradas.obtener_horarios_parada",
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

        def fake_cache(url, familia, ttl, headers, timeout, **kwargs):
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


class DetalleViajeHoraRealTests(unittest.TestCase):
    """Detalle del viaje con hora real registrada (registro en vivo).

    Tiempo congelado: jueves 2026-12-10 a las 23:00 Europe/Madrid,
    día en el que circula el viaje T05-01 Fraga 07:30 -> Zaragoza.
    A esa hora todas sus paradas son «pasada» y el feed ya no estima
    ninguna, así que la hora real solo puede venir del registro (o de
    una estimación pasada del feed). Sin red: TripUpdates, estimaciones
    y vehículo se parchean a {} / None.
    """

    TRIP = "787c4db4-43b1-4f46-9537-03b0305d67f4"
    FIJA = datetime(2026, 12, 10, 23, 0, tzinfo=ZoneInfo("Europe/Madrid"))

    def setUp(self):
        self.client = app.test_client()
        from app.gtfsrt import registro as registro_mod
        from app.gtfsrt import vehiculos as vehiculos_mod
        self.registro = registro_mod
        self.vehiculos = vehiculos_mod
        # El registro no expone reseteo: se guarda/restaura el store en
        # memoria (no se toca el fichero en disco).
        self._store_copia = copy.deepcopy(registro_mod._store)
        self._sucio_copia = registro_mod._sucio
        # Aislamiento: sin pasos de otros tests en memoria.
        with registro_mod._BLOQUEO:
            registro_mod._store.clear()
            registro_mod._store.update({
                "fecha": registro_mod._hoy_iso(),
                "pasos": {}, "ocupaciones": {}})

        fija = self.FIJA
        real_dt = datetime

        class _Reloj(real_dt):
            @classmethod
            def now(cls, tz=None):
                return fija

            @classmethod
            def strptime(cls, *args, **kwargs):
                return real_dt.strptime(*args, **kwargs)

            @classmethod
            def combine(cls, *args, **kwargs):
                return real_dt.combine(*args, **kwargs)

            @classmethod
            def fromtimestamp(cls, *args, **kwargs):
                return real_dt.fromtimestamp(*args, **kwargs)

        self._patchers = [
            patch("app.gtfsrt.vehiculos.datetime", _Reloj),
            patch("app.gtfsrt.vehiculos.time.time",
                  return_value=int(fija.timestamp())),
            patch("app.gtfsrt.vehiculos.obtener_actualizaciones_viaje_tripupdates",
                  return_value={}),
            patch("app.gtfsrt.vehiculos.llegadas.obtener_estimaciones_tripupdates",
                  return_value={}),
            patch("app.gtfsrt.vehiculos.obtener_vehiculo_viaje_gtfsrt",
                  return_value=None),
            # Por si vehiculos se importó antes de existir registro.
            patch("app.gtfsrt.vehiculos.registro", registro_mod),
        ]
        for parche in self._patchers:
            parche.start()

        # stop_ids reales del viaje, resueltos desde el dataset.
        dataset = state_mod.obtener_dataset_gtfs("T05")
        registros = [
            r for r in dataset["schedule"]["stop_times"]
            if str(r.get("trip_id")) == self.TRIP
        ]
        seq = horarios_mod.secuencia_lookup_viaje(dataset, self.TRIP)
        registros.sort(
            key=lambda r: seq.get(str(r.get("stop_id") or ""), 10 ** 9))
        self.registros = registros
        self.fraga_stop = str(registros[0]["stop_id"])
        self.assertEqual(registros[0].get("departure_time"), "07:30:00")

    def tearDown(self):
        for parche in self._patchers:
            parche.stop()
        with self.registro._BLOQUEO:
            self.registro._store.clear()
            self.registro._store.update(self._store_copia)
            self.registro._sucio = self._sucio_copia

    def _epoch(self, hora, minuto):
        return int(datetime(
            2026, 12, 10, hora, minuto,
            tzinfo=ZoneInfo("Europe/Madrid")).timestamp())

    def _detalle(self):
        codigo, payload = self.vehiculos.obtener_detalle_viaje(
            "T05", self.TRIP)
        self.assertEqual(codigo, 200)
        return payload

    def test_pasada_con_paso_registrado_ensena_hora_real_y_retraso(self):
        self.assertTrue(self.registro.registrar_paso(
            self.TRIP, self.fraga_stop, self._epoch(7, 31)))
        d = self._detalle()
        fraga = d["paradas"][0]
        self.assertEqual(fraga["stop_id"], self.fraga_stop)
        self.assertEqual(fraga["programada"], "07:30")
        self.assertEqual(fraga["estado"], "pasada")
        self.assertIsNone(fraga["estimada"])
        self.assertEqual(fraga["hora_real"], "07:31")
        self.assertEqual(fraga["retraso_segundos"], 60)

    def test_sin_paso_registrado_hora_real_none_y_comportamiento_actual(self):
        d = self._detalle()
        fraga = d["paradas"][0]
        self.assertEqual(fraga["estado"], "pasada")
        self.assertIsNone(fraga["hora_real"])
        self.assertIsNone(fraga["estimada"])
        self.assertIsNone(fraga["retraso_segundos"])
        self.assertTrue(all(p["hora_real"] is None for p in d["paradas"]))

    def test_estimada_pasada_del_feed_como_hora_real_sin_registro(self):
        epoch_0731 = self._epoch(7, 31)
        with patch(
                "app.gtfsrt.vehiculos.obtener_actualizaciones_viaje_tripupdates",
                return_value={self.fraga_stop: (epoch_0731, 60)}):
            d = self._detalle()
        fraga = d["paradas"][0]
        self.assertEqual(fraga["estado"], "pasada")
        self.assertEqual(fraga["estimada"], "07:31")
        self.assertEqual(fraga["hora_real"], "07:31")
        # Con hora del feed se conserva el retraso del feed.
        self.assertEqual(fraga["retraso_segundos"], 60)

    def _detalle_adelantado_0720(self, actualizaciones):
        fija = datetime(2026, 12, 10, 7, 20,
                        tzinfo=ZoneInfo("Europe/Madrid"))
        real_dt = datetime

        class _Reloj(real_dt):
            @classmethod
            def now(cls, tz=None):
                return fija

            @classmethod
            def strptime(cls, *args, **kwargs):
                return real_dt.strptime(*args, **kwargs)

            @classmethod
            def combine(cls, *args, **kwargs):
                return real_dt.combine(*args, **kwargs)

            @classmethod
            def fromtimestamp(cls, *args, **kwargs):
                return real_dt.fromtimestamp(*args, **kwargs)

        with patch("app.gtfsrt.vehiculos.datetime", _Reloj), patch(
                "app.gtfsrt.vehiculos.time.time",
                return_value=int(fija.timestamp())), patch(
                "app.gtfsrt.vehiculos."
                "obtener_actualizaciones_viaje_tripupdates",
                return_value=actualizaciones):
            return self._detalle()

    def test_adelantado_con_registro_no_queda_pendiente_programado(self):
        # Fraga programada 07:30; a las 07:20 ya consta el paso
        # observado de las 07:18. Debe salir pasada con su hora real.
        self.assertTrue(self.registro.registrar_paso(
            self.TRIP, self.fraga_stop, self._epoch(7, 18)))
        segunda = str(self.registros[1]["stop_id"])
        d = self._detalle_adelantado_0720(
            {segunda: (self._epoch(7, 45), -300)})
        fraga = d["paradas"][0]
        self.assertEqual(fraga["programada"], "07:30")
        self.assertEqual(fraga["estado"], "pasada")
        self.assertEqual(fraga["hora_real"], "07:18")
        self.assertEqual(fraga["texto_paso"],
                         "pasó a las 07:18 · hora real")
        self.assertEqual(fraga["retraso_segundos"], -720)
        self.assertNotEqual(d["paradas"][1]["estado"], "pasada")

    def test_adelantado_sin_registro_feed_solo_posteriores(self):
        tercera = str(self.registros[2]["stop_id"])
        d = self._detalle_adelantado_0720(
            {tercera: (self._epoch(8, 0), -600)})
        self.assertEqual(d["paradas"][0]["estado"], "pasada")
        self.assertEqual(d["paradas"][1]["estado"], "pasada")
        self.assertIsNone(d["paradas"][0]["hora_real"])
        self.assertEqual(d["paradas"][0]["texto_paso"],
                         "ya pasó · sin registro de paso")
        self.assertEqual(d["paradas"][0]["nota_paso"],
                         "ya pasó · sin registro de paso")
        self.assertNotEqual(d["paradas"][2]["estado"], "pasada")

    def test_paso_estimado_gps_se_distigue_del_observado(self):
        # Paso por GPS: misma hora en el detalle, pero rotulada
        # como estimación, nunca como hora real observada.
        self.assertTrue(self.registro.registrar_paso(
            self.TRIP, self.fraga_stop, self._epoch(7, 31),
            fuente="gps"))
        d = self._detalle()
        fraga = d["paradas"][0]
        self.assertEqual(fraga["hora_real"], "07:31")
        self.assertEqual(fraga["fuente_hora_real"], "gps")
        self.assertTrue(fraga["hora_real_estimada_gps"])
        self.assertEqual(fraga["texto_paso"],
                         "pasó sobre las 07:31 · estimado")
        self.assertIsNone(fraga["nota_paso"])

    # -- Corte del feed y reaparición más adelante (2026-12-13) --
    TRIP_VUELTA = "87ef1eeb-751d-485e-b799-940065662bb8"

    def _detalle_vuelta(self, fija, vehiculo):
        real_dt = datetime

        class _Reloj(real_dt):
            @classmethod
            def now(cls, tz=None):
                return fija

            @classmethod
            def strptime(cls, *args, **kwargs):
                return real_dt.strptime(*args, **kwargs)

            @classmethod
            def combine(cls, *args, **kwargs):
                return real_dt.combine(*args, **kwargs)

            @classmethod
            def fromtimestamp(cls, *args, **kwargs):
                return real_dt.fromtimestamp(*args, **kwargs)

        with patch("app.gtfsrt.vehiculos.datetime", _Reloj), patch(
                "app.gtfsrt.vehiculos.time.time",
                return_value=int(fija.timestamp())), patch(
                "app.gtfsrt.vehiculos."
                "obtener_actualizaciones_viaje_tripupdates",
                return_value={}), patch(
                "app.gtfsrt.vehiculos."
                "obtener_vehiculo_viaje_gtfsrt",
                return_value=vehiculo):
            codigo, payload = self.vehiculos.obtener_detalle_viaje(
                "T05", self.TRIP_VUELTA)
        self.assertEqual(codigo, 200)
        return payload

    def test_corte_feed_reaparece_en_destino_sin_proxima_por_reloj(self):
        # Captura de Daniel 2026-12-13 19:43/19:47: vuelta a
        # Zaragoza, Alfajarín pasado 19:27 (-11), corte del feed y
        # reaparición ya en Delicias. La Puebla/Lugarico no pueden
        # salir como próxima según el horario programado.
        paradas_viaje = self.vehiculos._paradas_ordenadas_viaje(
            "T05", self.TRIP_VUELTA)
        por_nombre = {p["nombre"]: p for p in paradas_viaje}
        self.assertEqual(
            [p["nombre"] for p in paradas_viaje[-5:]],
            ["Nuez de Ebro. Avenida Zaragoza, 1",
             "Alfajarín. Avenida Europa 127",
             "La Puebla Alfindén",
             "Lugarico de Cerdán",
             "Zaragoza. Estación Intermodal"])
        epoch_alfajarin = int(datetime(
            2026, 12, 13, 19, 27,
            tzinfo=ZoneInfo("Europe/Madrid")).timestamp())
        self.assertTrue(self.registro.registrar_paso(
            self.TRIP_VUELTA,
            por_nombre["Alfajarín. Avenida Europa 127"]["stop_id"],
            epoch_alfajarin))
        for hora, minuto in ((19, 43), (19, 47)):
            fija = datetime(
                2026, 12, 13, hora, minuto,
                tzinfo=ZoneInfo("Europe/Madrid"))
            vehiculo = {
                "lat": 41.66001892089844, "lon": -0.9101277589797974,
                "timestamp": int(fija.timestamp()) - 30,
            }
            d = self._detalle_vuelta(fija, vehiculo)
            por_nombre_det = {p["nombre"]: p for p in d["paradas"]}
            # Nuez, anterior a Alfajarín registrado: pasada sin
            # hora inventada.
            nuez = por_nombre_det["Nuez de Ebro. Avenida Zaragoza, 1"]
            self.assertEqual(nuez["estado"], "pasada")
            self.assertIsNone(nuez["hora_real"])
            self.assertEqual(
                por_nombre_det["Alfajarín. Avenida Europa 127"]
                ["hora_real"], "19:27")
            for nombre in ("La Puebla Alfindén",
                           "Lugarico de Cerdán",
                           "Zaragoza. Estación Intermodal"):
                self.assertEqual(
                    por_nombre_det[nombre]["estado"], "pasada",
                    (hora, minuto, nombre))
                self.assertIsNone(
                    por_nombre_det[nombre]["hora_real"], nombre)
            self.assertFalse(any(
                p["estado"] == "proxima" for p in d["paradas"]))

    def test_proxima_sale_de_la_posicion_no_del_reloj(self):
        # Con retraso: a las 19:50 el horario ya habría pasado La
        # Puebla (19:43), pero el GPS sigue entre Alfajarín y La
        # Puebla: la próxima es La Puebla, no Lugarico.
        fija = datetime(
            2026, 12, 13, 19, 50,
            tzinfo=ZoneInfo("Europe/Madrid"))
        vehiculo = {
            "lat": 41.6225, "lon": -0.7265,
            "timestamp": int(fija.timestamp()) - 20,
        }
        d = self._detalle_vuelta(fija, vehiculo)
        por_nombre = {p["nombre"]: p for p in d["paradas"]}
        self.assertEqual(
            por_nombre["La Puebla Alfindén"]["estado"], "proxima")
        self.assertEqual(
            por_nombre["Lugarico de Cerdán"]["estado"], "futura")

    def test_endpoint_viaje_devuelve_hora_real(self):
        self.assertTrue(self.registro.registrar_paso(
            self.TRIP, self.fraga_stop, self._epoch(7, 31)))
        r = self.client.get(f"/api/v2/viaje/T05/{self.TRIP}")
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        fraga = d["paradas"][0]
        self.assertEqual(fraga["stop_id"], self.fraga_stop)
        self.assertEqual(fraga["estado"], "pasada")
        self.assertEqual(fraga["hora_real"], "07:31")
        self.assertEqual(fraga["retraso_segundos"], 60)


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

    def test_rutas_desconocidas_sirven_la_shell(self):
        # I14: una URL desconocida sirve la shell (el router muestra
        # «En preparación» o Inicio), no un JSON 404 crudo. Las rutas
        # /api/* que no existen siguen siendo JSON 404.
        for ruta in ("/noexiste", "/foo/bar", "/ruta-inexistente"):
            r = self.client.get(ruta)
            self.assertEqual(r.status_code, 200, ruta)
            self.assertIn("text/html", r.content_type)
            self.assertIn("Mapa TPA", r.get_data(as_text=True))
        r = self.client.get("/api/inexistente")
        self.assertEqual(r.status_code, 404)
        self.assertIn("application/json", r.content_type)
        self.assertEqual(
            self.client.get("/api/v2/inexistente").status_code, 404)
        r = self.client.get("/static/no-existe.js")
        self.assertEqual(r.status_code, 404)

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


class ConcesionesRevisadasTests(unittest.TestCase):
    """I1, actualizado 2026-12-12: ya están revisadas las 15
    concesiones (T06/T07/T08/T09/T10/T11/T15 reconstruidas desde sus
    PDF), así que los ocho endpoints sirven también la T06 y el
    catálogo las lista todas disponibles. La puerta I1 sigue
    existiendo para códigos desconocidos (404)."""

    def setUp(self):
        self.client = app.test_client()
        dataset_t06 = state_mod.obtener_dataset_gtfs("T06")
        self.stop_t06 = next(
            iter(dataset_t06["map"]["stops"].values()))[0]["id"]
        self.trip_t06 = dataset_t06["schedule"]["stop_times"][0]["trip_id"]

    def test_t06_da_200_en_los_ocho_endpoints(self):
        self.assertEqual(
            self.client.get("/api/mapa/T06").status_code, 200)
        self.assertEqual(
            self.client.get(
                "/api/v2/lineas/T06/T06-01/recorrido").status_code, 200)
        self.assertEqual(
            self.client.get(
                f"/api/v2/paradas/{self.stop_t06}/salidas"
                "?concesion=T06").status_code, 200)
        self.assertEqual(
            self.client.get(
                f"/api/v2/paradas/{self.stop_t06}"
                "?concesion=T06").status_code, 200)
        self.assertEqual(
            self.client.get(
                f"/api/v2/viaje/T06/{self.trip_t06}").status_code, 200)
        # Extensión I1: horarios, llegadas y líneas de la concesión.
        self.assertEqual(
            self.client.get(
                f"/api/v2/paradas/{self.stop_t06}/horarios"
                "?concesion=T06").status_code, 200)
        self.assertEqual(
            self.client.get(
                f"/api/v2/paradas/{self.stop_t06}/llegadas"
                "?concesion=T06").status_code, 200)
        self.assertEqual(
            self.client.get("/api/v2/concesiones/T06/lineas").status_code,
            200)

    def test_shim_api_horarios_y_llegadas_sirven_la_t06(self):
        self.assertEqual(
            self.client.get(
                f"/api/paradas/{self.stop_t06}/horarios"
                f"?concesion=T06&fecha={JUEVES}").status_code, 200)
        self.assertEqual(
            self.client.get(
                f"/api/paradas/{self.stop_t06}/llegadas"
                "?concesion=T06").status_code, 200)

    def test_t06_da_200_tambien_por_el_shim_v1(self):
        # El shim delega en los mismos handlers.
        self.assertEqual(
            self.client.get("/api/recorrido/T06/T06-01").status_code, 200)
        self.assertEqual(
            self.client.get(f"/api/viaje/T06/{self.trip_t06}").status_code,
            200)

    def test_desconocida_da_404_en_los_endpoints(self):
        # Ya no hay concesiones no revisadas: la puerta I1 solo
        # rechaza códigos que no existen.
        self.assertEqual(
            self.client.get("/api/mapa/T99").status_code, 404)
        self.assertEqual(
            self.client.get(
                "/api/v2/lineas/T99/T99-01/recorrido").status_code, 404)
        self.assertEqual(
            self.client.get("/api/v2/concesiones/T99/lineas").status_code,
            404)

    def test_t13_sigue_200_en_los_ocho_endpoints(self):
        self.assertEqual(
            self.client.get("/api/v2/concesiones/T13/mapa").status_code,
            200)
        self.assertEqual(
            self.client.get(
                "/api/v2/lineas/T13/T13-01/recorrido").status_code, 200)
        self.assertEqual(
            self.client.get(
                f"/api/v2/paradas/{DELICIAS_T13}/salidas"
                f"?concesion=T13&fecha={JUEVES}").status_code, 200)
        self.assertEqual(
            self.client.get(
                f"/api/v2/paradas/{DELICIAS_T13}").status_code, 200)
        dataset = state_mod.obtener_dataset_gtfs("T13")
        trip_t13 = dataset["schedule"]["stop_times"][0]["trip_id"]
        self.assertEqual(
            self.client.get(
                f"/api/v2/viaje/T13/{trip_t13}?fecha={JUEVES}"
            ).status_code, 200)
        # Extensión I1: horarios, llegadas y líneas de la concesión.
        self.assertEqual(
            self.client.get(
                f"/api/v2/paradas/{DELICIAS_T13}/horarios"
                f"?concesion=T13&fecha={JUEVES}").status_code, 200)
        self.assertEqual(
            self.client.get(
                f"/api/v2/paradas/{DELICIAS_T13}/llegadas"
                "?concesion=T13").status_code, 200)
        self.assertEqual(
            self.client.get("/api/v2/concesiones/T13/lineas").status_code,
            200)

    def test_catalogo_lista_las_15_concesiones_disponibles(self):
        concesiones = self.client.get(
            "/api/v2/concesiones").get_json()["concesiones"]
        self.assertEqual(len(concesiones), 15)
        self.assertTrue(all(c["disponible"] for c in concesiones))
        self.assertFalse(any(c["estado"] == "En preparación"
                             for c in concesiones))
        t06 = next(c for c in concesiones if c["codigo"] == "T06")
        self.assertTrue(t06["disponible"])

    def test_grupo_fusionado_delicias_sigue_funcionando(self):
        # Delicias agrupa las paradas de las concesiones que paran
        # en la Intermodal; con las 15 revisadas el grupo incluye
        # también T06, T11 y T15 (verificado en los datasets: las
        # tres tienen parada «Zaragoza. Estación Intermodal» en el
        # grupo fusionado).
        d = self.client.get(
            f"/api/v2/paradas/{DELICIAS_T13}").get_json()
        self.assertEqual(d["name"], "Zaragoza. Estación Intermodal")
        self.assertEqual(
            sorted(d["concesiones"]),
            ["T01", "T04", "T05", "T06", "T11", "T12", "T13", "T14",
             "T15"])


class RecorridoServicioHoyTests(unittest.TestCase):
    """I8 (servicio_hoy/terminado) e I12 (validación de fecha)."""

    def setUp(self):
        self.client = app.test_client()

    def test_terminado_de_noche_hoy_si_manana_no(self):
        # 23:51 del miércoles: la última T13-01 termina 23:30.
        with _congelar_hora(datetime(
                2026, 12, 9, 23, 51, tzinfo=ZoneInfo("Europe/Madrid"))):
            d = self.client.get(
                "/api/v2/lineas/T13/T13-01/recorrido"
                "?fecha=2026-12-09").get_json()
            self.assertTrue(d["servicio_hoy"])
            self.assertTrue(d["terminado"])
            d = self.client.get(
                "/api/v2/lineas/T13/T13-01/recorrido"
                "?fecha=2026-12-10").get_json()
            self.assertTrue(d["servicio_hoy"])
            self.assertFalse(d["terminado"])
            self.assertIsNone(d["proxima_fecha_disponible"])

    def test_a_mediodia_hoy_no_esta_terminado(self):
        with _congelar_hora(HOY_MEDIODIA):
            d = self.client.get(
                "/api/v2/lineas/T13/T13-01/recorrido"
                "?fecha=2026-12-09").get_json()
            self.assertTrue(d["servicio_hoy"])
            self.assertFalse(d["terminado"])

    def test_sin_servicio_ese_dia_con_proxima_fecha(self):
        # La T12-53 no circula el viernes 2026-12-11; la próxima es
        # el jueves 2026-12-17. Sin horas inventadas.
        with _congelar_hora(HOY_MEDIODIA):
            d = self.client.get(
                "/api/v2/lineas/T12/T12-53/recorrido"
                "?fecha=2026-12-11").get_json()
            self.assertFalse(d["servicio_hoy"])
            self.assertFalse(d["terminado"])
            self.assertEqual(d["proxima_fecha_disponible"], "2026-12-17")
            self.assertTrue(all(
                p["hora_proxima"] is None
                for s in d["sentidos"] for p in s["paradas"]))

    def test_fecha_fuera_de_vigencia_400(self):
        with _congelar_hora(HOY_MEDIODIA):
            r = self.client.get(
                "/api/v2/lineas/T13/T13-01/recorrido?fecha=2027-01-10")
            self.assertEqual(r.status_code, 400)
            d = r.get_json()
            self.assertIn("vigencia", d["error"])
            self.assertEqual(d["vigencia_gtfs_hasta"], "2027-01-03")
            self.assertIsNone(d["proxima_fecha_disponible"])
            self.assertNotIn("sentidos", d)

    def test_fecha_pasada_400_con_proxima_fecha(self):
        with _congelar_hora(HOY_MEDIODIA):
            r = self.client.get(
                "/api/v2/lineas/T13/T13-01/recorrido?fecha=2026-12-08")
            self.assertEqual(r.status_code, 400)
            d = r.get_json()
            self.assertIn("pasó", d["error"])
            self.assertEqual(d["vigencia_gtfs_hasta"], "2027-01-03")
            self.assertEqual(d["proxima_fecha_disponible"], "2026-12-09")

    def test_fecha_invalida_400(self):
        r = self.client.get(
            "/api/v2/lineas/T13/T13-01/recorrido?fecha=09-12-2026")
        self.assertEqual(r.status_code, 400)


class ViajeFechaTests(unittest.TestCase):
    """M4: el detalle de viaje lleva la fecha pedida y si circula."""

    TRIP_T01_12 = "corr-T01-T01-12-0-005-6c9feba8"

    def setUp(self):
        self.client = app.test_client()

    def test_viaje_fecha_y_circula_ese_dia(self):
        # Ese viaje de la T01-12 circula el martes 2026-12-08 y el
        # domingo 2026-12-13, pero no el jueves 2026-12-10. Sin
        # fecha se usa hoy y el campo fecha va en el payload.
        from unittest.mock import patch
        from types import SimpleNamespace
        with patch("app.gtfsrt.cliente.obtener_respuesta_cacheada",
                   return_value=SimpleNamespace(status_code=0,
                                                content=b"")):
            for fecha, circula in (("2026-12-08", True),
                                   ("2026-12-13", True),
                                   ("2026-12-10", False)):
                r = self.client.get(
                    f"/api/v2/viaje/T01/{self.TRIP_T01_12}?fecha={fecha}")
                self.assertEqual(r.status_code, 200, fecha)
                d = r.get_json()
                self.assertEqual(d["fecha"], fecha)
                self.assertEqual(d["servicio_hoy"], circula, fecha)
                self.assertTrue(d["paradas"])

    def test_viaje_fecha_invalida_400(self):
        r = self.client.get(
            f"/api/v2/viaje/T01/{self.TRIP_T01_12}?fecha=mal")
        self.assertEqual(r.status_code, 400)


class MezclaTiempoRealTests(unittest.TestCase):
    """I11 (pasado retira la salida) y M8 (tramo en llegadas solo-RT).

    Con datos simulados: de noche el feed viene vacío y no se puede
    verificar en vivo; queda pendiente de verificación en horario de
    servicio.
    """

    def setUp(self):
        self.client = app.test_client()

    def test_pasado_retira_la_salida_programada(self):
        from unittest.mock import patch
        from app.api.paradas import _mezclar_tiempo_real
        programada_pasada = {
            "linea": "T05-01", "destino": "Fraga", "sentido": "Fraga",
            "headsign": "Fraga - Zaragoza por Pueblos", "hora": "18:31",
            "timestamp": 1765305060, "a_demanda": False,
            "telefono_reserva": "", "nota_reserva": "",
            "tramo_a_demanda": [], "direccion": "1", "direction_id": 1,
            "trip_id": "trip-pasado", "fuente": "Horario oficial",
        }
        programada_futura = dict(programada_pasada)
        programada_futura.update({
            "hora": "19:42", "timestamp": 1765309320,
            "trip_id": "trip-futuro", "direccion": "0", "direction_id": 0,
        })
        rt = {
            "llegadas": [
                {"linea": "T05-01", "destino": "Fraga",
                 "sentido": "Fraga", "headsign": "Fraga - Zaragoza",
                 "hora": "18:25", "minutos": 0, "timestamp": 1765304700,
                 "retraso_segundos": -360, "pasado": True,
                 "fuente": "Tiempo real", "trip_id": "trip-pasado",
                 "direccion": "1", "direction_id": 1,
                 "vehicle_id": "999"},
                {"linea": "T05-01", "destino": "Zaragoza",
                 "sentido": "Zaragoza", "headsign": "Fraga - Zaragoza",
                 "hora": "19:42", "minutos": 60, "timestamp": 1765309320,
                 "retraso_segundos": None, "pasado": False,
                 "fuente": "Tiempo real", "trip_id": "trip-futuro",
                 "direccion": "0", "direction_id": 0,
                 "vehicle_id": "888"},
            ],
            "tiempo_real_disponible": True,
            "actualizado": "18:30:00",
        }
        salidas = [dict(programada_pasada), dict(programada_futura)]
        with patch(
                "app.gtfsrt.llegadas.obtener_llegadas_en_tiempo_real",
                return_value=rt):
            disponible, actualizado = _mezclar_tiempo_real(
                salidas, "T05",
                "8ddaeb32-d3d4-4d85-85b9-b553093d0507", "")
        self.assertTrue(disponible)
        self.assertEqual(actualizado, "18:30:00")
        # El autobús adelantado que ya pasó no se muestra como
        # «Llegando»: su salida programada se retira.
        self.assertEqual([s["trip_id"] for s in salidas], ["trip-futuro"])
        self.assertEqual(salidas[0]["fuente"], "Tiempo real")
        self.assertFalse(salidas[0]["pasado"])

    def test_paso_registrado_adelantado_retira_programada_sin_feed(self):
        # El feed ya no publica la parada (o no responde): si el
        # registro observó el paso antes de la hora programada, la
        # salida no reaparece como «Horario oficial». La segunda
        # pasada futura del mismo viaje se conserva.
        import time
        from unittest.mock import patch
        from app.api.paradas import _mezclar_tiempo_real
        ahora = int(time.time())
        base = {
            "linea": "T05-01", "concesion": "T05", "destino": "Fraga",
            "sentido": "Fraga", "hora": "18:31",
            "timestamp": ahora + 600, "a_demanda": False,
            "telefono_reserva": "", "nota_reserva": "",
            "tramo_a_demanda": [], "direccion": "1", "direction_id": 1,
            "trip_id": "trip-adelantado", "fuente": "Horario oficial",
        }
        segunda = dict(base, hora="20:31", timestamp=ahora + 7800)
        salidas = [dict(base), segunda]
        rt = {"llegadas": [], "tiempo_real_disponible": False,
              "actualizado": None}
        with patch(
                "app.gtfsrt.llegadas.obtener_llegadas_en_tiempo_real",
                return_value=rt), patch(
                "app.api.paradas.registro_rt.hora_real_paso",
                return_value=ahora - 300):
            _mezclar_tiempo_real(
                salidas, "T05",
                "8ddaeb32-d3d4-4d85-85b9-b553093d0507", "")
        self.assertEqual(len(salidas), 1)
        self.assertEqual(salidas[0]["timestamp"], ahora + 7800)
        self.assertEqual(salidas[0]["fuente"], "Horario oficial")

    def test_pasado_y_segunda_pasada_futura_mismo_viaje(self):
        import time
        from unittest.mock import patch
        from app.api.paradas import _mezclar_tiempo_real
        ahora = int(time.time())
        base = {
            "linea": "T05-01", "concesion": "T05", "destino": "Fraga",
            "sentido": "Fraga", "hora": "18:31",
            "timestamp": ahora + 600, "a_demanda": False,
            "telefono_reserva": "", "nota_reserva": "",
            "tramo_a_demanda": [], "direccion": "1", "direction_id": 1,
            "trip_id": "trip-dos-pasadas", "fuente": "Horario oficial",
        }
        salidas = [dict(base),
                   dict(base, hora="20:31", timestamp=ahora + 7800)]
        rt = {
            "llegadas": [
                {"linea": "T05-01", "destino": "Fraga",
                 "sentido": "Fraga", "hora": "18:25", "minutos": 0,
                 "timestamp": ahora - 300, "retraso_segundos": -900,
                 "pasado": True, "fuente": "Tiempo real",
                 "trip_id": "trip-dos-pasadas", "direccion": "1",
                 "direction_id": 1, "vehicle_id": "999"},
                {"linea": "T05-01", "destino": "Fraga",
                 "sentido": "Fraga", "hora": "20:29", "minutos": 120,
                 "timestamp": ahora + 7680, "retraso_segundos": -120,
                 "pasado": False, "fuente": "Tiempo real",
                 "trip_id": "trip-dos-pasadas", "direccion": "1",
                 "direction_id": 1, "vehicle_id": "999"},
            ],
            "tiempo_real_disponible": True,
            "actualizado": "18:30:00",
        }
        with patch(
                "app.gtfsrt.llegadas.obtener_llegadas_en_tiempo_real",
                return_value=rt), patch(
                "app.api.paradas.registro_rt.hora_real_paso",
                return_value=None):
            _mezclar_tiempo_real(
                salidas, "T05",
                "8ddaeb32-d3d4-4d85-85b9-b553093d0507", "")
        self.assertEqual(len(salidas), 1)
        self.assertEqual(salidas[0]["timestamp"], ahora + 7680)
        self.assertEqual(salidas[0]["fuente"], "Tiempo real")

    def test_llegada_solo_rt_lleva_tramo_a_demanda(self):
        from unittest.mock import patch
        from app.api.paradas import _mezclar_tiempo_real
        llegada = {
            "linea": "T13-08", "destino": "Purujosa",
            "sentido": "Purujosa", "headsign": "Calatayud - Purujosa",
            "hora": "10:00", "minutos": 5, "timestamp": 1765274400,
            "retraso_segundos": 0, "pasado": False,
            "fuente": "Tiempo real", "trip_id": "trip-rt-t1308",
            "direccion": "1", "direction_id": 1, "vehicle_id": "1",
        }
        rt = {"llegadas": [llegada], "tiempo_real_disponible": True,
              "actualizado": "09:55:00"}
        salidas = []
        with patch(
                "app.gtfsrt.llegadas.obtener_llegadas_en_tiempo_real",
                return_value=rt):
            _mezclar_tiempo_real(salidas, "T13", CALATAYUD_EST, "")
        self.assertEqual(len(salidas), 1)
        self.assertEqual(salidas[0]["fuente"], "Tiempo real")
        self.assertEqual(
            [t["paradas_cortas"] for t in salidas[0]["tramo_a_demanda"]],
            [["Tierga", "Trasobares", "Calcena", "Purujosa"]])
        self.assertEqual(salidas[0]["telefono_reserva"], "976 21 93 20")

    def test_llegada_solo_rt_pasada_no_se_anade(self):
        from unittest.mock import patch
        from app.api.paradas import _mezclar_tiempo_real
        llegada = {
            "linea": "T05-01", "destino": "Fraga", "sentido": "Fraga",
            "headsign": "Fraga - Zaragoza", "hora": "18:25",
            "minutos": 0, "timestamp": 1765304700,
            "retraso_segundos": -360, "pasado": True,
            "fuente": "Tiempo real", "trip_id": "trip-rt-pasado",
            "direccion": "1", "direction_id": 1, "vehicle_id": "999",
        }
        rt = {"llegadas": [llegada], "tiempo_real_disponible": True,
              "actualizado": "18:30:00"}
        salidas = []
        with patch(
                "app.gtfsrt.llegadas.obtener_llegadas_en_tiempo_real",
                return_value=rt):
            _mezclar_tiempo_real(
                salidas, "T05",
                "8ddaeb32-d3d4-4d85-85b9-b553093d0507", "")
        self.assertEqual(salidas, [])


class PlanificadorFechaTests(unittest.TestCase):
    """M13: el planificador no acepta fechas pasadas y distingue
    antes-del-inicio / después-del-fin fuera de vigencia."""

    def setUp(self):
        self.client = app.test_client()

    def _planificar(self, fecha, hora="07:00"):
        return self.client.post("/api/v2/rutas/planificar", json={
            "origen": {"stop_id": DELICIAS_T13, "concesion": "T13"},
            "destino": {"stop_id": CALATAYUD_EST, "concesion": "T13"},
            "fecha": fecha, "hora": hora})

    def test_fecha_pasada_400(self):
        r = self._planificar("2026-12-08")
        self.assertEqual(r.status_code, 400)
        self.assertIn("anterior a hoy", r.get_json()["error"])

    def test_fecha_futura_fuera_de_vigencia_despues_del_fin(self):
        r = self._planificar("2027-01-10")
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertEqual(d["opciones"], [])
        self.assertIn("servicio", d["motivo"].lower())
        self.assertEqual(d["fuera_de_vigencia"], "despues_del_fin")
        self.assertEqual(d["vigencia_inicio"], "2026-12-03")
        self.assertEqual(d["vigencia_fin"], "2027-01-03")

    def test_fecha_valida_sin_fuera_de_vigencia(self):
        # Primera fecha futura con ruta Zaragoza -> Calatayud
        # (dinámica: la fecha fija caduca).
        hoy = date.today()
        fecha = None
        for delta in range(1, 8):
            candidata = (hoy + timedelta(days=delta)).isoformat()
            r = self._planificar(candidata)
            if r.status_code == 200 and r.get_json()["opciones"]:
                fecha = candidata
                break
        self.assertIsNotNone(fecha, "sin fecha con ruta en 7 días")
        d = r.get_json()
        self.assertNotIn("fuera_de_vigencia", d)
        self.assertEqual(d["fecha"], fecha)


if __name__ == "__main__":
    unittest.main()
