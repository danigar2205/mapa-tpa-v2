"""Foto compartida del feed GTFS-RT (2026-12-13, 16:07 en vivo).

El arreglo anterior se publicó pero /api/v2/vehiculos seguía
devolviendo 503 en ~4,5 s aunque el registrador sí descargaba el
feed GMV (guardó un paso con redis_ok): en frío la petición
descargaba TripUpdates en serie dentro de su presupuesto de 4 s y
nunca llegaba a VehiclePositions, y los hilos abandonados por el
presupuesto seguían ocupando el lock del feed.

Ahora las rutas de usuario descargan bajo demanda como la v1
(caché corta de 15 s y foto compartida) y el registrador sondea
como mucho cada 60 s con backoff creciente si el feed falla o se
cuelga: nada de sondeo continuo cada 5 s, que en vivo colgó las
descargas GMV 34-52 s en Render mientras la v1 tardaba 1,6 s.
"""
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import requests

from app import app, config, state
from app.gtfsrt import cliente

URL_VP = config.VEHICLES_ENDPOINTS[0]
URL_TU = config.TRIPUPDATES_ENDPOINTS[0]


def _limpiar():
    state.CACHE_RESPUESTAS_GTFSRT.clear()
    state.ULTIMO_ERROR_GTFSRT.clear()
    state.CACHE_GTFSRT_DESCARGANDO.clear()
    state.DESCARGA_GTFSRT_EN_CURSO.clear()
    state.CACHE_GTFSRT_REFRESCANDO.clear()
    state.FOTO_GTFSRT_ULTIMO_INTENTO.clear()
    state.BACKOFF_GTFSRT.clear()
    with state.FOTO_GTFSRT_COND:
        state.FOTO_GTFSRT.clear()


class FotoFeedTests(unittest.TestCase):
    def setUp(self):
        _limpiar()

    def tearDown(self):
        _limpiar()

    def test_foto_del_registrador_se_sirve_sin_descargar(self):
        # El registrador descarga fresco (sin permitir_obsoleta) y
        # deja la foto; la ruta de usuario la sirve al instante
        # aunque la red ya no responda.
        buena = SimpleNamespace(status_code=200, content=b"\n\x00feed")
        with mock.patch.object(state.session, "get", return_value=buena):
            cliente.obtener_respuesta_cacheada(
                URL_VP, "vehiclepositions", 5, {}, 8)

        def no_descargar(*args, **kwargs):
            raise AssertionError("la petición no debe descargar")

        with mock.patch.object(state.session, "get",
                               side_effect=no_descargar):
            t0 = time.time()
            r = cliente.obtener_respuesta_cacheada(
                URL_VP, "vehiclepositions", 5, {}, 8,
                permitir_obsoleta=True, espera_frio=9)
            self.assertLess(time.time() - t0, 0.5)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content, b"\n\x00feed")
        self.assertIsNotNone(r.antiguedad_segundos)

    def test_error_posterior_no_borra_la_foto(self):
        buena = SimpleNamespace(status_code=200, content=b"\n\x00feed")
        with mock.patch.object(state.session, "get", return_value=buena):
            cliente.obtener_respuesta_cacheada(
                URL_VP, "vehiclepositions", 5, {}, 8)
        # Caducan caché y foto (pero dentro de la antigüedad máxima)
        # y la siguiente descarga del registrador falla: la foto
        # buena sigue sirviéndose.
        clave = ("vehiclepositions", URL_VP)
        state.CACHE_RESPUESTAS_GTFSRT[clave]["timestamp"] -= 30
        with state.FOTO_GTFSRT_COND:
            state.FOTO_GTFSRT[clave]["timestamp"] -= 30
        with mock.patch.object(
                state.session, "get",
                side_effect=requests.Timeout("sin respuesta")):
            r_error = cliente.obtener_respuesta_cacheada(
                URL_VP, "vehiclepositions", 5, {}, 8)
            self.assertEqual(r_error.status_code, 0)
            r = cliente.obtener_respuesta_cacheada(
                URL_VP, "vehiclepositions", 5, {}, 8,
                permitir_obsoleta=True, espera_frio=0)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content, b"\n\x00feed")
        self.assertGreaterEqual(r.antiguedad_segundos, 30)

    def test_frio_espera_primera_descarga_en_segundo_plano(self):
        hilos = []

        def lento(*args, **kwargs):
            hilos.append(threading.current_thread().name)
            time.sleep(0.4)
            return SimpleNamespace(status_code=200, content=b"\n\x00feed")

        with mock.patch.object(state.session, "get", side_effect=lento):
            t0 = time.time()
            r = cliente.obtener_respuesta_cacheada(
                URL_VP, "vehiclepositions", 5, {}, 8,
                permitir_obsoleta=True, espera_frio=5)
            duracion = time.time() - t0
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content, b"\n\x00feed")
        # Esperó a la descarga, pero no descargó en este hilo.
        self.assertGreaterEqual(duracion, 0.4)
        self.assertTrue(hilos)
        self.assertNotIn(threading.current_thread().name, hilos)

    def test_error_solo_si_nunca_hubo_datos(self):
        with mock.patch.object(
                state.session, "get",
                side_effect=requests.Timeout("sin respuesta")) as get:
            t0 = time.time()
            r = cliente.obtener_respuesta_cacheada(
                URL_VP, "vehiclepositions", 5, {}, 8,
                permitir_obsoleta=True, espera_frio=0.6)
            duracion = time.time() - t0
        self.assertEqual(r.status_code, 0)
        self.assertEqual(r.content, b"")
        # Espera acotada y sin martillear la fuente.
        self.assertLess(duracion, 2.0)
        self.assertLessEqual(get.call_count, 2)

    def test_vehiculos_13443_desde_la_foto_sin_descargar(self):
        # Integración: foto de VehiclePositions con el coche 13443
        # (como la que deja el registrador) y red caída después:
        # /api/v2/vehiculos lo sirve igual, sin 503.
        from google.transit import gtfs_realtime_pb2

        dataset = state.obtener_dataset_gtfs("T05")
        route_id = next(
            rid for rid, info in dataset["map"]["routes"].items()
            if info.get("short_name") == "T05-01")
        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        entidad = feed.entity.add()
        entidad.id = "ent-13443"
        entidad.vehicle.trip.trip_id = "trip-13443"
        entidad.vehicle.trip.route_id = route_id
        entidad.vehicle.vehicle.id = "veh-13443"
        entidad.vehicle.vehicle.label = "13443"
        entidad.vehicle.position.latitude = 41.65
        entidad.vehicle.position.longitude = -0.88
        contenido = feed.SerializeToString()

        vacio = gtfs_realtime_pb2.FeedMessage()
        vacio.header.gtfs_realtime_version = "2.0"
        contenido_vacio = vacio.SerializeToString()

        def descargar(url, **kwargs):
            if "vehiclepositions" in url:
                return SimpleNamespace(status_code=200, content=contenido)
            return SimpleNamespace(status_code=200,
                                   content=contenido_vacio)

        # Tick del registrador: deja las fotos de ambos feeds.
        with mock.patch.object(state.session, "get",
                               side_effect=descargar):
            cliente.obtener_respuesta_cacheada(URL_VP, "vehiclepositions",
                                               5, {}, 8)
            cliente.obtener_respuesta_cacheada(URL_TU, "tripupdates",
                                               5, {}, 8)

        with mock.patch.object(
                state.session, "get",
                side_effect=requests.Timeout("sin respuesta")):
            r = app.test_client().get("/api/v2/vehiculos?concesion=T05")
        self.assertEqual(r.status_code, 200)
        buses = r.get_json()
        self.assertEqual([b["coche"] for b in buses], ["13443"])

    def test_descarga_como_v1_conexion_nueva(self):
        # En vivo 2026-12-13 16:16: v2 503 tras ~9,5 s y v1 1,6 s
        # con el 13443, mismas URLs GMV/cabeceras/timeout. La
        # descarga v2 elimina la diferencia de proceso: conexión
        # nueva por descarga (no reutilizar el keep-alive del pool
        # compartido), manteniendo
        # trust_env por defecto como la v1 (sin el proxy del
        # entorno GMV muere con SSLError, reproducido en local).
        self.assertTrue(state.session.trust_env)
        buena = SimpleNamespace(status_code=200, content=b"\n\x00feed")
        with mock.patch.object(state.session, "get",
                               return_value=buena) as get:
            cliente.obtener_respuesta_cacheada(
                URL_VP, "vehiclepositions", 5,
                {"User-Agent": "Mozilla/5.0"}, 8)
        cabeceras = get.call_args.kwargs["headers"]
        self.assertEqual(cabeceras["Connection"], "close")
        self.assertEqual(cabeceras["User-Agent"], "Mozilla/5.0")
        # Timeout (conexión, lectura) + límite duro total en
        # _descargar_con_limite_total: el escalar de requests no
        # acota DNS ni un goteo de bytes.
        self.assertEqual(get.call_args.kwargs["timeout"], (3.05, 8))

    def test_descarga_colgada_timeout_duro_y_error_visible(self):
        # Regresión 2026-12-13 16:20 en vivo (Render): hilo vivo,
        # ultimo_tick null y ultimo_error vacío: la descarga no
        # volvía nunca pese a timeout=8 (no acota DNS/goteo) y el
        # lock del feed quedaba tomado. Con límite duro total la
        # descarga se da por fallida, el error queda observable y
        # la llamada vuelve acotada.
        liberar = threading.Event()

        def colgada(*args, **kwargs):
            liberar.wait(timeout=30)
            return SimpleNamespace(status_code=200, content=b"\n\x00feed")

        sesion_vieja = state.session
        try:
            with mock.patch.object(state.session, "get",
                                   side_effect=colgada), \
                    mock.patch.object(cliente, "url_proxy_respaldo",
                                      return_value=None):
                t0 = time.time()
                r = cliente.obtener_respuesta_cacheada(
                    URL_VP, "vehiclepositions", 5, {}, 1)
                duracion = time.time() - t0
            self.assertEqual(r.status_code, 0)
            # Límite duro: timeout(1) + 4 s, no 30 s de la fuente.
            self.assertLess(duracion, 8)
            fallo = state.ULTIMO_ERROR_GTFSRT[("vehiclepositions", URL_VP)]
            self.assertEqual(fallo["tipo"], "TimeoutTotal")
            # Caché negativa larga: no acumular hilos abandonados
            # reintentando cada tick.
            entrada = state.CACHE_RESPUESTAS_GTFSRT[
                ("vehiclepositions", URL_VP)]
            self.assertGreaterEqual(entrada["ttl"], 45)
            # Ya no figura como descarga en curso.
            self.assertNotIn(("vehiclepositions", URL_VP),
                             state.DESCARGA_GTFSRT_EN_CURSO)
            # La sesión se rota: el pool viejo (pool_maxsize=2)
            # quedaba ocupado por descargas abandonadas y las
            # siguientes esperaban en su cola (2027-01-02).
            self.assertIsNot(state.session, sesion_vieja)
        finally:
            liberar.set()

    def test_ultimo_error_visible_en_estado_y_se_limpia(self):
        with mock.patch.object(
                state.session, "get",
                side_effect=requests.ConnectTimeout("sin respuesta")):
            cliente.obtener_respuesta_cacheada(
                URL_VP, "vehiclepositions", 5, {}, 8)
        r = app.test_client().get("/api/v2/estado")
        self.assertEqual(r.status_code, 200)
        fallo = r.get_json()["feeds_rt"]["T05"]["ultimo_error"][
            "vehiclepositions"]
        self.assertEqual(fallo["tipo"], "ConnectTimeout")
        self.assertIn("sin respuesta", fallo["mensaje"])
        self.assertEqual(fallo["status_code"], 0)
        self.assertIn("duracion_segundos", fallo)
        self.assertIn("hace_segundos", fallo)
        # Al recuperarse el feed (pasado el backoff), el error
        # deja de enseñarse.
        state.CACHE_RESPUESTAS_GTFSRT.clear()
        state.BACKOFF_GTFSRT.clear()
        buena = SimpleNamespace(status_code=200, content=b"\n\x00feed")
        with mock.patch.object(state.session, "get", return_value=buena):
            cliente.obtener_respuesta_cacheada(
                URL_VP, "vehiclepositions", 5, {}, 8)
        r = app.test_client().get("/api/v2/estado")
        self.assertEqual(
            r.get_json()["feeds_rt"]["T05"]["ultimo_error"], {})


    def test_backoff_creciente_y_puerta_sin_martillear(self):
        # Modelo v1: si GMV falla/se cuelga, backoff 1, 2, 5, 10
        # min y ninguna descarga más hasta que toque, venga del
        # registrador o de una petición de usuario.
        clave = ("vehiclepositions", URL_VP)
        with mock.patch.object(
                state.session, "get",
                side_effect=requests.Timeout("colgado")) as get:
            for espera in (60, 120, 300, 600, 600):
                r = cliente.obtener_respuesta_cacheada(
                    URL_VP, "vehiclepositions", 15, {}, 8)
                self.assertEqual(r.status_code, 0)
                restante = cliente.backoff_restante_segundos(clave)
                self.assertGreater(restante, espera - 5)
                self.assertLessEqual(restante, espera)
                # En backoff: ni fresco ni bajo demanda descargan.
                llamadas = get.call_count
                r2 = cliente.obtener_respuesta_cacheada(
                    URL_VP, "vehiclepositions", 15, {}, 8)
                self.assertEqual(r2.status_code, 0)
                self.assertGreater(r2.backoff_segundos, 0)
                r3 = cliente.obtener_respuesta_cacheada(
                    URL_VP, "vehiclepositions", 15, {}, 8,
                    permitir_obsoleta=True, espera_frio=9)
                self.assertEqual(r3.status_code, 0)
                self.assertEqual(get.call_count, llamadas)
                # Vence el backoff para el siguiente fallo.
                state.BACKOFF_GTFSRT[clave]["hasta_monotonic"] = \
                    time.monotonic() - 1
                state.CACHE_RESPUESTAS_GTFSRT.clear()
        # Al recuperarse, el backoff se limpia.
        buena = SimpleNamespace(status_code=200, content=b"\n\x00feed")
        with mock.patch.object(state.session, "get", return_value=buena):
            r = cliente.obtener_respuesta_cacheada(
                URL_VP, "vehiclepositions", 15, {}, 8)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(cliente.backoff_restante_segundos(clave), 0)
        self.assertNotIn(clave, state.BACKOFF_GTFSRT)

    def test_una_sola_descarga_a_la_vez_en_todo_el_proceso(self):
        # Registrador, refrescos y usuarios se serializan: nunca
        # dos descargas del feed en paralelo contra GMV.
        en_curso = 0
        maximo = 0
        bloqueo = threading.Lock()

        def lento(*args, **kwargs):
            nonlocal en_curso, maximo
            with bloqueo:
                en_curso += 1
                maximo = max(maximo, en_curso)
            time.sleep(0.25)
            with bloqueo:
                en_curso -= 1
            return SimpleNamespace(status_code=200, content=b"\n\x00feed")

        with mock.patch.object(state.session, "get", side_effect=lento):
            hilos = [
                threading.Thread(
                    target=cliente.obtener_respuesta_cacheada,
                    args=(URL_VP, "vehiclepositions", 15, {}, 8)),
                threading.Thread(
                    target=cliente.obtener_respuesta_cacheada,
                    args=(URL_TU, "tripupdates", 15, {}, 8)),
                threading.Thread(
                    target=cliente.obtener_respuesta_cacheada,
                    args=(URL_VP, "vehiclepositions", 15, {}, 8,
                          True, 5)),
            ]
            for hilo in hilos:
                hilo.start()
            for hilo in hilos:
                hilo.join(timeout=10)
        self.assertEqual(maximo, 1)

    def test_bajo_demanda_con_cache_corta(self):
        # Como la v1: con foto fresca (<15 s) no se descarga;
        # caducada, una petición de usuario dispara un solo
        # refresco en segundo plano y sirve la foto mientras.
        buena = SimpleNamespace(status_code=200, content=b"\n\x00feed")
        with mock.patch.object(state.session, "get",
                               return_value=buena) as get:
            cliente.obtener_respuesta_cacheada(
                URL_VP, "vehiclepositions", 15, {}, 8)
            self.assertEqual(get.call_count, 1)
            r = cliente.obtener_respuesta_cacheada(
                URL_VP, "vehiclepositions", 15, {}, 8,
                permitir_obsoleta=True, espera_frio=0)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(get.call_count, 1)
            # La foto caduca (>15 s): la siguiente petición sirve
            # la foto y refresca una vez en segundo plano.
            clave = ("vehiclepositions", URL_VP)
            state.CACHE_RESPUESTAS_GTFSRT[clave]["timestamp"] -= 20
            with state.FOTO_GTFSRT_COND:
                state.FOTO_GTFSRT[clave]["timestamp"] -= 20
            r = cliente.obtener_respuesta_cacheada(
                URL_VP, "vehiclepositions", 15, {}, 8,
                permitir_obsoleta=True, espera_frio=0)
            self.assertEqual(r.status_code, 200)
            limite = time.time() + 5
            while get.call_count < 2 and time.time() < limite:
                time.sleep(0.05)
            self.assertEqual(get.call_count, 2)

    def test_directa_caida_usa_proxy_v1_y_luego_no_la_reintenta(self):
        # 2027-01-02 en vivo: GMV se cuelga desde el servicio v2
        # en Render (12 s por feed, En vivo 503) mientras la v1
        # descarga el mismo feed. Respaldo por el proxy propio
        # de la v1; la directa queda en backoff y el siguiente
        # tick va al proxy sin volver a colgarse.
        llamadas = []

        def descargar(url, **kwargs):
            llamadas.append(url)
            if "proxy-rt" in url:
                return SimpleNamespace(status_code=200,
                                       content=b"\n\x00feed")
            raise requests.Timeout("directa colgada")

        with mock.patch.object(state.session, "get",
                               side_effect=descargar):
            r = cliente.obtener_respuesta_cacheada(
                URL_VP, "vehiclepositions", 5, {}, 8)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.content, b"\n\x00feed")
            self.assertEqual(len(llamadas), 2)
            self.assertIn("proxy-rt/gmv-vehiclepositions",
                          llamadas[1])
            # Foto servible a usuarios y directa en backoff.
            r2 = cliente.obtener_respuesta_cacheada(
                URL_VP, "vehiclepositions", 5, {}, 8,
                permitir_obsoleta=True, espera_frio=0)
            self.assertEqual(r2.status_code, 200)
            # Caducada la caché, el tick va solo al proxy.
            clave = ("vehiclepositions", URL_VP)
            state.CACHE_RESPUESTAS_GTFSRT[clave]["timestamp"] -= 30
            llamadas.clear()
            r3 = cliente.obtener_respuesta_cacheada(
                URL_VP, "vehiclepositions", 5, {}, 8)
            self.assertEqual(r3.status_code, 200)
            self.assertEqual(len(llamadas), 1)
            self.assertIn("proxy-rt", llamadas[0])


    def test_feed_empujado_se_sirve_sin_descargar_directo(self):
        # Empuje externo autenticado: la foto queda y el registro
        # la usa sin intentar la directa que se cuelga en Render.
        import os as _os
        from unittest import mock as _mock
        from google.transit import gtfs_realtime_pb2
        _feed = gtfs_realtime_pb2.FeedMessage()
        _feed.header.gtfs_realtime_version = "2.0"
        contenido = _feed.SerializeToString()
        with _mock.patch.dict(_os.environ,
                              {"CENTRO_GESTION_RUTA": "secreto-test"}):
            cliente_http = app.test_client()
            r = cliente_http.post(
                "/api/v2/feed-rt/ingesta/gmv-vehiclepositions",
                data=contenido,
                headers={"X-MapaTPA-Ingesta": "secreto-test"})
            self.assertEqual(r.status_code, 200)
            r_mal = cliente_http.post(
                "/api/v2/feed-rt/ingesta/gmv-vehiclepositions",
                data=contenido,
                headers={"X-MapaTPA-Ingesta": "malo"})
            self.assertEqual(r_mal.status_code, 401)

        def no_descargar(*args, **kwargs):
            raise AssertionError("no debe descargar directo")

        with mock.patch.object(state.session, "get",
                               side_effect=no_descargar):
            r2 = cliente.obtener_respuesta_cacheada(
                URL_VP, "vehiclepositions", 5, {}, 8)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.content, contenido)



if __name__ == "__main__":
    unittest.main()


class TestDiagnosticoRed(unittest.TestCase):
    def test_diag_red_reporta_fases_y_proceso_sin_lanzar(self):
        # Host inexistente: cada fase falla acotada y el
        # diagnóstico devuelve estructura completa sin lanzar.
        r = cliente.diagnostico_red_gmv(
            "https://no-existe-mapa-tpa.invalid/feed", timeout=1)
        self.assertIn("dns", r["fases"])
        self.assertIn("tcp_tls_primer_byte", r["fases"])
        self.assertEqual(
            set(r["descargas"]),
            {"urllib", "requests_nueva", "requests_compartida"})
        self.assertGreaterEqual(r["proceso"]["hilos_total"], 1)

    def test_diag_red_ruta_retirada(self):
        # Diagnóstico temporal retirado el 2026-12-29: ruta pública
        # que lanzaba sondas contra GMV en cada petición.
        respuesta = app.test_client().get("/api/v2/diag-red")
        self.assertEqual(respuesta.status_code, 404)
        self.assertEqual(
            respuesta.get_json()["codigo"], "NO_ENCONTRADO")
