"""Renfe en Aragón en conjunto con el autobús (API v2).

Datos reales de los recortes data/cercanias_c1.json (C1, GTFS
Renfe 2026-12-23 a 2027-01-21) y data/renfe_aragon.json
(Regional/Avant/AVE solo Aragón, hasta 2027-01-24), y feeds
GTFS-RT simulados: vacío, caído y con un tren, para comprobar que
nunca se inventa posición ni retraso y que el Regional que el
GTFS de Cercanías enseña como C1 sale una sola vez como Regional.
Las salidas se piden para mañana dentro de la vigencia; si caduca,
hay que actualizar los GTFS con los scripts de recorte y estos
tests lo dicen saltando.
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
                            and "C1" in e["lineas"]
                            and "C1" in e["tipos_tren"]
                            and e["concesion"] == "RENFE"
                            for e in d["estaciones"]))
        self.assertEqual(d["total_aragon"], 83)
        self.assertEqual(d["atribucion"],
                         "Datos: Renfe Operadora, CC BY 4.0")
        self.assertEqual(d["vigencia"]["desde"], "2026-12-23")
        self.assertEqual(d["vigencia"]["hasta"], "2027-01-21")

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
        for q in ("C1", "cercanias"):
            d = self.client.get(f"/api/v2/paradas?q={q}").get_json()
            trenes = [p["stop_id"] for p in d["paradas"]
                      if p.get("modo") == "tren"]
            self.assertEqual(
                trenes,
                ["renfe:70800", "renfe:70801", "renfe:04040",
                 "renfe:70806", "renfe:70807", "renfe:71100"], q)
            self.assertEqual(d["atribucion_renfe"],
                             "Datos: Renfe Operadora, CC BY 4.0")
        # «tren»: las 83 aragonesas, primero las 6 de la C1.
        d = self.client.get("/api/v2/paradas?q=tren&limite=50").get_json()
        trenes = [p["stop_id"] for p in d["paradas"]
                  if p.get("modo") == "tren"]
        self.assertEqual(
            trenes[:6],
            ["renfe:70800", "renfe:70801", "renfe:04040",
             "renfe:70806", "renfe:70807", "renfe:71100"])
        self.assertGreater(len(trenes), 6)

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
        self.assertEqual(d["lineas"], ["C1", "Regional"])
        self.assertEqual(d["tipos_tren"], ["C1", "Regional"])
        inter = self.client.get(
            "/api/v2/paradas?q=zaragoza&limite=1").get_json(
            )["paradas"][0]
        d = self.client.get(
            f"/api/v2/paradas/{inter['stop_id']}"
            f"?concesion={inter['concesion']}").get_json()
        for tipo in ("C1", "Regional"):
            self.assertIn(tipo, d["lineas"])
            self.assertEqual(d["linea_concesion"][tipo], "RENFE")
        self.assertEqual(d["trenes"]["tipos_tren"],
                         ["C1", "Regional"])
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
                self.assertIn(salida["linea"],
                              ("C1", "Regional"))
                self.assertEqual(salida["tipo_tren"], salida["linea"])
                self.assertTrue(salida["numero_tren"])
                self.assertFalse(salida["necesita_reserva"])
                self.assertEqual(salida["concesion"], "RENFE")
                self.assertEqual(salida["fuente"], "Horario oficial")
                self.assertIsNone(salida["retraso_segundos"])
                self.assertTrue(salida["hora"])
                self.assertTrue(salida["timestamp"])
                self.assertIn("minutos", salida)
                self.assertTrue(salida["trip_id"])
                self.assertIn("/linea/RENFE/" + salida["linea"],
                              salida["enlace_linea"])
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
        # El parcial Delicias-Miraflores que antes salía como C1 es
        # el mismo tren que un Regional y ya no se duplica: se usa
        # un C1 completo Casetas-Miraflores.
        parcial = next(s for s in d["salidas"]
                       if s["origen"] == "Casetas"
                       and s["tipo_tren"] == "C1"
                       and s["destino"] == "Zaragoza-Miraflores")
        for url in (f"/api/v2/cercanias/viaje/{parcial['trip_id']}"
                    f"?fecha={FECHA}",
                    f"/api/v2/viaje/RENFE/{parcial['trip_id']}"
                    f"?fecha={FECHA}"):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)
            viaje = r.get_json()
            self.assertEqual(viaje["modo"], "tren")
            self.assertEqual(viaje["origen"], "Casetas")
            self.assertEqual(viaje["destino"], "Zaragoza-Miraflores")
            self.assertEqual(len(viaje["paradas"]), 6)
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
            self.assertIn("no publican trenes", d["mensaje"])
            self.assertIn("Aragón", d["mensaje"])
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
            if v["tipo_tren"] == "C1"
            and any(p[0] == "04040" for p in v["paradas"][:-1]))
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



def _fecha_laborable():
    """Primer laborable desde manana dentro de la vigencia C1."""
    vig = cercanias_mod.vigencia()
    dia = MANANA
    while dia.isoformat() <= vig["hasta"]:
        if dia.weekday() < 5 and dia.isoformat() >= vig["desde"]:
            return dia.isoformat()
        dia += timedelta(days=1)
    return None


FECHA_LABORABLE = _fecha_laborable()


class PlanificadorCercaniasTests(unittest.TestCase):
    """Combinado autobus + tren C1 en el planificador (web/API)."""

    def setUp(self):
        self.client = app.test_client()
        if FECHA_LABORABLE is None:
            self.skipTest("Sin laborable dentro de la vigencia C1")

    def planificar(self, origen, destino, fecha=None, criterios=None):
        cuerpo = {"origen": origen, "destino": destino,
                  "fecha": fecha or FECHA_LABORABLE}
        if criterios is not None:
            cuerpo["criterios"] = criterios
        r = self.client.post("/api/v2/rutas/planificar", json=cuerpo)
        self.assertEqual(r.status_code, 200, r.get_json())
        return r.get_json()

    def parada_bus(self, texto, contiene=None):
        paradas = self.client.get(
            "/api/v2/paradas?q=" + texto + "&limite=20").get_json(
            )["paradas"]
        paradas = [p for p in paradas if p.get("modo") == "autobus"]
        if contiene:
            paradas = [p for p in paradas
                       if contiene.lower() in p["name"].lower()]
        self.assertTrue(paradas, texto)
        return paradas[0]

    def test_casetas_miraflores_tren_directo(self):
        d = self.planificar(
            {"stop_id": "renfe:70800", "concesion": "RENFE"},
            {"stop_id": "renfe:71100", "concesion": "RENFE"})
        self.assertTrue(d["opciones"])
        self.assertEqual(d["atribucion_renfe"],
                         "Datos: Renfe Operadora, CC BY 4.0")
        self.assertEqual(d["origen"]["modo"], "tren")
        directas = [o for o in d["opciones"] if o["transbordos"] == 0]
        self.assertTrue(directas)
        opcion = directas[0]
        self.assertTrue(opcion["hay_tren"])
        self.assertEqual(opcion["modos"], ["tren"])
        self.assertEqual(opcion["atribucion_renfe"],
                         "Datos: Renfe Operadora, CC BY 4.0")
        tramo = opcion["tramos"][0]
        # tipo "bus" por compatibilidad, modo tren de verdad. La
        # primera directa puede ser un Regional (antes salía como
        # C1 duplicado); entre las directas sigue habiendo C1.
        self.assertEqual(tramo["tipo"], "bus")
        self.assertEqual(tramo["modo"], "tren")
        self.assertIn(tramo["linea"], ("C1", "Regional"))
        self.assertEqual(tramo["tipo_tren"], tramo["linea"])
        self.assertTrue(tramo["numero_tren"])
        self.assertTrue(any(
            o["tramos"][0].get("tipo_tren") == "C1"
            for o in directas))
        self.assertEqual(tramo["concesion"], "RENFE")
        self.assertEqual(tramo["atribucion_renfe"],
                         "Datos: Renfe Operadora, CC BY 4.0")
        self.assertEqual(tramo["desde"]["stop_id"], "renfe:70800")
        self.assertEqual(tramo["hasta"]["stop_id"], "renfe:71100")
        self.assertTrue(all(
            pd["stop_id"].startswith("renfe:")
            and pd["modo"] == "tren"
            for pd in tramo["paradas_detalle"]))

    def test_utebo_y_favorito_tren(self):
        d = self.planificar({"favorito": "renfe:70801"},
                            {"stop_id": "renfe:70807"})
        self.assertTrue(any(o["modos"] == ["tren"]
                            for o in d["opciones"]))

    def test_goya_miraflores_dentro_de_zaragoza_en_tren(self):
        d = self.planificar({"stop_id": "renfe:70807"},
                            {"stop_id": "renfe:71100"})
        self.assertTrue(d["opciones"])
        for opcion in d["opciones"]:
            self.assertTrue(all(
                t.get("modo") in ("tren", "a_pie")
                for t in opcion["tramos"]), opcion)

    def test_intermodal_bus_a_estacion_y_viceversa(self):
        intermodal = self.parada_bus("Zaragoza Intermodal",
                                     "Estación Intermodal")
        for origen, destino in (
                ({"stop_id": intermodal["stop_id"]},
                 {"stop_id": "renfe:70807"}),
                ({"stop_id": "renfe:70807"},
                 {"stop_id": intermodal["stop_id"]})):
            d = self.planificar(origen, destino)
            self.assertTrue(d["opciones"], (origen, destino))
            enlaces = [t for o in d["opciones"] for t in o["tramos"]
                       if t.get("enlace_interno")]
            self.assertTrue(enlaces)
            self.assertTrue(all(
                t["distancia_m"] == 650 and t["duracion_min"] == 8
                for t in enlaces))

    def test_combinado_pueblo_goya_por_intermodal_delicias(self):
        pina = self.parada_bus("Pina de Ebro", "Plaza de España")
        d = self.planificar({"stop_id": pina["stop_id"]},
                            {"stop_id": "renfe:70807"})
        combinadas = []
        for opcion in d["opciones"]:
            detalle = opcion["transbordos_detalle"]
            if (opcion["modos"] == ["autobus", "tren"] and detalle
                    and detalle[0]["enlace_interno"]):
                combinadas.append(opcion)
        self.assertTrue(combinadas, d["opciones"])
        opcion = combinadas[0]
        self.assertGreaterEqual(opcion["transbordos"], 1)
        td = opcion["transbordos_detalle"][0]
        self.assertEqual(td["modo_llegada"], "autobus")
        self.assertEqual(td["modo_salida"], "tren")
        self.assertEqual(td["a_pie_min"], 8)
        self.assertEqual(td["a_pie_m"], 650)
        # Enlace minimo honesto: 8 min andando + 5 de margen para
        # subir al tren, nunca cero.
        self.assertGreaterEqual(td["tiempo_conexion_min"], 13)
        self.assertGreaterEqual(td["espera_min"], 5)
        # Con 0 transbordos el combinado no se ofrece.
        d0 = self.planificar({"stop_id": pina["stop_id"]},
                             {"stop_id": "renfe:70807"},
                             criterios={"max_transbordos": 0})
        self.assertFalse(any(o["hay_tren"] and o["transbordos"] > 0
                             for o in d0["opciones"]))

    def test_combinado_casetas_tren_a_pueblo(self):
        pina = self.parada_bus("Pina de Ebro", "Plaza de España")
        d = self.planificar({"stop_id": "renfe:70800"},
                            {"stop_id": pina["stop_id"]})
        combinadas = [o for o in d["opciones"]
                      if o["modos"] == ["tren", "autobus"]
                      and o["transbordos_detalle"]
                      and o["transbordos_detalle"][0]["enlace_interno"]]
        self.assertTrue(combinadas, d["opciones"])
        td = combinadas[0]["transbordos_detalle"][0]
        # De tren a autobus: 8 min andando + 3 de margen.
        self.assertGreaterEqual(td["tiempo_conexion_min"], 11)
        self.assertGreaterEqual(td["espera_min"], 3)

    def test_autobus_dentro_de_zaragoza_sigue_bloqueado(self):
        clinico = self.parada_bus("Hospital Clinico")
        intermodal = self.parada_bus("Zaragoza Intermodal",
                                     "Estación Intermodal")
        d = self.planificar({"stop_id": clinico["stop_id"]},
                            {"stop_id": intermodal["stop_id"]})
        self.assertEqual(d["opciones"], [])
        self.assertIn("autobuses urbanos", d["motivo"])
        # Ni siquiera con una estacion como destino se cuela un
        # tramo de autobus que suba y baje en Zaragoza.
        d = self.planificar({"stop_id": clinico["stop_id"]},
                            {"stop_id": "renfe:70807"})
        for opcion in d["opciones"]:
            self.assertFalse(any(t.get("modo") == "autobus"
                                 for t in opcion["tramos"]))

    def test_tiempo_real_renfe_sin_feed_gmv(self):
        from app.api import planificador_api
        hoy = HOY.isoformat()
        alerta = {"texto": "Aviso de prueba C1", "modo": "tren",
                  "linea": "C1", "concesion": "RENFE",
                  "atribucion": "Datos: Renfe Operadora, CC BY 4.0"}
        base_rt = {"retrasos": {}, "cancelados": [],
                   "alertas": [alerta],
                   "estado": {"disponible": True, "mensaje": None},
                   "atribucion": "Datos: Renfe Operadora, CC BY 4.0"}
        with patch.object(cercanias_mod, "tiempo_real_planificador",
                          return_value=dict(base_rt)), \
                patch.object(
                    planificador_api.llegadas,
                    "obtener_estimaciones_tripupdates",
                    side_effect=AssertionError("RENFE no va al GMV")):
            d = self.planificar({"stop_id": "renfe:70800"},
                                {"stop_id": "renfe:71100"}, fecha=hoy)
        self.assertEqual(d["alertas_cercanias"], [alerta])
        self.assertEqual(d["atribucion_renfe"],
                         "Datos: Renfe Operadora, CC BY 4.0")
        if not d["opciones"]:
            self.skipTest("Ya no quedan trenes hoy para el retraso")
        trip_id = next(t["trip_id"] for o in d["opciones"]
                       for t in o["tramos"] if t.get("modo") == "tren")
        salida_antes = next(
            o["salida"] for o in d["opciones"]
            if any(t.get("trip_id") == trip_id for t in o["tramos"]))
        con_retraso = dict(base_rt, retrasos={trip_id: 600})
        with patch.object(cercanias_mod, "tiempo_real_planificador",
                          return_value=con_retraso):
            d2 = self.planificar({"stop_id": "renfe:70800"},
                                 {"stop_id": "renfe:71100"}, fecha=hoy)
        ajustada = next(
            o for o in d2["opciones"]
            if any(t.get("trip_id") == trip_id for t in o["tramos"]))
        self.assertTrue(ajustada["tiempo_real"])
        self.assertNotEqual(ajustada["salida"], salida_antes)
        cancelado = dict(base_rt, cancelados=[trip_id])
        with patch.object(cercanias_mod, "tiempo_real_planificador",
                          return_value=cancelado):
            d3 = self.planificar({"stop_id": "renfe:70800"},
                                 {"stop_id": "renfe:71100"}, fecha=hoy)
        self.assertFalse(any(
            t.get("trip_id") == trip_id
            for o in d3["opciones"] for t in o["tramos"]))

    def test_tiempo_real_planificador_desde_feed_renfe(self):
        # TripUpdates simulado: retraso y cancelado salen del feed,
        # sin inventar nada si el feed viene vacio.
        datos, indice = cercanias_mod._cargar()
        viajes_hoy = indice["por_fecha"].get(HOY.isoformat(), [])
        if len(viajes_hoy) < 2:
            self.skipTest("Sin trenes C1 hoy en el horario")
        from google.transit import gtfs_realtime_pb2
        feed_tu = _feed_vacio()
        entidad = feed_tu.entity.add()
        entidad.id = "TU-PLAN"
        entidad.trip_update.trip.trip_id = viajes_hoy[0]["trip_id"]
        entidad.trip_update.delay = 420
        entidad = feed_tu.entity.add()
        entidad.id = "TU-CANCELADO"
        entidad.trip_update.trip.trip_id = viajes_hoy[1]["trip_id"]
        entidad.trip_update.trip.schedule_relationship = 3
        with _mock_feeds({"trip_updates": feed_tu,
                          "alertas": _feed_vacio()}):
            rt = cercanias_mod.tiempo_real_planificador()
        self.assertEqual(rt["retrasos"],
                         {viajes_hoy[0]["trip_id"]: 420})
        self.assertEqual(rt["cancelados"],
                         [viajes_hoy[1]["trip_id"]])
        self.assertEqual(rt["alertas"], [])
        self.assertTrue(rt["estado"]["disponible"])
        with _mock_feeds({}):
            rt = cercanias_mod.tiempo_real_planificador()
        self.assertEqual(rt["retrasos"], {})
        self.assertFalse(rt["estado"]["disponible"])
        self.assertIn("horario programado", rt["estado"]["mensaje"])

    def test_web_selector_y_enlace_renfe(self):
        import json as _json
        import pathlib
        import re
        import shutil
        import subprocess
        html = (pathlib.Path(__file__).resolve().parent.parent
                / "templates" / "index.html").read_text(
                    encoding="utf-8")
        self.assertNotIn("no combina tren y autobús", html)
        self.assertIn("Buscar rutas", html)
        self.assertIn("caminas unos 8 minutos entre autobuses y tren",
                      html)
        self.assertIn("paradaPlanSoloTren", html)
        self.assertNotIn("return !esSoloTren(p);", html)
        self.assertNotIn('return (f.tipo || "parada") === "parada" '
                         '&& !esTren(f);', html)
        self.assertIn("Tren ", html)
        self.assertIn("Transbordo a pie dentro de la estación", html)
        if not shutil.which("node"):
            self.skipTest("sin node")
        trozos = []
        for nombre in ("fechaValidaISO", "parametrosTrayecto",
                       "urlTrayecto", "formDesdeParametrosTrayecto"):
            m = re.search(r"  function %s\(.*?\n  \}\n" % nombre,
                          html, re.S)
            self.assertIsNotNone(m, nombre)
            trozos.append(m.group(0))
        script = ("function fechaLarga(f){return f;}\n"
                  + "\n".join(trozos) + """
const form = {origen:{stop_id:"renfe:70800",concesion:"RENFE",modo:"tren",
  name:"Casetas. Estación de tren"},
 destino:{stop_id:"renfe:71100",concesion:"RENFE",modo:"tren",
  name:"Zaragoza. Miraflores (tren C1)"},
 fecha:"2026-12-21", maxTransbordos:"2", evitarDemanda:false};
const url = urlTrayecto(form, null);
const leido = formDesdeParametrosTrayecto(
  new URLSearchParams(url.split("?")[1]), "2026-12-20");
console.log(JSON.stringify({url, form: leido.form}));
""")
        salida = subprocess.run(["node", "-e", script],
                                capture_output=True, text=True,
                                timeout=30)
        self.assertEqual(salida.returncode, 0, salida.stderr)
        datos = _json.loads(salida.stdout.strip())
        self.assertIn("o=renfe%3A70800", datos["url"])
        self.assertEqual(datos["form"]["origen"]["stop_id"],
                         "renfe:70800")
        self.assertEqual(datos["form"]["origen"]["modo"], "tren")
        self.assertEqual(datos["form"]["destino"]["concesion"],
                         "RENFE")



class TestPuntualidadTren(unittest.TestCase):
    """El feed C1 no manda delay: solo hora prevista de la próxima
    estación. La puntualidad se deriva de ahí (caso 31512,
    2026-12-20: prevista 11:39 frente a programada 11:38)."""

    def test_retraso_derivado_de_hora_prevista(self):
        datos, indice = cercanias_mod._cargar()
        viajes = indice["por_fecha"].get(HOY.isoformat(), [])
        viaje = next((v for v in viajes
                      if v["tipo_tren"] == "C1"
                      and len(v["paradas"]) >= 2), None)
        if viaje is None:
            self.skipTest("Sin C1 hoy")
        estacion_id, llegada, salida = viaje["paradas"][-1]
        segundos = llegada if llegada is not None else salida
        programada = cercanias_mod._instante(HOY, segundos)
        actualizacion = {"retraso_segundos": None, "paradas": {
            estacion_id: {
                "timestamp": int(programada.timestamp()) + 60,
                "retraso_segundos": None, "saltada": False}}}
        self.assertEqual(
            cercanias_mod._retraso_de_actualizacion(
                viaje, actualizacion, HOY), 60)
        self.assertEqual(cercanias_mod._retraso_texto(60), "En hora")
        self.assertEqual(
            cercanias_mod._retraso_texto(300), "5 min de retraso")
        self.assertIsNone(cercanias_mod._retraso_de_actualizacion(
            viaje, {"retraso_segundos": None, "paradas": {}}, HOY))

    def test_registro_paso_observado_y_estimado(self):
        datos, indice = cercanias_mod._cargar()
        viajes = indice["por_fecha"].get(HOY.isoformat(), [])
        viaje = next((v for v in viajes
                      if len(v["paradas"]) >= 3), None)
        if viaje is None:
            self.skipTest("Sin trenes hoy")
        cercanias_mod._PASOS_TREN.clear()
        cercanias_mod._ULTIMA_VISTA_TREN.clear()
        marca = int(time.time())
        ids = [parada[0] for parada in viaje["paradas"]]
        cercanias_mod._registrar_vista_tren(viaje, ids[0], 2, marca)
        cercanias_mod._registrar_vista_tren(
            viaje, ids[2], 1, marca + 600)
        pasos = cercanias_mod._pasos_tren(viaje)
        self.assertEqual(pasos[ids[0]]["tipo"], "observado")
        self.assertEqual(pasos[ids[1]]["tipo"], "estimado")
        cercanias_mod._PASOS_TREN.clear()
        cercanias_mod._ULTIMA_VISTA_TREN.clear()

    def test_textos_paso_cortos(self):
        self.assertEqual(
            cercanias_mod._texto_paso("11:39", False, True),
            "pasó a las 11:39 · hora real")
        self.assertEqual(
            cercanias_mod._texto_paso("11:39", True, True),
            "pasó sobre las 11:39 · estimado")
        self.assertEqual(
            cercanias_mod._texto_paso(None, False, True),
            "ya pasó · sin registro de paso")
        self.assertIsNone(
            cercanias_mod._texto_paso(None, False, False))

    def test_tren_no_sale_antes_de_la_programada(self):
        # Renfe prevé llegar 5 min antes: la salida prevista y
        # la cuenta atrás se quedan en la hora programada.
        datos, indice = cercanias_mod._cargar()
        viajes = indice["por_fecha"].get(HOY.isoformat(), [])
        viaje = next((v for v in viajes
                      if len(v["paradas"]) >= 3), None)
        if viaje is None:
            self.skipTest("Sin trenes hoy")
        estacion_id, llegada, salida = viaje["paradas"][1]
        segundos = salida if salida is not None else llegada
        programada = cercanias_mod._instante(HOY, segundos)
        ahora = programada - timedelta(minutes=20)
        actualizacion = {"vehicle_id": None, "paradas": {
            estacion_id: {
                "timestamp": int(programada.timestamp()) - 300,
                "retraso_segundos": None, "saltada": False}}}
        payload = cercanias_mod._salida_payload(
            viaje, 1, HOY, ahora, actualizacion, [])
        self.assertEqual(payload["hora"],
                         programada.strftime("%H:%M"))
        self.assertEqual(payload["hora_salida_prevista"],
                         programada.strftime("%H:%M"))
        self.assertEqual(payload["timestamp"],
                         int(programada.timestamp()))
        self.assertEqual(payload["retraso_segundos"], 0)
        self.assertEqual(payload["minutos"], 20)
        self.assertEqual(
            payload["hora_llegada_prevista"],
            (programada - timedelta(minutes=5)).strftime("%H:%M"))

    def test_puntualidad_salida_no_cuenta_adelantado(self):
        # Paso 5 min antes en estación intermedia: salió a su
        # hora (en hora, retraso 0). En destino final, llegar
        # 5 min antes sí cuenta como adelantado.
        datos, indice = cercanias_mod._cargar()
        viajes = indice["por_fecha"].get(HOY.isoformat(), [])
        viaje = next((v for v in viajes
                      if v["tipo_tren"] == "C1"
                      and len(v["paradas"]) >= 3), None)
        if viaje is None:
            self.skipTest("Sin C1 hoy")
        cercanias_mod._PASOS_TREN.clear()
        cercanias_mod._PREVISTAS_TREN.clear()
        cercanias_mod._HISTORICO_PUNTUALIDAD.clear()
        cercanias_mod._HISTORICO_PUNTUALIDAD_CARGADO = True
        try:
            clave = cercanias_mod._clave_viaje(viaje)
            pasos = {}
            for posicion in (1, len(viaje["paradas"]) - 1):
                estacion_id, llegada, salida = \
                    viaje["paradas"][posicion]
                segundos = llegada if llegada is not None else salida
                programada = cercanias_mod._instante(HOY, segundos)
                pasos[estacion_id] = {
                    "timestamp": int(programada.timestamp()) - 300,
                    "tipo": "observado"}
            cercanias_mod._PASOS_TREN[clave] = pasos
            payload = cercanias_mod.puntualidad_trenes()
            c1 = next(s for s in payload["servicios"]
                      if s["tipo_tren"] == "C1")
            self.assertEqual(c1["muestra_pasos"], 2)
            self.assertEqual(c1["en_hora"], 1)
            self.assertEqual(c1["adelantado"], 1)
            self.assertEqual(c1["tarde"], 0)
        finally:
            cercanias_mod._PASOS_TREN.clear()
            cercanias_mod._PREVISTAS_TREN.clear()
            cercanias_mod._HISTORICO_PUNTUALIDAD.clear()
            cercanias_mod._HISTORICO_PUNTUALIDAD_CARGADO = False

    def test_puntualidad_c1_y_regional_muestra_real(self):
        datos, indice = cercanias_mod._cargar()
        viajes = indice["por_fecha"].get(HOY.isoformat(), [])
        cercanias_mod._PASOS_TREN.clear()
        cercanias_mod._PREVISTAS_TREN.clear()
        cercanias_mod._HISTORICO_PUNTUALIDAD.clear()
        cercanias_mod._HISTORICO_PUNTUALIDAD_CARGADO = True
        try:
            for tipo, retraso in (("C1", 60), ("Regional", 600)):
                viaje = next((v for v in viajes
                              if v["tipo_tren"] == tipo
                              and len(v["paradas"]) >= 2), None)
                if viaje is None:
                    continue
                estacion_id, llegada, salida = viaje["paradas"][1]
                segundos = llegada if llegada is not None else salida
                programada = cercanias_mod._instante(HOY, segundos)
                clave = cercanias_mod._clave_viaje(viaje)
                cercanias_mod._PASOS_TREN[clave] = {
                    estacion_id: {
                        "timestamp": int(programada.timestamp())
                        + retraso,
                        "tipo": "observado"}}
            payload = cercanias_mod.puntualidad_trenes()
            servicios = {s["tipo_tren"]: s
                         for s in payload["servicios"]}
            self.assertEqual(set(servicios), {"C1", "Regional"})
            self.assertEqual(
                payload["criterio_en_hora_minutos"], 2)
            if servicios["C1"]["muestra_pasos"]:
                self.assertEqual(
                    servicios["C1"]["en_hora_porcentaje"], 100.0)
                self.assertTrue(
                    servicios["C1"]["muestra_pequena"])
                self.assertIn("Muestra pequeña",
                              servicios["C1"]["aviso_muestra"])
                self.assertIsNotNone(
                    servicios["C1"]["periodo"]["desde"])
            if servicios["Regional"]["muestra_pasos"]:
                self.assertEqual(
                    servicios["Regional"]["tarde_porcentaje"],
                    100.0)
                self.assertEqual(
                    servicios["Regional"]
                    ["retraso_mediano_segundos"], 600)
        finally:
            cercanias_mod._PASOS_TREN.clear()
            cercanias_mod._PREVISTAS_TREN.clear()
            cercanias_mod._HISTORICO_PUNTUALIDAD.clear()
            cercanias_mod._HISTORICO_PUNTUALIDAD_CARGADO = False



class TestDuplicadosYNumeroLD(unittest.TestCase):
    """Mismo tren con distinto número C1/Regional y casado LD por
    número (verificación en servicio 2026-12-20)."""

    def test_sin_duplicados_c1_regional_mismas_horas(self):
        datos, indice = cercanias_mod._cargar()
        for fecha, viajes in indice["por_fecha"].items():
            regionales = [v for v in viajes
                          if v["tipo_tren"] == "Regional"]
            for viaje in viajes:
                if viaje["tipo_tren"] != "C1":
                    continue
                for regional in regionales:
                    horas = {p[0]: p for p in regional["paradas"]}
                    self.assertFalse(all(
                        p[0] in horas
                        and (horas[p[0]][1] or horas[p[0]][2])
                        == (p[1] or p[2])
                        and (horas[p[0]][2] or horas[p[0]][1])
                        == (p[2] or p[1])
                        for p in viaje["paradas"]),
                        (fecha, viaje["trip_id"],
                         regional["trip_id"]))

    def test_casar_ld_por_numero_otra_fecha(self):
        datos, indice = cercanias_mod._cargar()
        viajes = [v for v in indice["por_fecha"].get(
            HOY.isoformat(), []) if v["tipo_tren"] != "C1"]
        if not viajes:
            self.skipTest("Sin LD hoy")
        viaje = viajes[0]
        import re as _re
        feed_id = _re.sub(r"\d{4}-\d{2}-\d{2}$", "2026-12-19",
                          viaje["trip_id"])
        casado = cercanias_mod._viaje_ld_por_numero(
            feed_id, HOY.isoformat(), viaje["paradas"][0][0])
        self.assertIsNotNone(casado)
        self.assertEqual(
            str(casado["numero_tren"]).lstrip("0"),
            str(viaje["numero_tren"]).lstrip("0"))

class RespaldoProxyRenfeTests(unittest.TestCase):
    def test_directa_caida_usa_proxy_v1(self):
        # 2027-01-02: Renfe también se cuelga desde el servicio
        # v2; respaldo por el proxy restringido de la v1.
        from types import SimpleNamespace
        import requests as _requests
        cercanias_mod._CACHE_RT.pop("vehiculos", None)
        llamadas = []

        def descargar(url, **kwargs):
            llamadas.append(url)
            if "proxy-rt" in url:
                return SimpleNamespace(
                    status_code=200,
                    content=_feed_vacio().SerializeToString())
            raise _requests.Timeout("directa colgada")

        with patch.object(cercanias_mod.requests, "get",
                          side_effect=descargar):
            feed, estado = cercanias_mod._descargar_feed("vehiculos")
        self.assertIsNotNone(feed)
        self.assertTrue(estado["disponible"])
        self.assertEqual(len(llamadas), 2)
        self.assertIn("proxy-rt/renfe-vehiculos", llamadas[1])
        cercanias_mod._CACHE_RT.pop("vehiculos", None)



if __name__ == "__main__":
    unittest.main()
