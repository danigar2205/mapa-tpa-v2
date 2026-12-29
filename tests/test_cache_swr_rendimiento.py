"""Rendimiento servidor (2026-12-29): caché SWR, payloads y guardados.

Daniel: «casi todo tarda muchísimo» (/estado 10,85 s y timeout,
vehículos 6,4 s, puntualidad trenes 8,67 s, planos 3,48 s/680 KB).
Estos tests fijan: SWR single-flight con refresco en fondo, planos
recortados con ETag/304, avisos cacheados, guardados coalescidos
fuera de la petición y versión de correcciones sin parsear 2,5 MB.
"""
import gzip
import hashlib
import json
import os
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("ARAMOBI_SIN_HILO_PASOS", "1")
os.environ.setdefault("MAPA_TPA_REGISTRO_VIVO", "0")

from app import app, cercanias
from app.api import paradas as paradas_mod
from app.api import v2 as api_v2
from app.cache_swr import CacheSWR
from app.data import correcciones
from app.gtfsrt import llegadas, registro


class CacheSWRTests(unittest.TestCase):
    def test_fresco_no_recalcula_y_obsoleto_refresca_detras(self):
        cache = CacheSWR(ttl_segundos=0.2, max_obsoleto_segundos=10)
        llamadas = []

        def construir():
            llamadas.append(1)
            return len(llamadas)

        self.assertEqual(cache.obtener("k", construir), 1)
        self.assertEqual(cache.obtener("k", construir), 1)
        self.assertEqual(len(llamadas), 1)
        time.sleep(0.25)
        # Obsoleto: se sirve al instante el viejo y se refresca.
        self.assertEqual(cache.obtener("k", construir), 1)
        for _ in range(50):
            if cache.obtener("k", construir) == 2:
                break
            time.sleep(0.02)
        self.assertEqual(cache.obtener("k", construir), 2)

    def test_frio_single_flight(self):
        cache = CacheSWR(ttl_segundos=60, max_obsoleto_segundos=600)
        llamadas = []
        barrera = threading.Barrier(6)

        def construir():
            llamadas.append(1)
            time.sleep(0.2)
            return "valor"

        resultados = []

        def pedir():
            barrera.wait()
            resultados.append(cache.obtener("k", construir))

        hilos = [threading.Thread(target=pedir) for _ in range(6)]
        for hilo in hilos:
            hilo.start()
        for hilo in hilos:
            hilo.join()
        self.assertEqual(resultados, ["valor"] * 6)
        self.assertEqual(len(llamadas), 1)

    def test_error_en_refresco_conserva_copia_buena(self):
        cache = CacheSWR(ttl_segundos=0.1, max_obsoleto_segundos=10)
        self.assertEqual(cache.obtener("k", lambda: "bueno"), "bueno")
        time.sleep(0.15)

        def falla():
            raise RuntimeError("feed caído")

        self.assertEqual(cache.obtener("k", falla), "bueno")
        time.sleep(0.1)
        self.assertEqual(cache.obtener("k", falla), "bueno")

    def test_valor_no_cacheable_no_se_guarda(self):
        cache = CacheSWR(ttl_segundos=60, max_obsoleto_segundos=600)
        llamadas = []

        def construir():
            llamadas.append(1)
            return 503

        for _ in range(2):
            self.assertEqual(
                cache.obtener("k", construir,
                              cachear=lambda v: v == 200), 503)
        self.assertEqual(len(llamadas), 2)


class PayloadsTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_planos_recortados_y_etag(self):
        r = self.client.get("/api/v2/planos",
                            headers={"Accept-Encoding": "gzip"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("Content-Encoding"), "gzip")
        crudo = gzip.decompress(r.data)
        # Antes: 679.511 B crudos / 62.690 gzip con lat/lon por
        # parada y las 83 estaciones que la app no pinta.
        self.assertLess(len(crudo), 450_000)
        self.assertLess(len(r.data), 45_000)
        datos = json.loads(crudo)
        parada = datos["concesiones"][0]["lineas"][0]["sentidos"][0][
            "paradas"][0]
        self.assertIn("nombre", parada)
        self.assertNotIn("lat", parada)
        self.assertNotIn("lon", parada)
        self.assertEqual(len(datos["trenes"]["c1"]), 6)
        self.assertIn("nombre", datos["trenes"]["c1"][0])
        etag = r.headers.get("ETag")
        self.assertTrue(etag)
        r2 = self.client.get("/api/v2/planos",
                             headers={"If-None-Match": etag})
        self.assertEqual(r2.status_code, 304)
        self.assertEqual(r2.data, b"")

    def test_version_correcciones_sin_parsear_todo(self):
        self.assertEqual(
            correcciones.version_correcciones(),
            correcciones.cargar_correcciones().get("version"))

    def test_estado_no_store_y_version(self):
        r = self.client.get("/api/v2/estado")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("Cache-Control"), "no-store")
        self.assertIn("correcciones v", r.get_json()["version_datos"])

    def test_avisos_cacheados_swr(self):
        api_v2._CACHE_AVISOS.invalidar()
        payload = {"avisos": [], "total": 0, "fuentes": {},
                   "mensaje": None, "generado": "x"}
        try:
            with mock.patch.object(
                    api_v2.avisos_rt, "payload_avisos",
                    return_value=payload) as construir:
                r1 = self.client.get("/api/v2/avisos")
                r2 = self.client.get("/api/v2/avisos")
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r1.get_json(), r2.get_json())
            self.assertEqual(construir.call_count, 1)
        finally:
            api_v2._CACHE_AVISOS.invalidar()

    def test_salidas_hoy_swr_no_reconstruye(self):
        paradas_mod._CACHE_SALIDAS_HOY.invalidar()
        from flask import jsonify
        llamadas = []

        def falso(*args):
            llamadas.append(args)
            return jsonify({"salidas": [], "n": len(llamadas)}), 200

        try:
            with mock.patch.object(
                    paradas_mod, "_salidas_parada_sin_cache",
                    side_effect=falso):
                r1 = self.client.get(
                    "/api/v2/paradas/una/salidas?concesion=T05")
                r2 = self.client.get(
                    "/api/v2/paradas/una/salidas?concesion=T05")
            self.assertEqual(r1.get_json(), {"salidas": [], "n": 1})
            self.assertEqual(r2.get_json(), {"salidas": [], "n": 1})
            self.assertEqual(len(llamadas), 1)
        finally:
            paradas_mod._CACHE_SALIDAS_HOY.invalidar()


class GuardadosCoalescidosTests(unittest.TestCase):
    def test_guardar_registro_pronto_coalesce(self):
        with mock.patch.object(registro, "guardar_registro",
                               return_value=True) as guardar:
            registro.guardar_registro_pronto(retraso_segundos=0.05)
            registro.guardar_registro_pronto(retraso_segundos=0.05)
            registro.guardar_registro_pronto(retraso_segundos=0.05)
            for _ in range(50):
                if guardar.called:
                    break
                time.sleep(0.02)
            time.sleep(0.1)
        self.assertEqual(guardar.call_count, 1)

    def test_guardado_pasos_tren_coalesce(self):
        cercanias._ULTIMO_GUARDADO_PASOS = 0.0

        def guardar_de_verdad():
            # El guardado real marca la hora al empezar.
            cercanias._ULTIMO_GUARDADO_PASOS = time.monotonic()

        with mock.patch.object(
                cercanias, "_guardar_pasos_persistidos",
                side_effect=guardar_de_verdad) as guardar:
            for _ in range(5):
                cercanias._programar_guardado_pasos()
            for _ in range(50):
                if guardar.called:
                    break
                time.sleep(0.02)
            time.sleep(0.1)
        self.assertEqual(guardar.call_count, 1)

    def test_estimaciones_cacheadas_por_hash(self):
        contenido = b"feed-de-prueba"
        huella = hashlib.sha1(contenido).hexdigest()
        minuto = int(time.time() // 60)
        esperado = {"viaje1": {"retraso": "En hora"}}
        for m in (minuto, minuto + 1):
            llegadas._CACHE_ESTIMACIONES[("T05", huella, m)] = esperado
        respuesta = SimpleNamespace(status_code=200,
                                    content=contenido)
        try:
            with mock.patch.object(
                    llegadas.cliente, "obtener_respuesta_cacheada",
                    return_value=respuesta):
                resultado = llegadas.obtener_estimaciones_tripupdates(
                    "T05")
            self.assertEqual(resultado, esperado)
        finally:
            for m in (minuto, minuto + 1):
                llegadas._CACHE_ESTIMACIONES.pop(
                    ("T05", huella, m), None)


if __name__ == "__main__":
    unittest.main()
