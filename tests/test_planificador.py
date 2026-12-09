"""Casos de aceptacion del planificador (Fase 4, P5; DESIGN.md §2.5 y §3.4).

Escritos ANTES de programar: el itinerario debe coincidir con los
horarios oficiales de los PDF (T01/T12/T13/T14). Origen/destino reales,
con y sin transbordo, con tramo a la demanda, fecha sin servicio y
origen=destino. Respuesta < 2 s y sin inventar horarios.

Paradas (stop_id reales de los datasets):
  DELICIAS_T13  Zaragoza. Estacion Intermodal (T13, grupo fusionado)
  CALATAYUD_EST Calatayud. Estacion de autobuses (T13)
  TIERMAS       Tiermas (T01-12)
  PURUJOSA      Purujosa (T13-07/08, a la demanda)
  UTRILLAS      Utrillas. C/ San Vicente de Paul (T12-01)

Estilo unittest (lo ejecutan tanto `pytest` como `unittest discover`).
"""
import time
import unittest

from app import app
from app.dominio import planificador as planificador_mod

DELICIAS_T13 = "0b291231-f435-4bf6-8cf5-1ba10cab0e78"
CALATAYUD_EST = "2e9df172-3660-40db-83fa-a03da770073c"
TIERMAS = "corr-t01-tiermas"
PURUJOSA = "95829155-cb7e-463e-b07e-c4fa628accce"
UTRILLAS = "36d884ce-3db7-449a-993f-a692a5f77e87"

MIERCOLES = "2026-12-09"  # miercoles; los PDF y el GTFS cubren este dia
JUEVES = "2026-12-10"  # jueves; mismo servicio LMXJV que el miercoles


def _planificar(client, origen, destino, fecha=MIERCOLES, hora="07:00",
                criterios=None):
    cuerpo = {"origen": origen, "destino": destino,
              "fecha": fecha, "hora": hora}
    if criterios is not None:
        cuerpo["criterios"] = criterios
    return client.post("/api/v2/rutas/planificar", json=cuerpo)


def _planificar_sin_hora(client, origen, destino, fecha=JUEVES,
                         criterios=None):
    """POST sin "hora": todo el día (desde ahora si la fecha es hoy)."""
    cuerpo = {"origen": origen, "destino": destino, "fecha": fecha}
    if criterios is not None:
        cuerpo["criterios"] = criterios
    return client.post("/api/v2/rutas/planificar", json=cuerpo)


class PlanificadorDirectoTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_zaragoza_calatayud_22h_del_pdf(self):
        # PDF T13: Zaragoza -> Calatayud 22:00 (LMXJV) llega 23:30.
        r = _planificar(self.client,
                        {"stop_id": DELICIAS_T13, "concesion": "T13"},
                        {"stop_id": CALATAYUD_EST, "concesion": "T13"},
                        hora="21:00")
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertTrue(d["opciones"])
        opcion = d["opciones"][0]
        self.assertEqual(opcion["salida"], "22:00")
        self.assertEqual(opcion["llegada"], "23:30")
        self.assertEqual(opcion["duracion_min"], 90)
        self.assertEqual(opcion["transbordos"], 0)
        self.assertEqual(len(opcion["tramos"]), 1)
        tramo = opcion["tramos"][0]
        self.assertEqual(tramo["tipo"], "bus")
        self.assertEqual(tramo["linea"], "T13-01")
        self.assertEqual(tramo["desde"]["stop_id"], DELICIAS_T13)
        self.assertEqual(tramo["hasta"]["stop_id"], CALATAYUD_EST)
        self.assertFalse(tramo["a_demanda"])

    def test_zaragoza_calatayud_0705(self):
        # PDF T13: Zaragoza 07:05 -> Calatayud 08:15 (T13-01).
        r = _planificar(self.client,
                        {"stop_id": DELICIAS_T13, "concesion": "T13"},
                        {"stop_id": CALATAYUD_EST, "concesion": "T13"},
                        hora="06:30")
        d = r.get_json()
        opcion = d["opciones"][0]
        self.assertEqual(opcion["salida"], "07:05")
        self.assertEqual(opcion["llegada"], "08:15")
        self.assertEqual(opcion["tramos"][0]["linea"], "T13-01")

    def test_utrillas_zaragoza_directo_t12(self):
        # PDF T12: Utrillas 06:45 -> Zaragoza Delicias 08:55 (T12-01).
        r = _planificar(self.client,
                        {"stop_id": UTRILLAS, "concesion": "T12"},
                        {"stop_id": DELICIAS_T13, "concesion": "T13"},
                        hora="06:00")
        d = r.get_json()
        opcion = d["opciones"][0]
        self.assertEqual(opcion["salida"], "06:45")
        self.assertEqual(opcion["llegada"], "08:55")
        self.assertEqual(opcion["transbordos"], 0)
        self.assertEqual(opcion["tramos"][0]["linea"], "T12-01")

    def test_varias_opciones_ordenadas_por_llegada(self):
        r = _planificar(self.client,
                        {"stop_id": DELICIAS_T13, "concesion": "T13"},
                        {"stop_id": CALATAYUD_EST, "concesion": "T13"},
                        hora="06:00")
        d = r.get_json()
        self.assertGreaterEqual(len(d["opciones"]), 2)
        llegadas = [o["llegada"] for o in d["opciones"]]
        self.assertEqual(llegadas, sorted(llegadas))
        self.assertEqual(d["opciones"][0]["salida"], "07:05")


class PlanificadorTransbordoTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_tiermas_zaragoza_con_transbordo_en_jaca(self):
        # PDF T01: Tiermas 07:20 (T01-12) -> Jaca 08:47; Jaca 09:00
        # (T01-01) -> Zaragoza Delicias 11:30. Un transbordo.
        # Fase 6: la parada T01 de Delicias esta fusionada con la de la
        # T13 (misma parada fisica), asi que ya no hay tramo a pie final:
        # la llegada es a las 11:30, no a las 11:31.
        r = _planificar(self.client,
                        {"stop_id": TIERMAS, "concesion": "T01"},
                        {"stop_id": DELICIAS_T13, "concesion": "T13"},
                        hora="07:00")
        d = r.get_json()
        self.assertTrue(d["opciones"])
        opcion = d["opciones"][0]
        self.assertEqual(opcion["salida"], "07:20")
        self.assertEqual(opcion["llegada"], "11:30")
        self.assertEqual(opcion["transbordos"], 1)
        buses = [t for t in opcion["tramos"] if t["tipo"] == "bus"]
        self.assertEqual([t["linea"] for t in buses], ["T01-12", "T01-01"])
        self.assertEqual(buses[0]["hasta"]["name"],
                         "Jaca. Estación de autobuses.")
        self.assertEqual(buses[1]["desde"]["name"],
                         "Jaca. Estación de autobuses.")
        # Sin tramo a pie: el bus deja en la misma Delicias fusionada.
        self.assertEqual(
            [t["tipo"] for t in opcion["tramos"]], ["bus", "bus"])

    def test_max_transbordos_cero_no_encuentra_ruta(self):
        r = _planificar(self.client,
                        {"stop_id": TIERMAS, "concesion": "T01"},
                        {"stop_id": DELICIAS_T13, "concesion": "T13"},
                        hora="07:00", criterios={"max_transbordos": 0})
        d = r.get_json()
        self.assertEqual(d["opciones"], [])
        self.assertIn("motivo", d)
        self.assertTrue(d["motivo"])


class PlanificadorDemandaTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_zaragoza_purujosa_tramo_a_la_demanda(self):
        # PDF T13: Zaragoza 13:45 (T13-07) -> Purujosa 15:43; el tramo
        # Tierga-Trasobares-Calcena-Purujosa es a la demanda (976 21 93 20).
        r = _planificar(self.client,
                        {"stop_id": DELICIAS_T13, "concesion": "T13"},
                        {"stop_id": PURUJOSA, "concesion": "T13"},
                        hora="13:00")
        d = r.get_json()
        opcion = d["opciones"][0]
        self.assertEqual(opcion["salida"], "13:45")
        self.assertEqual(opcion["llegada"], "15:43")
        tramo = opcion["tramos"][0]
        self.assertEqual(tramo["linea"], "T13-07")
        self.assertTrue(tramo["a_demanda"])
        self.assertEqual(tramo["telefono"], "976 21 93 20")
        self.assertIn("Purujosa", tramo["paradas"])
        self.assertTrue(any("Tierga" in p for p in tramo["paradas"]))

    def test_evitar_a_demanda_no_ofrece_la_ruta(self):
        r = _planificar(self.client,
                        {"stop_id": DELICIAS_T13, "concesion": "T13"},
                        {"stop_id": PURUJOSA, "concesion": "T13"},
                        hora="13:00",
                        criterios={"evitar_a_demanda": True})
        d = r.get_json()
        self.assertEqual(d["opciones"], [])
        self.assertIn("demanda", d["motivo"].lower())


class PlanificadorSinRutaTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_sin_salidas_despues_de_la_hora(self):
        # Miercoles 23:30: la ultima Zaragoza -> Calatayud salio a las 22:00.
        r = _planificar(self.client,
                        {"stop_id": DELICIAS_T13, "concesion": "T13"},
                        {"stop_id": CALATAYUD_EST, "concesion": "T13"},
                        hora="23:30")
        d = r.get_json()
        self.assertEqual(d["opciones"], [])
        self.assertTrue(d["motivo"])
        self.assertTrue(d.get("sugerencia"))

    def test_fecha_sin_servicio_fuera_de_vigencia(self):
        # 2027-01-10: fuera de la vigencia GTFS (hasta 2027-01-03).
        r = _planificar(self.client,
                        {"stop_id": DELICIAS_T13, "concesion": "T13"},
                        {"stop_id": CALATAYUD_EST, "concesion": "T13"},
                        fecha="2027-01-10", hora="07:00")
        d = r.get_json()
        self.assertEqual(d["opciones"], [])
        self.assertIn("servicio", d["motivo"].lower())

    def test_origen_igual_destino_es_a_pie(self):
        r = _planificar(self.client,
                        {"stop_id": DELICIAS_T13, "concesion": "T13"},
                        {"stop_id": DELICIAS_T13, "concesion": "T13"},
                        hora="07:00")
        d = r.get_json()
        self.assertEqual(len(d["opciones"]), 1)
        opcion = d["opciones"][0]
        self.assertEqual(opcion["duracion_min"], 0)
        self.assertEqual(opcion["transbordos"], 0)
        self.assertEqual(opcion["tramos"][0]["tipo"], "a_pie")


class PlanificadorCoordenadasTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_origen_por_coordenadas_cerca_de_delicias(self):
        # Unos 10 m de Delicias: el primer tramo es a pie hasta la parada.
        r = _planificar(self.client,
                        {"lat": 41.6596, "lon": -0.9107},
                        {"stop_id": CALATAYUD_EST, "concesion": "T13"},
                        hora="21:00")
        d = r.get_json()
        self.assertTrue(d["opciones"])
        opcion = d["opciones"][0]
        self.assertEqual(opcion["tramos"][0]["tipo"], "a_pie")
        self.assertEqual(opcion["tramos"][0]["hasta"]["stop_id"],
                         DELICIAS_T13)
        self.assertLessEqual(opcion["tramos"][0]["distancia_m"], 400)
        # Se sale a pie a las 21:00 y se espera el bus de las 22:00.
        self.assertEqual(opcion["salida"], "21:00")
        self.assertEqual(opcion["tramos"][1]["desde"]["hora"], "22:00")
        self.assertEqual(opcion["llegada"], "23:30")

    def test_origen_por_coordenadas_sin_parada_cerca(self):
        # En medio del mar: no hay parada a menos de 400 m.
        r = _planificar(self.client,
                        {"lat": 41.0, "lon": -1.0},
                        {"stop_id": CALATAYUD_EST, "concesion": "T13"},
                        hora="07:00")
        self.assertEqual(r.status_code, 404)
        self.assertIn("parada", r.get_json()["error"].lower())


class PlanificadorValidacionTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_falta_destino_400(self):
        r = self.client.post("/api/v2/rutas/planificar", json={
            "origen": {"stop_id": DELICIAS_T13}, "fecha": MIERCOLES,
            "hora": "07:00"})
        self.assertEqual(r.status_code, 400)

    def test_parada_desconocida_404(self):
        r = _planificar(self.client,
                        {"stop_id": "no-existe"},
                        {"stop_id": CALATAYUD_EST, "concesion": "T13"})
        self.assertEqual(r.status_code, 404)

    def test_fecha_invalida_400(self):
        r = _planificar(self.client,
                        {"stop_id": DELICIAS_T13, "concesion": "T13"},
                        {"stop_id": CALATAYUD_EST, "concesion": "T13"},
                        fecha="09-12-2026")
        self.assertEqual(r.status_code, 400)

    def test_hora_invalida_400(self):
        r = _planificar(self.client,
                        {"stop_id": DELICIAS_T13, "concesion": "T13"},
                        {"stop_id": CALATAYUD_EST, "concesion": "T13"},
                        hora="25:00")
        self.assertEqual(r.status_code, 400)

    def test_max_transbordos_fuera_de_rango_400(self):
        r = _planificar(self.client,
                        {"stop_id": DELICIAS_T13, "concesion": "T13"},
                        {"stop_id": CALATAYUD_EST, "concesion": "T13"},
                        criterios={"max_transbordos": 5})
        self.assertEqual(r.status_code, 400)


class PlanificadorRendimientoTests(unittest.TestCase):
    def test_respuesta_menor_de_2_segundos(self):
        client = app.test_client()
        inicio = time.monotonic()
        r = _planificar(client,
                        {"stop_id": TIERMAS, "concesion": "T01"},
                        {"stop_id": DELICIAS_T13, "concesion": "T13"},
                        hora="07:00")
        duracion = time.monotonic() - inicio
        self.assertEqual(r.status_code, 200)
        self.assertLess(duracion, 2.0, f"Tardo {duracion:.2f} s")

    def test_sin_hora_todo_el_dia_jueves(self):
        # Sin "hora" y fecha futura: todas las salidas del día, no
        # solo las 3 primeras (petición de Daniel, 2026-12-09).
        r = _planificar_sin_hora(
            app.test_client(),
            {"stop_id": DELICIAS_T13, "concesion": "T13"},
            {"stop_id": CALATAYUD_EST, "concesion": "T13"},
            fecha=JUEVES)
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertTrue(d["todo_el_dia"])
        self.assertEqual(d["hora"], "00:00")
        salidas = [o["salida"] for o in d["opciones"]]
        self.assertGreater(len(salidas), 3)
        self.assertEqual(salidas[0], "07:05")
        self.assertEqual(salidas[-1], "22:00")
        self.assertEqual(salidas, sorted(salidas))
        self.assertTrue(all(o["transbordos"] == 0 for o in d["opciones"]))

    def test_todo_el_dia_desde_hora_dada(self):
        # Todo el día con hora: solo desde esa hora, pero todas.
        from datetime import date
        resultado = planificador_mod.planificar(
            {"stop_id": DELICIAS_T13, "concesion": "T13"},
            {"stop_id": CALATAYUD_EST, "concesion": "T13"},
            date(2026, 12, 10), "21:00", todo_el_dia=True)
        salidas = [o["salida"] for o in resultado["opciones"]]
        self.assertEqual(salidas, ["22:00"])

    def test_con_hora_sigue_max_3_opciones(self):
        # Con "hora" el comportamiento no cambia: 3 opciones máximo.
        r = _planificar(
            app.test_client(),
            {"stop_id": DELICIAS_T13, "concesion": "T13"},
            {"stop_id": CALATAYUD_EST, "concesion": "T13"},
            fecha=JUEVES, hora="07:00")
        d = r.get_json()
        self.assertFalse(d["todo_el_dia"])
        self.assertEqual(len(d["opciones"]), 3)
        self.assertEqual([o["salida"] for o in d["opciones"]],
                         ["07:05", "09:00", "11:00"])

    def test_sin_hora_hoy_solo_desde_ahora(self):
        # Sin "hora" y fecha de hoy: desde la hora actual, nunca
        # salidas que ya pasaron (válido a cualquier hora del día:
        # de noche la lista queda vacía, pero nunca con horas
        # pasadas).
        from datetime import datetime
        from app import config as config_app
        ahora = datetime.now(config_app.ZONA_HORARIA)
        r = _planificar_sin_hora(
            app.test_client(),
            {"stop_id": DELICIAS_T13, "concesion": "T13"},
            {"stop_id": CALATAYUD_EST, "concesion": "T13"},
            fecha=ahora.date().isoformat())
        d = r.get_json()
        self.assertTrue(d["todo_el_dia"])
        self.assertEqual(d["hora"], ahora.strftime("%H:%M"))
        self.assertTrue(all(o["salida"] >= ahora.strftime("%H:%M")
                            for o in d["opciones"]))


class PlanificadorTiempoRealTests(unittest.TestCase):
    """El ajuste RT (solo T05) es una funcion pura y testeable."""

    def test_retraso_en_t05_ajusta_horas_sin_inventar(self):
        # Un retraso de +10 min en el viaje: la salida y la llegada se
        # desplazan 10 min; sin estimacion, las horas quedan programadas.
        tramo = {"tipo": "bus", "concesion": "T05",
                 "trip_id": "viaje-t05", "linea": "T05-01",
                 "desde": {"hora": "07:30"}, "hasta": {"hora": "09:00"}}
        ajustado = planificador_mod.aplicar_tiempo_real_a_tramo(
            tramo, {"viaje-t05": 600})
        self.assertEqual(ajustado["desde"]["hora"], "07:40")
        self.assertEqual(ajustado["hasta"]["hora"], "09:10")
        self.assertTrue(ajustado["tiempo_real"])
        self.assertEqual(ajustado["retraso_segundos"], 600)
        sin_ajuste = planificador_mod.aplicar_tiempo_real_a_tramo(
            tramo, {})
        self.assertEqual(sin_ajuste["desde"]["hora"], "07:30")
        self.assertFalse(sin_ajuste["tiempo_real"])


if __name__ == "__main__":
    unittest.main()
