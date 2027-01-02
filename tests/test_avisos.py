"""Avisos (GET /api/v2/avisos): GMV ServiceAlerts + Renfe Aragón.

Feeds sintéticos y descargas mockeadas: parseo con ruta/parada/
periodo mapeados a concesión/línea/nombre, ids sin identificar
crudos rotulados, feed vacío, feed caído con estado honesto
(nunca «sin avisos» sin haber podido comprobar) y endpoint que
combina ambas fuentes con vigentes primero.
"""
import os
import time
from datetime import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")
os.environ.setdefault("ARAMOBI_SIN_HILO_PASOS", "1")

from app import cercanias as cercanias_mod
from app import config as config_mod
from app import create_app
from app.gtfsrt import avisos as avisos_mod
from app.gtfsrt import cliente as cliente_mod
from app.api import v2 as api_v2_mod
from app.gtfsrt import identidad as identidad_mod
from app import desvios_oficiales

AHORA = int(time.time())
ANO_NUEVO = datetime(2027, 1, 1, 12, tzinfo=config_mod.ZONA_HORARIA).timestamp()
# T05-01 Fraga-Zaragoza y su parada de Fraga (datasets reales).
ROUTE_T0501 = "d3efc296-1916-41c3-90c2-166ff0e8e4fb"
STOP_FRAGA = "51d66e5a-5e4f-45e5-96b2-da375c2ff9ee"


def _feed():
    from google.transit import gtfs_realtime_pb2
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    feed.header.timestamp = AHORA
    return feed


def _alerta(feed, entity_id, titulo, texto, inicio=None, fin=None,
            causa=None, efecto=None, severidad=None):
    entidad = feed.entity.add()
    entidad.id = entity_id
    alerta = entidad.alert
    if inicio is not None or fin is not None:
        periodo = alerta.active_period.add()
        if inicio is not None:
            periodo.start = inicio
        if fin is not None:
            periodo.end = fin
    if causa is not None:
        alerta.cause = causa
    if efecto is not None:
        alerta.effect = efecto
    if severidad is not None:
        alerta.severity_level = severidad
    traduccion = alerta.header_text.translation.add()
    traduccion.text = titulo
    traduccion.language = "es"
    traduccion = alerta.description_text.translation.add()
    traduccion.text = texto
    traduccion.language = "es"
    return alerta


def _feed_gmv_sintetico():
    feed = _feed()
    # Vigente, con ruta/parada/expedición conocidas de la T05-01.
    alerta = _alerta(
        feed, "gmv-1", "Desvío en Fraga",
        "La T05-01 se desvía por obras.", inicio=AHORA - 3600,
        fin=AHORA + 3600, causa=10, efecto=4, severidad=3)
    informada = alerta.informed_entity.add()
    informada.route_id = ROUTE_T0501
    informada = alerta.informed_entity.add()
    informada.stop_id = STOP_FRAGA
    viaje_id = next(
        trip_id for trip_id, viaje
        in identidad_mod._indice()["viaje_por_id"].items()
        if viaje["route_id"] == ROUTE_T0501)
    informada = alerta.informed_entity.add()
    informada.trip.trip_id = viaje_id
    informada.trip.route_id = ROUTE_T0501
    # Futura y sin identificar: ids crudos rotulados, nada inventado.
    alerta = _alerta(
        feed, "gmv-2", "Aviso futuro", "Empieza mañana.",
        inicio=AHORA + 86400, fin=AHORA + 90000)
    informada = alerta.informed_entity.add()
    informada.route_id = "ruta-que-no-existe"
    informada = alerta.informed_entity.add()
    informada.stop_id = "parada-que-no-existe"
    # Ya terminada: no se enseña.
    _alerta(feed, "gmv-3", "Aviso viejo", "Ya acabó.",
            inicio=AHORA - 90000, fin=AHORA - 3600)
    return feed


def _mock_descarga_gmv(contenido, status_code=200):
    respuesta = SimpleNamespace(status_code=status_code,
                                content=contenido,
                                antiguedad_segundos=0)
    return patch.object(cliente_mod, "obtener_respuesta_cacheada",
                        return_value=respuesta)


def _mock_feed_renfe(feed):
    def descargar(nombre):
        if feed is None:
            return None, {"disponible": False, "actualizado": None,
                          "timestamp": None, "entidades": 0,
                          "error": "simulado"}
        return feed, {"disponible": True, "actualizado": "00:00:00",
                      "timestamp": AHORA,
                      "entidades": len(feed.entity), "error": None}
    return patch.object(cercanias_mod, "_descargar_feed", descargar)


class AvisosGmvTests(unittest.TestCase):
    def test_config_servicealerts(self):
        self.assertEqual(
            config_mod.fuentes_gtfsrt()["servicealerts"],
            ["https://tpaits.gmv.com/gtfsrtapi/api/servicealerts/"])

    def test_parseo_con_ruta_parada_y_periodo(self):
        avisos = avisos_mod.parsear_feed_avisos(
            _feed_gmv_sintetico(), ahora=AHORA)
        # La terminada fuera; vigente primero, futura después.
        self.assertEqual([a["id"] for a in avisos], ["gmv-1", "gmv-2"])
        aviso = avisos[0]
        self.assertEqual(aviso["fuente"], "DGA/GMV")
        self.assertEqual(aviso["modo"], "autobus")
        self.assertEqual(aviso["titulo"], "Desvío en Fraga")
        self.assertEqual(aviso["texto"], "La T05-01 se desvía por obras.")
        self.assertEqual((aviso["causa"], aviso["causa_texto"]),
                         (10, "Obras"))
        self.assertEqual((aviso["efecto"], aviso["efecto_texto"]),
                         (4, "Desvío"))
        self.assertEqual(aviso["severidad"], 3)
        self.assertTrue(aviso["vigente"])
        self.assertIsNotNone(aviso["inicio"])
        self.assertIsNotNone(aviso["fin"])
        self.assertEqual(aviso["concesion"], "T05")
        self.assertEqual(aviso["linea"], "T05-01")
        ruta = aviso["rutas"][0]
        self.assertTrue(ruta["identificada"])
        self.assertEqual(ruta["linea"], "T05-01")
        parada = aviso["paradas"][0]
        self.assertTrue(parada["identificada"])
        self.assertEqual(parada["nombre"], "Fraga. Estación")
        self.assertEqual(parada["concesiones"], ["T05"])
        viaje = aviso["viajes"][0]
        self.assertTrue(viaje["identificada"])
        self.assertEqual(viaje["linea"], "T05-01")

    def test_sin_identificar_crudo_rotulado(self):
        avisos = avisos_mod.parsear_feed_avisos(
            _feed_gmv_sintetico(), ahora=AHORA)
        futuro = avisos[1]
        self.assertFalse(futuro["vigente"])
        self.assertIsNone(futuro["concesion"])
        self.assertIsNone(futuro["linea"])
        self.assertFalse(futuro["rutas"][0]["identificada"])
        self.assertIn("ruta-que-no-existe",
                      futuro["rutas"][0]["etiqueta"])
        self.assertIn("sin identificar", futuro["rutas"][0]["etiqueta"])
        self.assertFalse(futuro["paradas"][0]["identificada"])
        self.assertIn("parada-que-no-existe",
                      futuro["paradas"][0]["etiqueta"])

    def test_feed_vacio_disponible_sin_avisos(self):
        with _mock_descarga_gmv(_feed().SerializeToString()):
            avisos, estado = avisos_mod.obtener_avisos_gmv(ahora=AHORA)
        self.assertEqual(avisos, [])
        self.assertTrue(estado["disponible"])
        self.assertEqual(estado["total"], 0)
        self.assertEqual(estado["entidades_feed"], 0)
        self.assertIn("Sin avisos de autobús", estado["mensaje"])

    def test_feed_caido_estado_honesto(self):
        with _mock_descarga_gmv(b"", status_code=0):
            avisos, estado = avisos_mod.obtener_avisos_gmv(ahora=AHORA)
        self.assertEqual(avisos, [])
        self.assertFalse(estado["disponible"])
        self.assertIn("no se puede confirmar", estado["mensaje"])
        self.assertNotIn("Sin avisos", estado["mensaje"])


class AvisosRenfeOtroNucleoTests(unittest.TestCase):
    """Líneas de otro núcleo que pasan por Aragón (2026-12-28)."""

    def _ids(self, feed, estacion_id=None):
        return [a["id"] for a in
                cercanias_mod._alertas_de_feed(feed, estacion_id)]

    def test_aviso_470390_c5_valencia_real(self):
        # Caso real del feed nacional: sin título, solo rutas
        # 40T...C5 de Cercanías València y la mención a
        # Zaragoza-Teruel dentro de la URL de la descripción.
        feed = _feed()
        entidad = feed.entity.add()
        entidad.id = "AVISO_470390"
        alerta = entidad.alert
        periodo = alerta.active_period.add()
        periodo.start = AHORA - 86400
        traduccion = alerta.description_text.translation.add()
        traduccion.text = (
            "SERVICIO POR AUTOBÚS C-5: Plan alternativo de "
            "transporte por carretera. Más información: "
            "https://www.renfe.com/es/es/grupo-renfe/comunicacion/"
            "renfe-al-dia/avisos/plan-alternativo-carretera-"
            "zaragoza-teruel-sagunto-valencia-obras")
        traduccion.language = "es"
        for ruta in ("40T0031C5", "40T0053C5", "40T0056C5",
                     "40T0020C5", "40T0012C5", "40T0011C5",
                     "40T0019C5"):
            alerta.informed_entity.add().route_id = ruta
        self.assertEqual(self._ids(feed), ["AVISO_470390"])
        # En la estación de Teruel (67200) y en Zaragoza Delicias
        # (04040) sí; en Casetas (70800), que no menciona, no.
        self.assertEqual(self._ids(feed, "67200"), ["AVISO_470390"])
        self.assertEqual(self._ids(feed, "04040"), ["AVISO_470390"])
        self.assertEqual(self._ids(feed, "70800"), [])

    def test_c5_especifica_si_nucleo_valencia_no(self):
        feed = _feed()
        # Específico de la C-5 aunque el texto no nombre lugares:
        # la línea es Zaragoza-Teruel-Sagunto-València.
        alerta = _alerta(feed, "c5-sola", "Servicio por autobús C-5",
                         "Plan alternativo por carretera.",
                         inicio=AHORA - 3600)
        alerta.informed_entity.add().route_id = "40T0031C5"
        alerta.informed_entity.add().route_id = "40T0011C5"
        # De todo Cercanías València (mezcla C1/C5/C6, como el de
        # horarios de fiestas): ajeno, no entra por la ruta C5.
        alerta = _alerta(
            feed, "valencia-entera", "",
            "Los servicios de Cercanías València adaptan sus "
            "horarios por las festividades.",
            inicio=AHORA - 3600)
        for ruta in ("40T0001C1", "40T0031C5", "40T0013C6"):
            alerta.informed_entity.add().route_id = ruta
        self.assertEqual(self._ids(feed), ["c5-sola"])

    def test_corredor_zaragoza_guadalajara_por_mencion(self):
        feed = _feed()
        # Rutas de otro núcleo, pero estaciones aragonesas del
        # corredor en el texto.
        alerta = _alerta(
            feed, "corredor-1", "Corte de vía",
            "Sin trenes entre Calatayud y Ariza; autobús entre "
            "Alhama de Aragón y Ateca.",
            inicio=AHORA - 3600)
        alerta.informed_entity.add().route_id = "10T0001C2"
        alerta = _alerta(
            feed, "corredor-2", "Obras",
            "Obras en Épila y Ricla, paso por Morata de Jalón "
            "con limitación de velocidad.",
            inicio=AHORA - 3600)
        alerta.informed_entity.add().route_id = "10T0002C2"
        self.assertEqual(self._ids(feed),
                         ["corredor-1", "corredor-2"])

    def test_ascensor_alcala_guadalajara_no_es_aragon(self):
        # Falso positivo real del feed: ascensor madrileño sentido
        # Alcalá-Guadalajara. «Guadalajara» a secas no cuenta.
        feed = _feed()
        alerta = _alerta(
            feed, "AVISO_533105", "",
            "ASC 3 con acceso a vestíbulo superior a vías 4 y 5 "
            "sentido P. Pío/ Alcalá-Guadalajara\r\nLINEAS C8 Y C10",
            inicio=AHORA - 3600)
        alerta.informed_entity.add().stop_id = "10200"
        alerta = _alerta(feed, "guadalajara-sola", "",
                         "Ascensor fuera de servicio en Guadalajara.",
                         inicio=AHORA - 3600)
        alerta.informed_entity.add().stop_id = "10200"
        self.assertEqual(self._ids(feed), [])


class AvisosDesviosOficialesTests(unittest.TestCase):
    def test_ano_nuevo_urbano_sin_buho_de_anoche(self):
        avisos = desvios_oficiales.avisos_desvios(ahora=ANO_NUEVO)
        navidad = next(a for a in avisos
                       if a["id"] == "desvio-navidad-urbano")
        self.assertEqual(
            navidad["texto"],
            "Hoy 1 de enero: inicio general a las 07:30. "
            "Consulta tu línea en el aviso oficial.")
        self.assertNotIn("Esta noche", navidad["texto"])

    def test_ano_nuevo_ctaz_sin_buhos_de_anoche(self):
        avisos = desvios_oficiales.avisos_desvios(ahora=ANO_NUEVO)
        navidad = next(a for a in avisos
                       if a["id"] == "desvio-ctaz-navidad")
        self.assertEqual(
            navidad["texto"],
            "Hoy 1 de enero: inicio posterior del servicio en "
            "barrios rurales y área de Zaragoza. Consulta tu línea "
            "en el aviso oficial.")
        self.assertEqual(navidad["lineas"], [])

    def test_paros_tranvia_sin_31_dic(self):
        avisos = desvios_oficiales.avisos_desvios()
        paros = next(a for a in avisos
                     if a["id"] == "desvio-tranvia-paros")
        self.assertNotIn("31 dic", paros["texto"])
        self.assertIn("2 ene 18:00–20:20 (50 %)", paros["texto"])
        self.assertIn("5 ene 20:00–22:20 (50 %)", paros["texto"])

    def test_tranvia_nocturno_y_refuerzo_domingo(self):
        avisos = desvios_oficiales.avisos_desvios()
        nocturno = next(a for a in avisos
                        if a["id"] == "desvio-tranvia-nocturno")
        self.assertEqual(nocturno["lineas"], ["L1"])
        self.assertIn("01:30 las noches del 1, 2 y 5 de enero",
                      nocturno["texto"])
        self.assertIn("Domingo 3 de enero", nocturno["texto"])
        self.assertIn("cada 8,5 min 17:00–21:00", nocturno["texto"])

    def test_urbano_cabalgata_5_ene(self):
        avisos = desvios_oficiales.avisos_desvios()
        urbano = next(a for a in avisos
                      if a["id"] == "desvio-urbano-cabalgata")
        self.assertEqual(urbano["modo"], "urbano")
        self.assertEqual(len(urbano["lineas"]), 21)
        self.assertIn("Ci4", urbano["lineas"])
        self.assertIn("17:30–20:30", urbano["texto"])
        self.assertIn("Echegaray y Caballero", urbano["texto"])

    def test_tranvia_solo_cabalgata_5_ene(self):
        avisos = desvios_oficiales.avisos_desvios()
        tranvia = next(a for a in avisos
                       if a["id"] == "desvio-tranvia-navidad")
        self.assertEqual(tranvia["titulo"], "Tranvía en Cabalgata")
        self.assertNotIn("31 dic", tranvia["texto"])
        self.assertIn("17:00–18:00", tranvia["texto"])
        self.assertIn("18:00–19:15", tranvia["texto"])
        self.assertIn("19:15–21:00", tranvia["texto"])


class AvisosEndpointTests(unittest.TestCase):
    def setUp(self):
        # El endpoint cachea SWR 60 s: cada caso mockea feeds
        # distintos y debe partir de caché vacía.
        api_v2_mod._CACHE_AVISOS.invalidar()
        self.client = create_app().test_client()

    def test_endpoint_combina_fuentes_vigentes_primero(self):
        feed_renfe = _feed()
        # Alerta Renfe futura de una estación aragonesa (Casetas).
        alerta = _alerta(
            feed_renfe, "renfe-1", "Obras en Casetas",
            "Mañana habrá obras.", inicio=AHORA + 86400,
            fin=AHORA + 90000, causa=10, efecto=6)
        informada = alerta.informed_entity.add()
        informada.stop_id = "70800"
        # Y una nacional fuera de Aragón: no debe salir.
        alerta = _alerta(feed_renfe, "renfe-2", "Obras en Sevilla",
                         "No sale.", inicio=AHORA - 3600,
                         fin=AHORA + 3600)
        informada = alerta.informed_entity.add()
        informada.stop_id = "99999"
        contenido_gmv = _feed_gmv_sintetico().SerializeToString()
        with _mock_descarga_gmv(contenido_gmv), \
                _mock_feed_renfe(feed_renfe):
            respuesta = self.client.get("/api/v2/avisos")
        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.get_json()
        self.assertEqual(datos["total"], 3 + datos["fuentes"]["desvios"]["total"])
        self.assertEqual(
            [(a["fuente"], a["id"], a["vigente"])
             for a in datos["avisos"]
             if not a["id"].startswith("desvio-")],
            [("DGA/GMV", "gmv-1", True),
             ("DGA/GMV", "gmv-2", False),
             ("Renfe", "renfe-1", False)])
        tren = [a for a in datos["avisos"] if a["id"] == "renfe-1"][0]
        self.assertEqual(tren["modo"], "tren")
        self.assertEqual(tren["concesion"], "RENFE")
        self.assertEqual(tren["paradas"][0]["stop_id"], "renfe:70800")
        self.assertTrue(tren["paradas"][0]["identificada"])
        self.assertIsNotNone(tren["paradas"][0]["nombre"])
        self.assertIn("CC BY 4.0", datos["atribucion"])
        self.assertTrue(datos["fuentes"]["gmv"]["disponible"])
        self.assertEqual(datos["fuentes"]["gmv"]["total"], 2)
        self.assertEqual(datos["fuentes"]["gmv"]["entidades_feed"], 3)
        self.assertTrue(datos["fuentes"]["renfe"]["disponible"])
        self.assertEqual(datos["fuentes"]["renfe"]["total"], 1)
        # Entidades del feed nacional, no solo las de Aragón.
        self.assertEqual(datos["fuentes"]["renfe"]["entidades_feed"], 2)
        self.assertIsNone(datos["mensaje"])

    def test_endpoint_una_fuente_caida_no_dice_sin_avisos(self):
        with _mock_descarga_gmv(b"", status_code=0), \
                _mock_feed_renfe(_feed()):
            datos = self.client.get("/api/v2/avisos").get_json()
        self.assertEqual(datos["total"], datos["fuentes"]["desvios"]["total"])
        self.assertFalse(datos["fuentes"]["gmv"]["disponible"])
        self.assertTrue(datos["fuentes"]["renfe"]["disponible"])
        self.assertIn("Sin avisos de trenes",
                      datos["fuentes"]["renfe"]["mensaje"])
        # El mensaje global no afirma que no haya avisos: GMV no
        # se pudo comprobar.
        self.assertIn("No se pudo comprobar", datos["mensaje"])
        self.assertNotIn("Sin avisos ahora mismo", datos["mensaje"])


if __name__ == "__main__":
    unittest.main()
