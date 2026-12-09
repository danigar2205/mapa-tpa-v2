"""Regresion: orden del recorrido y horas de una sola expedicion.

El recorrido salia ordenado por el codigo interno de la parada (UUID)
porque los stop_times de la T05 no traen stop_sequence (todos valen 0)
y ordenar tuplas (secuencia, stop_id) degeneraba en ordenar por
stop_id. Y las horas de paso mezclaban expediciones distintas: Plenas
aparecia con las 18:28 dentro de la expedicion de las 10:00 de la
T12-20, que va por Moneva y no sirve Plenas.
"""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import create_app

app = create_app()

T05_20_IDA_NOMBRES = [
    "Castejón de Monegros.",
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
    "Av. De Cataluña N.º 159",
    "Av. Salvador Allende N.º 107",
    "Plaza Europa",
    "Zaragoza.  Estación Intermodal",
]
T05_20_IDA_HORAS = [
    "08:00", "08:09", "08:19", "08:40", "08:58", "09:13", "09:22",
    "09:26", "09:28", "09:32", "09:37", "09:42", "09:50", "09:53",
    "09:56", "09:59",
]
T05_20_VUELTA_NOMBRES = [
    "Zaragoza.  Estación Intermodal",
    "Av. Pablo Gargallo / Plaza Europa",
    "Av. Salvador Allende / San Juan De La Peña",
    "Av. De Cataluña N.º 188",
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
    "Castejón de Monegros.",
]
T05_20_VUELTA_HORAS = [
    "15:00", "15:01", "15:05", "15:08", "15:16", "15:21", "15:26",
    "15:30", "15:32", "15:36", "15:45", "16:00", "16:18", "16:39",
    "16:49", "16:59",
]


class RecorridoOrdenTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def _recorrido(self, codigo, linea, fecha):
        r = self.client.get(
            f"/api/v2/lineas/{codigo}/{linea}/recorrido?fecha={fecha}")
        self.assertEqual(r.status_code, 200, linea)
        return r.get_json()

    def test_t05_20_orden_y_destino_por_sentido(self):
        d = self._recorrido("T05", "T05-20", "2026-12-10")
        sentidos = {s["direccion"]: s for s in d["sentidos"]}
        ida = sentidos[0]
        self.assertEqual(ida["destino"], "Zaragoza.  Estación Intermodal")
        self.assertEqual([p["name"] for p in ida["paradas"]],
                         T05_20_IDA_NOMBRES)
        self.assertEqual([p["hora_proxima"] for p in ida["paradas"]],
                         T05_20_IDA_HORAS)
        vuelta = sentidos[1]
        self.assertEqual(vuelta["destino"], "Castejón de Monegros.")
        self.assertEqual([p["name"] for p in vuelta["paradas"]],
                         T05_20_VUELTA_NOMBRES)
        self.assertEqual([p["hora_proxima"] for p in vuelta["paradas"]],
                         T05_20_VUELTA_HORAS)

    def test_t05_01_orden_y_destino_por_sentido(self):
        d = self._recorrido("T05", "T05-01", "2026-12-10")
        sentidos = {s["direccion"]: s for s in d["sentidos"]}
        ida = sentidos[0]
        self.assertEqual(ida["destino"], "Zaragoza.  Estación Intermodal")
        nombres = [p["name"] for p in ida["paradas"]]
        self.assertEqual(nombres[0], "Fraga. Estación")
        self.assertEqual(nombres[-1], "Zaragoza.  Estación Intermodal")
        horas = [p["hora_proxima"] for p in ida["paradas"]]
        self.assertEqual(horas, sorted(horas))
        self.assertEqual((horas[0], horas[-1]), ("07:30", "09:29"))
        vuelta = sentidos[1]
        self.assertEqual(vuelta["destino"], "Fraga. Estación")
        nombres = [p["name"] for p in vuelta["paradas"]]
        self.assertEqual(nombres[0], "Zaragoza.  Estación Intermodal")
        self.assertEqual(nombres[-1], "Fraga. Estación")
        horas = [p["hora_proxima"] for p in vuelta["paradas"]]
        self.assertEqual(horas, sorted(horas))
        self.assertEqual((horas[0], horas[-1]), ("10:00", "11:59"))

    def test_t12_20_plenas_sin_hora_en_la_expedicion_de_las_10(self):
        # La captura del usuario era de la T12-20 (no de la T12-51):
        # expedicion Zaragoza 10:00 -> Muniesa 12:20 por Moneva, el
        # viernes 2026-12-11. Plenas la sirve otra expedicion (17:00) y
        # no debe aparecer con las 18:28 mezclada en la de las 10:00.
        d = self._recorrido("T12", "T12-20", "2026-12-11")
        sentidos = {s["direccion"]: s for s in d["sentidos"]}
        ida = sentidos[1]
        self.assertEqual(ida["destino"],
                         "Muniesa.  Marquesina C/Los Muros 35")
        por_nombre = {p["name"]: p["hora_proxima"]
                      for p in ida["paradas"]}
        self.assertIsNone(
            por_nombre["Plenas. Marquesina carretera de entrada"])
        self.assertEqual(por_nombre["Moneva. C/ Tablao"], "11:42")
        self.assertEqual(
            por_nombre["Muniesa.  Marquesina C/Los Muros 35"], "12:20")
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
            por_nombre_v["Muniesa.  Marquesina C/Los Muros 35"], "06:45")

    def test_viaje_t05_20_en_orden(self):
        # Detalle de la expedicion Castejon 08:00 -> Zaragoza 09:59.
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


if __name__ == "__main__":
    unittest.main()
