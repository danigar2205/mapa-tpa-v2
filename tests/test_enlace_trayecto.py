"""Enlace compartible del trayecto, ruleta de carga y rendimiento.

Pedidos de Daniel (2026-12-13): compartir el trayecto planificado
con un enlace que restaure búsqueda y detalle en otro dispositivo;
animación de carga (ruleta) en las cargas principales; y arreglo de
las cargas que no terminaban (recorrido T01-01 «Actualizando…»,
salidas de la Intermodal y «Comprobando líneas de otras
concesiones…»).
"""
import json
import re
import shutil
import subprocess
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from app import app
from app import config

RAIZ = Path(__file__).resolve().parent.parent
HTML = (RAIZ / "templates" / "index.html").read_text(encoding="utf-8")
INTERMODAL = "77159a86-d1bd-4527-9c6b-272795da770b"
JACA = "d7f6aa60-c895-432f-b7fa-0af08e502c47"


def _hoy():
    return datetime.now(config.ZONA_HORARIA).date()


class EnlaceTrayectoTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_url_ida_y_vuelta_con_node(self):
        if not shutil.which("node"):
            self.skipTest("sin node")
        # Extrae las funciones puras del enlace y las ejecuta.
        trozos = []
        for nombre in ("fechaValidaISO", "parametrosTrayecto",
                       "urlTrayecto", "formDesdeParametrosTrayecto"):
            m = re.search(
                r"  function %s\(.*?\n  \}\n" % nombre, HTML, re.S)
            self.assertIsNotNone(m, nombre)
            trozos.append(m.group(0))
        script = (
            "function fechaLarga(f){return f;}\n" + "\n".join(trozos) + """
const form = {origen:{stop_id:"abc",concesion:"T01",name:"Zaragoza. Estación Intermodal"},
 destino:{stop_id:"xyz",concesion:"T01",name:"Jaca. Estación de autobuses"},
 fecha:"2026-12-20", maxTransbordos:"1", evitarDemanda:true};
const url = urlTrayecto(form, 3);
const qs = url.split("?")[1];
const leido = formDesdeParametrosTrayecto(new URLSearchParams(qs), "2026-12-13");
console.log(JSON.stringify({url, leido}));
const pasado = formDesdeParametrosTrayecto(
  new URLSearchParams("o=abc&d=xyz&fecha=2026-12-01"), "2026-12-13");
const incompleto = formDesdeParametrosTrayecto(
  new URLSearchParams("o=abc&fecha=2026-12-20"), "2026-12-13");
const coords = formDesdeParametrosTrayecto(new URLSearchParams(
  parametrosTrayecto({origen:{lat:41.65,lon:-0.88,name:"Mi ubicación"},
  destino:{stop_id:"xyz",name:"Jaca"},fecha:"2026-12-20",
  maxTransbordos:"2",evitarDemanda:false})), "2026-12-13");
console.log(JSON.stringify({pasado, incompleto, coords}));
""")
        salida = subprocess.run(
            ["node", "-e", script], capture_output=True, text=True,
            timeout=30)
        self.assertEqual(salida.returncode, 0, salida.stderr)
        linea1, linea2 = salida.stdout.strip().splitlines()
        datos = json.loads(linea1)
        self.assertTrue(datos["url"].startswith("/planificar/ruta/3?"))
        form = datos["leido"]["form"]
        self.assertEqual(form["origen"]["stop_id"], "abc")
        self.assertEqual(form["destino"]["name"],
                         "Jaca. Estación de autobuses")
        self.assertEqual(form["fecha"], "2026-12-20")
        self.assertEqual(form["maxTransbordos"], "1")
        self.assertTrue(form["evitarDemanda"])
        resto = json.loads(linea2)
        # Fecha pasada: aviso claro y búsqueda de hoy, sin romper.
        self.assertIn("ya pasó", resto["pasado"]["aviso"])
        self.assertEqual(resto["pasado"]["form"]["fecha"], "2026-12-13")
        self.assertIn("incompleto", resto["incompleto"]["error"])
        self.assertEqual(resto["coords"]["form"]["origen"]["lat"], 41.65)

    def test_boton_compartir_y_restauracion_en_frontend(self):
        self.assertIn("Compartir trayecto", HTML)
        self.assertIn("navigator.share", HTML)
        self.assertIn("navigator.clipboard.writeText", HTML)
        self.assertIn("Enlace copiado.", HTML)
        # La búsqueda manual refleja la URL y el detalle lleva la
        # búsqueda entera; al abrir el enlace se busca sola.
        self.assertIn("urlTrayecto(form, null)", HTML)
        self.assertIn("urlTrayecto(estado.planForm, indice)", HTML)
        self.assertIn("enviarPlanificacion(true, avisoEnlace)", HTML)
        self.assertIn("reejecutarPlanificacionGuardada(indice, formEnlace)",
                      HTML)

    def test_enlace_profundo_sirve_shell(self):
        manana = (_hoy() + timedelta(days=1)).isoformat()
        for ruta in (
                f"/planificar?o={INTERMODAL}&oc=T01&d={JACA}&dc=T01"
                f"&fecha={manana}",
                f"/planificar/ruta/0?o={INTERMODAL}&oc=T01&d={JACA}"
                f"&dc=T01&fecha={manana}"):
            r = self.client.get(ruta)
            self.assertEqual(r.status_code, 200, ruta)


class RuletaCargaTests(unittest.TestCase):
    def test_ruleta_animada_y_reduced_motion(self):
        self.assertIn(".ruleta-carga", HTML)
        self.assertIn("@keyframes girar-ruleta", HTML)
        self.assertIn("animation: girar-ruleta .8s linear infinite", HTML)
        self.assertIn("@media (prefers-reduced-motion: reduce)", HTML)
        self.assertIn("function htmlCargando(texto)", HTML)
        self.assertIn('role="status"', HTML)
        self.assertIn('aria-hidden="true"', HTML)

    def test_cargas_principales_con_ruleta(self):
        for texto in (
                'htmlCargando("Cargando recorrido…")',
                'htmlCargando("Cargando próximas salidas…")',
                'htmlCargando("Buscando…")',
                'htmlRuletaPequena() + "Buscando rutas…"',
                "Actualizando el recorrido…",
                "Comprobando líneas de otras concesiones…",
                'htmlCargando("Cargando paradas y líneas de la "'):
            self.assertIn(texto, HTML, texto)
        # Ningún «Cargando…» pelado en las vistas principales.
        for m in re.finditer(r'<p class="cargando">([^<]+)</p>', HTML):
            self.fail("Cargando pelado: " + m.group(1))

    def test_comprobando_otras_concesiones_termina(self):
        # La causa del cuelgue: al repintar con el grupo ya
        # comprobado volvía a nacer el indicador sin dueño.
        self.assertIn("grupoParadaComprobado", HTML)
        self.assertIn(
            "estado.grupoParadaComprobado = String(stopId);", HTML)
        self.assertIn("No se pudieron comprobar las líneas", HTML)


class RendimientoCargasTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_recorrido_t01_01_rapido(self):
        manana = (_hoy() + timedelta(days=1)).isoformat()
        t0 = time.time()
        r = self.client.get(
            f"/api/v2/lineas/T01/T01-01/recorrido?fecha={manana}")
        self.assertEqual(r.status_code, 200)
        self.assertLess(time.time() - t0, 1.0)

    def test_salidas_intermodal_no_esperan_al_feed(self):
        # Feed lentísimo simulado: las salidas programadas de hoy
        # salen con presupuesto, sin esperar al tiempo real.
        def lento(*args, **kwargs):
            time.sleep(4)
            return {"llegadas": [], "tiempo_real_disponible": False}

        with mock.patch(
                "app.api.paradas.llegadas."
                "obtener_llegadas_en_tiempo_real", side_effect=lento):
            t0 = time.time()
            r = self.client.get(
                f"/api/v2/paradas/{INTERMODAL}/salidas"
                f"?concesion=T01&fecha={_hoy().isoformat()}&grupo=1")
            duracion = time.time() - t0
        self.assertEqual(r.status_code, 200)
        self.assertLess(duracion, 3.0)
        self.assertTrue(r.get_json()["salidas"])

    def test_planificador_cache_segunda_vez(self):
        manana = (_hoy() + timedelta(days=1)).isoformat()
        cuerpo = {
            "origen": {"stop_id": INTERMODAL, "concesion": "T01"},
            "destino": {"stop_id": JACA, "concesion": "T01"},
            "fecha": manana,
            "criterios": {"max_transbordos": 2},
        }
        r1 = self.client.post("/api/v2/rutas/planificar", json=cuerpo)
        t0 = time.time()
        r2 = self.client.post("/api/v2/rutas/planificar", json=cuerpo)
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r1.get_json()["opciones"],
                         r2.get_json()["opciones"])
        self.assertLess(time.time() - t0, 0.5)

    def test_alias_lineas_en_plural(self):
        # Enlace roto detectado el 2026-12-13: /lineas/T05 devolvía
        # «Esta dirección no existe». El alias en plural debe abrir
        # la concesión (vista mapa) y la línea si viene dada.
        if not shutil.which("node"):
            self.skipTest("sin node")
        router = (RAIZ / "static" / "js" / "router.js").read_text(
            encoding="utf-8")
        script = (
            "global.window = {addEventListener(){}};\n" + router + """
console.log(JSON.stringify([
  window.MapaTPARouter.resolverRuta("/lineas/T05"),
  window.MapaTPARouter.resolverRuta("/lineas/T05/T05-01"),
  window.MapaTPARouter.resolverRuta("/mapa/T05"),
  window.MapaTPARouter.resolverRuta("/linea/T05/T05-01"),
]));
""")
        salida = subprocess.run(
            ["node", "-e", script], capture_output=True, text=True,
            timeout=30)
        self.assertEqual(salida.returncode, 0, salida.stderr)
        alias_conc, alias_linea, mapa, linea = json.loads(
            salida.stdout.strip())
        self.assertEqual(alias_conc["vista"], "mapa")
        self.assertEqual(alias_conc["params"], ["T05"])
        self.assertEqual(alias_linea["vista"], "linea")
        self.assertEqual(alias_linea["params"], ["T05", "T05-01"])
        self.assertEqual(mapa["vista"], "mapa")
        self.assertEqual(linea["vista"], "linea")

    def test_shell_y_json_con_gzip(self):
        r = self.client.get("/", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(r.headers.get("Content-Encoding"), "gzip")
        self.assertLess(len(r.data), 150_000)

    def test_gunicorn_con_hilos(self):
        # El comando real de render.yaml (no un comentario histórico:
        # antes este test pasaba por el comentario «--threads 4» con
        # el servicio en vivo sin hilos) y gunicorn.conf.py, que es
        # lo que Render carga aunque su comando no lleve --threads.
        yaml = (RAIZ / "render.yaml").read_text(encoding="utf-8")
        comando = [l for l in yaml.splitlines()
                   if l.strip().startswith("startCommand:")][0]
        self.assertIn("--threads 8", comando)
        self.assertIn("gthread", comando)
        conf = (RAIZ / "gunicorn.conf.py").read_text(encoding="utf-8")
        self.assertIn("threads = 8", conf)
        self.assertIn('worker_class = "gthread"', conf)
        self.assertIn("workers = 1", conf)


if __name__ == "__main__":
    unittest.main()
