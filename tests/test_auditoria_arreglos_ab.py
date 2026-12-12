"""Regresiones backend de la auditoría 2026-12-12, grupos A y B.

Grupo 1: cada salida de parada lleva concesión, línea, fecha y
trip_id inequívocos (Fraga, T04 frente a T05).
Grupo 2: parada y línea coinciden el fin de semana (Calatayud sábado
por la noche: hubo servicio y terminó; Fraga T04: sin servicio el fin
de semana, próximo lunes). Sin jerga «GTFS» en los mensajes.
Grupo 3: la próxima expedición nunca está en el pasado; la que va en
curso se rotula como en curso (T01-01 20:00 a las 22:18, T14-01
22:15 a las 22:19).
Grupo 8 (backend): recorrido con fecha y expedición elegida, lista de
expediciones por sentido, días de circulación veraces, paradas sin
paso distinguidas de paradas sin hora publicada y vigencia caducada.

Reloj congelado en el sábado de la auditoría (2026-12-12) para que
las fechas concretas 12/13/14 no caduquen.
"""
import unittest
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app import app
from app.api import v2 as v2_mod

ZONA = ZoneInfo("Europe/Madrid")
FRAGA_T04 = "8ff8b5a8-160a-4dc5-aec1-7d72048fed14"
CALATAYUD_EST = "2e9df172-3660-40db-83fa-a03da770073c"


def _congelar(fija):
    class _Reloj(datetime):
        @classmethod
        def now(cls, tz=None):
            return fija

    return patch.multiple(
        "app.api.v2", datetime=_Reloj), patch(
        "app.api.paradas.datetime", _Reloj)


class _Base(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def get(self, url, fija=None):
        fija = fija or datetime(2026, 12, 12, 22, 18, tzinfo=ZONA)
        parche_v2, parche_paradas = _congelar(fija)
        with parche_v2, parche_paradas:
            return self.client.get(url)


class Grupo1IdentidadSalidaTests(_Base):
    def test_salida_t04_lleva_concesion_linea_fecha_y_trip(self):
        # Lunes 2026-12-14 en Fraga (T04): la salida de las 08:00 es
        # la T04-01 de la T04, y el enlace conserva fecha y expedición.
        r = self.get(
            f"/api/v2/paradas/{FRAGA_T04}/horarios"
            "?concesion=T04&fecha=2026-12-14")
        self.assertEqual(r.status_code, 200)
        salidas = r.get_json()["horarios"]
        salida = next(s for s in salidas if s["hora"] == "08:00")
        self.assertEqual(salida["concesion"], "T04")
        self.assertEqual(salida["linea"], "T04-01")
        self.assertEqual(salida["fecha"], "2026-12-14")
        self.assertTrue(salida["trip_id"])
        self.assertEqual(
            salida["enlace_linea"],
            "/linea/T04/T04-01?fecha=2026-12-14&expedicion="
            + salida["trip_id"])

    def test_grupo_fraga_0730_es_t05_y_0800_es_t04(self):
        # La parada física de Fraga mezcla T04 y T05: la salida de las
        # 07:30 del lunes es la T05-01 (T05) y la de las 08:00 la
        # T04-01 (T04). Cada una lleva su identidad; ninguna se abre
        # con la concesión de la vista.
        r = self.get(
            f"/api/v2/paradas/{FRAGA_T04}/salidas"
            "?concesion=T04&fecha=2026-12-14&grupo=1")
        self.assertEqual(r.status_code, 200)
        por_hora = {s["hora"]: s for s in r.get_json()["salidas"]}
        self.assertEqual(
            (por_hora["07:30"]["concesion"],
             por_hora["07:30"]["linea"],
             por_hora["07:30"]["fecha"]),
            ("T05", "T05-01", "2026-12-14"))
        self.assertEqual(
            (por_hora["08:00"]["concesion"],
             por_hora["08:00"]["linea"],
             por_hora["08:00"]["fecha"]),
            ("T04", "T04-01", "2026-12-14"))
        for salida in por_hora.values():
            self.assertTrue(salida["trip_id"])
            self.assertTrue(salida["enlace_linea"].startswith(
                "/linea/" + salida["concesion"] + "/"
                + salida["linea"] + "?fecha=2026-12-14&expedicion="))


class Grupo2FinDeSemanaTests(_Base):
    def test_calatayud_sabado_terminado_no_sin_servicio(self):
        # Sábado 2026-12-12, 22:18: la T13-01 sí circuló (última
        # llegada a Calatayud 20:37 aprox.); la parada debe decir
        # «terminado hoy», no que no hay salidas ese día.
        r = self.get(
            f"/api/v2/paradas/{CALATAYUD_EST}/horarios"
            "?concesion=T13&fecha=2026-12-12")
        d = r.get_json()
        self.assertEqual(d["estado_servicio"], "terminado_hoy")
        self.assertTrue(d["servicio_en_fecha"])
        self.assertTrue(d["terminado_hoy"])
        self.assertEqual(d["proxima_fecha_servicio"], "2026-12-13")
        self.assertEqual(d["proxima_fecha_disponible"], "2026-12-13")
        self.assertEqual(d["proxima_salida"]["fecha"], "2026-12-13")
        self.assertIn("ya ha terminado", d["mensaje"])
        self.assertNotIn("GTFS", d["mensaje"])

    def test_calatayud_parada_y_linea_coinciden(self):
        parada = self.get(
            f"/api/v2/paradas/{CALATAYUD_EST}/horarios"
            "?concesion=T13&fecha=2026-12-12").get_json()
        linea = self.get(
            "/api/v2/lineas/T13/T13-01/recorrido"
            "?fecha=2026-12-12").get_json()
        self.assertTrue(linea["servicio_en_fecha"])
        self.assertTrue(linea["terminado"])
        self.assertEqual(linea["estado_servicio"], "terminado_hoy")
        self.assertEqual(
            linea["proxima_fecha_servicio"],
            parada["proxima_fecha_servicio"])
        self.assertEqual(linea["proxima_fecha_servicio"], "2026-12-13")
        # Primera expedición del domingo: 09:00 hacia Calatayud.
        self.assertEqual(linea["proxima_expedicion"]["fecha"],
                         "2026-12-13")
        self.assertEqual(linea["proxima_expedicion"]["hora_salida"],
                         "09:00")

    def test_fraga_t04_sin_servicio_fin_de_semana(self):
        # En la T04 no hay servicio sábado ni domingo: próximo lunes
        # 14, con motivo deducible de los datos.
        for fecha in ("2026-12-12", "2026-12-13"):
            d = self.get(
                f"/api/v2/paradas/{FRAGA_T04}/horarios"
                f"?concesion=T04&fecha={fecha}").get_json()
            self.assertEqual(d["estado_servicio"],
                             "sin_servicio_en_fecha", fecha)
            self.assertFalse(d["servicio_en_fecha"], fecha)
            self.assertEqual(
                d["motivo_sin_salidas"]["codigo"],
                "sin_servicio_fin_de_semana", fecha)
            self.assertEqual(d["proxima_fecha_servicio"],
                             "2026-12-14", fecha)
            self.assertEqual(d["proxima_salida"]["hora"], "08:00")
            self.assertEqual(d["proxima_salida"]["linea"], "T04-01")
            self.assertNotIn("GTFS", d["mensaje"])
        linea = self.get(
            "/api/v2/lineas/T04/T04-01/recorrido"
            "?fecha=2026-12-12").get_json()
        self.assertEqual(linea["estado_servicio"],
                         "sin_servicio_en_fecha")
        self.assertEqual(linea["proxima_fecha_servicio"], "2026-12-14")
        self.assertIn("lunes, martes, jueves y viernes",
                      linea["dias_circulacion"]["texto"].lower())

    def test_fraga_t05_si_tuvo_servicio_el_sabado(self):
        # La parada física sí tuvo servicio el sábado (T05 09:00 y
        # 15:00 desde Fraga) y el domingo hay T05 a las 18:00: por
        # concesión, la T05 dice terminado hoy y próximo domingo 13.
        # (La agregación de grupo debe quedarse con la fecha menor.)
        fraga_t05 = "51d66e5a-5e4f-45e5-96b2-da375c2ff9ee"
        d = self.get(
            f"/api/v2/paradas/{fraga_t05}/horarios"
            "?concesion=T05&fecha=2026-12-12").get_json()
        self.assertEqual(d["estado_servicio"], "terminado_hoy")
        self.assertEqual(d["proxima_fecha_servicio"], "2026-12-13")
        self.assertEqual(d["proxima_salida"]["hora"], "18:00")
        self.assertEqual(d["proxima_salida"]["linea"], "T05-01")


class Grupo3ProximaNoEnElPasadoTests(_Base):
    def test_t01_01_en_curso_no_proxima(self):
        # Sábado 22:18: la expedición de las 20:00 Zaragoza->Jaca va
        # en curso; la próxima es la del domingo 06:25.
        d = self.get(
            "/api/v2/lineas/T01/T01-01/recorrido"
            "?fecha=2026-12-12").get_json()
        sentidos = {s["direccion"]: s for s in d["sentidos"]}
        hacia_jaca = sentidos[1]
        self.assertEqual(
            hacia_jaca["expedicion_en_curso"]["hora_salida"], "20:00")
        self.assertEqual(
            hacia_jaca["expedicion_mostrada"]["estado"], "en_curso")
        self.assertEqual(hacia_jaca["proxima_expedicion"]["fecha"],
                         "2026-12-13")
        self.assertEqual(
            hacia_jaca["proxima_expedicion"]["hora_salida"], "06:25")
        origen = hacia_jaca["paradas"][0]
        self.assertEqual(origen["hora_paso"], "20:00")
        self.assertTrue(origen["ya_paso"])
        # El sentido contrario ya terminó hoy.
        self.assertTrue(sentidos[0]["terminado_hoy"])
        self.assertEqual(sentidos[0]["proxima_expedicion"]["fecha"],
                         "2026-12-13")
        self.assertEqual(
            sentidos[0]["proxima_expedicion"]["hora_salida"], "09:00")

    def test_t14_01_en_curso_a_las_2219(self):
        d = self.get(
            "/api/v2/lineas/T14/T14-01/recorrido?fecha=2026-12-12",
            fija=datetime(2026, 12, 12, 22, 19, tzinfo=ZONA)).get_json()
        sentidos = {s["direccion"]: s for s in d["sentidos"]}
        hacia_tarazona = sentidos[1]
        self.assertEqual(
            hacia_tarazona["expedicion_en_curso"]["hora_salida"],
            "22:15")
        self.assertEqual(
            hacia_tarazona["proxima_expedicion"]["fecha"],
            "2026-12-13")
        self.assertEqual(
            hacia_tarazona["proxima_expedicion"]["hora_salida"],
            "12:30")

    def test_proxima_nunca_anterior_a_ahora(self):
        for codigo, linea in (("T01", "T01-01"), ("T04", "T04-01"),
                              ("T05", "T05-01"), ("T12", "T12-20"),
                              ("T13", "T13-01"), ("T14", "T14-01")):
            d = self.get(
                f"/api/v2/lineas/{codigo}/{linea}/recorrido"
                "?fecha=2026-12-12").get_json()
            for sentido in d["sentidos"]:
                proxima = sentido["proxima_expedicion"]
                if proxima and proxima["fecha"] == "2026-12-12":
                    self.assertGreaterEqual(
                        proxima["hora_salida"], "22:18",
                        f"{linea} dir {sentido['direccion']}")


class Grupo8RecorridoExpedicionTests(_Base):
    def test_expediciones_del_dia_por_sentido(self):
        d = self.get(
            "/api/v2/lineas/T13/T13-01/recorrido"
            "?fecha=2026-12-14").get_json()
        sentidos = {s["direccion"]: s for s in d["sentidos"]}
        horas_ida = [e["hora_salida"]
                     for e in sentidos[0]["expediciones"]]
        self.assertEqual(horas_ida, ["06:30", "09:15", "10:45",
                                     "13:35", "15:00", "18:30",
                                     "20:30"])
        for expedicion in sentidos[0]["expediciones"]:
            self.assertTrue(expedicion["trip_id"])
            self.assertEqual(expedicion["fecha"], "2026-12-14")
            self.assertTrue(expedicion["destino_corto"])
            self.assertIn("dias_circulacion", expedicion)
        # La de las 06:30 es laborable; la de las 10:45, todos los
        # días (laborable + sábado + domingos y festivos).
        por_hora = {e["hora_salida"]: e
                    for e in sentidos[0]["expediciones"]}
        self.assertEqual(
            por_hora["06:30"]["dias_circulacion"]["categorias"],
            ["laborables"])
        self.assertEqual(
            por_hora["10:45"]["dias_circulacion"]["texto"],
            "Todos los días")
        self.assertEqual(d["dias_circulacion"]["texto"],
                         "Todos los días")
        self.assertFalse(d["vigencia_caducada"])
        self.assertEqual(d["vigencia"]["hasta"], "2027-01-03")

    def test_expedicion_elegida_horas_y_sin_paso(self):
        base = self.get(
            "/api/v2/lineas/T13/T13-01/recorrido"
            "?fecha=2026-12-14").get_json()
        ida = {s["direccion"]: s for s in base["sentidos"]}[0]
        elegida = next(e for e in ida["expediciones"]
                       if e["hora_salida"] == "10:45")
        d = self.get(
            "/api/v2/lineas/T13/T13-01/recorrido?fecha=2026-12-14"
            "&expedicion=" + elegida["trip_id"]).get_json()
        self.assertTrue(d["expedicion_elegida"]["circula_en_fecha"])
        ida = {s["direccion"]: s for s in d["sentidos"]}[0]
        self.assertEqual(ida["expedicion_mostrada"]["trip_id"],
                         elegida["trip_id"])
        self.assertEqual(ida["expedicion_mostrada"]["estado"],
                         "elegida")
        con_hora = [p for p in ida["paradas"] if p["hora_paso"]]
        sin_paso = [p for p in ida["paradas"]
                    if p["motivo_sin_hora"]
                    == "no_para_en_esta_expedicion"]
        self.assertEqual(con_hora[0]["hora_paso"], "10:45")
        self.assertTrue(sin_paso)
        for parada in sin_paso:
            self.assertIsNone(parada["hora_paso"])
            self.assertFalse(parada["para_en_expedicion"])

    def test_expedicion_de_otra_fecha_resuelve_hermana(self):
        # trip_id del lunes 14 pedido el martes 15: se muestra la
        # hermana de las 08:00 del martes y se dice.
        lunes = self.get(
            f"/api/v2/paradas/{FRAGA_T04}/horarios"
            "?concesion=T04&fecha=2026-12-14").get_json()
        trip_lunes = next(s["trip_id"] for s in lunes["horarios"]
                          if s["hora"] == "08:00")
        d = self.get(
            "/api/v2/lineas/T04/T04-01/recorrido?fecha=2026-12-15"
            "&expedicion=" + trip_lunes).get_json()
        self.assertTrue(d["expedicion_elegida"]["circula_en_fecha"])
        self.assertTrue(d["expedicion_elegida"]["resuelta_por_hora"])
        self.assertNotEqual(d["expedicion_elegida"]["trip_id"],
                            trip_lunes)
        ida = {s["direccion"]: s for s in d["sentidos"]}[0]
        self.assertEqual(ida["paradas"][0]["hora_paso"], "08:00")

    def test_expedicion_que_no_circula_en_la_fecha(self):
        # La T04-01 del lunes pedida el sábado: no circula, y se dice
        # cuándo es la próxima fecha en que sí.
        lunes = self.get(
            f"/api/v2/paradas/{FRAGA_T04}/horarios"
            "?concesion=T04&fecha=2026-12-14").get_json()
        trip_lunes = next(s["trip_id"] for s in lunes["horarios"]
                          if s["hora"] == "08:00")
        d = self.get(
            "/api/v2/lineas/T04/T04-01/recorrido?fecha=2026-12-12"
            "&expedicion=" + trip_lunes).get_json()
        self.assertFalse(d["expedicion_elegida"]["circula_en_fecha"])
        self.assertEqual(
            d["expedicion_elegida"]["proxima_fecha_circulacion"],
            "2026-12-14")
        ida = {s["direccion"]: s for s in d["sentidos"]}[0]
        self.assertTrue(all(
            p["motivo_sin_hora"]
            == "expedicion_no_circula_en_la_fecha"
            for p in ida["paradas"]))

    def test_expedicion_inexistente_404(self):
        r = self.get(
            "/api/v2/lineas/T04/T04-01/recorrido?fecha=2026-12-14"
            "&expedicion=no-existe")
        self.assertEqual(r.status_code, 404)
        self.assertNotIn("GTFS", r.get_json()["error"])

    def test_dias_lectivo_se_dicen_con_fechas(self):
        # T04-06: la de las 06:30 deja de circular tras el 22-12 y la
        # de las 07:55 empieza el 23-12 (lectivo/no lectivo del PDF).
        # El dataset no trae la etiqueta lectivo: se dice con fechas.
        d = self.get(
            "/api/v2/lineas/T04/T04-06/recorrido"
            "?fecha=2026-12-14").get_json()
        ida = {s["direccion"]: s for s in d["sentidos"]}[0]
        por_hora = {e["hora_salida"]: e for e in ida["expediciones"]}
        texto_0630 = por_hora["06:30"]["dias_circulacion"]["texto"]
        self.assertIn("hasta el 22 de diciembre de 2026", texto_0630)
        self.assertIsNone(
            por_hora["06:30"]["dias_circulacion"]["lectivo"])
        d2 = self.get(
            "/api/v2/lineas/T04/T04-06/recorrido"
            "?fecha=2026-12-23").get_json()
        ida2 = {s["direccion"]: s for s in d2["sentidos"]}[0]
        por_hora2 = {e["hora_salida"]: e for e in ida2["expediciones"]}
        self.assertIn("desde el 23 de diciembre de 2026",
                      por_hora2["07:55"]["dias_circulacion"]["texto"])

    def test_demanda_por_expedicion_en_lista(self):
        # T14-53 jueves 2026-12-17: solo la de las 06:23 es a la
        # demanda; las demás expediciones del sentido no.
        d = self.get(
            "/api/v2/lineas/T14/T14-53/recorrido"
            "?fecha=2026-12-17").get_json()
        ida = {s["direccion"]: s for s in d["sentidos"]}[0]
        por_hora = {e["hora_salida"]: e for e in ida["expediciones"]}
        self.assertTrue(por_hora["06:23"]["a_demanda"])
        self.assertEqual(por_hora["06:23"]["telefono_reserva"],
                         "976 909 147")
        for hora, expedicion in por_hora.items():
            if hora != "06:23":
                self.assertFalse(expedicion["a_demanda"], hora)

    def test_vigencia_caducada_no_se_presenta_como_vigente(self):
        r = self.get(
            "/api/v2/lineas/T13/T13-01/recorrido",
            fija=datetime(2027, 1, 10, 12, 0, tzinfo=ZONA))
        self.assertEqual(r.status_code, 400)
        d = r.get_json()
        self.assertTrue(d["vigencia_caducada"])
        self.assertFalse(d["vigencia"]["vigente"])
        self.assertEqual(d["vigencia"]["hasta"], "2027-01-03")
        self.assertIn("ya no están vigentes", d["error"])
        self.assertNotIn("GTFS", d["error"])

    def test_hora_no_publicada_distinta_de_sin_paso(self):
        # Dataset sintético: la expedición para en B pero el horario
        # no publica su hora; en C no para.
        dataset = {
            "schedule": {
                "routes": {"r1": {"short_name": "TX-01"}},
                "services": {"s1": {
                    "monday": "1", "tuesday": "1", "wednesday": "1",
                    "thursday": "1", "friday": "1", "saturday": "1",
                    "sunday": "1", "start_date": "20261201",
                    "end_date": "20261231"}},
                "exceptions": [],
                "stop_times": [
                    {"route_id": "r1", "trip_id": "t1",
                     "service_id": "s1", "direction_id": 0,
                     "stop_id": "A", "departure_time": "08:00:00"},
                    {"route_id": "r1", "trip_id": "t1",
                     "service_id": "s1", "direction_id": 0,
                     "stop_id": "B", "departure_time": ""},
                ],
            },
            "lookup": {"stops": {"A": "A. Origen", "B": "B. Pueblo",
                                 "C": "C. Pueblo"},
                       "trips": {"t1": {"1": "A", "2": "B"}}},
            "map": {"routes": {}, "stops": {}},
        }
        detalle = v2_mod._detalle_expediciones_linea(
            dataset, "r1", {"short_name": "TX-01"},
            datetime(2026, 12, 14, tzinfo=ZONA).date(),
            datetime(2026, 12, 12, 22, 18, tzinfo=ZONA))
        mostrada = detalle["sentidos"][0]["mostrada_viaje"]
        self.assertEqual(mostrada["horas"], {"A": "08:00"})
        self.assertEqual(mostrada["paradas_sin_hora"], {"B"})
        self.assertNotIn("C", mostrada["orden"])


if __name__ == "__main__":
    unittest.main()
