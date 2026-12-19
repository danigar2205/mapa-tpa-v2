"""Regional/Avant/AVE solo Aragón + deduplicación Cercanías/Regional.

Datos reales de data/renfe_aragon.json (recorte LD 2026-12-18 a
2027-01-24) y feeds GTFS-RT simulados. Ninguna estación ni destino
de fuera de Aragón debe aparecer en buscador, salidas, detalle ni
planificador; el tren que el GTFS de Cercanías enseña como C1 y es
Regional sale una sola vez, como Regional.
"""
import json
import os
import pathlib
import time
import unittest
from collections import Counter
from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

from app import app
from app import cercanias as cercanias_mod

ZONA = ZoneInfo("Europe/Madrid")
HOY = datetime.now(ZONA).date()
RAIZ = pathlib.Path(__file__).resolve().parent.parent


def _lunes_prueba():
    """Primer lunes desde mañana dentro de la vigencia LD."""
    vig = cercanias_mod.vigencia_ld()
    dia = max(HOY + timedelta(days=1),
              datetime.strptime(vig["desde"], "%Y-%m-%d").date())
    while dia.isoformat() <= vig["hasta"]:
        if dia.weekday() == 0:
            return dia.isoformat()
        dia += timedelta(days=1)
    return None


FECHA = _lunes_prueba()


def _feed_vacio(timestamp=None):
    from google.transit import gtfs_realtime_pb2
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    feed.header.timestamp = int(timestamp or time.time())
    return feed


def _mock_feeds(feeds, obsoletos=()):
    """Patch de _descargar_feed: {nombre: feed_o_None}."""
    def descargar(nombre):
        feed = feeds.get(nombre)
        if feed is None:
            return None, {"disponible": False, "actualizado": None,
                          "timestamp": None, "entidades": 0,
                          "error": "simulado", "obsoleto": False}
        return feed, {"disponible": True, "actualizado": "00:00:00",
                      "timestamp": int(time.time()),
                      "entidades": len(feed.entity), "error": None,
                      "obsoleto": nombre in obsoletos}
    return patch.object(cercanias_mod, "_descargar_feed", descargar)


class DatosRenfeAragonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.datos = json.loads(
            (RAIZ / "data" / "renfe_aragon.json").read_text(
                encoding="utf-8"))

    def test_recorte_solo_aragon(self):
        datos = self.datos
        self.assertEqual(len(datos["estaciones"]), 83)
        self.assertEqual(datos["vigencia"]["desde"], "2026-12-18")
        self.assertEqual(datos["vigencia"]["hasta"], "2027-01-24")
        ids = {e["id"] for e in datos["estaciones"]}
        por_tipo = Counter(
            t for e in datos["estaciones"] for t in e["tipos"])
        self.assertEqual(por_tipo["Regional"], 83)
        self.assertEqual(por_tipo["Avant"], 2)
        self.assertEqual(por_tipo["AVE"], 4)
        tipos_viaje = Counter(v["tipo_tren"] for v in datos["viajes"])
        self.assertEqual(set(tipos_viaje),
                         {"Regional", "Avant", "AVE"})
        self.assertEqual(sum(tipos_viaje.values()), 3405)
        for viaje in datos["viajes"]:
            self.assertGreaterEqual(len(viaje["paradas"]), 2)
            for estacion_id, _llegada, _salida in viaje["paradas"]:
                self.assertIn(estacion_id, ids)

    def test_cruce_cercanias_regional(self):
        datos = self.datos
        cruce = datos["cruce_cercanias"]
        self.assertEqual(len(datos["c1_suprimidos"]), 904)
        self.assertEqual(cruce["exacto_todas_las_paradas_c1"], 752)
        self.assertEqual(cruce["parcial_horas_difieren_en_alguna"], 61)
        self.assertEqual(cruce["sin_horas_exactas_comunes"], 91)
        self.assertEqual(cruce["c1_sin_regional_ese_dia"], 1282)
        numeros = {s["numero_tren"] for s in datos["c1_suprimidos"]}
        self.assertEqual(len(numeros), 45)
        self.assertIn("15646", numeros)
        # 15646: en C1 solo Delicias-Miraflores; es el Regional a
        # Huesca y queda cosido con su trip_id de Cercanías.
        viaje = next(v for v in datos["viajes"]
                     if v["fecha"] == "2026-12-21"
                     and v["numero_tren"] == "15646")
        self.assertEqual(viaje["tipo_tren"], "Regional")
        self.assertTrue(viaje["c1_trip_id"].endswith("15646C1"))
        self.assertEqual(viaje["destino"], "74200")
        # 18502/18515: el tramo C1 prolonga al Regional en Delicias
        # y queda cosido (Miraflores en el recorrido Regional).
        for numero in ("18502", "18515"):
            cosidos = [v for v in datos["viajes"]
                       if v["fecha"] == "2026-12-21"
                       and v["numero_tren"] == numero
                       and v.get("incluye_tramo_cercanias")]
            self.assertTrue(cosidos, numero)
            self.assertTrue(any(
                p[0] == "71100" for v in cosidos
                for p in v["paradas"]), numero)


class ApiRenfeAragonTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        if FECHA is None:
            self.skipTest("Vigencia LD caducada: actualizar el GTFS "
                          "con scripts/recortar_renfe_aragon.py")

    def salidas(self, estacion):
        r = self.client.get(
            f"/api/v2/trenes/estaciones/{estacion}"
            f"/salidas?fecha={FECHA}")
        self.assertEqual(r.status_code, 200, estacion)
        return r.get_json()

    def test_estaciones_trenes_83(self):
        d = self.client.get("/api/v2/trenes/estaciones").get_json()
        self.assertEqual(len(d["estaciones"]), 83)
        self.assertEqual(d["tipos_tren"],
                         ["C1", "Regional", "Avant", "AVE"])
        self.assertEqual(d["cruce_cercanias"]
                         ["exacto_todas_las_paradas_c1"], 752)
        self.assertEqual(d["atribucion"],
                         "Datos: Renfe Operadora, CC BY 4.0")

    def test_buscador_aragon_y_fuera_no(self):
        for q, stop_id in (("huesca", "renfe:74200"),
                           ("calatayud", "renfe:70600"),
                           ("teruel", "renfe:67200"),
                           ("caspe", "renfe:71204"),
                           ("canfranc", "renfe:74217")):
            d = self.client.get(
                f"/api/v2/paradas?q={q}&limite=50").get_json()
            trenes = [p["stop_id"] for p in d["paradas"]
                      if p.get("modo") == "tren"]
            self.assertIn(stop_id, trenes, q)
        d = self.client.get("/api/v2/paradas?q=ave&limite=50").get_json()
        trenes = [p for p in d["paradas"] if p.get("modo") == "tren"]
        self.assertEqual(len(trenes), 4)
        self.assertTrue(all("AVE" in p["tipos_tren"] for p in trenes))
        d = self.client.get(
            "/api/v2/paradas?q=avant&limite=50").get_json()
        trenes = [p for p in d["paradas"] if p.get("modo") == "tren"]
        self.assertEqual(len(trenes), 2)
        for q in ("madrid", "barcelona", "lleida"):
            d = self.client.get(
                f"/api/v2/paradas?q={q}&limite=50").get_json()
            self.assertFalse(
                any(p.get("modo") == "tren" for p in d["paradas"]), q)

    def test_salidas_delicias_mezcla_sin_duplicados(self):
        d = self.salidas("04040")
        tipos = {s["tipo_tren"] for s in d["salidas"]}
        self.assertEqual(tipos, {"C1", "Regional", "Avant", "AVE"})
        timestamps = [s["timestamp"] for s in d["salidas"]]
        self.assertEqual(timestamps, sorted(timestamps))
        claves = [(s["tipo_tren"], s["numero_tren"],
                   s["hora_programada"]) for s in d["salidas"]]
        self.assertEqual(len(claves), len(set(claves)))
        # El Regional 15646, una sola vez y como Regional a Huesca.
        regional = [s for s in d["salidas"]
                    if s["numero_tren"] == "15646"]
        self.assertEqual(len(regional), 1)
        self.assertEqual(regional[0]["tipo_tren"], "Regional")
        self.assertEqual(regional[0]["destino"], "Huesca")
        self.assertFalse(regional[0]["necesita_reserva"])
        self.assertIn("no es un Cercanías C1",
                      regional[0]["aviso_billete"])
        for salida in d["salidas"]:
            self.assertEqual(
                salida["necesita_reserva"],
                salida["tipo_tren"] in ("Avant", "AVE"))
            if salida["necesita_reserva"]:
                self.assertIn("reserva", salida["aviso_billete"])

    def test_salidas_huesca_y_calatayud(self):
        d = self.salidas("74200")
        self.assertEqual({s["tipo_tren"] for s in d["salidas"]},
                         {"Regional", "AVE"})
        # Acoplado idéntico 3272/10272: una sola salida AVE.
        ave_0805 = [s for s in d["salidas"]
                    if s["tipo_tren"] == "AVE"
                    and s["hora_programada"] == "08:05"]
        self.assertEqual(len(ave_0805), 1)
        d = self.salidas("70600")
        self.assertEqual({s["tipo_tren"] for s in d["salidas"]},
                         {"Regional", "Avant", "AVE"})
        # Avant y AVE a la misma hora son productos distintos.
        numeros = {s["numero_tren"] for s in d["salidas"]
                   if s["hora_programada"] == "07:42"}
        self.assertEqual(numeros, {"3063", "34963"})

    def test_grupo_intermodal_cuatro_tipos(self):
        inter = self.client.get(
            "/api/v2/paradas?q=zaragoza&limite=1").get_json(
            )["paradas"][0]
        r = self.client.get(
            f"/api/v2/paradas/{inter['stop_id']}/salidas"
            f"?concesion={inter['concesion']}&fecha={FECHA}&grupo=1")
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertIn("autobus", {s["modo"] for s in d["salidas"]})
        self.assertEqual(
            {s["tipo_tren"] for s in d["salidas"]
             if s["modo"] == "tren"},
            {"C1", "Regional", "Avant", "AVE"})
        timestamps = [s["timestamp"] for s in d["salidas"]]
        self.assertEqual(timestamps, sorted(timestamps))
        self.assertEqual(d["alertas_renfe"], d["alertas_cercanias"])

    def test_detalle_viaje_solo_aragon_y_alias_c1(self):
        d = self.salidas("04040")
        regional = next(s for s in d["salidas"]
                        if s["numero_tren"] == "15646")
        for trip_id in (regional["trip_id"], regional["c1_trip_id"]):
            r = self.client.get(
                f"/api/v2/trenes/viaje/{trip_id}?fecha={FECHA}")
            self.assertEqual(r.status_code, 200, trip_id)
            viaje = r.get_json()
            self.assertEqual(viaje["tipo_tren"], "Regional")
            self.assertEqual(viaje["numero_tren"], "15646")
            self.assertEqual(viaje["destino"], "Huesca")
            self.assertTrue(all(
                p["stop_id"].startswith("renfe:")
                for p in viaje["paradas"]))
        ave = next(s for s in self.salidas("70600")["salidas"]
                   if s["numero_tren"] == "3063")
        viaje = self.client.get(
            f"/api/v2/viaje/RENFE/{ave['trip_id']}"
            f"?fecha={FECHA}").get_json()
        self.assertEqual(viaje["tipo_tren"], "AVE")
        self.assertTrue(viaje["necesita_reserva"])
        # Destino enseñado: última parada en Aragón, sin nombrar
        # ninguna estación de fuera.
        self.assertEqual(viaje["destino"], "Zaragoza Delicias")
        self.assertNotIn("Madrid", json.dumps(viaje))

    def test_lineas_y_recorrido_por_tipo(self):
        d = self.client.get("/api/v2/concesiones/RENFE/lineas").get_json()
        self.assertEqual([l["short_name"] for l in d["lineas"]],
                         ["C1", "Regional", "Avant", "AVE"])
        for tipo in ("Regional", "Avant", "AVE"):
            r = self.client.get(
                f"/api/v2/lineas/RENFE/{tipo}/recorrido"
                f"?fecha={FECHA}")
            self.assertEqual(r.status_code, 200, tipo)
            recorrido = r.get_json()
            self.assertEqual(recorrido["tipo_tren"], tipo)
            expediciones = recorrido["sentidos"][0]["expediciones"]
            self.assertTrue(expediciones, tipo)
            self.assertTrue(all(
                e["tipo_tren"] == tipo for e in expediciones))
        d = self.client.get("/api/v2/lineas/buscar?q=huesca").get_json()
        trenes = {l["short_name"] for l in d["lineas"]
                  if l.get("modo") == "tren"}
        self.assertTrue({"Regional", "AVE"} <= trenes)


class PlanificadorRenfeAragonTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        if FECHA is None:
            self.skipTest("Vigencia LD caducada")

    def planificar(self, origen, destino):
        r = self.client.post("/api/v2/rutas/planificar", json={
            "origen": origen, "destino": destino, "fecha": FECHA})
        self.assertEqual(r.status_code, 200, r.get_json())
        return r.get_json()

    def test_delicias_huesca_regional(self):
        d = self.planificar({"stop_id": "renfe:04040"},
                            {"stop_id": "renfe:74200"})
        regionales = [t for o in d["opciones"] for t in o["tramos"]
                      if t.get("tipo_tren") == "Regional"
                      and t.get("numero_tren") == "15646"]
        self.assertEqual(len(regionales), 1)
        self.assertIn("no es un Cercanías C1",
                      regionales[0]["aviso_billete"])
        self.assertFalse(regionales[0]["necesita_reserva"])

    def test_calatayud_zaragoza_avant_y_ave(self):
        d = self.planificar({"stop_id": "renfe:70600"},
                            {"stop_id": "renfe:04040"})
        por_numero = {t["numero_tren"]: t
                      for o in d["opciones"] for t in o["tramos"]
                      if t.get("modo") == "tren"}
        self.assertEqual(por_numero["3063"]["tipo_tren"], "AVE")
        self.assertEqual(por_numero["34963"]["tipo_tren"], "Avant")
        self.assertTrue(por_numero["3063"]["necesita_reserva"])
        self.assertTrue(por_numero["34963"]["necesita_reserva"])

    def test_combinado_autobus_regional(self):
        paradas = self.client.get(
            "/api/v2/paradas?q=Pina de Ebro&limite=20").get_json(
            )["paradas"]
        pina = next(p for p in paradas
                    if p.get("modo") == "autobus"
                    and "Plaza de España" in p["name"])
        d = self.planificar({"stop_id": pina["stop_id"]},
                            {"stop_id": "renfe:67200"})
        combinadas = [o for o in d["opciones"]
                      if o["modos"] == ["autobus", "tren"]
                      and any(t.get("tipo_tren") == "Regional"
                              for t in o["tramos"])]
        self.assertTrue(combinadas, d["opciones"])
        td = combinadas[0]["transbordos_detalle"][0]
        self.assertTrue(td["enlace_interno"])
        self.assertEqual(td["a_pie_m"], 650)
        self.assertEqual(td["a_pie_min"], 8)
        # 8 min andando + 5 de margen para subir al tren.
        self.assertGreaterEqual(td["tiempo_conexion_min"], 13)
        self.assertGreaterEqual(td["espera_min"], 5)

    def test_fuera_de_aragon_no_se_ofrece(self):
        r = self.client.post("/api/v2/rutas/planificar", json={
            "origen": {"stop_id": "renfe:04040"},
            "destino": {"stop_id": "renfe:99999"},
            "fecha": FECHA})
        self.assertEqual(r.status_code, 404)


class TiempoRealLdTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        _datos, indice = cercanias_mod._cargar()
        ahora = datetime.now(ZONA)
        self.viaje = None
        for viaje in indice["por_fecha"].get(HOY.isoformat(), []):
            if viaje["tipo_tren"] != "Regional":
                continue
            for estacion_id, _llegada, salida in viaje["paradas"][:-1]:
                if estacion_id != "04040":
                    continue
                instante = ahora.replace(
                    hour=0, minute=0, second=0, microsecond=0
                ) + timedelta(seconds=salida)
                if instante > ahora + timedelta(minutes=30):
                    self.viaje = viaje
                    self.salida_delicias = instante
                    break
            if self.viaje:
                break
        if self.viaje is None:
            self.skipTest("Sin Regional futuro hoy en Delicias")

    def _feed_tu_ld(self, retraso=None, cancelado=False):
        feed = _feed_vacio()
        entidad = feed.entity.add()
        entidad.id = "TU-LD"
        entidad.trip_update.trip.trip_id = self.viaje["trip_id"]
        if cancelado:
            entidad.trip_update.trip.schedule_relationship = 3
        elif retraso is not None:
            entidad.trip_update.delay = retraso
            stu = entidad.trip_update.stop_time_update.add()
            stu.stop_id = "04040"
            stu.departure.time = int(
                self.salida_delicias.timestamp()) + retraso
        return feed

    def test_retraso_ld_aplica(self):
        with _mock_feeds({"trip_updates_ld": self._feed_tu_ld(600),
                          "trip_updates": _feed_vacio(),
                          "alertas": _feed_vacio()}):
            d = self.client.get(
                "/api/v2/trenes/estaciones/04040/salidas").get_json()
        salida = next(s for s in d["salidas"]
                      if s["trip_id"] == self.viaje["trip_id"])
        self.assertEqual(salida["tipo_tren"], "Regional")
        self.assertEqual(salida["fuente"], "Tiempo real")
        self.assertEqual(salida["retraso_segundos"], 600)

    def test_entidad_ld_vieja_se_descarta(self):
        # Resto viejo del feed: retraso de más de 3 h.
        with _mock_feeds({"trip_updates_ld": self._feed_tu_ld(20000),
                          "trip_updates": _feed_vacio(),
                          "alertas": _feed_vacio()}):
            d = self.client.get(
                "/api/v2/trenes/estaciones/04040/salidas").get_json()
        salida = next(s for s in d["salidas"]
                      if s["trip_id"] == self.viaje["trip_id"])
        self.assertEqual(salida["fuente"], "Horario oficial")
        self.assertIsNone(salida["retraso_segundos"])

    def test_cancelacion_ld_retira_salida(self):
        with _mock_feeds({
                "trip_updates_ld": self._feed_tu_ld(cancelado=True),
                "trip_updates": _feed_vacio(),
                "alertas": _feed_vacio()}):
            d = self.client.get(
                "/api/v2/trenes/estaciones/04040/salidas").get_json()
        self.assertFalse(any(
            s["trip_id"] == self.viaje["trip_id"]
            for s in d["salidas"]))

    def test_vehiculo_ld_una_sola_vez_y_obsoleto_no(self):
        def feed_vp():
            feed = _feed_vacio()
            entidad = feed.entity.add()
            entidad.id = "VP-LD"
            entidad.vehicle.trip.trip_id = self.viaje["trip_id"]
            entidad.vehicle.position.latitude = 41.6586576
            entidad.vehicle.position.longitude = -0.9112693
            entidad.vehicle.timestamp = int(time.time())
            entidad.vehicle.stop_id = "04040"
            entidad.vehicle.vehicle.id = "999"
            return feed

        vacio = _feed_vacio()
        with _mock_feeds({"vehiculos": feed_vp(),
                          "vehiculos_ld": feed_vp(),
                          "trip_updates": vacio,
                          "trip_updates_ld": vacio}):
            d = self.client.get("/api/v2/trenes/vehiculos").get_json()
        self.assertEqual(len(d["vehiculos"]), 1)
        self.assertEqual(d["vehiculos"][0]["tipo_tren"], "Regional")
        self.assertEqual(d["vehiculos"][0]["numero_tren"],
                         self.viaje["numero_tren"])
        # Cabecera LD obsoleta: esa posición no es de ahora.
        with _mock_feeds({"vehiculos": vacio,
                          "vehiculos_ld": feed_vp(),
                          "trip_updates": vacio,
                          "trip_updates_ld": vacio},
                         obsoletos=("vehiculos_ld",)):
            d = self.client.get("/api/v2/trenes/vehiculos").get_json()
        self.assertEqual(d["vehiculos"], [])

    def test_alerta_estacion_no_c1(self):
        feed_al = _feed_vacio()
        entidad = feed_al.entity.add()
        entidad.id = "AVISO-HUESCA"
        informada = entidad.alert.informed_entity.add()
        informada.stop_id = "74200"
        traduccion = entidad.alert.description_text.translation.add()
        traduccion.text = "Aviso de prueba Huesca"
        traduccion.language = "es"
        with _mock_feeds({"alertas": feed_al}):
            d = self.client.get(
                "/api/v2/trenes/alertas?estacion=renfe:74200"
            ).get_json()
        self.assertEqual(len(d["alertas"]), 1)
        self.assertEqual(d["alertas"][0]["texto"],
                         "Aviso de prueba Huesca")


if __name__ == "__main__":
    unittest.main()
