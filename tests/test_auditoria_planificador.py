"""Regresiones de la auditoria 2026-12-12 (grupos 7 y 14, backend).

Casos auditados en vivo: resultados desordenados
(Calatayud->Fraga 08:30, 06:30, 13:35, 10:45, 09:15, 15:00, 15:00),
duplicados exactos (15:00 dos veces; Zaragoza->Calatayud 16:45 en
T13-01 y T13-02), opcion de 8h15 junto a una de 3h29 sin marcar la
mejor, transbordo de 5 min en Zaragoza sin aviso ni espera visible y
detalle sin fecha ni horas intermedias ni espera de transbordo.

Fecha fija de dominio: lunes 2026-12-14 (mismo servicio LMXJV que el
dia auditado). La API se prueba con el proximo lunes futuro.
"""
import unittest
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app import app
from app.dominio import planificador as P

DELICIAS = "0b291231-f435-4bf6-8cf5-1ba10cab0e78"  # Zaragoza Intermodal
CALATAYUD = "2e9df172-3660-40db-83fa-a03da770073c"  # Calatayud Estacion
FRAGA = "51d66e5a-5e4f-45e5-96b2-da375c2ff9ee"  # Fraga Estacion
LUNES = date(2026, 12, 14)


def _todo_el_dia(origen, destino):
    return P.planificar({"stop_id": origen}, {"stop_id": destino},
                        LUNES, None, todo_el_dia=True)


def _opcion(salida="10:00", llegada="11:00", linea="T13-01",
            trip_id="viaje-1", a_demanda=False, telefono="",
            parada_transbordo=None):
    """Opcion sintetica minima para finalizar_opciones."""
    if parada_transbordo is None:
        tramos = [{
            "tipo": "bus", "linea": linea, "concesion": "T13",
            "trip_id": trip_id,
            "desde": {"stop_id": "a", "name": "A", "hora": salida},
            "hasta": {"stop_id": "b", "name": "B", "hora": llegada},
            "duracion_min": 60, "paradas": ["A", "B"],
            "paradas_detalle": [], "a_demanda": a_demanda,
            "telefono": telefono, "nota": "",
            "tiempo_real": False, "retraso_segundos": None,
        }]
        transbordos = 0
    else:
        tramos = [
            {"tipo": "bus", "linea": linea, "concesion": "T13",
             "trip_id": trip_id,
             "desde": {"stop_id": "a", "name": "A", "hora": salida},
             "hasta": {"stop_id": parada_transbordo,
                       "name": parada_transbordo, "hora": "10:30"},
             "duracion_min": 30, "paradas": ["A", parada_transbordo],
             "paradas_detalle": [], "a_demanda": a_demanda,
             "telefono": telefono, "nota": "",
             "tiempo_real": False, "retraso_segundos": None},
            {"tipo": "bus", "linea": "T05-01", "concesion": "T05",
             "trip_id": "viaje-2",
             "desde": {"stop_id": parada_transbordo,
                       "name": parada_transbordo, "hora": "10:35"},
             "hasta": {"stop_id": "b", "name": "B", "hora": llegada},
             "duracion_min": 25, "paradas": [parada_transbordo, "B"],
             "paradas_detalle": [], "a_demanda": False,
             "telefono": "", "nota": "",
             "tiempo_real": False, "retraso_segundos": None},
        ]
        transbordos = 1
    duracion = (P._hhmm_a_segundos(llegada)
                - P._hhmm_a_segundos(salida)) // 60
    return {"salida": salida, "llegada": llegada,
            "llegada_dia_siguiente": False, "duracion_min": duracion,
            "transbordos": transbordos, "tiempo_real": False,
            "a_demanda": a_demanda, "fecha": "2026-12-14",
            "tramos": tramos}


class AuditoriaOrdenDuplicadosTests(unittest.TestCase):
    def test_calatayud_fraga_orden_cronologico_sin_duplicados(self):
        d = _todo_el_dia(CALATAYUD, FRAGA)
        salidas = [o["salida"] for o in d["opciones"]]
        # Antes: 08:30, 06:30, 13:35, 10:45, 09:15, 15:00, 15:00.
        self.assertEqual(
            salidas,
            ["06:30", "08:30", "09:15", "10:45", "13:35", "15:00"])
        self.assertEqual(salidas, sorted(salidas))
        quince = [o for o in d["opciones"] if o["salida"] == "15:00"]
        self.assertEqual(len(quince), 1)
        # La otra linea del mismo viaje queda anotada, no duplicada.
        self.assertEqual(quince[0]["tramos"][0]["linea"], "T13-01")
        self.assertEqual(
            [a["linea"] for a in quince[0]["lineas_alternativas"]],
            ["T13-02"])

    def test_zaragoza_calatayud_1645_una_sola_con_alternativa(self):
        d = _todo_el_dia(DELICIAS, CALATAYUD)
        salidas = [o["salida"] for o in d["opciones"]]
        self.assertEqual(salidas, sorted(salidas))
        self.assertEqual(salidas.count("16:45"), 1)
        opcion = next(o for o in d["opciones"] if o["salida"] == "16:45")
        self.assertEqual(opcion["llegada"], "17:52")
        self.assertEqual(opcion["tramos"][0]["linea"], "T13-01")
        alternativas = opcion["lineas_alternativas"]
        self.assertEqual([a["linea"] for a in alternativas], ["T13-02"])
        # El detalle de la alternativa conserva sus paradas (difieren
        # en una intermedia: T13-01 para en El Vergel, T13-02 no).
        self.assertNotIn("El Vergel de la Planilla",
                         alternativas[0]["paradas"])
        self.assertIn("El Vergel de la Planilla",
                      opcion["tramos"][0]["paradas"])

    def test_duplicado_exacto_sintetico_se_fusiona(self):
        opciones = P.finalizar_opciones(
            [_opcion(linea="T13-02", trip_id="v2"),
             _opcion(linea="T13-01", trip_id="v1")],
            fecha=LUNES, todo_el_dia=True)
        self.assertEqual(len(opciones), 1)
        self.assertEqual(opciones[0]["tramos"][0]["linea"], "T13-01")
        self.assertEqual(
            [a["linea"] for a in opciones[0]["lineas_alternativas"]],
            ["T13-02"])

    def test_opciones_distintas_no_se_fusionan(self):
        # Distinta hora, distinta demanda y distinto transbordo son
        # opciones realmente distintas: ninguna se elimina.
        casos = [
            [_opcion(), _opcion(salida="10:05", llegada="11:05",
                                trip_id="v2")],
            [_opcion(), _opcion(a_demanda=True, telefono="976 000 000",
                                trip_id="v2")],
            [_opcion(parada_transbordo="x"),
             _opcion(parada_transbordo="y", trip_id="v2")],
        ]
        for opciones in casos:
            finalizadas = P.finalizar_opciones(
                opciones, fecha=LUNES, todo_el_dia=True)
            self.assertEqual(len(finalizadas), 2, opciones)


class AuditoriaMejorOpcionTests(unittest.TestCase):
    def test_mejor_marcada_sin_reordenar_la_lista(self):
        # La de 8h15 (09:15->17:44) sigue en su sitio cronologico y
        # la mejor es la de 3h29 (08:30->11:59): llegada mas temprana
        # y, entre las dos que llegan 11:59, menor duracion.
        d = _todo_el_dia(CALATAYUD, FRAGA)
        mejores = [o for o in d["opciones"] if o["es_mejor"]]
        self.assertEqual(len(mejores), 1)
        self.assertEqual(mejores[0]["salida"], "08:30")
        # El PDF T05 corregido el 14/10/2025 fija llegada a Fraga a las 12:00.
        self.assertEqual(mejores[0]["llegada"], "12:00")
        self.assertEqual(mejores[0]["duracion_min"], 209)
        self.assertIn("Llegada más temprana", mejores[0]["motivo_mejor"])
        self.assertEqual(d["mejor_opcion_indice"], 1)
        self.assertTrue(d["opciones"][1]["es_mejor"])
        self.assertIn("llegada más temprana",
                      d["criterio_mejor_opcion"].lower())
        larga = next(o for o in d["opciones"] if o["salida"] == "09:15")
        self.assertEqual(larga["duracion_min"], 509)  # 8h29 del dato
        self.assertFalse(larga["es_mejor"])
        self.assertIsNone(larga["motivo_mejor"])

    def test_mejor_desempate_menor_duracion(self):
        opciones = P.finalizar_opciones(
            [_opcion(salida="08:00", llegada="11:00", trip_id="v1"),
             _opcion(salida="09:30", llegada="11:00", trip_id="v2")],
            fecha=LUNES, todo_el_dia=True)
        # Orden cronologico intacto; la mejor es la segunda.
        self.assertEqual([o["salida"] for o in opciones],
                         ["08:00", "09:30"])
        self.assertFalse(opciones[0]["es_mejor"])
        self.assertTrue(opciones[1]["es_mejor"])


class AuditoriaTransbordosTests(unittest.TestCase):
    def test_transbordo_corto_5_min_en_zaragoza_con_aviso(self):
        d = _todo_el_dia(CALATAYUD, FRAGA)
        opcion = next(o for o in d["opciones"] if o["salida"] == "08:30")
        self.assertEqual(len(opcion["transbordos_detalle"]), 1)
        detalle = opcion["transbordos_detalle"][0]
        self.assertEqual(detalle["parada"]["name"],
                         "Zaragoza. Estación Intermodal")
        self.assertEqual(detalle["llega"], "09:55")
        self.assertEqual(detalle["sale"], "10:00")
        self.assertEqual(detalle["espera_min"], 5)
        self.assertEqual(detalle["tiempo_conexion_min"], 5)
        self.assertTrue(detalle["transbordo_corto"])
        self.assertEqual(detalle["tipo_espera"], "corta")
        self.assertIn("Transbordo corto", detalle["aviso"])
        self.assertTrue(opcion["tiene_transbordo_corto"])
        self.assertEqual(opcion["espera_total_min"], 5)
        self.assertTrue(any("Transbordo corto" in a
                            for a in opcion["avisos"]))
        # Y en el tramo siguiente, para pintarlo entre tramos.
        segundo = opcion["tramos"][1]
        self.assertEqual(segundo["espera_previa_min"], 5)
        self.assertTrue(segundo["transbordo_corto_previo"])
        self.assertIn("Transbordo corto",
                      segundo["aviso_transbordo_previo"])
        self.assertIsNone(opcion["tramos"][0]["espera_previa_min"])

    def test_espera_larga_visible(self):
        d = _todo_el_dia(CALATAYUD, FRAGA)
        opcion = next(o for o in d["opciones"] if o["salida"] == "06:30")
        detalle = opcion["transbordos_detalle"][0]
        self.assertEqual(detalle["espera_min"], 130)
        self.assertTrue(detalle["espera_larga"])
        self.assertEqual(detalle["tipo_espera"], "larga")
        self.assertIn("Espera larga", detalle["aviso"])
        self.assertFalse(opcion["tiene_transbordo_corto"])

    def test_espera_descuenta_el_tramo_a_pie(self):
        opcion = _opcion(parada_transbordo="x")
        # Llega 10:30 a x, anda 4 min hasta y y el bus sale 10:35:
        # conexion 5 min, espera real en la parada 1 min (corta).
        opcion["tramos"][1]["desde"] = {
            "stop_id": "y", "name": "y", "hora": "10:35"}
        opcion["tramos"].insert(1, {
            "tipo": "a_pie",
            "desde": {"stop_id": "x", "name": "x", "hora": "10:30"},
            "hasta": {"stop_id": "y", "name": "y", "hora": "10:34"},
            "duracion_min": 4, "distancia_m": 320,
            "a_demanda": False, "telefono": "", "nota": ""})
        finalizadas = P.finalizar_opciones(
            [opcion], fecha=LUNES, todo_el_dia=True)
        detalle = finalizadas[0]["transbordos_detalle"][0]
        self.assertEqual(detalle["tiempo_conexion_min"], 5)
        self.assertEqual(detalle["a_pie_min"], 4)
        self.assertEqual(detalle["espera_min"], 1)
        self.assertTrue(detalle["transbordo_corto"])


class AuditoriaDetalleTests(unittest.TestCase):
    def test_detalle_con_fecha_y_horas_intermedias(self):
        d = _todo_el_dia(CALATAYUD, FRAGA)
        self.assertEqual(d["fecha"], "2026-12-14")
        opcion = next(o for o in d["opciones"] if o["salida"] == "08:30")
        self.assertEqual(opcion["fecha"], "2026-12-14")
        self.assertEqual(opcion["fecha_llegada"], "2026-12-14")
        tramo = opcion["tramos"][0]
        self.assertEqual(tramo["fecha_salida"], "2026-12-14")
        self.assertEqual(tramo["desde"]["fecha"], "2026-12-14")
        # Compatibilidad: paradas sigue siendo la lista de nombres.
        self.assertEqual(tramo["paradas"][0],
                         "Calatayud. Estación de autobuses")
        detalle = tramo["paradas_detalle"]
        self.assertEqual([p["name"] for p in detalle], tramo["paradas"])
        self.assertEqual(detalle[0]["hora"], "08:30")
        self.assertTrue(detalle[0]["es_origen"])
        self.assertEqual(detalle[-1]["hora"], "09:55")
        self.assertTrue(detalle[-1]["es_destino"])
        intermedias = [p for p in detalle if p["es_intermedia"]]
        self.assertTrue(intermedias)
        for parada in intermedias:
            self.assertFalse(parada["sin_hora"])
            self.assertRegex(parada["hora"], r"^\d{2}:\d{2}$")
            self.assertEqual(parada["fecha"], "2026-12-14")
            # El dataset no distingue hora interpolada: desconocido.
            self.assertIsNone(parada["hora_estimada"])
        horas = [p["hora"] for p in detalle]
        self.assertEqual(horas, sorted(horas))

    def test_parada_intermedia_sin_hora_no_se_interpola(self):
        viaje = {"a_demanda": False, "paradas_a_demanda": set()}
        nodos = {clave: {"name": clave} for clave in ("a", "b", "c")}
        paradas = [
            {"nodo": "a", "stop_id": "a",
             "llegada_s": 36000, "salida_s": 36000},
            {"nodo": "b", "stop_id": "b",
             "llegada_s": None, "salida_s": None},
            {"nodo": "c", "stop_id": "c",
             "llegada_s": 39600, "salida_s": 39600},
        ]
        detalle = P._paradas_detalle(viaje, paradas, nodos, LUNES)
        self.assertIsNone(detalle[1]["hora"])
        self.assertTrue(detalle[1]["sin_hora"])
        self.assertIsNone(detalle[1]["fecha"])
        self.assertEqual(detalle[0]["hora"], "10:00")
        self.assertEqual(detalle[2]["hora"], "11:00")

    def test_tiempo_real_conserva_detalle_y_recalcula_espera(self):
        d = _todo_el_dia(CALATAYUD, FRAGA)
        opcion = next(o for o in d["opciones"] if o["salida"] == "08:30")
        trip_t05 = opcion["tramos"][1]["trip_id"]
        ajustada = P.aplicar_tiempo_real_a_opcion(
            opcion, {trip_t05: 600})
        self.assertIsNotNone(ajustada)
        self.assertEqual(ajustada["fecha"], "2026-12-14")
        self.assertEqual(ajustada["llegada"], "12:10")
        # La espera pasa de 5 a 15 min: ya no es transbordo corto.
        detalle = ajustada["transbordos_detalle"][0]
        self.assertEqual(detalle["espera_min"], 15)
        self.assertFalse(detalle["transbordo_corto"])
        # Intermedias del tramo T05 desplazadas y marcadas estimadas.
        paradas = ajustada["tramos"][1]["paradas_detalle"]
        self.assertTrue(paradas)
        self.assertTrue(all(p["hora_estimada"] for p in paradas
                            if not p["sin_hora"]))
        self.assertEqual(paradas[0]["hora"], "10:10")
        # La marca de mejor se limpia hasta refinalizar la lista.
        self.assertFalse(ajustada["es_mejor"])
        finalizadas = P.finalizar_opciones(
            [ajustada], fecha=LUNES, todo_el_dia=True)
        self.assertTrue(finalizadas[0]["es_mejor"])


class AuditoriaCompatibilidadTests(unittest.TestCase):
    def test_con_hora_comportamiento_anterior_y_mejor_marcada(self):
        d = P.planificar({"stop_id": DELICIAS}, {"stop_id": CALATAYUD},
                         LUNES, "06:00", todo_el_dia=False)
        self.assertFalse(d["todo_el_dia"])
        self.assertEqual(len(d["opciones"]), 3)
        llegadas = [o["llegada"] for o in d["opciones"]]
        self.assertEqual(llegadas, sorted(llegadas))
        self.assertEqual(d["mejor_opcion_indice"], 0)
        self.assertTrue(d["opciones"][0]["es_mejor"])

    def test_api_sin_hora_contrato_completo(self):
        hoy = datetime.now(ZoneInfo("Europe/Madrid")).date()
        lunes = hoy + timedelta(days=1)
        while lunes.weekday() != 0:
            lunes += timedelta(days=1)
        r = app.test_client().post("/api/v2/rutas/planificar", json={
            "origen": {"stop_id": CALATAYUD},
            "destino": {"stop_id": FRAGA},
            "fecha": lunes.isoformat()})
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertTrue(d["todo_el_dia"])
        self.assertEqual(d["fecha"], lunes.isoformat())
        salidas = [o["salida"] for o in d["opciones"]]
        self.assertEqual(salidas, sorted(salidas))
        self.assertEqual(len(salidas), len(set(salidas)))
        indice = d["mejor_opcion_indice"]
        self.assertIsNotNone(indice)
        self.assertTrue(d["opciones"][indice]["es_mejor"])
        self.assertEqual(
            sum(1 for o in d["opciones"] if o["es_mejor"]), 1)
        for opcion in d["opciones"]:
            self.assertEqual(opcion["fecha"], lunes.isoformat())
            self.assertIn("transbordos_detalle", opcion)
            self.assertIn("lineas_alternativas", opcion)
            for tramo in opcion["tramos"]:
                if tramo["tipo"] == "bus":
                    self.assertIn("paradas_detalle", tramo)
                    self.assertIn("paradas", tramo)


if __name__ == "__main__":
    unittest.main()
