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
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from scripts.extender_calendario_pdf import FESTIVOS as FESTIVOS_PDF

from app import app
from app.dominio import planificador as planificador_mod

DELICIAS_T13 = "0b291231-f435-4bf6-8cf5-1ba10cab0e78"
CALATAYUD_EST = "2e9df172-3660-40db-83fa-a03da770073c"
TIERMAS = "corr-t01-tiermas"
PURUJOSA = "95829155-cb7e-463e-b07e-c4fa628accce"
UTRILLAS = "36d884ce-3db7-449a-993f-a692a5f77e87"


def _proximo_dia_semana(dia_semana):
    """Próximo día con ese día de semana (0=lunes), estrictamente
    futuro. Las fechas fijas 2026-12-09/10 caducan y el planificador
    ya no acepta fechas pasadas (M13: 400); el servicio LMXJV es el
    mismo todos los miércoles y jueves dentro de la vigencia, así
    que las expectativas (22:00 -> 23:30, 07:05 -> 08:15, ...) no
    cambian. Hoy se toma en Madrid (la app usa Europe/Madrid, no la
    zona del sistema)."""
    hoy = datetime.now(ZoneInfo("Europe/Madrid")).date()
    d = hoy + timedelta(days=1)
    # Los casos de horario ordinario no deben caer en un festivo
    # autonómico: el 06/01/2027 es miércoles, pero usa expediciones DF.
    while d.weekday() != dia_semana or d in FESTIVOS_PDF:
        d += timedelta(days=1)
    return d.isoformat()


MIERCOLES = _proximo_dia_semana(2)  # siguiente miércoles ordinario
JUEVES = _proximo_dia_semana(3)  # siguiente jueves ordinario
MARTES = _proximo_dia_semana(1)  # siguiente martes ordinario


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
                         "Jaca. Estación de autobuses")
        self.assertEqual(buses[1]["desde"]["name"],
                         "Jaca. Estación de autobuses")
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

    def test_t14_53_solo_0623_a_la_demanda(self):
        # T14-53 (martes ordinario): Añón -> Tarazona 06:23 a la
        # demanda (976 909 147) y 07:45 normal, por las mismas
        # paradas. Solo la opción de las 06:23 lleva a_demanda con
        # teléfono y nota; la de las 07:45 no.
        anon = {"stop_id": "06916c57-cc6b-49c3-8e77-007d2a38674c",
                "concesion": "T14"}
        tarazona = {"stop_id": "ec38688e-1814-4323-a1d9-1063e734143e",
                    "concesion": "T14"}
        r = _planificar_sin_hora(self.client, anon, tarazona,
                                 fecha=MARTES)
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        por_salida = {op["salida"]: op for op in d["opciones"]}
        self.assertEqual(set(por_salida), {"06:23", "07:45"})
        seis = por_salida["06:23"]
        self.assertEqual(seis["llegada"], "06:58")
        self.assertTrue(seis["a_demanda"])
        tramo = seis["tramos"][0]
        self.assertEqual(tramo["linea"], "T14-53")
        self.assertTrue(tramo["a_demanda"])
        self.assertEqual(tramo["telefono"], "976 909 147")
        self.assertIn("6:23", tramo["nota"])
        siete = por_salida["07:45"]
        self.assertEqual(siete["llegada"], "08:20")
        self.assertFalse(siete["a_demanda"])
        self.assertFalse(siete["tramos"][0]["a_demanda"])
        self.assertEqual(siete["tramos"][0]["telefono"], "")
        self.assertEqual(siete["tramos"][0]["nota"], "")

    def test_t14_53_evitar_a_demanda_quita_solo_0623(self):
        # Con evitar_a_demanda, la 06:23 desaparece y la 07:45 queda.
        anon = {"stop_id": "06916c57-cc6b-49c3-8e77-007d2a38674c",
                "concesion": "T14"}
        tarazona = {"stop_id": "ec38688e-1814-4323-a1d9-1063e734143e",
                    "concesion": "T14"}
        r = _planificar_sin_hora(
            self.client, anon, tarazona, fecha=MARTES,
            criterios={"evitar_a_demanda": True})
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertEqual(
            [op["salida"] for op in d["opciones"]], ["07:45"])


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
        # 2027-07-10: fuera de la vigencia extendida por reglas PDF (hasta 2027-06-18).
        r = _planificar(self.client,
                        {"stop_id": DELICIAS_T13, "concesion": "T13"},
                        {"stop_id": CALATAYUD_EST, "concesion": "T13"},
                        fecha="2027-07-10", hora="07:00")
        d = r.get_json()
        self.assertEqual(d["opciones"], [])
        self.assertIn("servicio", d["motivo"].lower())

    def test_origen_igual_destino_sin_opciones(self):
        # Misma parada (diciembre 2026): ya no se ofrece el trayecto
        # absurdo «a pie, 0 min»; no hay opciones y el motivo lo dice.
        r = _planificar(self.client,
                        {"stop_id": DELICIAS_T13, "concesion": "T13"},
                        {"stop_id": DELICIAS_T13, "concesion": "T13"},
                        hora="07:00")
        d = r.get_json()
        self.assertEqual(d["opciones"], [])
        self.assertEqual(d["motivo"],
                         "El origen y el destino son la misma parada.")
        self.assertTrue(d.get("sugerencia"))

    def test_misma_parada_fusionada_alagon_sin_opciones(self):
        # Alagón. Marquesina Esq. C/ Mayor con C/ Fernando el
        # Católico. está registrada en T13 y en T14 a 7 m (diciembre
        # 2026): el planificador la fusionaba en listas y buscador
        # pero planeaba «18:24 → 18:24 · A pie · 7 m · 0 min» de un
        # registro al otro. Con la fusión física, misma parada.
        r = _planificar(
            self.client,
            {"stop_id": "a053b47a-6f69-474d-ad7c-cc02b838c788",
             "concesion": "T13"},
            {"stop_id": "530c250e-cfbd-49a9-a2f9-4b631527cdbb",
             "concesion": "T14"},
            hora="18:00")
        d = r.get_json()
        self.assertEqual(d["opciones"], [])
        self.assertEqual(d["motivo"],
                         "El origen y el destino son la misma parada.")

    def test_misma_parada_fusionada_huesca_sin_opciones(self):
        # Huesca. Estación de autobuses está registrada en T01
        # (42.1333632, -0.4102138, «autobuses» en minúscula) y en
        # T04 (42.1337222, -0.4096834, «Autobuses» en mayúscula,
        # nombre del PDF): 59 m y solo difiere la mayúscula, así
        # que la clave física antigua (nombre exacto + coordenadas
        # a 4 decimales, ~11 m) no las fusionaba y el planificador
        # ofrecía «A pie · 59 m · 1 min» de un registro al otro.
        # Con nombre normalizado y fusión a <=100 m, misma parada.
        r = _planificar(
            self.client,
            {"stop_id": "b752ad5b-ef42-4fb4-a40a-06b750975e7c",
             "concesion": "T01"},
            {"stop_id": "daaf50c8-4c5c-4667-955d-9f0fe0e26ade",
             "concesion": "T04"},
            hora="07:00")
        d = r.get_json()
        self.assertEqual(d["opciones"], [])
        self.assertEqual(d["motivo"],
                         "El origen y el destino son la misma parada.")

    def test_huesca_estacion_un_solo_nodo_y_pbus_separado(self):
        # Ambos stop_id resuelven al mismo nodo; la parada nueva
        # «Huesca. P. Bus / frente estación de autobuses» (mismas
        # coordenadas que la T04, solo T04-25) tiene otro nombre y
        # sigue siendo otro nodo.
        nodos = planificador_mod.obtener_nodos()["id_a_nodo"]
        self.assertEqual(
            nodos["b752ad5b-ef42-4fb4-a40a-06b750975e7c"],
            nodos["daaf50c8-4c5c-4667-955d-9f0fe0e26ade"])
        self.assertNotEqual(
            nodos["corr-t04-huesca-p-bus"],
            nodos["b752ad5b-ef42-4fb4-a40a-06b750975e7c"])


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
        # El paseo (3 m) se temporiza para llegar al bus de las
        # 22:00: se sale a las 21:59, no a las 21:00 (el planificador
        # no hace esperar en la parada). El bus sale a las 22:00 y
        # llega a Calatayud a las 23:30.
        self.assertEqual(opcion["salida"], "21:59")
        self.assertEqual(opcion["tramos"][0]["desde"]["hora"], "21:59")
        self.assertEqual(opcion["tramos"][1]["desde"]["hora"], "22:00")
        self.assertEqual(opcion["llegada"], "23:30")

    def test_origen_por_coordenadas_sin_parada_cerca(self):
        # Lejos de la red: no hay parada planificable a menos de 5 km.
        r = _planificar(self.client,
                        {"lat": 39.9, "lon": -2.1},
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
    """El ajuste RT es una funcion pura y testeable."""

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


HUESCA = "b752ad5b-ef42-4fb4-a40a-06b750975e7c"  # Huesca. Estación (T01)
JACA = "d7f6aa60-c895-432f-b7fa-0af08e502c47"  # Jaca. Estación (T01)
PRADILLA = "corr-t14-pradilla-costa"  # Pradilla de Ebro (T14-05)
DELICIAS_T01 = "77159a86-d1bd-4527-9c6b-272795da770b"  # Delicias (T01)
JUEVES_FIJO = date(2026, 12, 10)  # jueves LMXJV; fechas fijas a nivel
# de dominio (sin pasar por la API, que rechaza fechas pasadas).


def _planificar_dominio(origen, destino, fecha, hora=None, criterios=None,
                        todo_el_dia=False):
    return planificador_mod.planificar(
        origen, destino, fecha, hora, criterios, todo_el_dia=todo_el_dia)


class PlanificadorTodoElDiaTests(unittest.TestCase):
    """I2: todo el día enumera por primera salida, no por llegada."""

    def test_todo_el_dia_delicias_huesca_todas_las_salidas(self):
        # 26 salidas directas Delicias -> Huesca el jueves 2026-12-10
        # (GTFS + correcciones). Antes salían 22: el bucle avanzaba
        # por llegada más temprana y perdía las salidas anteriores
        # que llegan después (T01-06 06:35, 10:00 y 16:05, y la
        # T01-02 14:30). La tarea hablaba de 25; el dato trae 26.
        d = _planificar_dominio(
            {"stop_id": DELICIAS_T13}, {"stop_id": HUESCA},
            JUEVES_FIJO, todo_el_dia=True)
        self.assertEqual(d["todo_el_dia"], True)
        pares = {(o["salida"], o["llegada"]) for o in d["opciones"]}
        esperados = {
            ("06:00", "07:14"), ("06:35", "08:30"), ("07:00", "08:10"),
            ("08:00", "09:14"), ("09:00", "10:14"), ("09:30", "10:40"),
            ("10:00", "11:55"), ("10:30", "11:40"), ("11:30", "12:44"),
            ("12:30", "13:40"), ("13:30", "14:44"), ("14:30", "16:18"),
            ("14:50", "15:59"), ("15:30", "16:40"), ("16:05", "18:08"),
            ("16:30", "17:44"), ("17:00", "18:10"), ("17:30", "18:40"),
            ("18:00", "19:14"), ("18:40", "19:54"), ("18:45", "19:54"),
            ("19:30", "20:44"), ("20:00", "21:10"), ("20:35", "22:30"),
            ("21:35", "23:30"), ("22:35", "00:30"),
        }
        self.assertEqual(len(esperados), 26)
        self.assertTrue(esperados <= pares, pares ^ esperados)
        self.assertGreaterEqual(len(d["opciones"]), 26)
        # Las 3 que faltaban, con sus horas y líneas exactas.
        por_salida = {o["salida"]: o for o in d["opciones"]}
        for salida, llegada, linea in (
                ("06:35", "08:30", "T01-06"),
                ("10:00", "11:55", "T01-06"),
                ("16:05", "18:08", "T01-06"),
                ("14:30", "16:18", "T01-02")):
            opcion = por_salida[salida]
            self.assertEqual(opcion["llegada"], llegada)
            self.assertEqual(opcion["tramos"][0]["linea"], linea)
            self.assertEqual(opcion["transbordos"], 0)

    def test_llegada_dia_siguiente_marcada(self):
        # M9: la última Delicias -> Huesca llega a las 00:30 del día
        # siguiente y debe llevar la marca; las del mismo día no.
        d = _planificar_dominio(
            {"stop_id": DELICIAS_T13}, {"stop_id": HUESCA},
            JUEVES_FIJO, todo_el_dia=True)
        por_salida = {o["salida"]: o for o in d["opciones"]}
        self.assertTrue(por_salida["22:35"]["llegada_dia_siguiente"])
        self.assertEqual(por_salida["22:35"]["llegada"], "00:30")
        self.assertFalse(por_salida["07:00"]["llegada_dia_siguiente"])
        self.assertFalse(por_salida["06:00"]["llegada_dia_siguiente"])


class PlanificadorTransbordosParetoTests(unittest.TestCase):
    """I3: etiquetas Pareto y primera subida tras un tramo a pie."""

    def test_delicias_t01_max_cero_da_directas(self):
        # (a) La primera subida tras el paseo Delicias T01 -> T13
        # (0 m) contaba como transbordo: con el stop_id T01 y max 0
        # no salía nada; con el T13 salían 3 directas. Ahora igual.
        for origen in (DELICIAS_T01, DELICIAS_T13):
            d = _planificar_dominio(
                {"stop_id": origen}, {"stop_id": CALATAYUD_EST},
                JUEVES_FIJO, "07:00", {"max_transbordos": 0})
            self.assertEqual([o["salida"] for o in d["opciones"]],
                             ["07:05", "09:00", "11:00"])
            self.assertTrue(all(o["transbordos"] == 0
                                for o in d["opciones"]))

    def test_tiermas_jaca_directa_aparece(self):
        # (b) La directa Tiermas 07:20 -> Jaca 08:47 (0 transbordos)
        # se descartaba por una llegada 2 min antes con 1 transbordo
        # (07:20 -> 08:45 vía T01-31). Ahora aparecen las dos.
        d = _planificar_dominio(
            {"stop_id": TIERMAS}, {"stop_id": JACA},
            JUEVES_FIJO, "07:00")
        directas = [o for o in d["opciones"]
                    if o["salida"] == "07:20"
                    and o["llegada"] == "08:47"
                    and o["transbordos"] == 0]
        self.assertEqual(len(directas), 1)
        buses = [t for t in directas[0]["tramos"] if t["tipo"] == "bus"]
        self.assertEqual([t["linea"] for t in buses], ["T01-12"])

    def test_tiermas_delicias_max_uno(self):
        # (b) Tiermas -> Delicias con max 1 daba 0 opciones aunque la
        # ruta real tiene 1 transbordo (Jaca 09:00 -> 11:30).
        d = _planificar_dominio(
            {"stop_id": TIERMAS}, {"stop_id": DELICIAS_T13},
            JUEVES_FIJO, "07:00", {"max_transbordos": 1})
        self.assertTrue(d["opciones"])
        opcion = d["opciones"][0]
        self.assertEqual(opcion["salida"], "07:20")
        self.assertEqual(opcion["llegada"], "11:30")
        self.assertEqual(opcion["transbordos"], 1)
        buses = [t for t in opcion["tramos"] if t["tipo"] == "bus"]
        self.assertEqual([t["linea"] for t in buses], ["T01-12", "T01-01"])


class PlanificadorMotivosTests(unittest.TestCase):
    """M1 y M13 (dominio): motivos que distinguen la causa."""

    def test_sin_salidas_hoy_despues_de_la_hora(self):
        # M1 (1): el día sí tiene servicio (8 salidas Delicias ->
        # Calatayud) pero a las 23:30 ya no queda ninguna.
        d = _planificar_dominio(
            {"stop_id": DELICIAS_T13}, {"stop_id": CALATAYUD_EST},
            date(2026, 12, 9), "23:30")
        self.assertEqual(d["opciones"], [])
        self.assertIn("Ya no quedan salidas", d["motivo"])
        self.assertTrue(d.get("sugerencia"))
        # También aquí se sugiere la próxima fecha con servicio
        # (el día siguiente), con botón en la web.
        self.assertEqual(d.get("proxima_fecha_disponible"), "2026-12-10")

    def test_sabado_sin_servicio_proxima_lunes(self):
        # M1 (2): el sábado 2026-12-12 no hay ningún servicio
        # Delicias -> Purujosa. La próxima fecha con servicio es el
        # lunes 2026-12-14 (13:45 -> 15:43): el domingo 13 la T13-07
        # circula en sentido contrario, Purujosa -> Zaragoza
        # (17:45 -> 19:44), así que no vale como próxima.
        d = _planificar_dominio(
            {"stop_id": DELICIAS_T13}, {"stop_id": PURUJOSA},
            date(2026, 12, 12), "07:00")
        self.assertEqual(d["opciones"], [])
        self.assertIn("No hay servicio", d["motivo"])
        self.assertEqual(d.get("proxima_fecha_disponible"), "2026-12-14")

    def test_max_cero_motivo_criterios_no_servicio(self):
        # Sin ruta por los criterios (max 0) no es "sin servicio":
        # ese día sí hay servicio, con transbordo.
        d = _planificar_dominio(
            {"stop_id": TIERMAS}, {"stop_id": DELICIAS_T13},
            JUEVES_FIJO, "07:00", {"max_transbordos": 0})
        self.assertEqual(d["opciones"], [])
        self.assertIn("criterios", d["motivo"].lower())
        self.assertNotIn("no hay servicio", d["motivo"].lower())

    def test_criterios_sugiere_proxima_fecha_con_ruta_directa(self):
        # Caso de Daniel (2026-12-13): Trasobares -> Illueca el
        # lunes 2026-12-14 con 0 transbordos no hay ruta directa
        # (sí con transbordo, 07:42 -> 11:22), pero el jueves
        # 2026-12-17 sí la hay directa (07:39 -> 07:57). Antes la
        # rama «criterios» nunca buscaba la próxima fecha y solo
        # decía «prueba con más transbordos».
        d = _planificar_dominio(
            {"stop_id": "489f4158-5e15-4fd4-8b93-bc321e520c87"},
            {"stop_id": "a8dad8c8-94dd-414a-8c19-eb66737ec91e"},
            date(2026, 12, 14), None, {"max_transbordos": 0},
            todo_el_dia=True)
        self.assertEqual(d["opciones"], [])
        self.assertIn("criterios", d["motivo"].lower())
        self.assertEqual(d.get("proxima_fecha_disponible"), "2026-12-17")
        self.assertIn("2026-12-17", d["sugerencia"])

    def test_fecha_antes_de_vigencia_cita_inicio(self):
        # M13 (dominio): 2026-12-01 es anterior al inicio de la
        # vigencia (2026-12-03): el motivo cita el inicio, nunca el
        # fin, y la próxima fecha con servicio es el 2026-12-03.
        d = _planificar_dominio(
            {"stop_id": DELICIAS_T13}, {"stop_id": CALATAYUD_EST},
            date(2026, 12, 1), "07:00")
        self.assertEqual(d["opciones"], [])
        self.assertIn("empieza el 2026-12-03", d["motivo"])
        self.assertNotIn("termina", d["motivo"])
        self.assertEqual(d.get("proxima_fecha_disponible"), "2026-12-03")

    def test_fecha_despues_de_vigencia_cita_fin(self):
        # M13 (dominio): 2027-07-10 es posterior al fin de la
        # vigencia (2027-06-18): el motivo cita el fin.
        d = _planificar_dominio(
            {"stop_id": DELICIAS_T13}, {"stop_id": CALATAYUD_EST},
            date(2027, 7, 10), "07:00")
        self.assertEqual(d["opciones"], [])
        self.assertIn("termina el 2027-06-18", d["motivo"])
        self.assertNotIn("empieza", d["motivo"])
        self.assertIsNone(d.get("proxima_fecha_disponible"))


class PlanificadorOrdenTests(unittest.TestCase):
    """M10: entre llegadas iguales, la de menor duración primero."""

    def test_misma_llegada_menor_duracion_primero(self):
        # Calatayud -> Pradilla 2026-12-10 07:00: 3 opciones llegan
        # a las 13:53; antes salía primero la de 323 min.
        d = _planificar_dominio(
            {"stop_id": CALATAYUD_EST}, {"stop_id": PRADILLA},
            JUEVES_FIJO, "07:00")
        self.assertEqual(len(d["opciones"]), 3)
        self.assertTrue(all(o["llegada"] == "13:53"
                            for o in d["opciones"]))
        self.assertEqual([o["duracion_min"] for o in d["opciones"]],
                         [188, 278, 323])
        self.assertEqual([o["salida"] for o in d["opciones"]],
                         ["10:45", "09:15", "08:30"])

    def test_tiempo_real_conserva_llegada_dia_siguiente(self):
        # M9 en el ajuste RT: la marca sobrevive al ajuste.
        opcion = {"salida": "22:35", "llegada": "00:30",
                  "duracion_min": 115, "transbordos": 0,
                  "tiempo_real": False, "a_demanda": False,
                  "tramos": [{"tipo": "bus", "concesion": "T05",
                              "trip_id": "t1", "linea": "T05-01",
                              "desde": {"hora": "22:35"},
                              "hasta": {"hora": "00:30"}}]}
        ajustada = planificador_mod.aplicar_tiempo_real_a_opcion(
            opcion, {"t1": 0})
        self.assertTrue(ajustada["llegada_dia_siguiente"])
        opcion["llegada"] = "23:30"
        opcion["tramos"][0]["hasta"]["hora"] = "23:30"
        ajustada = planificador_mod.aplicar_tiempo_real_a_opcion(
            opcion, {"t1": 0})
        self.assertFalse(ajustada["llegada_dia_siguiente"])


if __name__ == "__main__":
    unittest.main()


class PlanificadorPuntoGeoTests(unittest.TestCase):
    def test_punto_geo_conserva_nombre_y_zaragoza(self):
        clave, nodo = planificador_mod.resolver_punto({
            "lat": 41.6488, "lon": -0.8891,
            "nombre": "Plaza España"}, 800)
        self.assertTrue(clave.startswith("geo:"))
        self.assertEqual(nodo["name"], "Plaza España")
        self.assertEqual(nodo["localidad"], "Zaragoza")
        self.assertTrue(nodo["es_punto_geo"])

    def test_punto_geo_no_exige_parada_a_800_m(self):
        # Puerto Venecia: la planificable cercana puede estar a
        # más de 800 m; el punto sigue siendo válido hasta 5 km.
        clave, nodo = planificador_mod.resolver_punto({
            "lat": 41.6060, "lon": -0.8870,
            "nombre": "Puerto Venecia"}, 800)
        self.assertTrue(clave.startswith("geo:"))
        self.assertGreater(nodo["distancia_parada_cercana_m"], 800)
        self.assertLessEqual(nodo["distancia_parada_cercana_m"], 5000)
