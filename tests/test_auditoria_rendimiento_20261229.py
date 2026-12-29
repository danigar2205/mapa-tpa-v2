"""Auditoría web/servidor 2026-12-29: correcciones seguras.

- Avisos en frío con espera acotada y respaldo honesto sin cachear
  (en vivo bloqueó >60 s y gunicorn mató el worker).
- Urbanos/tranvía/Bizi como bytes SWR (sin re-serializar 170 KB).
- Errores de la API en JSON y Leaflet vendorizado con caché.
- Importar el paquete no crea la app Flask (doble create_app).
"""
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("MAPA_TPA_REGISTRO_VIVO", "0")
os.environ.setdefault("ARAMOBI_SIN_HILO_PASOS", "1")

from app import create_app  # noqa: E402
from app.api import v2 as api_v2  # noqa: E402
from app import urbanos_zaragoza as urbanos  # noqa: E402

RAIZ = Path(__file__).resolve().parent.parent


class AvisosFrioAcotadoTests(unittest.TestCase):
    def setUp(self):
        self.client = create_app().test_client()
        api_v2._CACHE_AVISOS.invalidar()

    def tearDown(self):
        api_v2._CACHE_AVISOS.invalidar()

    def test_frio_lento_responde_comprobando_y_luego_cachea(self):
        payload = {"avisos": [], "total": 0, "fuentes": {},
                   "mensaje": None, "generado": "x"}

        def lento():
            time.sleep(1.2)
            return payload

        with mock.patch.object(
                api_v2, "_ESPERA_FRIO_AVISOS_SEGUNDOS", 0.2), \
                mock.patch.object(
                    api_v2.avisos_rt, "payload_avisos",
                    side_effect=lento):
            inicio = time.monotonic()
            r1 = self.client.get("/api/v2/avisos")
            espera = time.monotonic() - inicio
            self.assertLess(espera, 1.0)
            self.assertEqual(r1.status_code, 200)
            datos = r1.get_json()
            self.assertIn("Comprobando", datos["mensaje"])
            self.assertFalse(datos["fuentes"]["gmv"]["disponible"])
            self.assertFalse(datos["fuentes"]["renfe"]["disponible"])
            # El cálculo sigue detrás: al terminar, la siguiente
            # petición sirve la copia buena sin recalcular.
            time.sleep(1.3)
            r2 = self.client.get("/api/v2/avisos")
            self.assertEqual(r2.get_json()["generado"], "x")


class UrbanosBytesTests(unittest.TestCase):
    def setUp(self):
        self.client = create_app().test_client()
        for cache in (api_v2._CACHE_URBANOS, api_v2._CACHE_TRANVIA,
                      api_v2._CACHE_BIZI, api_v2._CACHE_TIEMPOS_POSTE,
                      api_v2._CACHE_LINEA_URBANA):
            cache.invalidar()

    def test_urbanos_no_reserializa_ni_reconstruye(self):
        payload = {"disponible": True, "lineas": [],
                   "postes": [{"id": "tuzsa-1"}]}
        with mock.patch.object(
                api_v2.urbanos, "payload_urbanos",
                return_value=payload) as construir:
            r1 = self.client.get(
                "/api/v2/urbanos",
                headers={"Accept-Encoding": "gzip"})
            r2 = self.client.get(
                "/api/v2/urbanos",
                headers={"Accept-Encoding": "gzip"})
        self.assertEqual(construir.call_count, 1)
        self.assertEqual(r1.headers.get("Content-Encoding"), "gzip")
        self.assertEqual(r1.data, r2.data)
        import gzip as _gzip
        import json as _json
        self.assertEqual(
            _json.loads(_gzip.decompress(r1.data)), payload)

    def test_no_disponible_no_se_cachea(self):
        payload = {"disponible": False, "estaciones": [],
                   "mensaje": "Sin dato ahora"}
        with mock.patch.object(
                api_v2.urbanos, "payload_bizi",
                return_value=payload) as construir:
            self.client.get("/api/v2/bizi")
            self.client.get("/api/v2/bizi")
        self.assertEqual(construir.call_count, 2)

    def test_cacheado_urbanos_single_flight(self):
        urbanos._cache.clear()
        llamadas = []

        def construir():
            llamadas.append(1)
            time.sleep(0.3)
            return {"ok": True}

        hilos = [threading.Thread(
            target=lambda: urbanos._cacheado(
                "prueba-single-flight", 60, construir))
            for _ in range(6)]
        for hilo in hilos:
            hilo.start()
        for hilo in hilos:
            hilo.join()
        self.assertEqual(len(llamadas), 1)
        urbanos._cache.pop("prueba-single-flight", None)


class ErroresYCacheTests(unittest.TestCase):
    def setUp(self):
        self.client = create_app().test_client()

    def test_api_metodo_no_permitido_en_json(self):
        # El catch-all SPA convierte el método no permitido en la
        # API en 404 JSON (nunca la página HTML de Flask).
        r = self.client.post("/api/v2/estado")
        self.assertIn(r.status_code, (404, 405))
        self.assertIn(r.get_json()["codigo"],
                      ("NO_ENCONTRADO", "METODO_NO_PERMITIDO"))

    def test_api_404_en_json(self):
        r = self.client.get("/api/v2/no-existe-esto")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.get_json()["codigo"], "NO_ENCONTRADO")

    def test_leaflet_con_cache_larga_y_resto_revalida(self):
        r = self.client.get("/static/leaflet/leaflet.js")
        self.assertEqual(r.status_code, 200)
        self.assertIn("max-age=86400",
                      r.headers.get("Cache-Control") or "")
        r2 = self.client.get("/static/js/router.js")
        self.assertNotIn("max-age=86400",
                         r2.headers.get("Cache-Control") or "")


class ArranquePerezosoTests(unittest.TestCase):
    def test_importar_paquete_no_crea_la_app(self):
        codigo = (
            "import app as m;"
            "assert m._instancia_app is None, 'creada al importar';"
            "from app import app;"
            "assert app is m._instancia_app;"
            "print('ok')")
        entorno = dict(os.environ, MAPA_TPA_REGISTRO_VIVO="0",
                       ARAMOBI_SIN_HILO_PASOS="1")
        resultado = subprocess.run(
            [sys.executable, "-c", codigo], cwd=str(RAIZ),
            env=entorno, capture_output=True, text=True, timeout=120)
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertIn("ok", resultado.stdout)


if __name__ == "__main__":
    unittest.main()
