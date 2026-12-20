"""Tiempo real de cualquier concesión (feed único de GMV).

Hoy GMV solo publica la T05, pero Daniel pidió que si añade
vehículos de otra concesión salgan automáticamente. Aquí se
simula un feed con una expedición T13 (trip_id original del feed,
distinto del interno «corr-…» reconstruido desde el PDF) y se
comprueba que aparece en vehículos, llegadas y registro, que una
entidad desconocida no se muestra con línea inventada pero queda
contada en la presencia, y que el tick sigue descargando una sola
vez por familia (sin sondeo extra por concesión).
"""
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app import app, state as state_mod
from app.dominio import horarios
from app.gtfsrt import identidad, llegadas, registro as registro_mod
from app.gtfsrt import vehiculos

ZONA = ZoneInfo("Europe/Madrid")


def _expedicion_t13_hoy():
    """Primera expedición T13 activa hoy con al menos 3 paradas."""
    dataset = state_mod.GTFS_DATASETS["T13"]
    hoy = datetime.now(ZONA).date()
    por_viaje = {}
    for registro in dataset["schedule"]["stop_times"]:
        por_viaje.setdefault(registro["trip_id"], []).append(registro)
    for trip_id, registros in por_viaje.items():
        primero = registros[0]
        if len(registros) < 3:
            continue
        if horarios.servicio_activo_gtfs(
                primero["service_id"], hoy, dataset["schedule"]):
            return dataset, trip_id, registros
    raise unittest.SkipTest("Sin expedición T13 activa hoy")


class TiempoRealOtraConcesionTests(unittest.TestCase):
    def setUp(self):
        self.dataset, self.trip_interno, self.registros = \
            _expedicion_t13_hoy()
        self.primero = self.registros[0]
        self.route_id = self.primero["route_id"]
        self.direccion = int(self.primero["direction_id"])
        self.salida = self.primero["departure_time"]
        self.hoy = datetime.now(ZONA).date()
        self.ahora = int(time.time())
        self.stop_objetivo = self.registros[1]["stop_id"]
        state_mod.PRESENCIA_GTFSRT.clear()

    def _descriptor(self, trip):
        trip.trip_id = "trip-original-gmv-t13"
        trip.route_id = self.route_id
        trip.direction_id = self.direccion
        trip.start_time = self.salida
        trip.start_date = self.hoy.strftime("%Y%m%d")

    def _feed_vehiculos(self, con_desconocido=True):
        from google.transit import gtfs_realtime_pb2

        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        ent = feed.entity.add()
        ent.id = "veh-t13"
        self._descriptor(ent.vehicle.trip)
        ent.vehicle.vehicle.id = "veh-t13"
        ent.vehicle.vehicle.label = "9999"
        ent.vehicle.position.latitude = 41.65
        ent.vehicle.position.longitude = -1.2
        ent.vehicle.position.speed = 10.0
        ent.vehicle.timestamp = self.ahora
        if con_desconocido:
            ent = feed.entity.add()
            ent.id = "veh-x"
            ent.vehicle.trip.trip_id = "trip-que-no-existe"
            ent.vehicle.trip.route_id = "ruta-que-no-existe"
            ent.vehicle.vehicle.id = "veh-x"
            ent.vehicle.position.latitude = 41.0
            ent.vehicle.position.longitude = -1.0
            ent.vehicle.timestamp = self.ahora
        return feed.SerializeToString()

    def _feed_tripupdates(self):
        from google.transit import gtfs_realtime_pb2

        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        ent = feed.entity.add()
        ent.id = "tu-t13"
        self._descriptor(ent.trip_update.trip)
        ent.trip_update.vehicle.id = "veh-t13"
        # Parada ya pasada (para el registro) y objetivo futura.
        stu = ent.trip_update.stop_time_update.add()
        stu.stop_sequence = int(self.registros[0]["stop_sequence"])
        stu.stop_id = self.registros[0]["stop_id"]
        stu.departure.time = self.ahora - 120
        stu = ent.trip_update.stop_time_update.add()
        stu.stop_sequence = int(self.registros[1]["stop_sequence"])
        stu.stop_id = self.stop_objetivo
        stu.departure.time = self.ahora + 600
        stu.departure.delay = 180
        stu = ent.trip_update.stop_time_update.add()
        stu.stop_sequence = int(self.registros[2]["stop_sequence"])
        stu.stop_id = self.registros[2]["stop_id"]
        stu.departure.time = self.ahora + 1200
        return feed.SerializeToString()

    def _respuesta(self, vp=None, tu=None):
        def _fake(url, familia, *args, **kwargs):
            contenido = vp if familia == "vehiclepositions" else tu
            return SimpleNamespace(status_code=200, content=contenido)
        return _fake

    def test_identidad_casa_expedicion_reconstruida(self):
        identidad_viaje = identidad.identificar(
            self.route_id, "trip-original-gmv-t13", self.direccion,
            self.salida, self.hoy)
        self.assertEqual(identidad_viaje["concesion"], "T13")
        self.assertEqual(
            identidad_viaje["trip_id_interno"], self.trip_interno)
        self.assertIsNone(identidad.identificar(
            "ruta-que-no-existe", "trip-que-no-existe", 0,
            "06:30:00", self.hoy))

    def test_vehiculos_t13_y_todos_sin_inventar_desconocido(self):
        vp = self._feed_vehiculos()
        tu = self._feed_tripupdates()
        with patch("app.gtfsrt.cliente.obtener_respuesta_cacheada",
                   side_effect=self._respuesta(vp, tu)):
            estado, buses = vehiculos.obtener_vehiculos("T13")
            self.assertEqual(estado, 200)
            self.assertEqual(len(buses), 1)
            bus = buses[0]
            self.assertEqual(bus["concesion"], "T13")
            self.assertTrue(bus["linea"].startswith("T13-"))
            self.assertEqual(bus["trip_id"], self.trip_interno)
            self.assertEqual(bus["trip_id_feed"],
                             "trip-original-gmv-t13")
            self.assertIsInstance(bus["retraso_segundos"], int)
            # Todos: sale la T13 y no el desconocido.
            estado, todos = vehiculos.obtener_vehiculos(None)
            self.assertEqual(estado, 200)
            self.assertEqual([b["concesion"] for b in todos], ["T13"])
            # Otra concesión sin vehículos en el feed: [] veraz.
            estado, vacio = vehiculos.obtener_vehiculos("T05")
            self.assertEqual((estado, vacio), (200, []))
        presencia = identidad.presencia()
        self.assertEqual(presencia["concesiones_en_feed"], ["T13"])
        self.assertEqual(
            presencia["por_familia"]["vehiclepositions"]
            ["sin_identificar"], 1)

    def test_llegadas_t13_con_trip_interno(self):
        tu = self._feed_tripupdates()
        with patch("app.gtfsrt.cliente.obtener_respuesta_cacheada",
                   side_effect=self._respuesta(None, tu)):
            datos = llegadas.obtener_llegadas_en_tiempo_real(
                self.stop_objetivo, "T13")
        self.assertTrue(datos["tiempo_real_disponible"])
        self.assertEqual(len(datos["llegadas"]), 1)
        llegada = datos["llegadas"][0]
        self.assertEqual(llegada["concesion"], "T13")
        self.assertEqual(llegada["trip_id"], self.trip_interno)
        self.assertIsInstance(llegada["retraso_segundos"], int)
        self.assertGreaterEqual(llegada["minutos"], 9)
        self.assertFalse(llegada["pasado"])

    def test_registro_t13_observado_y_gps(self):
        tu = self._feed_tripupdates()
        pasos = registro_mod.extraer_pasos_tripupdates(
            tu, None, self.ahora)
        self.assertIn(
            (self.trip_interno, self.registros[0]["stop_id"],
             self.ahora - 120, "tu"), pasos)
        # GPS: dos posiciones cruzando la parada objetivo.
        from google.transit import gtfs_realtime_pb2

        coords = registro_mod._coordenadas_paradas("T13").get(
            self.stop_objetivo)
        self.assertIsNotNone(coords)
        registro_mod._ultimas_posiciones_gps.clear()
        for desplazamiento, epoch in ((-0.002, self.ahora - 60),
                                      (0.002, self.ahora)):
            feed = gtfs_realtime_pb2.FeedMessage()
            feed.header.gtfs_realtime_version = "2.0"
            ent = feed.entity.add()
            ent.id = "veh-t13"
            self._descriptor(ent.vehicle.trip)
            ent.vehicle.vehicle.id = "veh-t13"
            ent.vehicle.position.latitude = coords[0] + desplazamiento
            ent.vehicle.position.longitude = coords[1]
            ent.vehicle.timestamp = epoch
            pasos_gps = registro_mod.extraer_pasos_gps(
                feed.SerializeToString(), None, self.ahora)
        self.assertTrue(any(
            trip == self.trip_interno and stop == self.stop_objetivo
            for trip, stop, _epoch, *_resto in pasos_gps))

    def test_tick_una_descarga_por_familia(self):
        registro_mod.detener_registrador()
        with tempfile.TemporaryDirectory() as tmp:
            ruta = Path(tmp) / "registro_vivo.json"
            with patch.object(registro_mod, "RUTA_REGISTRO", ruta):
                registro_mod.cargar_registro()
                vp = self._feed_vehiculos(con_desconocido=False)
                tu = self._feed_tripupdates()
                llamadas = []

                def _fake(url, familia, *args, **kwargs):
                    llamadas.append(familia)
                    contenido = vp if familia == "vehiclepositions" \
                        else tu
                    return SimpleNamespace(
                        status_code=200, content=contenido)

                with patch(
                        "app.gtfsrt.cliente.obtener_respuesta_cacheada",
                        side_effect=_fake):
                    registro_mod.procesar_tick(ahora=self.ahora)
                # Una por familia, no una por concesión.
                self.assertEqual(
                    sorted(llamadas),
                    ["tripupdates", "vehiclepositions"])
                self.assertIsNotNone(registro_mod.hora_real_paso(
                    self.trip_interno, self.registros[0]["stop_id"]))
                registro_mod.cargar_registro()

    def test_estado_muestra_presencia_sin_identificar(self):
        vp = self._feed_vehiculos()
        tu = self._feed_tripupdates()
        with patch("app.gtfsrt.cliente.obtener_respuesta_cacheada",
                   side_effect=self._respuesta(vp, tu)):
            vehiculos.obtener_vehiculos(None)
        datos = app.test_client().get("/api/v2/estado").get_json()
        self.assertEqual(datos["concesiones_en_feed"], ["T13"])
        self.assertEqual(
            datos["feeds_rt"]["GMV"]["presencia"]
            ["vehiclepositions"]["sin_identificar"], 1)
        self.assertEqual(len(datos["tiempo_real_concesiones"]), 15)


if __name__ == "__main__":
    unittest.main()
