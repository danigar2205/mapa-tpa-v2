"""Suite del hilo registrador del registro en vivo (GTFS-RT T05).

Cubre app/gtfsrt/registro.py con feeds simulados (mismo patrón que
test_vehiculos_t05_con_feed_simulado en tests/test_api_v2.py:
FeedMessage con google.transit.gtfs_realtime_pb2 y parcheo de
app.gtfsrt.cliente.obtener_respuesta_cacheada).

Los tests NO tocan el fichero real app/data/registro_vivo.json:
RUTA_REGISTRO se parchéa a un directorio temporal en cada test.

Estilo unittest (lo ejecutan tanto `pytest` como `unittest discover`).
"""
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app import app  # noqa: F401  (fija PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION)
from app import state as state_mod
from app.gtfsrt import registro as registro_mod

# Viaje real de T05-01 (Fraga 07:30 -> Zaragoza) usado en las pruebas.
TRIP_T0501 = "787c4db4-43b1-4f46-9537-03b0305d67f4"
ROUTE_T0501 = "d3efc296-1916-41c3-90c2-166ff0e8e4fb"
# stop_id del lookup de ese viaje: seq 0 Fraga, seq 1 Candásnos.
STOP_FRAGA = "51d66e5a-5e4f-45e5-96b2-da375c2ff9ee"
STOP_CANDASNOS = "61221702-ba35-4bc0-8ce7-d482343987be"
STOP_PENALBA = "3a7a7751-9720-4cef-8c37-9ac13cc6d998"

AHORA = 1_700_000_000  # Epoch fijo para los feeds simulados.
ZONA = ZoneInfo("Europe/Madrid")


def _hoy_iso():
    return datetime.now(ZONA).date().isoformat()


def _feed_tripupdates(pasado=AHORA - 300, futuro=AHORA + 3600):
    """Feed TripUpdates simulado: pasado, futuro, SKIPPED, sin stop_id
    (resuelto por stop_sequence), cancelado, ruta desconocida y un
    evento solo con delay (sin hora absoluta)."""
    from google.transit import gtfs_realtime_pb2

    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"

    # 1. Llegada pasada con stop_id -> se registra.
    ent = feed.entity.add()
    ent.id = "tu-1"
    ent.trip_update.trip.trip_id = TRIP_T0501
    ent.trip_update.trip.route_id = ROUTE_T0501
    stu = ent.trip_update.stop_time_update.add()
    stu.stop_id = STOP_FRAGA
    stu.arrival.time = pasado

    # 2. Llegada futura con stop_id -> no se registra.
    ent = feed.entity.add()
    ent.id = "tu-2"
    ent.trip_update.trip.trip_id = TRIP_T0501
    ent.trip_update.trip.route_id = ROUTE_T0501
    stu = ent.trip_update.stop_time_update.add()
    stu.stop_id = STOP_CANDASNOS
    stu.arrival.time = futuro

    # 3. SKIPPED pasado -> no se registra.
    ent = feed.entity.add()
    ent.id = "tu-3"
    ent.trip_update.trip.trip_id = TRIP_T0501
    ent.trip_update.trip.route_id = ROUTE_T0501
    stu = ent.trip_update.stop_time_update.add()
    stu.stop_id = STOP_PENALBA
    stu.schedule_relationship = (
        gtfs_realtime_pb2.TripUpdate.StopTimeUpdate.SKIPPED
    )
    stu.arrival.time = pasado

    # 4. Sin stop_id, con stop_sequence=1 y departure pasado: se
    # resuelve a Candásnos por lookup y manda departure (pasado-120)
    # sobre arrival (pasado-60).
    ent = feed.entity.add()
    ent.id = "tu-4"
    ent.trip_update.trip.trip_id = TRIP_T0501
    ent.trip_update.trip.route_id = ROUTE_T0501
    stu = ent.trip_update.stop_time_update.add()
    stu.stop_sequence = 1
    stu.departure.time = pasado - 120
    stu.arrival.time = pasado - 60

    # 5. Evento solo con delay, sin hora absoluta -> no se registra.
    ent = feed.entity.add()
    ent.id = "tu-5"
    ent.trip_update.trip.trip_id = TRIP_T0501
    ent.trip_update.trip.route_id = ROUTE_T0501
    stu = ent.trip_update.stop_time_update.add()
    stu.stop_id = STOP_PENALBA
    stu.arrival.delay = 120

    # 6. Viaje cancelado con llegada pasada -> no se registra.
    ent = feed.entity.add()
    ent.id = "tu-6"
    ent.trip_update.trip.trip_id = TRIP_T0501
    ent.trip_update.trip.route_id = ROUTE_T0501
    ent.trip_update.trip.schedule_relationship = (
        gtfs_realtime_pb2.TripDescriptor.CANCELED
    )
    stu = ent.trip_update.stop_time_update.add()
    stu.stop_id = STOP_PENALBA
    stu.arrival.time = pasado

    # 7. Ruta desconocida con llegada pasada -> no se registra.
    ent = feed.entity.add()
    ent.id = "tu-7"
    ent.trip_update.trip.trip_id = TRIP_T0501
    ent.trip_update.trip.route_id = "ruta-que-no-existe"
    stu = ent.trip_update.stop_time_update.add()
    stu.stop_id = STOP_PENALBA
    stu.arrival.time = pasado

    return feed.SerializeToString()


def _feed_vehiclepositions():
    """Feed VehiclePositions simulado: un STOPPED_AT, un
    IN_TRANSIT_TO, un STOPPED_AT sin current_stop_sequence y un
    STOPPED_AT de un viaje sin lookup."""
    from google.transit import gtfs_realtime_pb2

    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"

    # 1. STOPPED_AT en la secuencia 1 (Candásnos) -> se registra.
    ent = feed.entity.add()
    ent.id = "vp-1"
    ent.vehicle.trip.trip_id = TRIP_T0501
    ent.vehicle.trip.route_id = ROUTE_T0501
    ent.vehicle.vehicle.id = "veh-1"
    ent.vehicle.current_status = gtfs_realtime_pb2.VehiclePosition.STOPPED_AT
    ent.vehicle.current_stop_sequence = 1
    ent.vehicle.timestamp = AHORA - 120

    # 2. IN_TRANSIT_TO hacia la secuencia 2 -> no aporta horas.
    ent = feed.entity.add()
    ent.id = "vp-2"
    ent.vehicle.trip.trip_id = TRIP_T0501
    ent.vehicle.trip.route_id = ROUTE_T0501
    ent.vehicle.vehicle.id = "veh-2"
    ent.vehicle.current_status = (
        gtfs_realtime_pb2.VehiclePosition.IN_TRANSIT_TO
    )
    ent.vehicle.current_stop_sequence = 2
    ent.vehicle.timestamp = AHORA - 60

    # 3. STOPPED_AT sin current_stop_sequence -> se ignora.
    ent = feed.entity.add()
    ent.id = "vp-3"
    ent.vehicle.trip.trip_id = TRIP_T0501
    ent.vehicle.trip.route_id = ROUTE_T0501
    ent.vehicle.vehicle.id = "veh-3"
    ent.vehicle.current_status = gtfs_realtime_pb2.VehiclePosition.STOPPED_AT
    ent.vehicle.timestamp = AHORA - 60

    # 4. STOPPED_AT de un viaje sin lookup -> se ignora.
    ent = feed.entity.add()
    ent.id = "vp-4"
    ent.vehicle.trip.trip_id = "viaje-sin-lookup"
    ent.vehicle.trip.route_id = ROUTE_T0501
    ent.vehicle.vehicle.id = "veh-4"
    ent.vehicle.current_status = gtfs_realtime_pb2.VehiclePosition.STOPPED_AT
    ent.vehicle.current_stop_sequence = 1
    ent.vehicle.timestamp = AHORA - 60

    return feed.SerializeToString()


class RegistroVivoTests(unittest.TestCase):
    def setUp(self):
        registro_mod.detener_registrador()
        registro_mod._ultimo_tick_epoch = None
        registro_mod._ultimo_tick_nuevos = 0
        self._tmp = tempfile.TemporaryDirectory()
        self.ruta = Path(self._tmp.name) / "registro_vivo.json"
        self._parche_ruta = patch.object(
            registro_mod, "RUTA_REGISTRO", self.ruta
        )
        self._parche_ruta.start()
        registro_mod.cargar_registro()

    def tearDown(self):
        registro_mod.detener_registrador()
        self._parche_ruta.stop()
        self._tmp.cleanup()
        # Devuelve el store en memoria a su estado real (fichero
        # ausente -> vacío) para no contaminar otros tests.
        registro_mod.cargar_registro()

    def test_tripupdates_pasado_futuro_skipped_y_lookup(self):
        pasos = registro_mod.extraer_pasos_tripupdates(
            _feed_tripupdates(), "T05", AHORA
        )
        self.assertEqual(
            sorted(pasos),
            sorted([
                (TRIP_T0501, STOP_FRAGA, AHORA - 300),
                # Sin stop_id, resuelto por stop_sequence=1; manda
                # departure (AHORA-420) sobre arrival (AHORA-360).
                (TRIP_T0501, STOP_CANDASNOS, AHORA - 420),
            ]),
        )

    def test_vehiclepositions_solo_stopped_at(self):
        pasos = registro_mod.extraer_pasos_vehiclepositions(
            _feed_vehiclepositions(), "T05", AHORA
        )
        self.assertEqual(
            pasos, [(TRIP_T0501, STOP_CANDASNOS, AHORA - 120)]
        )

    def test_vehiclepositions_sin_timestamp_usa_ahora(self):
        from google.transit import gtfs_realtime_pb2

        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        ent = feed.entity.add()
        ent.id = "vp-1"
        ent.vehicle.trip.trip_id = TRIP_T0501
        ent.vehicle.trip.route_id = ROUTE_T0501
        ent.vehicle.current_status = (
            gtfs_realtime_pb2.VehiclePosition.STOPPED_AT
        )
        ent.vehicle.current_stop_sequence = 0
        contenido = feed.SerializeToString()
        pasos = registro_mod.extraer_pasos_vehiclepositions(
            contenido, "T05", AHORA
        )
        self.assertEqual(pasos, [(TRIP_T0501, STOP_FRAGA, AHORA)])

    def test_registrar_paso_el_primero_gana(self):
        self.assertTrue(
            registro_mod.registrar_paso(TRIP_T0501, STOP_FRAGA, 1000)
        )
        self.assertFalse(
            registro_mod.registrar_paso(TRIP_T0501, STOP_FRAGA, 2000)
        )
        self.assertEqual(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_FRAGA), 1000
        )
        self.assertIsNone(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_CANDASNOS)
        )

    def test_poda_fecha_de_ayer(self):
        ayer = (
            datetime.now(ZONA).date() - timedelta(days=1)
        ).isoformat()
        self.ruta.write_text(
            json.dumps({
                "fecha": ayer,
                "pasos": {TRIP_T0501: {STOP_FRAGA: 1000}},
            }),
            encoding="utf-8",
        )
        registro_mod.cargar_registro()
        self.assertIsNone(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_FRAGA)
        )
        self.assertEqual(registro_mod._store["pasos"], {})

    def test_fichero_corrupto_no_lanza_y_empieza_vacio(self):
        self.ruta.write_text("esto no es json {", encoding="utf-8")
        registro_mod.cargar_registro()  # No debe lanzar.
        self.assertIsNone(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_FRAGA)
        )
        self.assertEqual(registro_mod._store["pasos"], {})

    def test_procesar_tick_registra_y_guarda_solo_si_hay_cambios(self):
        contenido_tu = _feed_tripupdates()

        def fake_cache(url, familia, ttl, headers, timeout):
            return SimpleNamespace(status_code=200, content=contenido_tu)

        with patch(
            "app.gtfsrt.cliente.obtener_respuesta_cacheada",
            side_effect=fake_cache,
        ):
            nuevos = registro_mod.procesar_tick(ahora=AHORA)
        # Dos pasos nuevos (Fraga y Candásnos); las 5 URLs del feed
        # (3 TripUpdates + 2 VehiclePositions) repiten los mismos
        # pasos sin duplicarlos.
        self.assertEqual(nuevos, 2)
        self.assertEqual(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_FRAGA),
            AHORA - 300,
        )
        self.assertEqual(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_CANDASNOS),
            AHORA - 420,
        )
        self.assertTrue(self.ruta.is_file())
        datos = json.loads(self.ruta.read_text(encoding="utf-8"))
        self.assertEqual(datos["fecha"], _hoy_iso())
        self.assertEqual(
            datos["pasos"][TRIP_T0501][STOP_FRAGA], AHORA - 300
        )
        mtime = self.ruta.stat().st_mtime_ns
        with patch(
            "app.gtfsrt.cliente.obtener_respuesta_cacheada",
            side_effect=fake_cache,
        ):
            nuevos2 = registro_mod.procesar_tick(ahora=AHORA)
        self.assertEqual(nuevos2, 0)
        self.assertEqual(self.ruta.stat().st_mtime_ns, mtime)

    def test_procesar_tick_feed_que_falla_devuelve_0(self):
        with patch(
            "app.gtfsrt.cliente.obtener_respuesta_cacheada",
            side_effect=RuntimeError("feed caído"),
        ):
            self.assertEqual(registro_mod.procesar_tick(ahora=AHORA), 0)
        with patch(
            "app.gtfsrt.cliente.obtener_respuesta_cacheada",
            return_value=SimpleNamespace(status_code=0, content=b""),
        ):
            self.assertEqual(registro_mod.procesar_tick(ahora=AHORA), 0)
        self.assertFalse(self.ruta.is_file())

    def test_iniciar_registrador_idempotente_y_daemon(self):
        with patch(
            "app.gtfsrt.cliente.obtener_respuesta_cacheada",
            return_value=SimpleNamespace(status_code=0, content=b""),
        ):
            hilo1 = registro_mod.iniciar_registrador(intervalo_segundos=3600)
            hilo2 = registro_mod.iniciar_registrador(intervalo_segundos=3600)
        self.assertIs(hilo1, hilo2)
        self.assertTrue(hilo1.is_alive())
        self.assertTrue(hilo1.daemon)
        registro_mod.detener_registrador()
        self.assertFalse(hilo1.is_alive())

    def test_estado_registrador(self):
        estado = registro_mod.estado_registrador()
        self.assertFalse(estado["activo"])
        self.assertIsNone(estado["ultimo_tick"])
        self.assertEqual(estado["pasos_registrados"], 0)
        contenido_tu = _feed_tripupdates()

        def fake_cache(url, familia, ttl, headers, timeout):
            return SimpleNamespace(status_code=200, content=contenido_tu)

        with patch(
            "app.gtfsrt.cliente.obtener_respuesta_cacheada",
            side_effect=fake_cache,
        ):
            self.assertEqual(registro_mod.procesar_tick(ahora=AHORA), 2)
        estado = registro_mod.estado_registrador()
        self.assertIsNotNone(estado["ultimo_tick"])
        self.assertEqual(estado["ultimo_tick_nuevos"], 2)
        self.assertEqual(estado["pasos_registrados"], 2)

    def test_asegurar_tick_no_repite_antes_de_20s_y_revive_hilo(self):
        contenido_tu = _feed_tripupdates()

        def fake_cache(url, familia, ttl, headers, timeout):
            return SimpleNamespace(status_code=200, content=contenido_tu)

        # Tick reciente: asegurar_tick no vuelve a sondear.
        registro_mod._ultimo_tick_epoch = int(time.time())
        registro_mod._ultimo_tick_nuevos = 0
        with patch(
            "app.gtfsrt.cliente.obtener_respuesta_cacheada",
            side_effect=RuntimeError("no debe sondear"),
        ):
            registro_mod.asegurar_tick()
        # Con el último tick viejo y el hilo parado, sí sondea y
        # revive el hilo en este proceso.
        registro_mod.detener_registrador()
        registro_mod._ultimo_tick_epoch = int(time.time()) - 120
        with patch(
            "app.gtfsrt.cliente.obtener_respuesta_cacheada",
            side_effect=fake_cache,
        ):
            registro_mod.asegurar_tick()
        self.assertTrue(
            registro_mod._hilo is not None
            and registro_mod._hilo.is_alive()
        )
        registro_mod.detener_registrador()

    def test_guardar_es_atomico_y_cargar_lo_recupera(self):
        registro_mod.registrar_paso(TRIP_T0501, STOP_FRAGA, AHORA - 300)
        self.assertTrue(registro_mod.guardar_registro())
        registro_mod.cargar_registro()
        self.assertEqual(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_FRAGA),
            AHORA - 300,
        )


class RegistroVivoWsgiTests(unittest.TestCase):
    """El arranque en app/wsgi.py: con MAPA_TPA_REGISTRO_VIVO=0 no
    se lanza el hilo; por defecto sí."""

    def setUp(self):
        registro_mod.detener_registrador()

    def tearDown(self):
        registro_mod.detener_registrador()

    def test_wsgi_no_arranca_con_env_0(self):
        import importlib

        import app.wsgi as wsgi_mod

        with patch.dict(os.environ, {"MAPA_TPA_REGISTRO_VIVO": "0"}):
            importlib.reload(wsgi_mod)
        self.assertIsNone(registro_mod._hilo)

    def test_wsgi_arranca_por_defecto(self):
        import importlib

        import app.wsgi as wsgi_mod

        entorno = dict(os.environ)
        entorno.pop("MAPA_TPA_REGISTRO_VIVO", None)
        with patch.dict(os.environ, entorno, clear=True), patch(
            "app.gtfsrt.cliente.obtener_respuesta_cacheada",
            return_value=SimpleNamespace(status_code=0, content=b""),
        ):
            importlib.reload(wsgi_mod)
        hilo = registro_mod._hilo
        self.assertIsNotNone(hilo)
        self.assertTrue(hilo.is_alive())
        self.assertTrue(hilo.daemon)


if __name__ == "__main__":
    unittest.main()
