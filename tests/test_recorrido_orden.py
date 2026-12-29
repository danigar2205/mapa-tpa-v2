"""Regresion: orden del recorrido y horas de una sola expedicion.

El recorrido salia ordenado por el codigo interno de la parada (UUID)
porque los stop_times de la T05 no traen stop_sequence (todos valen 0)
y ordenar tuplas (secuencia, stop_id) degeneraba en ordenar por
stop_id. Y las horas de paso mezclaban expediciones distintas: Plenas
aparecia con las 18:28 dentro de la expedicion de las 10:00 de la
T12-20, que va por Moneva y no sirve Plenas.
"""
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app import create_app

app = create_app()


def _congelar_hora(fija):
    """Congela app.api.v2.datetime.now() en `fija` (datetime con zona).

    Para simular una hora concreta sin depender de la hora real de
    ejecución. Devuelve el patcher (usar como context manager o con
    start()/stop()).
    """
    class _Reloj(datetime):
        @classmethod
        def now(cls, tz=None):
            return fija

    return patch("app.api.v2.datetime", _Reloj)


# Hoy en los tests de recorrido: miércoles 2026-12-09 a las 12:00. Las
# fechas fijas (2026-12-10, 2026-12-11) siguen siendo futuras y el
# recorrido no las rechaza como pasadas (I12).
HOY_MEDIODIA = datetime(2026, 12, 9, 12, 0, tzinfo=ZoneInfo("Europe/Madrid"))


def _horas_monotonas(horas):
    """Horas HH:MM no decrecientes, admitiendo un único cruce de
    medianoche (23:58 -> 00:01 es la misma expedición al día
    siguiente, no un desorden como el de I10)."""
    minutos = [int(h[:2]) * 60 + int(h[3:]) for h in horas]
    desplazamiento = 0
    anterior = None
    for m in minutos:
        actual = m + desplazamiento
        if anterior is not None and actual < anterior:
            if (desplazamiento == 0 and anterior >= 23 * 60
                    and m <= 60):
                desplazamiento += 24 * 60
                actual = m + desplazamiento
            else:
                return False
        anterior = actual
    return True

T05_20_IDA_NOMBRES = [
    "Castejón de Monegros",
    "La Almolda. C/ San Antonio",
    "Bujaraloz. Rte español",
    "Venta de Santa Lucía",
    "Pina de Ebro. Plaza de España",
    "Osera de Ebro. C/ San Martín S/N",
    "Villafranca de Ebro. Avenida Zaragoza Nº 1",
    "Condado (El)",
    "Nuez de Ebro. Avenida Zaragoza, 1",
    "Alfajarín. Avenida Europa 127",
    "La Puebla Alfindén",
    "Lugarico de Cerdán",
    "Zaragoza. Av. De Cataluña N.º 159",
    "Zaragoza. Av. Salvador Allende N.º 107",
    "Zaragoza. Plaza Europa",
    "Zaragoza. Estación Intermodal",
]
# Horas del PDF oficial T05 (14/10/2025), no las del GTFS.
T05_20_IDA_HORAS = [
    "08:00", "08:10", "08:20", "08:35", "08:50", "09:05", "09:15",
    "09:20", "09:22", "09:27", "09:35", "09:40", "09:50", "09:53",
    "09:55", "10:00",
]
T05_20_VUELTA_NOMBRES = [
    "Zaragoza. Estación Intermodal",
    "Zaragoza. Av. Pablo Gargallo / Plaza Europa",
    "Zaragoza. Av. Salvador Allende / San Juan De La Peña",
    "Zaragoza. Av. De Cataluña N.º 188",
    "Lugarico de Cerdán",
    "La Puebla Alfindén",
    "Alfajarín. Avenida Europa 127",
    "Nuez de Ebro. Avenida Zaragoza, 1",
    "Condado (El)",
    "Villafranca de Ebro. Avenida Zaragoza Nº 1",
    "Osera de Ebro. C/ San Martín S/N",
    "Pina de Ebro. Plaza de España",
    "Venta de Santa Lucía",
    "Bujaraloz. Rte español",
    "La Almolda. C/ San Antonio",
    "Castejón de Monegros",
]
T05_20_VUELTA_HORAS = [
    "15:00", "15:05", "15:10", "15:15", "15:35", "15:40", "15:48",
    "16:00", "16:02", "16:10", "16:25", "16:30", "16:35", "16:40",
    "16:50", "17:00",
]


class RecorridoOrdenTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        self._parche_reloj = _congelar_hora(HOY_MEDIODIA)
        self._parche_reloj.start()
        self.addCleanup(self._parche_reloj.stop)

    def _recorrido(self, codigo, linea, fecha):
        r = self.client.get(
            f"/api/v2/lineas/{codigo}/{linea}/recorrido?fecha={fecha}")
        self.assertEqual(r.status_code, 200, linea)
        return r.get_json()

    def test_t05_20_orden_y_destino_por_sentido(self):
        d = self._recorrido("T05", "T05-20", "2026-12-10")
        sentidos = {s["direccion"]: s for s in d["sentidos"]}
        ida = sentidos[0]
        self.assertEqual(ida["destino"], "Zaragoza. Estación Intermodal")
        self.assertEqual([p["name"] for p in ida["paradas"]],
                         T05_20_IDA_NOMBRES)
        self.assertEqual([p["hora_proxima"] for p in ida["paradas"]],
                         T05_20_IDA_HORAS)
        vuelta = sentidos[1]
        self.assertEqual(vuelta["destino"], "Castejón de Monegros")
        self.assertEqual([p["name"] for p in vuelta["paradas"]],
                         T05_20_VUELTA_NOMBRES)
        self.assertEqual([p["hora_proxima"] for p in vuelta["paradas"]],
                         T05_20_VUELTA_HORAS)

    def test_t05_01_orden_y_destino_por_sentido(self):
        d = self._recorrido("T05", "T05-01", "2026-12-10")
        sentidos = {s["direccion"]: s for s in d["sentidos"]}
        ida = sentidos[0]
        self.assertEqual(ida["destino"], "Zaragoza. Estación Intermodal")
        nombres = [p["name"] for p in ida["paradas"]]
        self.assertEqual(nombres[0], "Fraga. Estación")
        self.assertEqual(nombres[-1], "Zaragoza. Estación Intermodal")
        horas = [p["hora_proxima"] for p in ida["paradas"]]
        self.assertEqual(horas, sorted(horas))
        self.assertEqual((horas[0], horas[-1]), ("07:30", "09:30"))
        vuelta = sentidos[1]
        self.assertEqual(vuelta["destino"], "Fraga. Estación")
        nombres = [p["name"] for p in vuelta["paradas"]]
        self.assertEqual(nombres[0], "Zaragoza. Estación Intermodal")
        self.assertEqual(nombres[-1], "Fraga. Estación")
        horas = [p["hora_proxima"] for p in vuelta["paradas"]]
        self.assertEqual(horas, sorted(horas))
        self.assertEqual((horas[0], horas[-1]), ("10:00", "12:00"))

    def test_t12_20_plenas_sin_hora_en_la_expedicion_de_las_10(self):
        # La captura del usuario era de la T12-20 (no de la T12-51):
        # expedicion Zaragoza 10:00 -> Muniesa 12:20 por Moneva, el
        # viernes 2026-12-11. Plenas la sirve otra expedicion (17:00) y
        # no debe aparecer con las 18:28 mezclada en la de las 10:00.
        d = self._recorrido("T12", "T12-20", "2026-12-11")
        sentidos = {s["direccion"]: s for s in d["sentidos"]}
        ida = sentidos[1]
        self.assertEqual(ida["destino"],
                         "Muniesa. Marquesina C/Los Muros 35")
        por_nombre = {p["name"]: p["hora_proxima"]
                      for p in ida["paradas"]}
        self.assertIsNone(
            por_nombre["Plenas. Marquesina carretera de entrada"])
        self.assertEqual(por_nombre["Moneva. C/ Tablao"], "11:42")
        self.assertEqual(
            por_nombre["Muniesa. Marquesina C/Los Muros 35"], "12:20")
        # Todas las horas con valor son de la expedicion de las 10:00.
        horas = [p["hora_proxima"] for p in ida["paradas"]
                 if p["hora_proxima"] is not None]
        self.assertEqual(horas, sorted(horas))
        self.assertEqual((horas[0], horas[-1]), ("10:00", "12:20"))
        # En el sentido contrario tampoco se mezclan: la expedicion de
        # las 06:45 no pasa por Moneva ni por Plenas.
        vuelta = sentidos[0]
        por_nombre_v = {p["name"]: p["hora_proxima"]
                        for p in vuelta["paradas"]}
        self.assertIsNone(por_nombre_v["Moneva. C/ Tablao"])
        self.assertIsNone(
            por_nombre_v["Plenas. Marquesina carretera de entrada"])
        self.assertEqual(
            por_nombre_v["Muniesa. Marquesina C/Los Muros 35"], "06:45")

    def test_viaje_t05_20_en_orden(self):
        # Detalle de la expedicion Castejon 08:00 -> Zaragoza 10:00 (PDF).
        with patch("app.gtfsrt.cliente.obtener_respuesta_cacheada",
                   return_value=SimpleNamespace(status_code=0,
                                                content=b"")):
            r = self.client.get(
                "/api/v2/viaje/T05/1ae89dbd-33c5-469b-b25f-bd4e587605a9")
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertEqual(d["destino"], "Zaragoza")
        # El nombre de la ultima parada llega con un espacio simple
        # (parada fusionada del mapa) frente al doble espacio del
        # recorrido; se comparan con el espacio normalizado.
        nombres = [" ".join(p["nombre"].split()) for p in d["paradas"]]
        self.assertEqual(
            nombres,
            [" ".join(n.split()) for n in T05_20_IDA_NOMBRES])
        programadas = [p["programada"] for p in d["paradas"]]
        self.assertEqual(programadas, T05_20_IDA_HORAS)


class RecorridoHorasEnCursoTests(unittest.TestCase):
    """I9: la próxima expedición no ignora el autobús en camino.

    Con datos simulados (reloj congelado): de noche el feed viene
    vacío y no se puede verificar en vivo; queda pendiente de
    verificación en horario de servicio.
    """

    def setUp(self):
        self.client = app.test_client()

    def test_t13_01_autobus_en_camino_a_las_21(self):
        # Miércoles 2026-12-09, 21:00: la expedición de las 20:30
        # sigue en camino (llega a Calatayud 21:37); no se salta a
        # las 23:30.
        with _congelar_hora(datetime(
                2026, 12, 9, 21, 0, tzinfo=ZoneInfo("Europe/Madrid"))):
            r = self.client.get(
                "/api/v2/lineas/T13/T13-01/recorrido?fecha=2026-12-09")
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        sentidos = {s["direccion"]: s for s in d["sentidos"]}
        hacia_calatayud = sentidos[1]
        por_nombre = {p["name"]: p["hora_proxima"]
                      for p in hacia_calatayud["paradas"]}
        self.assertEqual(
            por_nombre["Calatayud. Estación de autobuses"], "21:37")
        # El sentido contrario también sigue en curso (20:30 -> 22:00).
        hacia_zaragoza = sentidos[0]
        por_nombre_v = {p["name"]: p["hora_proxima"]
                        for p in hacia_zaragoza["paradas"]}
        self.assertEqual(
            por_nombre_v["Calatayud. Estación de autobuses"], "20:30")
        self.assertEqual(
            por_nombre_v["Zaragoza. Estación Intermodal"], "22:00")


class RecorridoHorasMonotonasTests(unittest.TestCase):
    """I10: las horas de una expedición variante salen en el orden
    de esa expedición, no en el de la línea."""

    def setUp(self):
        self.client = app.test_client()
        self._parche_reloj = _congelar_hora(HOY_MEDIODIA)
        self._parche_reloj.start()
        self.addCleanup(self._parche_reloj.stop)

    def _recorrido(self, codigo, linea, fecha):
        r = self.client.get(
            f"/api/v2/lineas/{codigo}/{linea}/recorrido?fecha={fecha}")
        self.assertEqual(r.status_code, 200, linea)
        return r.get_json()

    def test_t13_01_dir1_maria_agustin_antes_que_intermodal(self):
        # La variante de las 07:00 sirve María Agustín 07:00 antes
        # que Intermodal 07:05 (en el orden de la línea salía
        # Intermodal 07:05 -> María Agustín 07:00).
        d = self._recorrido("T13", "T13-01", "2026-12-10")
        sentidos = {s["direccion"]: s for s in d["sentidos"]}
        ida = sentidos[1]
        nombres = [p["name"] for p in ida["paradas"]]
        self.assertLess(
            nombres.index("Zaragoza. María Agustín 37 (frente Museo)"),
            nombres.index("Zaragoza. Estación Intermodal"))
        horas = [p["hora_proxima"] for p in ida["paradas"]
                 if p["hora_proxima"] is not None]
        self.assertEqual(horas, sorted(horas))
        self.assertEqual(horas[:2], ["07:00", "07:05"])

    def test_t12_02_dir1_codo_antes_que_belchite(self):
        # La expedición de las 09:45 sirve Codo 10:34 antes que
        # Belchite Marquesinas 10:44 y C/Mayor 78 10:45 (en el orden
        # de la línea salía 10:45 -> 10:44 -> 10:34).
        d = self._recorrido("T12", "T12-02", "2026-12-10")
        sentidos = {s["direccion"]: s for s in d["sentidos"]}
        ida = sentidos[1]
        por_nombre = {p["name"]: p["hora_proxima"]
                      for p in ida["paradas"]}
        self.assertEqual(por_nombre["Codo. Marquesina"], "10:34")
        self.assertEqual(por_nombre["Belchite. Marquesinas"], "10:44")
        self.assertEqual(por_nombre["Belchite C/Mayor 78"], "10:45")
        self.assertEqual(por_nombre["Lécera"], "11:02")
        horas = [p["hora_proxima"] for p in ida["paradas"]
                 if p["hora_proxima"] is not None]
        self.assertEqual(horas, sorted(horas))

    def test_horas_monotonas_en_varias_lineas_y_fechas(self):
        # El arreglo no rompe los demás recorridos: en varias líneas
        # y fechas las horas siguen monótonas por sentido (con el
        # único cruce de medianoche admitido, T01-04).
        for codigo, linea in (("T01", "T01-01"), ("T01", "T01-04"),
                              ("T05", "T05-01"), ("T05", "T05-20"),
                              ("T12", "T12-02"), ("T12", "T12-20"),
                              ("T13", "T13-01"), ("T13", "T13-08"),
                              ("T14", "T14-03")):
            for fecha in ("2026-12-10", "2026-12-11", "2026-12-12"):
                d = self._recorrido(codigo, linea, fecha)
                for sentido in d["sentidos"]:
                    horas = [p["hora_proxima"]
                             for p in sentido["paradas"]
                             if p["hora_proxima"] is not None]
                    self.assertTrue(
                        _horas_monotonas(horas),
                        f"{linea} {fecha} dir {sentido['direccion']}: "
                        f"{horas}")


if __name__ == "__main__":
    unittest.main()
