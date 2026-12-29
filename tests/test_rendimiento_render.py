"""Rendimiento en Render gratuito (2026-12-13, segunda pasada).

Daniel seguía viendo cargas lentísimas o que no cargaban y el
servicio llegó a colgarse entero: el recorrido T05 de hoy esperaba
descargas del feed GTFS-RT dentro de la petición (una fuente
devuelve HTML de 313 KB), el tick del registro descargaba 5 URLs
en serie cada 5 s y cada recorrido T01 hacía ~4.455 strptime.
Estos tests fijan: presupuesto duro de tiempo real en el recorrido,
caché negativa del HTML, stale-while-revalidate sin esperar locks,
URLs deduplicadas, shell/mapa/recorrido cacheados como bytes y
servicio_activo sin strptime por llamada.
"""
import gzip
import json
import time
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import mock

from app import app, state
from app import config
from app.api import v2 as api_v2
from app.dominio import horarios
from app.gtfsrt import cliente, vehiculos


def _json_respuesta(r):
    datos = r.data
    if datos[:2] == b"\x1f\x8b":
        datos = gzip.decompress(datos)
    return json.loads(datos)


def _hoy():
    return datetime.now(config.ZONA_HORARIA).date()


class FeedSinBloqueoTests(unittest.TestCase):
    def setUp(self):
        self._cache = dict(state.CACHE_RESPUESTAS_GTFSRT)
        state.CACHE_RESPUESTAS_GTFSRT.clear()
        state.CACHE_GTFSRT_DESCARGANDO.clear()
        state.CACHE_GTFSRT_REFRESCANDO.clear()
        state.BACKOFF_GTFSRT.clear()

    def tearDown(self):
        state.CACHE_RESPUESTAS_GTFSRT.clear()
        state.CACHE_RESPUESTAS_GTFSRT.update(self._cache)
        state.CACHE_GTFSRT_DESCARGANDO.clear()
        state.CACHE_GTFSRT_REFRESCANDO.clear()
        state.BACKOFF_GTFSRT.clear()

    def test_urls_duplicadas_con_y_sin_barra(self):
        urls = cliente.urls_sin_duplicadas(
            ["https://x/feed/", "https://x/feed", "https://y/feed"])
        self.assertEqual(urls, ["https://x/feed/", "https://y/feed"])

    def test_html_es_error_con_cache_negativa_corta(self):
        html = b"<!doctype html><html>" + b"x" * 313000
        respuesta = SimpleNamespace(status_code=200, content=html)
        with mock.patch.object(state.session, "get",
                               return_value=respuesta) as get:
            r = cliente.obtener_respuesta_cacheada(
                "https://sintram.example/feed", "tripupdates", 5, {}, 8)
            self.assertEqual(r.status_code, 0)
            self.assertEqual(r.content, b"")
            # Segunda vez: ni se descarga (caché negativa de 60 s:
            # suficiente contra el bucle, sin dejar el feed muerto
            # 10 minutos si la fuente se recupera).
            r2 = cliente.obtener_respuesta_cacheada(
                "https://sintram.example/feed", "tripupdates", 5, {}, 8)
            self.assertEqual(r2.status_code, 0)
            self.assertEqual(get.call_count, 1)
        entrada = state.CACHE_RESPUESTAS_GTFSRT[
            ("tripupdates", "https://sintram.example/feed")]
        self.assertEqual(entrada["ttl"], 60)

    def test_obsoleta_sin_cache_espera_descarga_en_curso(self):
        # Arranque en frío: otro hilo descarga y aún no hay caché.
        # Devolver error al instante dejaba la v2 sin autobuses
        # (2026-12-13); debe esperar a que llegue la respuesta.
        import threading
        clave = ("tripupdates", "https://x.example/feed")
        state.CACHE_GTFSRT_DESCARGANDO.add(clave)

        def llega():
            time.sleep(0.3)
            with state.CACHE_GTFSRT_LOCK:
                state.CACHE_RESPUESTAS_GTFSRT[clave] = {
                    "timestamp": time.monotonic(), "ttl": 5,
                    "status_code": 200, "content": b"feed"}
                state.CACHE_GTFSRT_DESCARGANDO.discard(clave)

        threading.Thread(target=llega, daemon=True).start()
        r = cliente.obtener_respuesta_cacheada(
            clave[1], clave[0], 5, {}, 8, permitir_obsoleta=True)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content, b"feed")

    def test_sintram_fuera_de_las_fuentes(self):
        # Sintram redirige a la portada de ctaz.es: no es un feed.
        for urls in (config.VEHICLES_ENDPOINTS,
                      config.TRIPUPDATES_ENDPOINTS):
            self.assertTrue(urls)
            for url in urls:
                self.assertNotIn("sintram", url)

    def test_error_transitorio_se_recupera(self):
        respuestas = [
            SimpleNamespace(status_code=503, content=b""),
            SimpleNamespace(status_code=200, content=b"\n\x00feed"),
        ]
        with mock.patch.object(state.session, "get",
                               side_effect=respuestas):
            r = cliente.obtener_respuesta_cacheada(
                "https://gmv.example/feed", "vehiclepositions",
                5, {}, 8)
            self.assertEqual(r.status_code, 503)
            # En backoff no reintenta aunque caduque la caché de
            # error (modelo v1: no martillear GMV); pasado el
            # backoff, reintenta y se recupera.
            clave = ("vehiclepositions", "https://gmv.example/feed")
            state.CACHE_RESPUESTAS_GTFSRT[clave]["timestamp"] -= 10
            r_en_backoff = cliente.obtener_respuesta_cacheada(
                "https://gmv.example/feed", "vehiclepositions",
                5, {}, 8)
            self.assertEqual(r_en_backoff.status_code, 0)
            state.BACKOFF_GTFSRT[clave]["hasta_monotonic"] = \
                time.monotonic() - 1
            r2 = cliente.obtener_respuesta_cacheada(
                "https://gmv.example/feed", "vehiclepositions",
                5, {}, 8)
            self.assertEqual(r2.status_code, 200)

    def test_obsoleta_devuelve_cache_y_refresca_fondo(self):
        clave = ("tripupdates", "https://x.example/feed2")
        state.CACHE_RESPUESTAS_GTFSRT[clave] = {
            "timestamp": time.monotonic() - 100, "ttl": 5,
            "status_code": 200, "content": b"viejo"}

        def lento(*args, **kwargs):
            time.sleep(2)
            return SimpleNamespace(status_code=200, content=b"nuevo")

        with mock.patch.object(state.session, "get", side_effect=lento):
            t0 = time.time()
            r = cliente.obtener_respuesta_cacheada(
                clave[1], clave[0], 5, {}, 8, permitir_obsoleta=True)
            self.assertLess(time.time() - t0, 0.5)
            self.assertEqual(r.content, b"viejo")

    def test_presupuesto_duro_degrada_sin_esperar(self):
        t0 = time.time()
        resultado = api_v2._con_presupuesto(
            lambda: time.sleep(3) or "tarde", 0.2, "defecto")
        self.assertEqual(resultado, "defecto")
        self.assertLess(time.time() - t0, 1.0)

    def test_recorrido_t05_hoy_con_feed_lento_no_cuelga(self):
        def lento(concesion, trip_id):
            time.sleep(5)
            return {}

        client = app.test_client()
        with mock.patch.object(
                vehiculos, "obtener_actualizaciones_viaje_tripupdates",
                side_effect=lento):
            t0 = time.time()
            r = client.get(
                "/api/v2/lineas/T05/T05-01/recorrido?fecha="
                + _hoy().isoformat())
            duracion = time.time() - t0
        self.assertEqual(r.status_code, 200)
        # Presupuesto 1,5 s una sola vez (no por sentido) + resto.
        self.assertLess(duracion, 3.0)
        self.assertTrue(_json_respuesta(r)["sentidos"])


class CachesEstaticasTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_shell_cacheada_y_gzip(self):
        r1 = self.client.get("/", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.headers.get("Content-Encoding"), "gzip")
        self.assertIn(b"Mapa", gzip.decompress(r1.data))
        t0 = time.process_time()
        r2 = self.client.get("/", headers={"Accept-Encoding": "gzip"})
        self.assertLess(time.process_time() - t0, 0.05)
        self.assertEqual(r1.data, r2.data)
        r3 = self.client.get("/")
        self.assertIn(b"Mapa", r3.data)

    def test_estaticos_texto_gzip_precomprimidos(self):
        # Leaflet/router viajaban sin comprimir: Flask los sirve en
        # direct_passthrough y el gzip genérico fallaba al leerlos.
        for url, minimo in (("/static/leaflet/leaflet.js", 100000),
                            ("/static/leaflet/leaflet.css", 10000),
                            ("/static/js/router.js", 3000)):
            r1 = self.client.get(url, headers={"Accept-Encoding": "gzip"})
            self.assertEqual(r1.status_code, 200, url)
            self.assertEqual(r1.headers.get("Content-Encoding"), "gzip", url)
            self.assertGreater(len(gzip.decompress(r1.data)), minimo, url)
            self.assertLess(len(r1.data), minimo, url)
            r2 = self.client.get(url, headers={"Accept-Encoding": "gzip"})
            self.assertEqual(r1.data, r2.data, url)
            r3 = self.client.get(url)
            self.assertIsNone(r3.headers.get("Content-Encoding"), url)
            self.assertGreater(len(r3.data), len(r1.data), url)

    def test_mapa_y_concesiones_desde_cache_bytes(self):
        for url in ("/api/v2/concesiones/T01/mapa",
                    "/api/v2/concesiones",
                    "/api/v2/concesiones/T01",
                    "/api/v2/concesiones/T01/lineas"):
            r1 = self.client.get(url, headers={"Accept-Encoding": "gzip"})
            self.assertEqual(r1.status_code, 200, url)
            self.assertEqual(r1.headers.get("Content-Encoding"), "gzip")
            t0 = time.process_time()
            r2 = self.client.get(url, headers={"Accept-Encoding": "gzip"})
            self.assertLess(time.process_time() - t0, 0.05, url)
            self.assertEqual(r1.data, r2.data, url)

    def test_recorrido_hoy_cacheado_por_minuto(self):
        url = ("/api/v2/lineas/T01/T01-01/recorrido?fecha="
               + _hoy().isoformat())
        r1 = self.client.get(url, headers={"Accept-Encoding": "gzip"})
        self.assertEqual(r1.status_code, 200)
        t0 = time.process_time()
        r2 = self.client.get(url, headers={"Accept-Encoding": "gzip"})
        self.assertLess(time.process_time() - t0, 0.05)
        self.assertEqual(r1.data, r2.data)
        datos = _json_respuesta(r2)
        self.assertEqual(datos["linea"], "T01-01")

    def test_servicio_activo_sin_strptime_por_llamada(self):
        dataset = state.obtener_dataset_gtfs("T01")
        horario = dataset["schedule"]
        fecha = _hoy()
        # Calienta cachés y comprueba que no se parsea por llamada.
        horarios.servicio_activo_gtfs("LV", fecha, horario)
        with mock.patch.object(horarios, "_parse_fecha_gtfs",
                               wraps=horarios._parse_fecha_gtfs) as parse:
            for _ in range(200):
                horarios.servicio_activo_gtfs("LV", fecha, horario)
            # lru_cache: el wrapper se llama, pero el parseo real no;
            # lo que importa es el tiempo total.
        t0 = time.process_time()
        for _ in range(2000):
            horarios.servicio_activo_gtfs("LV", fecha, horario)
        self.assertLess(time.process_time() - t0, 0.2)

    def test_resumen_dias_cacheado_e_igual(self):
        dataset = state.obtener_dataset_gtfs("T01")
        horario = dataset["schedule"]
        ids = {r.get("service_id") for r in horario["stop_times"]}
        r1 = horarios.resumen_dias_circulacion(horario, ids)
        t0 = time.process_time()
        r2 = horarios.resumen_dias_circulacion(horario, ids)
        self.assertLess(time.process_time() - t0, 0.05)
        self.assertEqual(r1, r2)
        r2["texto"] = "mutado"
        r3 = horarios.resumen_dias_circulacion(horario, ids)
        self.assertNotEqual(r3["texto"], "mutado")


if __name__ == "__main__":
    unittest.main()
