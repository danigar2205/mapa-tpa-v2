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

    # 5. Evento solo con delay: previsión estimada; con AHORA fijo
    # en 2023 la programada+delay no cae hoy y no se registra aquí.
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

    # 3. STOPPED_AT sin current_stop_sequence pero con stop_id de
    # la expedición (formato GMV) -> se registra por stop_id.
    ent = feed.entity.add()
    ent.id = "vp-3"
    ent.vehicle.trip.trip_id = TRIP_T0501
    ent.vehicle.trip.route_id = ROUTE_T0501
    ent.vehicle.vehicle.id = "veh-3"
    ent.vehicle.current_status = gtfs_realtime_pb2.VehiclePosition.STOPPED_AT
    ent.vehicle.stop_id = STOP_PENALBA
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

    # 5. STOPPED_AT con stop_id ajeno a la expedición -> se ignora.
    ent = feed.entity.add()
    ent.id = "vp-5"
    ent.vehicle.trip.trip_id = TRIP_T0501
    ent.vehicle.trip.route_id = ROUTE_T0501
    ent.vehicle.vehicle.id = "veh-5"
    ent.vehicle.current_status = gtfs_realtime_pb2.VehiclePosition.STOPPED_AT
    ent.vehicle.stop_id = "parada-ajena"
    ent.vehicle.timestamp = AHORA - 60

    return feed.SerializeToString()


class RegistroVivoTests(unittest.TestCase):
    def setUp(self):
        registro_mod.detener_registrador()
        registro_mod._ultimo_tick_epoch = None
        registro_mod._ultimo_tick_nuevos = 0
        registro_mod._ultimo_tick_feed_ok = None
        registro_mod._fallos_consecutivos_tick = 0
        registro_mod._backoff_tick_hasta_epoch = None
        registro_mod._ultimo_tick_entidades = 0
        registro_mod._ultimo_tick_duracion_segundos = None
        registro_mod._adaptativo_bloqueado_hasta_epoch = None
        # Proceso caliente: pasada la espera de arranque como la v1
        # (los tests de arranque en frío la fijan a ahora).
        registro_mod._proceso_arrancado_epoch = time.time() - 3600
        registro_mod._primera_descarga_usuario_ok_epoch = None
        registro_mod._arranque_programado = False
        registro_mod._ultimas_posiciones_gps.clear()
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
                (TRIP_T0501, STOP_FRAGA, AHORA - 300, "tu"),
                # Sin stop_id, resuelto por stop_sequence=1; manda
                # departure (AHORA-420) sobre arrival (AHORA-360).
                (TRIP_T0501, STOP_CANDASNOS, AHORA - 420, "tu"),
            ]),
        )

    def test_vehiclepositions_solo_stopped_at(self):
        pasos = registro_mod.extraer_pasos_vehiclepositions(
            _feed_vehiclepositions(), "T05", AHORA
        )
        self.assertEqual(
            pasos,
            [(TRIP_T0501, STOP_CANDASNOS, AHORA - 120),
             (TRIP_T0501, STOP_PENALBA, AHORA - 60)],
        )

    def test_vehiclepositions_sin_timestamp_no_inventa_hora(self):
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
        ent.vehicle.current_stop_sequence = 1
        contenido = feed.SerializeToString()
        pasos = registro_mod.extraer_pasos_vehiclepositions(
            contenido, "T05", AHORA
        )
        # Sin timestamp no hay hora observada: no se inventa «ahora»
        # (auditoría de fiabilidad 2026-12-17).
        self.assertEqual(pasos, [])

    def test_cruce_gps_corrige_prevision_tripupdates(self):
        # TripUpdates con hora pasada es previsión, no observación:
        # un cruce GPS posterior (posiciones reales) lo corrige, y
        # una previsión posterior no pisa el cruce.
        self.assertTrue(registro_mod.registrar_paso(
            TRIP_T0501, STOP_FRAGA, 1000, fuente="tu"))
        self.assertTrue(registro_mod.registrar_paso(
            TRIP_T0501, STOP_FRAGA, 1100, fuente="gps",
            metodo="cruce", dt=60))
        self.assertEqual(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_FRAGA), 1100)
        self.assertFalse(registro_mod.registrar_paso(
            TRIP_T0501, STOP_FRAGA, 900, fuente="tu"))
        # STOPPED_AT sí gana al cruce.
        self.assertTrue(registro_mod.registrar_paso(
            TRIP_T0501, STOP_FRAGA, 1150, fuente="vp"))
        self.assertEqual(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_FRAGA), 1150)

    def test_prevision_estimada_no_pisa_paso_mejor(self):
        # Previsión del feed (2026-12-20): se guarda estimada y
        # cualquier paso GPS u observado posterior la corrige.
        self.assertTrue(registro_mod.registrar_paso(
            TRIP_T0501, STOP_FRAGA, 1000, fuente="prevision"))
        paso = registro_mod.paso_registrado(TRIP_T0501, STOP_FRAGA)
        self.assertEqual(paso["fuente"], "prevision")
        self.assertTrue(paso["estimado"])
        self.assertFalse(paso["estimado_gps"])
        self.assertTrue(registro_mod.registrar_paso(
            TRIP_T0501, STOP_FRAGA, 1100, fuente="gps",
            metodo="presencia"))
        self.assertFalse(registro_mod.registrar_paso(
            TRIP_T0501, STOP_FRAGA, 900, fuente="prevision"))
        self.assertEqual(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_FRAGA), 1100)

    def test_fuente_desconocida_no_es_observado(self):
        self.assertFalse(registro_mod.registrar_paso(
            TRIP_T0501, STOP_FRAGA, 1000, fuente="inventada"))
        self.assertIsNone(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_FRAGA))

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
            datos["pasos"][TRIP_T0501][STOP_FRAGA],
            {"epoch": AHORA - 300, "fuente": "tu"},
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

    def test_tick_colgado_se_marca_y_error_visible(self):
        # Regresión 2026-12-13 16:20 en vivo: activo true,
        # ultimo_tick null y ningún error: pool.map esperaba para
        # siempre a un sondeo colgado. El tick ahora tiene límite
        # duro, se marca igualmente y el error queda en estado.
        import threading

        liberar = threading.Event()

        def colgado(url, familia, ttl, headers, timeout):
            liberar.wait(timeout=30)
            return SimpleNamespace(status_code=0, content=b"")

        try:
            with patch(
                "app.gtfsrt.cliente.obtener_respuesta_cacheada",
                side_effect=colgado,
            ), patch.object(registro_mod, "LIMITE_TICK_SEGUNDOS", 1):
                t0 = time.monotonic()
                self.assertEqual(
                    registro_mod.procesar_tick(ahora=AHORA), 0)
                self.assertLess(time.monotonic() - t0, 8)
        finally:
            liberar.set()
        estado = registro_mod.estado_registrador()
        self.assertIsNotNone(estado["ultimo_tick"])
        self.assertIsNone(estado["tick_en_curso_desde"])
        self.assertIsNotNone(estado["ultimo_error_hilo"])
        self.assertEqual(estado["ultimo_error_hilo"]["tipo"],
                         "TimeoutError")
        self.assertGreaterEqual(estado["ticks_completados"], 1)

    def test_estado_observabilidad_arranque_y_latido(self):
        with patch(
            "app.gtfsrt.cliente.obtener_respuesta_cacheada",
            return_value=SimpleNamespace(status_code=0, content=b""),
        ):
            hilo = registro_mod.iniciar_registrador(
                intervalo_segundos=3600)
            self.assertIsNotNone(hilo)
            # Tick inicial inmediato al arrancar.
            for _ in range(50):
                if registro_mod.estado_registrador()["ultimo_tick"]:
                    break
                time.sleep(0.1)
        estado = registro_mod.estado_registrador()
        self.assertTrue(estado["activo"])
        self.assertIsNotNone(estado["hilo_arrancado"])
        self.assertIsNotNone(estado["ultimo_latido"])
        self.assertIsNotNone(estado["ultimo_tick"])
        registro_mod.detener_registrador()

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

    def test_endpoint_exporta_todos_los_pasos_de_hoy(self):
        self.assertTrue(registro_mod.registrar_paso(
            TRIP_T0501, STOP_FRAGA, AHORA - 300, fuente="tu"))
        self.assertTrue(registro_mod.registrar_paso(
            TRIP_T0501, STOP_CANDASNOS, AHORA - 120, fuente="gps"))
        with patch.object(
                registro_mod, "FECHAS_OCUPACION_T0501",
                frozenset({_hoy_iso()})):
            self.assertTrue(registro_mod.registrar_ocupacion(
                TRIP_T0501, AHORA - 240, estado=1))
            # La misma observación repetida por caché no duplica.
            self.assertFalse(registro_mod.registrar_ocupacion(
                TRIP_T0501, AHORA - 240, estado=1))
            self.assertTrue(registro_mod.registrar_ocupacion(
                TRIP_T0501, AHORA - 180, estado=2, porcentaje=64))

        respuesta = app.test_client().get("/api/v2/registro/pasos")

        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(
            respuesta.headers.get("Cache-Control"), "no-store")
        datos = respuesta.get_json()
        self.assertEqual(datos["fecha"], _hoy_iso())
        self.assertEqual(datos["total_expediciones"], 1)
        self.assertEqual(datos["total_pasos"], 2)
        self.assertEqual(
            datos["pasos"][TRIP_T0501][STOP_FRAGA],
            {"epoch": AHORA - 300, "fuente": "tu"},
        )
        self.assertEqual(
            datos["pasos"][TRIP_T0501][STOP_CANDASNOS],
            {"epoch": AHORA - 120, "fuente": "gps"},
        )
        self.assertEqual(datos["total_expediciones_con_ocupacion"], 1)
        self.assertEqual(datos["total_observaciones_ocupacion"], 2)
        self.assertEqual(
            datos["ocupaciones"][TRIP_T0501],
            [
                {"epoch": AHORA - 240, "estado": 1},
                {"epoch": AHORA - 180, "estado": 2, "porcentaje": 64},
            ],
        )

    def test_extrae_ocupacion_solo_t0501_y_sin_inventar_porcentaje(self):
        from google.transit import gtfs_realtime_pb2

        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        ent = feed.entity.add()
        ent.id = "vp-occ-1"
        ent.vehicle.trip.trip_id = TRIP_T0501
        ent.vehicle.trip.route_id = ROUTE_T0501
        ent.vehicle.timestamp = AHORA - 60
        ent.vehicle.occupancy_status = 1
        ent = feed.entity.add()
        ent.id = "vp-occ-2"
        ent.vehicle.trip.trip_id = "viaje-sin-lookup"
        ent.vehicle.trip.route_id = ROUTE_T0501
        ent.vehicle.timestamp = AHORA - 30
        ent.vehicle.occupancy_status = 5

        self.assertEqual(
            registro_mod.extraer_ocupaciones_vehiclepositions(
                feed.SerializeToString(), AHORA),
            [(TRIP_T0501, AHORA - 60, 1, None)],
        )

    def test_ocupacion_persiste_y_formato_antiguo_sigue_valiendo(self):
        # Formato anterior a la ocupación: carga sin ocupaciones.
        self.ruta.write_text(json.dumps({
            "fecha": _hoy_iso(),
            "pasos": {TRIP_T0501: {STOP_FRAGA: AHORA - 300}},
        }), encoding="utf-8")
        registro_mod.cargar_registro()
        self.assertEqual(registro_mod._store["ocupaciones"], {})
        self.assertIsNotNone(
            registro_mod.paso_registrado(TRIP_T0501, STOP_FRAGA))

        with patch.object(
                registro_mod, "FECHAS_OCUPACION_T0501",
                frozenset({_hoy_iso()})):
            self.assertTrue(registro_mod.registrar_ocupacion(
                TRIP_T0501, AHORA - 120, estado=3))
        self.assertTrue(registro_mod.guardar_registro())
        registro_mod.cargar_registro()
        self.assertEqual(
            registro_mod._store["ocupaciones"][TRIP_T0501],
            [{"epoch": AHORA - 120, "estado": 3}],
        )

    def test_asegurar_tick_no_repite_antes_de_60s_y_revive_hilo(self):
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

    def test_asegurar_tick_revive_hilo_aunque_tick_sea_reciente(self):
        # Regresión 2026-12-11 en vivo: «activo: false» con un tick
        # de hacía 14 s, porque asegurar_tick salía por la recencia
        # sin mirar si el hilo estaba muerto.
        registro_mod.detener_registrador()
        registro_mod._ultimo_tick_epoch = int(time.time())
        with patch(
            "app.gtfsrt.cliente.obtener_respuesta_cacheada",
            return_value=SimpleNamespace(status_code=0, content=b""),
        ):
            registro_mod.asegurar_tick()
            self.assertTrue(
                registro_mod._hilo is not None
                and registro_mod._hilo.is_alive()
            )
        registro_mod.detener_registrador()

    def test_asegurar_tick_no_bloquea_la_peticion(self):
        # Regresión 2026-12-12 en vivo: asegurar_tick sondeaba en
        # síncrono dentro de before_request; en frío eso son hasta
        # 5 descargas de feed en serie (8 s de timeout cada una) y
        # la primera petición a /api/v2/estado tardó 30,7 s y
        # devolvió HTTP 500 (worker de gunicorn matado por su
        # timeout de 30 s). El tick de emergencia va en segundo
        # plano: asegurar_tick vuelve enseguida y el sondeo ocurre
        # igualmente.
        import threading

        iniciado = threading.Event()
        liberar = threading.Event()
        terminado = threading.Event()

        def tick_lento(ahora=None):
            iniciado.set()
            liberar.wait(timeout=10)
            terminado.set()
            return 0

        registro_mod.detener_registrador()
        registro_mod._ultimo_tick_epoch = int(time.time()) - 120
        with patch.object(registro_mod, "procesar_tick", tick_lento):
            t0 = time.monotonic()
            registro_mod.asegurar_tick()
            self.assertLess(time.monotonic() - t0, 2)
            self.assertTrue(iniciado.wait(timeout=5))
            liberar.set()
            self.assertTrue(terminado.wait(timeout=5))
        registro_mod.detener_registrador()

    def test_sin_sondeo_5s_intervalo_minimo_y_backoff(self):
        # Modelo v1: nada de sondeo continuo cada 5 s. El tick es
        # como mucho cada 60 s y, si el feed falla/se cuelga,
        # backoff creciente 1, 2, 5, 10 min.
        self.assertEqual(
            registro_mod.INTERVALO_MINIMO_TICK_SEGUNDOS, 60)
        self.assertEqual(registro_mod._espera_tras_tick(5), 60)
        self.assertEqual(registro_mod._espera_tras_tick(3600), 3600)
        for espera in (60, 120, 300, 600, 600):
            registro_mod._registrar_resultado_tick(False)
            self.assertEqual(registro_mod._espera_tras_tick(5), espera)
            estado = registro_mod.estado_registrador()
            self.assertFalse(estado["ultimo_tick_feed_ok"])
            self.assertGreater(estado["backoff_restante_segundos"], 0)
        registro_mod._registrar_resultado_tick(True)
        self.assertEqual(registro_mod._espera_tras_tick(5), 60)
        estado = registro_mod.estado_registrador()
        self.assertTrue(estado["ultimo_tick_feed_ok"])
        self.assertEqual(estado["fallos_consecutivos"], 0)
        self.assertEqual(estado["backoff_restante_segundos"], 0)
        self.assertEqual(estado["intervalo_minimo_segundos"], 60)

    def test_sondeo_adaptativo_solo_con_vehiculos_y_feed_sano(self):
        # Sin vehículos: 60 s. Con vehículos, tick ok y rápido:
        # 15 s. Lento o con cortocircuito: vuelta a 60 s.
        registro_mod._registrar_resultado_tick(True)
        registro_mod._ultimo_tick_entidades = 0
        registro_mod._ultimo_tick_duracion_segundos = 1.0
        self.assertEqual(registro_mod._espera_tras_tick(60), 60)
        registro_mod._ultimo_tick_entidades = 2
        self.assertEqual(registro_mod._espera_tras_tick(60), 15)
        self.assertTrue(
            registro_mod.estado_registrador()["sondeo_activo"])
        registro_mod._ultimo_tick_duracion_segundos = 30.0
        self.assertEqual(registro_mod._espera_tras_tick(60), 60)
        registro_mod._ultimo_tick_duracion_segundos = 1.0
        registro_mod._adaptativo_bloqueado_hasta_epoch = (
            int(time.time()) + 1800)
        self.assertEqual(registro_mod._espera_tras_tick(60), 60)
        self.assertFalse(
            registro_mod.estado_registrador()["sondeo_activo"])
        registro_mod._adaptativo_bloqueado_hasta_epoch = None
        registro_mod._registrar_resultado_tick(False)
        self.assertEqual(registro_mod._espera_tras_tick(60), 60)

    def test_tick_fallido_abre_cortocircuito_adaptativo(self):
        with patch(
            "app.gtfsrt.cliente.obtener_respuesta_cacheada",
            return_value=SimpleNamespace(status_code=0, content=b""),
        ):
            registro_mod.procesar_tick(ahora=AHORA)
        estado = registro_mod.estado_registrador()
        self.assertGreater(
            estado["adaptativo_bloqueado_restante_segundos"], 0)
        self.assertFalse(estado["sondeo_activo"])

    def test_asegurar_tick_no_martillea_en_backoff(self):
        # En backoff, asegurar_tick no lanza tick de emergencia
        # aunque el último tick sea viejo.
        registro_mod._ultimo_tick_epoch = int(time.time()) - 3600
        registro_mod._registrar_resultado_tick(False)
        with patch.object(
                registro_mod, "procesar_tick",
                side_effect=AssertionError("no debe sondear")):
            registro_mod.asegurar_tick()
        registro_mod.detener_registrador()

    def test_tick_fallido_cuenta_para_backoff(self):
        with patch(
            "app.gtfsrt.cliente.obtener_respuesta_cacheada",
            return_value=SimpleNamespace(status_code=0, content=b""),
        ):
            self.assertEqual(registro_mod.procesar_tick(ahora=AHORA), 0)
        self.assertFalse(registro_mod._ultimo_tick_feed_ok)
        self.assertEqual(registro_mod._fallos_consecutivos_tick, 1)
        self.assertGreater(
            registro_mod.estado_registrador()[
                "backoff_restante_segundos"], 0)

    def test_auto_ping_solo_en_horario_de_servicio_y_con_url(self):
        from datetime import datetime as _dt

        with patch.dict(
            os.environ,
            {"MAPA_TPA_PUBLIC_URL": "https://mapa-tpa-v2.onrender.com/"},
        ):
            mediodia = _dt(2026, 12, 11, 12, 0, tzinfo=ZONA)
            madrugada = _dt(2026, 12, 11, 3, 0, tzinfo=ZONA)
            self.assertEqual(
                registro_mod._debe_mantener_despierto(mediodia),
                "https://mapa-tpa-v2.onrender.com/api/v2/registro/estado",
            )
            self.assertIsNone(
                registro_mod._debe_mantener_despierto(madrugada)
            )
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(
                registro_mod._debe_mantener_despierto(
                    _dt(2026, 12, 11, 12, 0, tzinfo=ZONA)
                )
            )

    def test_guardar_es_atomico_y_cargar_lo_recupera(self):
        registro_mod.registrar_paso(TRIP_T0501, STOP_FRAGA, AHORA - 300)
        self.assertTrue(registro_mod.guardar_registro())
        registro_mod.cargar_registro()
        self.assertEqual(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_FRAGA),
            AHORA - 300,
        )


class _RedisFalso:
    """Cliente Redis en memoria para los tests: get/set/delete."""

    def __init__(self, fallar=False):
        self.datos = {}
        self.fallar = fallar

    def get(self, clave):
        if self.fallar:
            raise ConnectionError("redis caído")
        return self.datos.get(clave)

    def set(self, clave, valor, ex=None):
        if self.fallar:
            raise ConnectionError("redis caído")
        self.datos[clave] = valor
        return True

    def delete(self, clave):
        return self.datos.pop(clave, None) is not None


class RegistroVivoRedisTests(unittest.TestCase):
    """El registro sobrevive al reinicio del proceso: Redis es el
    almacén principal y el fichero local su espejo/fallback."""

    def setUp(self):
        registro_mod.detener_registrador()
        registro_mod._ultimo_tick_epoch = None
        registro_mod._ultimo_tick_nuevos = 0
        registro_mod._reiniciar_cliente_redis()
        self._tmp = tempfile.TemporaryDirectory()
        self.ruta = Path(self._tmp.name) / "registro_vivo.json"
        self._parche_ruta = patch.object(
            registro_mod, "RUTA_REGISTRO", self.ruta
        )
        self._parche_ruta.start()
        from app import config as config_mod

        self._parche_url = patch.object(
            config_mod, "REGISTRO_VIVO_REDIS_URL", "redis://falso:6379/0"
        )
        self._parche_url.start()
        self.fake = _RedisFalso()
        self._parche_cliente = patch.object(
            registro_mod, "_obtener_cliente_redis", return_value=self.fake
        )
        self._parche_cliente.start()
        registro_mod.cargar_registro()

    def tearDown(self):
        registro_mod.detener_registrador()
        self._parche_cliente.stop()
        self._parche_url.stop()
        self._parche_ruta.stop()
        self._tmp.cleanup()
        registro_mod._reiniciar_cliente_redis()
        registro_mod.cargar_registro()

    def _clave_redis(self):
        from app import config as config_mod

        return config_mod.REGISTRO_VIVO_REDIS_KEY

    def test_guardar_sube_a_redis_y_cargar_recupera_sin_fichero(self):
        # Simula el reinicio de Render: el fichero local desaparece.
        self.assertTrue(
            registro_mod.registrar_paso(TRIP_T0501, STOP_FRAGA, 1000)
        )
        self.assertTrue(registro_mod.guardar_registro())
        crudo = self.fake.get(self._clave_redis())
        self.assertIsNotNone(crudo)
        self.assertEqual(
            json.loads(crudo)["pasos"][TRIP_T0501][STOP_FRAGA],
            {"epoch": 1000, "fuente": "tu"},
        )
        self.ruta.unlink()
        registro_mod.cargar_registro()
        self.assertEqual(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_FRAGA), 1000
        )
        # Y el fichero se vuelve a escribir como espejo.
        self.assertTrue(self.ruta.is_file())

    def test_el_primero_gana_tambien_tras_recargar_de_redis(self):
        registro_mod.registrar_paso(TRIP_T0501, STOP_FRAGA, 1000)
        registro_mod.guardar_registro()
        self.assertFalse(
            registro_mod.registrar_paso(TRIP_T0501, STOP_FRAGA, 2000)
        )
        self.ruta.unlink()
        registro_mod.cargar_registro()
        self.assertEqual(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_FRAGA), 1000
        )

    def test_redis_caido_no_rompe_el_fichero(self):
        self.fake.fallar = True
        self.assertTrue(
            registro_mod.registrar_paso(TRIP_T0501, STOP_FRAGA, 1000)
        )
        # El fichero guarda igual aunque Redis falle.
        self.assertTrue(registro_mod.guardar_registro())
        self.assertEqual(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_FRAGA), 1000
        )
        # Y al cargar con Redis caído, el fichero hace de fallback.
        registro_mod.cargar_registro()
        self.assertEqual(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_FRAGA), 1000
        )

    def test_redis_con_fecha_de_ayer_se_descarta(self):
        ayer = (
            datetime.now(ZONA).date() - timedelta(days=1)
        ).isoformat()
        self.fake.set(
            self._clave_redis(),
            json.dumps({
                "fecha": ayer,
                "pasos": {TRIP_T0501: {STOP_FRAGA: 1000}},
            }),
        )
        registro_mod.cargar_registro()
        self.assertIsNone(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_FRAGA)
        )
        self.assertEqual(registro_mod._store["pasos"], {})

    def test_fichero_sirve_de_fallback_y_luego_se_sube_a_redis(self):
        self.ruta.write_text(
            json.dumps({
                "fecha": _hoy_iso(),
                "pasos": {TRIP_T0501: {STOP_FRAGA: 1000}},
            }),
            encoding="utf-8",
        )
        registro_mod.cargar_registro()
        self.assertEqual(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_FRAGA), 1000
        )
        self.assertTrue(registro_mod.guardar_registro())
        self.assertEqual(
            json.loads(self.fake.get(self._clave_redis()))["pasos"][
                TRIP_T0501
            ][STOP_FRAGA],
            {"epoch": 1000, "fuente": "observado"},
        )

    def test_sin_url_de_redis_solo_fichero(self):
        with patch.object(
            registro_mod, "_obtener_cliente_redis", return_value=None
        ):
            self.assertTrue(
                registro_mod.registrar_paso(TRIP_T0501, STOP_FRAGA, 1000)
            )
            self.assertTrue(registro_mod.guardar_registro())
            self.assertTrue(self.ruta.is_file())
            estado = registro_mod.estado_registrador()
        self.assertFalse(estado["redis_configurado"])

    def test_redis_sano_sin_clave_no_sale_caido(self):
        # Regresión 2027-01-01: día nuevo sin clave en Redis y sin
        # pasos aún que guardar; el estado decía redis_ok False
        # todo el día («Redis caído») con Redis respondiendo.
        registro_mod.cargar_registro()
        estado = registro_mod.estado_registrador()
        self.assertTrue(estado["redis_configurado"])
        self.assertTrue(estado["redis_ok"])
        self.assertIsNone(estado["redis_ultimo_error"])

    def test_estado_muestra_redis_tras_guardar(self):
        registro_mod.registrar_paso(TRIP_T0501, STOP_FRAGA, 1000)
        registro_mod.guardar_registro()
        estado = registro_mod.estado_registrador()
        self.assertTrue(estado["redis_configurado"])
        self.assertTrue(estado["redis_ok"])
        self.assertEqual(estado["pasos_registrados"], 1)

    def test_cargar_fusiona_redis_y_fichero_sin_perder_pasos(self):
        # Regresión 2026-12-17: memoria/fichero y Redis divergieron
        # y al reiniciar se perdió un paso (Osera) porque cargar
        # elegía Redis y descartaba el fichero. La carga fusiona.
        self.fake.set(
            self._clave_redis(),
            json.dumps({
                "fecha": _hoy_iso(),
                "pasos": {TRIP_T0501: {
                    STOP_FRAGA: {"epoch": 1000, "fuente": "gps"},
                }},
                "ocupaciones": {TRIP_T0501: [
                    {"epoch": 1000, "estado": 0},
                ]},
            }),
        )
        self.ruta.write_text(
            json.dumps({
                "fecha": _hoy_iso(),
                "pasos": {TRIP_T0501: {
                    STOP_FRAGA: {"epoch": 1100, "fuente": "tu"},
                    STOP_CANDASNOS: {"epoch": 2000, "fuente": "gps"},
                }},
                "ocupaciones": {TRIP_T0501: [
                    {"epoch": 2000, "estado": 1},
                ]},
            }),
            encoding="utf-8",
        )
        registro_mod.cargar_registro()
        # Observado gana a GPS aunque llegue de la otra copia, y el
        # paso que solo tenía el fichero no se pierde.
        paso = registro_mod.paso_registrado(TRIP_T0501, STOP_FRAGA)
        self.assertEqual(paso["epoch"], 1100)
        self.assertEqual(paso["fuente"], "tu")
        self.assertEqual(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_CANDASNOS),
            2000,
        )
        exportado = registro_mod.exportar_pasos_registrados()
        self.assertEqual(exportado["total_pasos"], 2)
        self.assertEqual(exportado["total_observaciones_ocupacion"], 2)
        # Y la unión queda reescrita en Redis.
        en_redis = json.loads(self.fake.get(self._clave_redis()))
        self.assertEqual(
            en_redis["pasos"][TRIP_T0501][STOP_CANDASNOS]["epoch"],
            2000,
        )

    def test_guardar_no_pisa_pasos_que_solo_tiene_redis(self):
        # Otro escritor guardó en Redis un paso que este proceso no
        # tiene en memoria: guardar debe fusionarlo, no pisarlo.
        registro_mod.registrar_paso(TRIP_T0501, STOP_FRAGA, 1000)
        self.assertTrue(registro_mod.guardar_registro())
        self.fake.set(
            self._clave_redis(),
            json.dumps({
                "fecha": _hoy_iso(),
                "pasos": {TRIP_T0501: {
                    STOP_CANDASNOS: {"epoch": 2000, "fuente": "gps"},
                }},
            }),
        )
        registro_mod.registrar_paso(TRIP_T0501, STOP_PENALBA, 3000)
        self.assertTrue(registro_mod.guardar_registro())
        self.assertEqual(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_CANDASNOS),
            2000,
        )
        en_redis = json.loads(self.fake.get(self._clave_redis()))
        self.assertEqual(
            sorted(en_redis["pasos"][TRIP_T0501]),
            sorted([STOP_FRAGA, STOP_CANDASNOS, STOP_PENALBA]),
        )

    def test_recuperacion_fusiona_copia_exportada_de_hoy(self):
        # El fichero de recuperación (copia exportada del propio
        # registro) restaura pasos perdidos sin inventar horas.
        recuperacion = self.ruta.with_name("registro_recuperacion.json")
        recuperacion.write_text(
            json.dumps({
                "fecha": _hoy_iso(),
                "pasos": {TRIP_T0501: {
                    STOP_CANDASNOS: {"epoch": 2000, "fuente": "gps"},
                }},
            }),
            encoding="utf-8",
        )
        registro_mod.cargar_registro()
        self.assertEqual(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_CANDASNOS),
            2000,
        )

    def test_ttl_hasta_fin_de_dia(self):
        segundos = registro_mod._segundos_hasta_fin_dia()
        self.assertGreaterEqual(segundos, 60)
        self.assertLessEqual(segundos, 25 * 3600)


class RegistroVivoWsgiTests(unittest.TestCase):
    """El arranque en app/wsgi.py es como la v1: al importar no se
    descarga nada del feed ni arranca el registrador; solo se
    programa su arranque con calma. Con MAPA_TPA_REGISTRO_VIVO=0
    ni siquiera se programa."""

    def setUp(self):
        registro_mod.detener_registrador()
        registro_mod._arranque_programado = False
        registro_mod._primera_descarga_usuario_ok_epoch = None

    def tearDown(self):
        registro_mod.detener_registrador()
        registro_mod._arranque_programado = False

    def test_wsgi_no_arranca_con_env_0(self):
        import importlib

        import app.wsgi as wsgi_mod

        with patch.dict(os.environ, {"MAPA_TPA_REGISTRO_VIVO": "0"}):
            importlib.reload(wsgi_mod)
        self.assertIsNone(registro_mod._hilo)
        self.assertFalse(registro_mod._arranque_programado)

    def test_wsgi_arranque_como_v1_sin_descargar_nada(self):
        import importlib

        import app.wsgi as wsgi_mod

        entorno = dict(os.environ)
        entorno.pop("MAPA_TPA_REGISTRO_VIVO", None)
        # Espera larga para que el temporizador no dispare en la
        # suite: lo que se comprueba es que al importar no hay hilo
        # registrador ni ninguna descarga del feed.
        with patch.dict(os.environ, entorno, clear=True), patch.object(
            registro_mod, "ESPERA_ARRANQUE_REGISTRADOR_SEGUNDOS", 3600
        ), patch(
            "app.gtfsrt.cliente.obtener_respuesta_cacheada",
            side_effect=AssertionError("no debe descargar al arrancar"),
        ):
            importlib.reload(wsgi_mod)
        self.assertIsNone(registro_mod._hilo)
        self.assertTrue(registro_mod._arranque_programado)


def _feed_posicion_gps(lat, lon, epoch, secuencia_actual=2):
    """VehiclePositions con un vehículo en movimiento (IN_TRANSIT_TO)
    en la posición/timestamp dados, expedición T05-01."""
    from google.transit import gtfs_realtime_pb2

    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    ent = feed.entity.add()
    ent.id = "vp-gps"
    ent.vehicle.trip.trip_id = TRIP_T0501
    ent.vehicle.trip.route_id = ROUTE_T0501
    ent.vehicle.vehicle.id = "veh-gps"
    ent.vehicle.current_status = (
        gtfs_realtime_pb2.VehiclePosition.IN_TRANSIT_TO)
    ent.vehicle.current_stop_sequence = secuencia_actual
    ent.vehicle.position.latitude = lat
    ent.vehicle.position.longitude = lon
    ent.vehicle.timestamp = epoch
    return feed.SerializeToString()


def _coords_parada(stop_id):
    return registro_mod._coordenadas_paradas("T05")[stop_id]


class RegistroPasosGpsTests(unittest.TestCase):
    """Paso estimado por GPS: cruce claro entre dos posiciones."""

    def setUp(self):
        registro_mod.detener_registrador()
        registro_mod._ultimas_posiciones_gps.clear()
        self._tmp = tempfile.TemporaryDirectory()
        self.ruta = Path(self._tmp.name) / "registro_vivo.json"
        self._parche_ruta = patch.object(
            registro_mod, "RUTA_REGISTRO", self.ruta)
        self._parche_ruta.start()
        registro_mod.cargar_registro()

    def tearDown(self):
        registro_mod.detener_registrador()
        registro_mod._ultimas_posiciones_gps.clear()
        self._parche_ruta.stop()
        self._tmp.cleanup()
        registro_mod.cargar_registro()

    def test_cruce_claro_registra_paso_estimado_gps(self):
        lat, lon = _coords_parada(STOP_CANDASNOS)
        # Primera posición: sin anterior no hay segmento ni paso.
        pasos = registro_mod.extraer_pasos_gps(
            _feed_posicion_gps(lat - 0.005, lon - 0.005, AHORA - 60),
            "T05", AHORA)
        self.assertEqual(pasos, [])
        # Segunda posición al otro lado de la parada: el segmento
        # cruza Candásnos hacia la mitad -> paso sobre AHORA-30.
        pasos = registro_mod.extraer_pasos_gps(
            _feed_posicion_gps(lat + 0.005, lon + 0.005, AHORA),
            "T05", AHORA)
        self.assertEqual(len(pasos), 1)
        trip_id, stop_id, epoch, metodo, dt = pasos[0]
        self.assertEqual((metodo, dt), ("cruce", 60))
        self.assertEqual((trip_id, stop_id), (TRIP_T0501, STOP_CANDASNOS))
        self.assertAlmostEqual(epoch, AHORA - 30, delta=5)
        self.assertTrue(registro_mod.registrar_paso(
            trip_id, stop_id, epoch, fuente="gps"))
        paso = registro_mod.paso_registrado(TRIP_T0501, STOP_CANDASNOS)
        self.assertEqual(paso["fuente"], "gps")
        self.assertTrue(paso["estimado_gps"])
        self.assertEqual(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_CANDASNOS),
            epoch)

    def test_secuencia_confirma_paso_aunque_punto_desplazado(self):
        # Segmento a ~220 m del punto guardado: sin cruce claro,
        # pero la secuencia pasa de Candásnos (1) a la siguiente
        # (2), así que el paso ocurrió entre ambas posiciones.
        lat, lon = _coords_parada(STOP_CANDASNOS)
        registro_mod.extraer_pasos_gps(
            _feed_posicion_gps(lat + 0.002, lon - 0.005, AHORA - 60,
                               secuencia_actual=1),
            "T05", AHORA)
        pasos = registro_mod.extraer_pasos_gps(
            _feed_posicion_gps(lat + 0.002, lon + 0.005, AHORA,
                               secuencia_actual=2),
            "T05", AHORA)
        self.assertEqual(len(pasos), 1)
        self.assertEqual(pasos[0][1], STOP_CANDASNOS)
        self.assertAlmostEqual(pasos[0][2], AHORA - 30, delta=5)

    def test_sin_cruce_claro_no_registra(self):
        lat, lon = _coords_parada(STOP_CANDASNOS)
        # Segmento paralelo a ~1,1 km de la parada: no hay cruce.
        registro_mod.extraer_pasos_gps(
            _feed_posicion_gps(lat + 0.01, lon - 0.005, AHORA - 60),
            "T05", AHORA)
        pasos = registro_mod.extraer_pasos_gps(
            _feed_posicion_gps(lat + 0.01, lon + 0.005, AHORA),
            "T05", AHORA)
        self.assertEqual(pasos, [])

    def test_posicion_en_la_parada_aunque_proyeccion_fuera(self):
        # Visto en vivo en Condado (2026-12-16): una posición a
        # pocos metros de la parada cuya proyección cae justo
        # fuera del segmento no debe perderse; el paso es esa
        # posición. Y al salir de la parada, lo mismo al revés.
        lat, lon = _coords_parada(STOP_CANDASNOS)
        self.assertEqual(
            registro_mod._cruce_gps(
                (lat + 0.0036, lon + 0.0036, AHORA - 60),
                (lat + 0.0002, lon + 0.0001, AHORA),
                lat, lon),
            1.0)
        self.assertEqual(
            registro_mod._cruce_gps(
                (lat + 0.0002, lon + 0.0001, AHORA - 60),
                (lat + 0.0036, lon + 0.0036, AHORA),
                lat, lon),
            0.0)
        # Pero un extremo lejos de la parada sigue sin ser cruce.
        self.assertIsNone(
            registro_mod._cruce_gps(
                (lat + 0.0036, lon + 0.0036, AHORA - 60),
                (lat + 0.002, lon + 0.002, AHORA),
                lat, lon))

    def test_hueco_grande_o_sin_timestamp_no_registra(self):
        lat, lon = _coords_parada(STOP_CANDASNOS)
        registro_mod.extraer_pasos_gps(
            _feed_posicion_gps(lat - 0.005, lon - 0.005, AHORA - 3600),
            "T05", AHORA)
        # Hueco de una hora entre posiciones: cruce no claro.
        pasos = registro_mod.extraer_pasos_gps(
            _feed_posicion_gps(lat + 0.005, lon + 0.005, AHORA),
            "T05", AHORA)
        self.assertEqual(pasos, [])

    def test_reaparicion_tras_hueco_en_destino_registra_presencia(self):
        # Visto en vivo el 2026-12-17: el feed se cortó durante la
        # llegada a la Intermodal (20:45-20:50) y el cruce solo se
        # registró maniobrando a las 20:52, tarde; en la expedición
        # de las 13:00 la llegada se perdió entera. Si al reaparecer
        # el autobús ya está en la parada, esa presencia es el paso.
        stop_intermodal = "8ddaeb32-d3d4-4d85-85b9-b553093d0507"
        lat, lon = _coords_parada(stop_intermodal)
        registro_mod.extraer_pasos_gps(
            _feed_posicion_gps(
                lat - 0.05, lon + 0.05, AHORA - 600,
                secuencia_actual=14),
            "T05", AHORA)
        pasos = registro_mod.extraer_pasos_gps(
            _feed_posicion_gps(
                lat, lon, AHORA, secuencia_actual=14),
            "T05", AHORA)
        self.assertEqual(
            pasos, [(TRIP_T0501, stop_intermodal, AHORA,
                     "cruce", 600)])

    def test_primera_posicion_en_la_parada_registra_presencia(self):
        lat, lon = _coords_parada(STOP_CANDASNOS)
        pasos = registro_mod.extraer_pasos_gps(
            _feed_posicion_gps(lat, lon, AHORA),
            "T05", AHORA)
        self.assertEqual(
            pasos, [(TRIP_T0501, STOP_CANDASNOS, AHORA,
                     "presencia", None)])
        # Lejos de toda parada de la expedición no hay presencia.
        registro_mod._ultimas_posiciones_gps.clear()
        pasos = registro_mod.extraer_pasos_gps(
            _feed_posicion_gps(lat + 0.01, lon, AHORA),
            "T05", AHORA)
        self.assertEqual(pasos, [])

    def test_presencia_en_origen_demasiado_temprano_no_registra(self):
        lat, lon = _coords_parada(STOP_FRAGA)
        salida = int(datetime.combine(
            datetime.now(ZONA).date(),
            datetime.min.time().replace(hour=7, minute=30),
            tzinfo=ZONA).timestamp())
        pasos = registro_mod.extraer_pasos_gps(
            _feed_posicion_gps(
                lat, lon, salida - 435, secuencia_actual=1),
            "T05", salida)
        self.assertEqual(pasos, [])

    def test_metodo_y_dt_se_conservan_y_cruce_gana_a_presencia(self):
        # Auditoría de fiabilidad 2026-12-17: presencia y cruce no
        # se distinguían en el store (ambos «gps») y una presencia
        # bloqueaba un cruce posterior con mejor hora.
        self.assertTrue(registro_mod.registrar_paso(
            TRIP_T0501, STOP_CANDASNOS, 1000, fuente="gps",
            metodo="presencia", dt=600))
        self.assertTrue(registro_mod.registrar_paso(
            TRIP_T0501, STOP_CANDASNOS, 900, fuente="gps",
            metodo="cruce", dt=25))
        paso = registro_mod.paso_registrado(TRIP_T0501, STOP_CANDASNOS)
        self.assertEqual(paso["epoch"], 900)
        self.assertEqual(paso["metodo"], "cruce")
        self.assertEqual(paso["dt"], 25)
        exportado = registro_mod.exportar_pasos_registrados()
        guardado = exportado["pasos"][TRIP_T0501][STOP_CANDASNOS]
        self.assertEqual(guardado["metodo"], "cruce")
        self.assertEqual(guardado["dt"], 25)

    def test_secuencia_desde_stop_id_y_epoch_futuro(self):
        # GMV no publica current_stop_sequence, solo stop_id: la
        # guarda de secuencia debe derivarse de esa parada. Y una
        # posición con reloj adelantado no registra nada.
        from google.transit import gtfs_realtime_pb2
        lat, lon = _coords_parada(STOP_CANDASNOS)

        def feed(stop_id, epoch):
            f = gtfs_realtime_pb2.FeedMessage()
            f.header.gtfs_realtime_version = "2.0"
            ent = f.entity.add()
            ent.id = "vp-stop-id"
            ent.vehicle.trip.trip_id = TRIP_T0501
            ent.vehicle.trip.route_id = ROUTE_T0501
            ent.vehicle.vehicle.id = "veh-stop-id"
            ent.vehicle.stop_id = stop_id
            ent.vehicle.position.latitude = lat
            ent.vehicle.position.longitude = lon
            ent.vehicle.timestamp = epoch
            return f.SerializeToString()

        # En Candasnos pero el feed dice que la parada actual es
        # Fraga (secuencia anterior): presencia descartada.
        pasos = registro_mod.extraer_pasos_gps(
            feed(STOP_FRAGA, AHORA), "T05", AHORA)
        self.assertEqual(pasos, [])
        # Epoch en el futuro: ignorado aunque esté en la parada.
        registro_mod._ultimas_posiciones_gps.clear()
        pasos = registro_mod.extraer_pasos_gps(
            feed(STOP_CANDASNOS, AHORA + 3600), "T05", AHORA)
        self.assertEqual(pasos, [])

    def test_observado_gana_a_gps_y_al_reves_no(self):
        self.assertTrue(registro_mod.registrar_paso(
            TRIP_T0501, STOP_FRAGA, 1000, fuente="gps"))
        # Llega el paso observado: sustituye a la estimación.
        self.assertTrue(registro_mod.registrar_paso(
            TRIP_T0501, STOP_FRAGA, 1100, fuente="tu"))
        paso = registro_mod.paso_registrado(TRIP_T0501, STOP_FRAGA)
        self.assertEqual(paso, {"epoch": 1100, "fuente": "tu",
                                "estimado": False,
                                "estimado_gps": False})
        # Y una estimación posterior no pisa el observado.
        self.assertFalse(registro_mod.registrar_paso(
            TRIP_T0501, STOP_FRAGA, 900, fuente="gps"))
        self.assertEqual(
            registro_mod.hora_real_paso(TRIP_T0501, STOP_FRAGA), 1100)

    def test_presencia_en_origen_mucho_antes_de_salir_no_es_salida(self):
        # Visto en vivo el 2026-12-16: falsa «salida» de la
        # Intermodal 7,2 min antes, con la siguiente parada ya con
        # retraso. La presencia en origen (cruce GPS o STOPPED_AT)
        # más de 2 min antes de la salida programada se ignora; a
        # 1 min antes sí puede ser la salida real.
        from google.transit import gtfs_realtime_pb2

        lat, lon = _coords_parada(STOP_FRAGA)
        salida = int(datetime.combine(
            datetime.now(ZONA).date(),
            datetime.min.time().replace(hour=7, minute=30),
            tzinfo=ZONA).timestamp())
        # Cruce estimado a salida-435 s (7,2 min antes): nada.
        registro_mod.extraer_pasos_gps(
            _feed_posicion_gps(
                lat - 0.005, lon - 0.005, salida - 495,
                secuencia_actual=1),
            "T05", salida)
        pasos = registro_mod.extraer_pasos_gps(
            _feed_posicion_gps(
                lat + 0.005, lon + 0.005, salida - 375,
                secuencia_actual=1),
            "T05", salida)
        self.assertEqual(pasos, [])
        # Cruce estimado a salida-60 s: salida real plausible.
        registro_mod._ultimas_posiciones_gps.clear()
        registro_mod.extraer_pasos_gps(
            _feed_posicion_gps(
                lat - 0.005, lon - 0.005, salida - 120,
                secuencia_actual=1),
            "T05", salida)
        pasos = registro_mod.extraer_pasos_gps(
            _feed_posicion_gps(
                lat + 0.005, lon + 0.005, salida,
                secuencia_actual=1),
            "T05", salida)
        self.assertEqual(len(pasos), 1)
        self.assertEqual(pasos[0][1], STOP_FRAGA)
        self.assertAlmostEqual(pasos[0][2], salida - 60, delta=5)
        # STOPPED_AT en origen a salida-435 s: tampoco es salida.
        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        ent = feed.entity.add()
        ent.id = "vp-origen-temprano"
        ent.vehicle.trip.trip_id = TRIP_T0501
        ent.vehicle.trip.route_id = ROUTE_T0501
        ent.vehicle.vehicle.id = "veh-origen"
        ent.vehicle.current_status = (
            gtfs_realtime_pb2.VehiclePosition.STOPPED_AT)
        ent.vehicle.stop_id = STOP_FRAGA
        ent.vehicle.timestamp = salida - 435
        self.assertEqual(
            registro_mod.extraer_pasos_vehiclepositions(
                feed.SerializeToString(), "T05", salida),
            [])

    def test_purga_al_cargar_falso_paso_de_origen(self):
        salida = int(datetime.combine(
            datetime.now(ZONA).date(),
            datetime.min.time().replace(hour=7, minute=30),
            tzinfo=ZONA).timestamp())
        self.ruta.write_text(
            json.dumps({
                "fecha": _hoy_iso(),
                "pasos": {TRIP_T0501: {
                    STOP_FRAGA: {
                        "epoch": salida - 435, "fuente": "gps"},
                    STOP_CANDASNOS: {
                        "epoch": salida + 22 * 60, "fuente": "gps"},
                }},
            }),
            encoding="utf-8",
        )
        registro_mod.cargar_registro()
        self.assertIsNone(
            registro_mod.paso_registrado(TRIP_T0501, STOP_FRAGA))
        self.assertIsNotNone(
            registro_mod.paso_registrado(TRIP_T0501, STOP_CANDASNOS))

    def test_formato_legado_solo_epoch_se_carga_como_observado(self):
        self.ruta.write_text(
            json.dumps({
                "fecha": _hoy_iso(),
                "pasos": {TRIP_T0501: {STOP_FRAGA: 1000}},
            }),
            encoding="utf-8",
        )
        registro_mod.cargar_registro()
        paso = registro_mod.paso_registrado(TRIP_T0501, STOP_FRAGA)
        self.assertEqual(paso, {"epoch": 1000, "fuente": "observado",
                                "estimado": False,
                                "estimado_gps": False})

    def test_tick_registra_paso_gps_desde_vehiclepositions(self):
        lat, lon = _coords_parada(STOP_CANDASNOS)
        contenidos = [
            _feed_posicion_gps(lat - 0.005, lon - 0.005, AHORA - 60),
            _feed_posicion_gps(lat + 0.005, lon + 0.005, AHORA),
        ]

        def fake_cache(url, familia, ttl, headers, timeout):
            if familia == "vehiclepositions":
                return SimpleNamespace(
                    status_code=200, content=contenidos[0])
            return SimpleNamespace(status_code=0, content=b"")

        with patch(
            "app.gtfsrt.cliente.obtener_respuesta_cacheada",
            side_effect=fake_cache,
        ):
            self.assertEqual(registro_mod.procesar_tick(ahora=AHORA), 0)
            contenidos.pop(0)
            self.assertEqual(registro_mod.procesar_tick(ahora=AHORA), 1)
        paso = registro_mod.paso_registrado(TRIP_T0501, STOP_CANDASNOS)
        self.assertIsNotNone(paso)
        self.assertTrue(paso["estimado_gps"])

    def test_web_rotula_estimado_por_gps(self):
        html = (Path(__file__).resolve().parents[1]
                / "templates" / "index.html").read_text(encoding="utf-8")
        self.assertIn("pasó sobre las", html)
        self.assertIn("estimado por GPS", html)


class ArranqueComoV1Tests(unittest.TestCase):
    """Arranque en frío: nada descarga hasta que un usuario pide."""

    def setUp(self):
        registro_mod.detener_registrador()
        registro_mod._proceso_arrancado_epoch = time.time()
        registro_mod._primera_descarga_usuario_ok_epoch = None
        registro_mod._arranque_programado = False
        registro_mod._ultimo_tick_epoch = None

    def tearDown(self):
        registro_mod.detener_registrador()
        registro_mod._proceso_arrancado_epoch = time.time() - 3600
        registro_mod._primera_descarga_usuario_ok_epoch = None
        registro_mod._arranque_programado = False

    def test_en_frio_asegurar_tick_no_arranca_ni_descarga(self):
        self.assertFalse(registro_mod.puede_arrancar_registrador())
        with patch(
            "app.gtfsrt.cliente.obtener_respuesta_cacheada",
            side_effect=AssertionError("no debe descargar en frío"),
        ):
            registro_mod.asegurar_tick()
        self.assertIsNone(registro_mod._hilo)
        estado = registro_mod.estado_registrador()
        self.assertFalse(estado["activo"])
        self.assertGreater(
            estado["arranque_registrador_en_segundos"], 0)
        self.assertFalse(estado["primera_descarga_usuario_ok"])

    def test_tras_espera_o_primera_descarga_usuario_puede_arrancar(self):
        ahora = time.time()
        self.assertTrue(registro_mod.puede_arrancar_registrador(
            ahora + registro_mod.ESPERA_ARRANQUE_REGISTRADOR_SEGUNDOS))
        registro_mod._primera_descarga_usuario_ok_epoch = ahora
        self.assertFalse(registro_mod.puede_arrancar_registrador(ahora))
        self.assertTrue(registro_mod.puede_arrancar_registrador(
            ahora
            + registro_mod.ESPERA_TRAS_PRIMERA_DESCARGA_USUARIO_SEGUNDOS))

    def test_notificar_descarga_usuario_programa_arranque_calmo(self):
        with patch.object(
            registro_mod,
            "ESPERA_TRAS_PRIMERA_DESCARGA_USUARIO_SEGUNDOS", 3600,
        ):
            registro_mod.notificar_descarga_usuario_ok()
        self.assertIsNotNone(
            registro_mod._primera_descarga_usuario_ok_epoch)
        # No arranca al instante: empieza con calma.
        self.assertIsNone(registro_mod._hilo)
        # Segunda notificación: no reprograma ni rompe.
        registro_mod.notificar_descarga_usuario_ok()


if __name__ == "__main__":
    unittest.main()
