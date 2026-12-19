"""Renfe Cercanías C1 en conjunto con el autobús (API v2).

Datos reales del recorte data/cercanias_c1.json (GTFS Renfe
2026-12-18 a 2027-01-16) y feeds GTFS-RT simulados: vacío, caído y
con un tren C1, para comprobar que nunca se inventa posición ni
retraso. Las salidas se piden para mañana dentro de la vigencia;
si la vigencia caduca, hay que actualizar el GTFS con
scripts/recortar_cercanias_c1.py y estos tests lo dicen saltando.
"""
import os
import time
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

from app import app
from app import cercanias as cercanias_mod

ZONA = ZoneInfo("Europe/Madrid")
HOY = datetime.now(ZONA).date()
MANANA = HOY + timedelta(days=1)


def _fecha_prueba():
    vig = cercanias_mod.vigencia()
    if MANANA.isoformat() > vig["hasta"]:
        return None
    return max(MANANA.isoformat(), vig["desde"])


FECHA = _fecha_prueba()


def _feed_vacio():
    from google.transit import gtfs_realtime_pb2
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    feed.header.timestamp = int(time.time())
    return feed


def _estado_ok(feed):
    return {"disponible": True, "actualizado": "00:00:00",
            "timestamp": int(time.time()),
            "entidades": len(feed.entity), "error": None}


def _mock_feeds(feeds):
    """Patch de _descargar_feed: {nombre: feed_o_None}."""
    def descargar(nombre):
        feed = feeds.get(nombre)
        if feed is None:
            return None, {"disponible": False, "actualizado": None,
                          "timestamp": None, "entidades": 0,
                          "error": "simulado"}
        return feed, _estado_ok(feed)
    return patch.object(cercanias_mod, "_descargar_feed", descargar)


class CercaniasDatosTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        if FECHA is None:
            self.skipTest("Vigencia C1 caducada: actualizar el GTFS "
                          "de Renfe con scripts/recortar_cercanias_c1.py")

    def test_estaciones_y_vigencia(self):
        r = self.client.get("/api/v2/cercanias/estaciones")
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertEqual(
            [e["stop_id"] for e in d["estaciones"]],
            ["renfe:70800", "renfe:70801", "renfe:04040",
             "renfe:70806", "renfe:70807", "renfe:71100"])
        self.assertTrue(all(e["modo"] == "tren"
                            and e["lineas"] == ["C1"]
                            and e["concesion"] == "RENFE"
                            for e in d["estaciones"]))
        self.assertEqual(d["atribucion"],
                         "Datos: Renfe Operadora, CC BY 4.0")
        self.assertEqual(d["vigencia"]["desde"], "2026-12-18")
        self.assertEqual(d["vigencia"]["hasta"], "2027-01-16")

    def test_busqueda_estaciones(self):
        casos = {
            "casetas": "renfe:70800",
            "utebo": "renfe:70801",
            "delicias": "renfe:04040",
            "portillo": "renfe:70806",
            "goya": "renfe:70807",
            "miraflores": "renfe:71100",
        }
        for q, stop_id in casos.items():
            d = self.client.get(
                f"/api/v2/paradas?q={q}&limite=50").get_json()
            trenes = [p for p in d["paradas"] if p.get("modo") == "tren"]
            self.assertIn(stop_id, [p["stop_id"] for p in trenes], q)
        for q in ("C1", "tren", "cercanias"):
            d = self.client.get(f"/api/v2/paradas?q={q}").get_json()
            trenes = [p["stop_id"] for p in d["paradas"]
                      if p.get("modo") == "tren"]
            self.assertEqual(
                trenes,
                ["renfe:70800", "renfe:70801", "renfe:04040",
                 "renfe:70806", "renfe:70807", "renfe:71100"], q)
            self.assertEqual(d["atribucion_renfe"],
                             "Datos: Renfe Operadora, CC BY 4.0")

    def test_busqueda_zaragoza_intermodal_primera(self):
        d = self.client.get(
            "/api/v2/paradas?q=zaragoza&limite=50").get_json()
        self.assertEqual(d["paradas"][0]["name"],
                         "Zaragoza. Estación Intermodal")
        self.assertEqual(d["paradas"][0]["modo"], "autobus")
        self.assertTrue(any(p.get("modo") == "tren"
                            for p in d["paradas"]))

    def test_busqueda_cerca_localidad_y_concesion(self):
        d = self.client.get(
            "/api/v2/paradas?cerca=41.6586576,-0.9112693"
            "&radio_m=500").get_json()
        self.assertEqual(d["paradas"][0]["stop_id"], "renfe:04040")
        d = self.client.get("/api/v2/paradas?localidad=Casetas").get_json()
        self.assertIn("renfe:70800",
                      [p["stop_id"] for p in d["paradas"]])
        d = self.client.get(
            "/api/v2/paradas?q=casetas&concesion=T13").get_json()
        self.assertFalse(any(p.get("modo") == "tren"
                             for p in d["paradas"]))
        d = self.client.get(
            "/api/v2/paradas?q=zaragoza&concesion=RENFE").get_json()
        self.assertTrue(d["paradas"])
        self.assertTrue(all(p["modo"] == "tren" for p in d["paradas"]))

    def test_detalle_estacion_e_intermodal(self):
        d = self.client.get("/api/v2/paradas/renfe:70800").get_json()
        self.assertEqual(d["modo"], "tren")
        self.assertEqual(d["concesiones"], ["RENFE"])
        self.assertEqual(d["lineas"], ["C1"])
        inter = self.client.get(
            "/api/v2/paradas?q=zaragoza&limite=1").get_json(
            )["paradas"][0]
        d = self.client.get(
            f"/api/v2/paradas/{inter['stop_id']}"
            f"?concesion={inter['concesion']}").get_json()
        self.assertIn("C1", d["lineas"])
        self.assertEqual(d["linea_concesion"]["C1"], "RENFE")
        self.assertTrue(d["tiene_trenes"])
        self.assertEqual(d["modos"], ["autobus", "tren"])
        # Favoritos/grupo de autobús sin cambios: RENFE fuera de
        # concesiones y paradas_fisicas.
        self.assertNotIn("RENFE", d["concesiones"])
        self.assertFalse(any(m["concesion"] == "RENFE"
                             for m in d["paradas_fisicas"]))

    def test_salidas_manana_destino_real_parcial(self):
        for estacion, minimo in (("04040", 30), ("70800", 10),
                                 ("71100", 10)):
            r = self.client.get(
                f"/api/v2/cercanias/estaciones/{estacion}"
                f"/salidas?fecha={FECHA}")
            self.assertEqual(r.status_code, 200, estacion)
            d = r.get_json()
            self.assertGreaterEqual(len(d["salidas"]), minimo, estacion)
            self.assertEqual(d["estado_servicio"], "con_salidas")
            for salida in d["salidas"]:
                self.assertEqual(salida["modo"], "tren")
                self.assertEqual(salida["linea"], "C1")
                self.assertEqual(salida["concesion"], "RENFE")
                self.assertEqual(salida["fuente"], "Horario oficial")
                self.assertIsNone(salida["retraso_segundos"])
                self.assertTrue(salida["hora"])
                self.assertTrue(salida["timestamp"])
                self.assertIn("minutos", salida)
                self.assertTrue(salida["trip_id"])
                self.assertIn("/linea/RENFE/C1", salida["enlace_linea"])
                self.assertEqual(salida["atribucion"],
                                 "Datos: Renfe Operadora, CC BY 4.0")
        # Parcial real Delicias -> Miraflores (no Casetas-Miraflores).
        d = self.client.get(
            f"/api/v2/cercanias/estaciones/renfe:04040"
            f"/salidas?fecha={FECHA}").get_json()
        parciales = [s for s in d["salidas"]
                     if s["origen"] == "Zaragoza Delicias"
                     and s["destino"] == "Zaragoza-Miraflores"]
        self.assertTrue(parciales)
        destinos = {s["destino"] for s in d["salidas"]}
        self.assertIn("Casetas", destinos)
        self.assertIn("Zaragoza-Miraflores", destinos)

    def test_detalle_expedicion_y_recorrido(self):
        d = self.client.get(
            f"/api/v2/cercanias/estaciones/04040"
            f"/salidas?fecha={FECHA}").get_json()
        parcial = next(s for s in d["salidas"]
                       if s["origen"] == "Zaragoza Delicias")
        for url in (f"/api/v2/cercanias/viaje/{parcial['trip_id']}"
                    f"?fecha={FECHA}",
                    f"/api/v2/viaje/RENFE/{parcial['trip_id']}"
                    f"?fecha={FECHA}"):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)
            viaje = r.get_json()
            self.assertEqual(viaje["modo"], "tren")
            self.assertEqual(viaje["origen"], "Zaragoza Delicias")
            self.assertEqual(viaje["destino"], "Zaragoza-Miraflores")
            self.assertEqual(len(viaje["paradas"]), 4)
            self.assertTrue(viaje["servicio_en_fecha"])
            self.assertTrue(all(p["hora_real"] is None
                                for p in viaje["paradas"]))
        r = self.client.get(
            f"/api/v2/lineas/RENFE/C1/recorrido?fecha={FECHA}"
            f"&expedicion={parcial['trip_id']}")
        self.assertEqual(r.status_code, 200)
        recorrido = r.get_json()
        self.assertEqual(recorrido["modo"], "tren")
        self.assertEqual(len(recorrido["sentidos"]), 2)
        for sentido in recorrido["sentidos"]:
            self.assertEqual(len(sentido["paradas"]), 6)
            self.assertTrue(sentido["expediciones"])
            self.assertGreater(len(sentido["trazado"]), 2)
        self.assertTrue(recorrido["expedicion_elegida"]
                        ["circula_en_fecha"])

    def test_intermodal_grupo_mezcla_autobus_y_tren(self):
        inter = self.client.get(
            "/api/v2/paradas?q=zaragoza&limite=1").get_json(
            )["paradas"][0]
        r = self.client.get(
            f"/api/v2/paradas/{inter['stop_id']}/salidas"
            f"?concesion={inter['concesion']}&fecha={FECHA}&grupo=1")
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        modos = {s["modo"] for s in d["salidas"]}
        self.assertEqual(modos, {"autobus", "tren"})
        timestamps = [s["timestamp"] for s in d["salidas"]]
        self.assertEqual(timestamps, sorted(timestamps))
        self.assertEqual(d["alertas_cercanias"], [])
        self.assertEqual(d["atribucion_renfe"],
                         "Datos: Renfe Operadora, CC BY 4.0")
        self.assertIn("RENFE", d["concesiones"])
        # Sin grupo, la misma parada en una concesión: solo autobús.
        r = self.client.get(
            f"/api/v2/paradas/{inter['stop_id']}/salidas"
            f"?concesion=T05&fecha={FECHA}")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(all(s["modo"] == "autobus"
                            for s in r.get_json()["salidas"]))

    def test_autobus_t05_sigue(self):
        r = self.client.get(
            f"/api/v2/lineas/T05/T05-01/recorrido?fecha={FECHA}")
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertEqual(d["modo"], "autobus")
        self.assertTrue(d["sentidos"])
        d = self.client.get("/api/v2/lineas/buscar?q=T05-01").get_json()
        self.assertTrue(any(linea["short_name"] == "T05-01"
                            and linea["modo"] == "autobus"
                            for linea in d["lineas"]))

    def test_fechas_y_estacion_invalidas(self):
        self.assertEqual(self.client.get(
            "/api/v2/cercanias/estaciones/99999/salidas").status_code,
            404)
        self.assertEqual(self.client.get(
            "/api/v2/cercanias/estaciones/04040"
            "/salidas?fecha=2027-02-01").status_code, 400)
        ayer = (HOY - timedelta(days=1)).isoformat()
        self.assertEqual(self.client.get(
            f"/api/v2/cercanias/estaciones/04040"
            f"/salidas?fecha={ayer}").status_code, 400)
        self.assertEqual(self.client.get(
            "/api/v2/cercanias/alertas?estacion=99999").status_code,
            404)


class CercaniasTiempoRealTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        if FECHA is None:
            self.skipTest("Vigencia C1 caducada")

    def test_feed_vacio_honesto(self):
        vacio = _feed_vacio()
        with _mock_feeds({"vehiculos": vacio, "trip_updates": vacio,
                          "alertas": vacio}):
            d = self.client.get("/api/v2/cercanias/vehiculos").get_json()
            self.assertEqual(d["vehiculos"], [])
            self.assertTrue(d["tiempo_real_disponible"])
            self.assertIn("no publica trenes C1", d["mensaje"])
            d = self.client.get("/api/v2/cercanias/alertas").get_json()
            self.assertEqual(d["alertas"], [])
            self.assertIn("Sin alertas", d["mensaje"])
            r = self.client.get("/api/v2/vehiculos?concesion=RENFE")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.get_json(), [])

    def test_feed_caido_honesto(self):
        with _mock_feeds({}):
            d = self.client.get("/api/v2/cercanias/vehiculos").get_json()
            self.assertEqual(d["vehiculos"], [])
            self.assertFalse(d["tiempo_real_disponible"])
            self.assertIn("No se pudo consultar", d["mensaje"])
            d = self.client.get("/api/v2/cercanias/alertas").get_json()
            self.assertFalse(d["tiempo_real_disponible"])
            self.assertIn("No se pudo consultar", d["mensaje"])
            r = self.client.get("/api/v2/vehiculos?concesion=RENFE")
            self.assertEqual(r.status_code, 503)
            # Salidas de hoy: programadas, sin retraso inventado.
            d = self.client.get(
                "/api/v2/cercanias/estaciones/04040/salidas").get_json()
            self.assertFalse(d["tiempo_real_disponible"])
            self.assertIn("No se pudo consultar",
                          d["mensaje_tiempo_real"])
            self.assertTrue(all(s["retraso_segundos"] is None
                                for s in d["salidas"]))

    def test_feed_con_tren_c1(self):
        from google.transit import gtfs_realtime_pb2
        # Una expedición de hoy que para en Delicias.
        datos, indice = cercanias_mod._cargar()
        viaje = next(
            v for v in indice["por_fecha"].get(HOY.isoformat(), [])
            if any(p[0] == "04040" for p in v["paradas"][:-1]))
        estimado = int(time.time()) + 600

        feed_tu = _feed_vacio()
        entidad = feed_tu.entity.add()
        entidad.id = "TU1"
        entidad.trip_update.trip.trip_id = viaje["trip_id"]
        # route_id vacío, como puede venir en el feed real.
        stu = entidad.trip_update.stop_time_update.add()
        stu.stop_id = "04040"
        stu.departure.time = estimado

        feed_vp = _feed_vacio()
        entidad = feed_vp.entity.add()
        entidad.id = "VP1"
        entidad.vehicle.trip.trip_id = viaje["trip_id"]
        entidad.vehicle.position.latitude = 41.6586576
        entidad.vehicle.position.longitude = -0.9112693
        entidad.vehicle.timestamp = int(time.time())
        entidad.vehicle.stop_id = "04040"
        entidad.vehicle.vehicle.id = "12345"
        entidad.vehicle.vehicle.label = "C1-12345"

        feed_al = _feed_vacio()
        entidad = feed_al.entity.add()
        entidad.id = "AVISO1"
        informada = entidad.alert.informed_entity.add()
        informada.route_id = "70T0001C1"
        periodo = entidad.alert.active_period.add()
        periodo.start = int(time.time()) - 3600
        traduccion = entidad.alert.description_text.translation.add()
        traduccion.text = "Aviso de prueba C1"
        traduccion.language = "es"

        with _mock_feeds({"vehiculos": feed_vp,
                          "trip_updates": feed_tu,
                          "alertas": feed_al}):
            d = self.client.get(
                "/api/v2/cercanias/estaciones/04040/salidas").get_json()
            salida = next(s for s in d["salidas"]
                          if s["trip_id"] == viaje["trip_id"])
            self.assertEqual(salida["fuente"], "Tiempo real")
            self.assertEqual(salida["timestamp"], estimado)
            self.assertIsNotNone(salida["retraso_segundos"])
            self.assertEqual(len(d["alertas_cercanias"]), 1)

            d = self.client.get("/api/v2/cercanias/vehiculos").get_json()
            self.assertEqual(len(d["vehiculos"]), 1)
            tren = d["vehiculos"][0]
            self.assertEqual(tren["modo"], "tren")
            self.assertEqual(tren["linea"], "C1")
            self.assertEqual(tren["trip_id"], viaje["trip_id"])
            self.assertTrue(tren["destino"])

            d = self.client.get(
                "/api/v2/cercanias/alertas?estacion=renfe:04040"
            ).get_json()
            self.assertEqual(len(d["alertas"]), 1)
            self.assertEqual(d["alertas"][0]["texto"],
                             "Aviso de prueba C1")

    def test_vehiculos_mezcla_sin_concesion_y_txx_sin_trenes(self):
        bus = {"id": "b1", "concesion": "T05", "linea": "T05-01",
               "lat": 41.65, "lon": -0.91}
        tren = {"id": "t1", "concesion": "RENFE", "linea": "C1",
                "modo": "tren", "lat": 41.65, "lon": -0.91}
        estado = {"disponible": True}
        with patch("app.api.v2.vehiculos.obtener_vehiculos",
                   return_value=(200, [dict(bus)])), \
                patch.object(cercanias_mod, "vehiculos",
                             return_value=([tren], estado, None)):
            d = self.client.get("/api/v2/vehiculos").get_json()
            self.assertEqual({v["modo"] for v in d},
                             {"autobus", "tren"})
            d = self.client.get(
                "/api/v2/vehiculos?concesion=T05").get_json()
            self.assertEqual([v["modo"] for v in d], ["autobus"])
            d = self.client.get(
                "/api/v2/vehiculos?concesion=RENFE").get_json()
            self.assertEqual([v["modo"] for v in d], ["tren"])
            d = self.client.get("/api/v2/vehiculos?linea=C1").get_json()
            self.assertEqual([v["modo"] for v in d], ["tren"])


if __name__ == "__main__":
    unittest.main()
