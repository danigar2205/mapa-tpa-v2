"""Tests del asistente IA preparado (sin red ni clave real).

Ejecutar: python3 -m pytest asistente-ia-preparado/test_asistente_ia.py
o con unittest: python3 asistente-ia-preparado/test_asistente_ia.py
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from app.asistente_ia import AsistenteIA, EjecutorHerramientas, LimiteUso


def api_falsa(metodo, ruta, params=None, json_body=None):
    if ruta == "/api/v2/paradas":
        return {"paradas": [{"stop_id": "zuera-1", "name": "Zuera. Av. Zaragoza, 21"}]}
    if ruta.endswith("/salidas"):
        return {"salidas": [{"hora": "07:42", "destino": "Zaragoza"}]}
    if ruta == "/api/v2/rutas/planificar":
        return {"opciones": [{"salida": "07:42", "llegada": "08:30"}]}
    if ruta == "/api/v2/vehiculos":
        return []
    return {"error": "ruta no esperada"}


class TestLimite(unittest.TestCase):
    def test_tope_ip_y_global(self):
        lim = LimiteUso(por_ip_hora=2, global_dia=3)
        self.assertTrue(lim.permitir("1.1.1.1", ahora=1000))
        self.assertTrue(lim.permitir("1.1.1.1", ahora=1001))
        self.assertFalse(lim.permitir("1.1.1.1", ahora=1002))
        self.assertTrue(lim.permitir("2.2.2.2", ahora=1003))
        self.assertFalse(lim.permitir("3.3.3.3", ahora=1004))


class TestEjecutor(unittest.TestCase):
    def test_herramientas_contra_api_propia(self):
        ej = EjecutorHerramientas(api_falsa)
        self.assertIn("paradas", ej.ejecutar("buscar_paradas", {"texto": "Zuera"}))
        self.assertIn("salidas", ej.ejecutar("salidas_parada", {"stop_id": "zuera-1"}))
        self.assertIn("opciones", ej.ejecutar(
            "planificar_ruta", {"origen_stop_id": "a", "destino_stop_id": "b"}))
        self.assertEqual([], ej.ejecutar("vehiculos_en_vivo", {}))
        self.assertIn("error", ej.ejecutar("otra", {}))


class TestAsistente(unittest.TestCase):
    def test_sin_clave_desactivado_limpio(self):
        a = AsistenteIA(api_key="", llamar_api=api_falsa)
        estado, cuerpo = a.responder([{"role": "user", "content": "hola"}])
        self.assertEqual(503, estado)

    def test_bucle_de_herramientas_y_respuesta(self):
        llamadas = []

        def transporte(payload):
            llamadas.append(payload)
            if len(llamadas) == 1:
                return {"choices": [{"message": {
                    "role": "assistant", "content": None,
                    "tool_calls": [{"id": "t1", "function": {
                        "name": "buscar_paradas",
                        "arguments": '{"texto": "Zuera"}'}}]}}]}
            # la segunda llamada debe llevar el resultado real de la herramienta
            self.assertTrue(any(m.get("role") == "tool" and "Zuera" in m["content"]
                                for m in payload["messages"]))
            return {"choices": [{"message": {
                "role": "assistant",
                "content": "La parada es Zuera. Av. Zaragoza, 21."}}]}

        a = AsistenteIA(api_key="clave-de-prueba", llamar_api=api_falsa,
                        transporte=transporte)
        estado, cuerpo = a.responder(
            [{"role": "user", "content": "¿Qué parada hay en Zuera?"}], ip="9.9.9.9")
        self.assertEqual(200, estado)
        self.assertIn("Zuera", cuerpo["respuesta"])
        self.assertEqual("openai/gpt-oss-120b", llamadas[0]["model"])
        self.assertTrue(llamadas[0]["tools"])

    def test_limite_ip_devuelve_429(self):
        a = AsistenteIA(api_key="x", llamar_api=api_falsa,
                        transporte=lambda p: {"choices": [{"message": {
                            "role": "assistant", "content": "ok"}}]},
                        limite=LimiteUso(por_ip_hora=1, global_dia=10))
        msg = [{"role": "user", "content": "hola"}]
        self.assertEqual(200, a.responder(msg, ip="5.5.5.5")[0])
        self.assertEqual(429, a.responder(msg, ip="5.5.5.5")[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestViaRapida(unittest.TestCase):
    def test_proximo_a_fraga_asume_intermodal_sin_llm(self):
        def api(metodo, ruta, params=None, json_body=None):
            if ruta == "/api/v2/paradas":
                q = (params or {}).get("q", "")
                if "Intermodal" in q:
                    return {"paradas": [{"stop_id": "zgz", "name": "Zaragoza. Estación Intermodal"}]}
                return {"paradas": [{"stop_id": "fraga", "name": "Fraga. Estación"}]}
            if ruta == "/api/v2/rutas/planificar":
                assert json_body["origen"]["stop_id"] == "zgz"
                return {"opciones": [{"salida": "10:00", "llegada": "11:59",
                        "tramos": [{"linea": "T05-01"}]},
                       {"salida": "15:45", "llegada": "17:44", "tramos": []}]}
            return {"error": "ruta no esperada"}
        def transporte(payload):
            raise AssertionError("la vía rápida no debe llamar al LLM")
        a = AsistenteIA(api_key="x", llamar_api=api, transporte=transporte)
        estado, cuerpo = a.responder(
            [{"role": "user", "content": "¿A qué hora sale el próximo a Fraga?"}],
            ip="7.7.7.7")
        self.assertEqual(200, estado)
        self.assertIn("10:00", cuerpo["respuesta"])
        self.assertIn("Intermodal", cuerpo["respuesta"])

    def test_saludo_sin_llm(self):
        a = AsistenteIA(api_key="x", llamar_api=api_falsa,
                        transporte=lambda p: (_ for _ in ()).throw(AssertionError()))
        estado, cuerpo = a.responder(
            [{"role": "user", "content": "hola"}], ip="7.7.7.8")
        self.assertEqual(200, estado)
        self.assertIn("Hola", cuerpo["respuesta"])


class TestContexto(unittest.TestCase):
    def test_desde_zaragoza_tras_pregunta_de_fraga(self):
        def api(metodo, ruta, params=None, json_body=None):
            if ruta == "/api/v2/paradas":
                q = (params or {}).get("q", "")
                if "zaragoza" in q.lower():
                    return {"paradas": [{"stop_id": "zgz", "name": "Zaragoza. Estación Intermodal"}]}
                return {"paradas": [{"stop_id": "fraga", "name": "Fraga. Estación"}]}
            if ruta.endswith("/salidas"):
                return {"salidas": [{"hora": "23:59", "destino": "Fraga", "linea": "T05-01"}]}
            return {"opciones": []}
        a = AsistenteIA(api_key="x", llamar_api=api,
                        transporte=lambda p: (_ for _ in ()).throw(AssertionError()))
        estado, cuerpo = a.responder([
            {"role": "user", "content": "¿A qué hora sale el próximo a Fraga?"},
            {"role": "assistant", "content": "¿Desde dónde?"},
            {"role": "user", "content": "desde Zaragoza"}], ip="7.7.7.9")
        self.assertEqual(200, estado)
        self.assertIn("23:59", cuerpo["respuesta"])
