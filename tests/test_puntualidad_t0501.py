"""Puntualidad T05-01 de Datos: semilla, rollup y persistencia.

Cubre app/gtfsrt/puntualidad_t0501.py y el endpoint
/api/v2/datos/puntualidad-autobus. Sin red ni Redis real: el
histórico va a un fichero temporal y Redis se simula.
"""
import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app import app
from app.gtfsrt import puntualidad_t0501 as puntualidad
from app.gtfsrt import registro as registro_mod

ZONA = ZoneInfo("Europe/Madrid")
AHORA = datetime(2026, 12, 20, 21, 8, tzinfo=ZONA)


class RedisFalso:
    def __init__(self):
        self.datos = {}

    def get(self, clave):
        return self.datos.get(clave)

    def set(self, clave, valor, ex=None):
        self.datos[clave] = valor
        return True


class TestPuntualidadT0501(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        raiz = Path(self.tmp.name)
        self._parches = [
            patch.object(puntualidad, "RUTA_HISTORICO",
                         raiz / "historico.json"),
            patch.object(registro_mod, "RUTA_REGISTRO",
                         raiz / "registro_vivo.json"),
            patch.object(registro_mod, "_obtener_cliente_redis",
                         lambda: None),
            # La retención no debe podar la semilla en tests
            # ejecutados mucho después de diciembre de 2026.
            patch.object(puntualidad, "RETENCION_DIAS", 100000),
        ]
        for parche in self._parches:
            parche.start()
            self.addCleanup(parche.stop)
        self._reiniciar_estado()
        with registro_mod._BLOQUEO:
            self._store_previo = json.loads(json.dumps(
                registro_mod._store))
            registro_mod._store.update(
                {"fecha": "", "pasos": {}, "ocupaciones": {}})
        self.addCleanup(self._restaurar_store)

    def _reiniciar_estado(self):
        """Simula un reinicio del proceso (sin tocar ficheros)."""
        with puntualidad._BLOQUEO:
            puntualidad._historico = {}
            puntualidad._historico_cargado = False
            puntualidad._ultimo_intento_carga = 0.0
            puntualidad._ultimo_guardado = 0.0
            puntualidad._redis_ok = None
            puntualidad._historico_guardado_en = None

    def _restaurar_store(self):
        with registro_mod._BLOQUEO:
            registro_mod._store.clear()
            registro_mod._store.update(self._store_previo)

    def _poner_pasos_hoy20(self):
        """Dos expediciones del domingo 20 con pasos conocidos."""
        activas, _ = puntualidad.expediciones_programadas(
            date(2026, 12, 20))
        self.assertEqual(len(activas), 2)
        pasos = {}
        for expedicion in activas:
            pasos[expedicion["trip_id"]] = {
                parada["stop_id"]: {
                    "epoch": parada["epoch_programada"] + 600,
                    "fuente": "gps", "metodo": "cruce",
                }
                for parada in expedicion["paradas"]
            }
        with registro_mod._BLOQUEO:
            registro_mod._store.update({
                "fecha": "2026-12-20", "pasos": pasos,
                "ocupaciones": {}})
        return pasos

    def test_semilla_17_19_y_dia_previo_separado(self):
        resultado = puntualidad.puntualidad_t0501(ahora=AHORA)
        self.assertEqual(resultado["periodo"]["desde"], "2026-12-17")
        self.assertEqual(resultado["periodo"]["hasta"], "2026-12-19")
        self.assertEqual(resultado["periodo"]["texto"],
                         "17–19 de diciembre de 2026")
        self.assertFalse(resultado["periodo"]["incluye_hoy"])
        self.assertEqual(resultado["muestra_pasos"], 210)
        self.assertEqual(resultado["adelantado_porcentaje"], 30.5)
        self.assertEqual(resultado["en_hora_porcentaje"], 27.6)
        self.assertEqual(resultado["tarde_porcentaje"], 41.9)
        self.assertEqual(resultado["observados"], 20)
        self.assertEqual(resultado["estimados_gps"], 190)
        por_dia = {d["fecha"]: d for d in resultado["por_dia"]}
        self.assertEqual(
            [(por_dia[f]["muestra_pasos"],
              por_dia[f]["adelantado_porcentaje"],
              por_dia[f]["en_hora_porcentaje"],
              por_dia[f]["tarde_porcentaje"])
             for f in ("2026-12-17", "2026-12-18", "2026-12-19")],
            [(78, 19.2, 25.6, 55.1), (80, 32.5, 33.8, 33.8),
             (52, 44.2, 21.2, 34.6)])
        # El 16 no entra en el total: va rotulado aparte.
        previo = resultado["dia_previo_no_incluido"]
        self.assertEqual(previo["fecha"], "2026-12-16")
        self.assertEqual(previo["muestra_pasos"], 72)
        self.assertNotIn("2026-12-16", por_dia)

    def test_llegada_zaragoza_no_cuenta_salidas(self):
        resultado = puntualidad.puntualidad_t0501(ahora=AHORA)
        llegada = resultado["llegada_zaragoza"]
        # 6 llegadas reales Fraga -> Zaragoza el 17-19, no las
        # 14 pasadas por la Intermodal contando salidas.
        self.assertEqual(llegada["muestra_llegadas"], 6)
        self.assertEqual(llegada["media_minutos"], 2.91)
        self.assertEqual(llegada["mediana_minutos"], 2.1)
        segmento = resultado["segmento_pina_osera"]
        self.assertEqual(segmento["muestra_expediciones"], 8)
        self.assertEqual(segmento["media_minutos"], 1.69)
        self.assertEqual(segmento["mediana_minutos"], 0.82)

    def test_hoy_se_incorpora_y_persiste_tras_reinicio(self):
        self._poner_pasos_hoy20()
        resultado = puntualidad.puntualidad_t0501(ahora=AHORA)
        self.assertTrue(resultado["periodo"]["incluye_hoy"])
        self.assertEqual(resultado["periodo"]["hasta"], "2026-12-20")
        self.assertEqual(resultado["hoy"]["muestra_pasos"], 28)
        self.assertEqual(resultado["muestra_pasos"], 210 + 28)
        # Reinicio: memoria vacía y registro ya podado; el
        # histórico persistido conserva el día 20.
        self._reiniciar_estado()
        with registro_mod._BLOQUEO:
            registro_mod._store.update(
                {"fecha": "2026-12-21", "pasos": {},
                 "ocupaciones": {}})
        resultado = puntualidad.puntualidad_t0501(
            ahora=datetime(2026, 12, 21, 9, 0, tzinfo=ZONA))
        self.assertEqual(resultado["periodo"]["hasta"], "2026-12-20")
        self.assertEqual(resultado["muestra_pasos"], 210 + 28)

    def test_rollup_ayer_antes_de_la_poda(self):
        # El store aún dice ayer (20) cuando llega el primer
        # guardado del día siguiente: guardar_registro acumula
        # antes de podar y el día no se pierde.
        self._poner_pasos_hoy20()
        with patch.object(registro_mod, "_hoy_iso",
                          return_value="2026-12-21"):
            registro_mod.guardar_registro()
            with registro_mod._BLOQUEO:
                self.assertEqual(registro_mod._store["fecha"],
                                 "2026-12-21")
                self.assertEqual(registro_mod._store["pasos"], {})
        resultado = puntualidad.puntualidad_t0501(
            ahora=datetime(2026, 12, 21, 9, 0, tzinfo=ZONA))
        self.assertEqual(resultado["periodo"]["hasta"], "2026-12-20")
        self.assertEqual(resultado["muestra_pasos"], 210 + 28)

    def test_historico_en_redis_sobrevive_sin_fichero(self):
        redis_falso = RedisFalso()
        with patch.object(registro_mod, "_obtener_cliente_redis",
                          lambda: redis_falso):
            self._poner_pasos_hoy20()
            puntualidad.puntualidad_t0501(ahora=AHORA)
            self.assertIn(puntualidad.CLAVE_REDIS, redis_falso.datos)
            # Reinicio con disco limpio (despliegue nuevo):
            # Redis devuelve el histórico.
            Path(puntualidad.RUTA_HISTORICO).unlink(missing_ok=True)
            self._reiniciar_estado()
            with registro_mod._BLOQUEO:
                registro_mod._store.update(
                    {"fecha": "2026-12-21", "pasos": {},
                     "ocupaciones": {}})
            resultado = puntualidad.puntualidad_t0501(
                ahora=datetime(2026, 12, 21, 9, 0, tzinfo=ZONA))
            self.assertEqual(resultado["muestra_pasos"], 210 + 28)
            self.assertTrue(
                resultado["actualizacion"]["persistencia"]
                ["redis_ok"])

    def test_endpoint_datos_puntualidad_autobus(self):
        with registro_mod._BLOQUEO:
            registro_mod._store.update({
                "fecha": registro_mod._hoy_iso(), "pasos": {},
                "ocupaciones": {}})
        cliente = app.test_client()
        respuesta = cliente.get("/api/v2/datos/puntualidad-autobus")
        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.get_json()
        self.assertEqual(datos["linea"], "T05-01")
        self.assertGreaterEqual(datos["muestra_pasos"], 210)
        self.assertEqual(datos["periodo"]["desde"], "2026-12-17")
        self.assertIn("llegada_zaragoza", datos)
        self.assertIn("segmento_pina_osera", datos)
        self.assertIn("por_dia", datos)


if __name__ == "__main__":
    unittest.main()
