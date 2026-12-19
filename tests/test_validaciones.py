import math
import os
import sys
import time
import app as app_module
import inspect
import unittest
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from unittest.mock import patch, Mock

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts")
)
from importar_gtfs import etiquetas_de_servicio
from app.api.v2 import _construir_mapa

from app import (
    app,
    state,
    validar_coordenadas,
    resolver_destino_y_parada,
    T05_ROUTE_NAMES,
    GTFS_T05_SCHEDULE,
    GTFS_DATASETS,
    servicio_activo_gtfs,
    segundos_horario_gtfs,
    obtener_destino_final_viaje_gtfs,
    obtener_ultima_parada_id_viaje_gtfs,
    es_ultima_parada_viaje_gtfs,
    resolver_destino_horario_gtfs,
    resolver_sentido_llegada_gtfs,
    obtener_respuesta_cacheada,
    CACHE_RESPUESTAS_GTFSRT,
    procesar_ocupacion,
    leer_campo_protobuf_opcional,
    convertir_velocidad_kmh,
    obtener_estimaciones_tripupdates,
    resolver_evento_horario_gtfs,
    formatear_retraso_gtfs,
    obtener_llegadas_en_tiempo_real,
)


def _proximo_dia_semana(dia_semana):
    """Próximo día con ese día de semana (0=lunes), estrictamente
    futuro (Europe/Madrid). Las fechas fijas caducan: el endpoint de
    horarios solo devuelve salidas por venir, así que un test con
    fecha de hoy falla en cuanto pasa la primera salida del día
    (p. ej. la T12-53 de Blesa sale a las 08:30). El servicio de cada
    día de semana es el mismo dentro de la vigencia del GTFS."""
    hoy = datetime.now(ZoneInfo("Europe/Madrid")).date()
    d = hoy + timedelta(days=1)
    while d.weekday() != dia_semana:
        d += timedelta(days=1)
    return d.isoformat()


MARTES = _proximo_dia_semana(1)
JUEVES = _proximo_dia_semana(3)
VIERNES = _proximo_dia_semana(4)
DOMINGO = _proximo_dia_semana(6)


class BuzonSugerenciasQuejasTests(unittest.TestCase):
    CONFIGURACION_SMTP = {
        "BUZON_SMTP_HOST": "smtp.test.local",
        "BUZON_SMTP_PORT": "587",
        "BUZON_SMTP_USER": "usuario@test.local",
        "BUZON_SMTP_PASSWORD": "secreto-de-prueba",
        "BUZON_EMAIL_DESTINO": "buzon@test.local",
        "BUZON_EMAIL_REMITENTE": "no-responder@test.local",
    }

    def setUp(self):
        app_module.BUZON_ULTIMO_ENVIO.clear()
        for categoria in app_module.BUZON_CUOTAS:
            app_module.BUZON_CUOTAS[categoria].clear()
        self.client = app.test_client()

    def test_estado_indica_buzon_no_configurado_sin_credenciales(self):
        with patch.dict(app_module.os.environ, {}, clear=True):
            respuesta = self.client.get("/api/buzon/estado")
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.get_json(), {"disponible": False})

    def test_estado_indica_disponible_con_api_key_de_resend_sin_smtp(self):
        with patch.dict(
            app_module.os.environ,
            {"BUZON_RESEND_API_KEY": "re_clave_de_prueba"},
            clear=True,
        ):
            respuesta = self.client.get("/api/buzon/estado")
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.get_json(), {"disponible": True})

    def test_configuracion_predeterminada_usa_gmail_y_el_destinatario_indicado(self):
        with patch.dict(
            app_module.os.environ,
            {"BUZON_SMTP_PASSWORD": "clave-de-aplicacion-de-prueba"},
            clear=True,
        ):
            configuracion = app_module.obtener_configuracion_buzon()

        self.assertEqual(configuracion["host"], "smtp.gmail.com")
        self.assertEqual(configuracion["puerto"], 587)
        self.assertEqual(configuracion["usuario"], "ribota2010@gmail.com")
        self.assertEqual(configuracion["destino"], "ribota2010@gmail.com")
        self.assertEqual(configuracion["remitente"], "ribota2010@gmail.com")
        self.assertFalse(configuracion["ssl"])

    def test_configuracion_elimina_espacios_de_la_contrasena_de_aplicacion(self):
        with patch.dict(
            app_module.os.environ,
            {"BUZON_SMTP_PASSWORD": "abcd efgh ijkl mnop"},
            clear=True,
        ):
            configuracion = app_module.obtener_configuracion_buzon()

        self.assertEqual(configuracion["password"], "abcdefghijklmnop")

    def test_envio_gmail_solo_necesita_la_contrasena_de_aplicacion_en_render(self):
        datos = {
            "tipo": "queja",
            "asunto": "Incidencia de prueba",
            "mensaje": "El menú de inicio tiene un problema que quiero comunicar.",
        }
        with (
            patch.dict(
                app_module.os.environ,
                {"BUZON_SMTP_PASSWORD": "clave-de-aplicacion-de-prueba"},
                clear=True,
            ),
            patch("app.api.buzon.smtplib.SMTP") as smtp,
        ):
            servidor = smtp.return_value.__enter__.return_value
            respuesta = self.client.post("/api/buzon", json=datos)

        self.assertEqual(respuesta.status_code, 200)
        mensaje = servidor.send_message.call_args.args[0]
        self.assertEqual(mensaje["To"], "ribota2010@gmail.com")
        self.assertEqual(mensaje["From"], "ribota2010@gmail.com")
        smtp.assert_called_once_with("smtp.gmail.com", 587, timeout=12)

    def test_envia_por_resend_https_sin_necesitar_smtp(self):
        datos = {
            "tipo": "sugerencia",
            "asunto": "Añadir aviso de incidencia",
            "mensaje": "Estaría bien mostrar un aviso cuando una línea no presta servicio.",
            "correo": "persona@example.com",
        }
        respuesta_api = type("RespuestaAPI", (), {
            "ok": True, "status_code": 200, "text": '{"id":"email-id"}'
        })()
        with (
            patch.dict(
                app_module.os.environ,
                {"BUZON_RESEND_API_KEY": "re_clave_de_prueba"},
                clear=True,
            ),
            patch("app.api.buzon.requests.post", return_value=respuesta_api) as post,
            patch("app.api.buzon.smtplib.SMTP") as smtp,
        ):
            respuesta = self.client.post("/api/buzon", json=datos)

        self.assertEqual(respuesta.status_code, 200)
        self.assertTrue(respuesta.get_json()["ok"])
        llamada = post.call_args
        self.assertEqual(llamada.args[0], "https://api.resend.com/emails")
        self.assertEqual(llamada.kwargs["headers"]["Authorization"], "Bearer re_clave_de_prueba")
        payload = llamada.kwargs["json"]
        self.assertEqual(payload["from"], "Mapa TPA <onboarding@resend.dev>")
        self.assertEqual(payload["to"], ["ribota2010@gmail.com"])
        self.assertEqual(payload["headers"]["Reply-To"], "persona@example.com")
        self.assertIn("Añadir aviso de incidencia", payload["text"])
        smtp.assert_not_called()

    def test_resend_no_retorna_exito_si_su_api_rechaza_el_envio(self):
        datos = {
            "tipo": "queja",
            "asunto": "No funciona el buscador",
            "mensaje": "El buscador de líneas no devuelve resultados al escribir.",
        }
        respuesta_api = type("RespuestaAPI", (), {
            "ok": False,
            "status_code": 403,
            "text": '{"message":"forbidden"}',
            "raise_for_status": lambda self: (_ for _ in ()).throw(
                app_module.requests.HTTPError("HTTP 403")
            ),
        })()
        with (
            patch.dict(
                app_module.os.environ,
                {"BUZON_RESEND_API_KEY": "re_clave_de_prueba"},
                clear=True,
            ),
            patch("app.api.buzon.requests.post", return_value=respuesta_api),
        ):
            respuesta = self.client.post("/api/buzon", json=datos)

        self.assertEqual(respuesta.status_code, 502)

    def test_no_acepta_mensajes_si_el_buzon_no_esta_configurado(self):
        with patch.dict(app_module.os.environ, {}, clear=True):
            respuesta = self.client.post("/api/buzon", json={
                "tipo": "queja",
                "asunto": "Problema con el mapa",
                "mensaje": "He encontrado un problema al consultar las paradas.",
            })
        self.assertEqual(respuesta.status_code, 503)

    def test_detecta_insultos_amenazas_y_variantes_disfrazadas(self):
        self.assertTrue(app_module.contenido_inadecuado_buzon(
            "El conductor es un GILIPOLLÁÁÁS"
        ))
        self.assertTrue(app_module.contenido_inadecuado_buzon(
            "Eres un g.i.l.i.p.o.l.l.a.s"
        ))
        self.assertTrue(app_module.contenido_inadecuado_buzon(
            "Te voy a matar"
        ))
        self.assertFalse(app_module.contenido_inadecuado_buzon(
            "El servicio no ha pasado por la parada y quiero comunicarlo."
        ))

    def test_bloquea_contenido_ofensivo_antes_de_contactar_con_proveedores(self):
        datos = {
            "tipo": "queja",
            "asunto": "Problema con el conductor",
            "mensaje": "El conductor es un gilipollas y no sirve para nada.",
        }
        entorno = {
            **self.CONFIGURACION_SMTP,
            "BUZON_RESEND_API_KEY": "re_clave_de_prueba",
        }
        with (
            patch.dict(app_module.os.environ, entorno, clear=True),
            patch("app.api.buzon.requests.post") as resend,
            patch("app.api.buzon.smtplib.SMTP") as smtp,
        ):
            respuesta = self.client.post("/api/buzon", json=datos)

        self.assertEqual(respuesta.status_code, 400)
        self.assertIn("lenguaje ofensivo", respuesta.get_json()["error"])
        resend.assert_not_called()
        smtp.assert_not_called()

    def test_permite_una_queja_firme_sin_insultos(self):
        datos = {
            "tipo": "queja",
            "asunto": "Servicio sin realizar",
            "mensaje": (
                "El autobús no pasó por la parada a la hora indicada y "
                "esto me ocasionó un retraso importante."
            ),
        }
        with (
            patch.dict(app_module.os.environ, self.CONFIGURACION_SMTP, clear=True),
            patch("app.api.buzon.smtplib.SMTP") as smtp,
        ):
            servidor = smtp.return_value.__enter__.return_value
            respuesta = self.client.post("/api/buzon", json=datos)

        self.assertEqual(respuesta.status_code, 200)
        servidor.send_message.assert_called_once()

    def test_limita_a_dos_envios_por_navegador_en_24_horas(self):
        ahora = 100000.0
        for numero in range(2):
            permitido, _ = app_module.comprobar_cuota_buzon(
                "a" * 32, "192.0.2.10", ahora + numero
            )
            self.assertTrue(permitido)
        permitido, minutos = app_module.comprobar_cuota_buzon(
            "a" * 32, "192.0.2.10", ahora + 4
        )
        self.assertFalse(permitido)
        self.assertGreater(minutos, 0)

    def test_limita_a_cinco_envios_por_ip_entre_navegadores(self):
        ahora = 200000.0
        for numero in range(5):
            permitido, _ = app_module.comprobar_cuota_buzon(
                f"{numero:032x}", "192.0.2.20", ahora + numero
            )
            self.assertTrue(permitido)
        permitido, _ = app_module.comprobar_cuota_buzon(
            "f" * 32, "192.0.2.20", ahora + 11
        )
        self.assertFalse(permitido)

    def test_cuota_se_reinicia_al_cumplirse_24_horas(self):
        ahora = 300000.0
        for numero in range(2):
            app_module.comprobar_cuota_buzon("b" * 32, "192.0.2.30", ahora + numero)
        permitido, _ = app_module.comprobar_cuota_buzon(
            "b" * 32, "192.0.2.30", ahora + app_module.BUZON_VENTANA_SEGUNDOS + 5
        )
        self.assertTrue(permitido)

    def test_cookie_de_dispositivo_es_http_only_y_persistente(self):
        datos = {
            "tipo": "sugerencia",
            "asunto": "Añadir un aviso visual",
            "mensaje": "Sería útil mostrar un aviso cuando se produzca una incidencia.",
        }
        with (
            patch.dict(app_module.os.environ, self.CONFIGURACION_SMTP, clear=True),
            patch("app.api.buzon.smtplib.SMTP") as smtp,
        ):
            smtp.return_value.__enter__.return_value.send_message.return_value = {}
            respuesta = self.client.post("/api/buzon", json=datos)
        self.assertEqual(respuesta.status_code, 200)
        cookie = respuesta.headers.get("Set-Cookie", "")
        self.assertIn("mapatpa_buzon_id=", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertIn("Max-Age=2592000", cookie)

    def test_valida_el_contenido_antes_de_contactar_con_smtp(self):
        with (
            patch.dict(app_module.os.environ, self.CONFIGURACION_SMTP, clear=True),
            patch("app.api.buzon.smtplib.SMTP") as smtp,
        ):
            respuesta = self.client.post("/api/buzon", json={
                "tipo": "queja",
                "asunto": "No",
                "mensaje": "Mensaje demasiado corto",
            })
        self.assertEqual(respuesta.status_code, 400)
        smtp.assert_not_called()

    def test_envia_sugerencia_por_correo_privado_y_usa_reply_to_opcional(self):
        datos = {
            "tipo": "sugerencia",
            "asunto": "Añadir más paradas al mapa",
            "mensaje": "Estaría bien incorporar las paradas de las próximas concesiones.",
            "nombre": "Usuario de prueba",
            "correo": "persona@example.com",
        }
        with (
            patch.dict(app_module.os.environ, self.CONFIGURACION_SMTP, clear=True),
            patch("app.api.buzon.smtplib.SMTP") as smtp,
        ):
            servidor = smtp.return_value.__enter__.return_value
            respuesta = self.client.post("/api/buzon", json=datos)

        self.assertEqual(respuesta.status_code, 200)
        self.assertTrue(respuesta.get_json()["ok"])
        smtp.assert_called_once_with("smtp.test.local", 587, timeout=12)
        servidor.starttls.assert_called_once()
        servidor.login.assert_called_once_with("usuario@test.local", "secreto-de-prueba")
        mensaje = servidor.send_message.call_args.args[0]
        self.assertEqual(mensaje["To"], "buzon@test.local")
        self.assertEqual(mensaje["Reply-To"], "persona@example.com")
        self.assertIn("Sugerencia", mensaje["Subject"])
        self.assertIn("Añadir más paradas al mapa", mensaje.get_content())

    def test_el_correo_de_contacto_es_opcional(self):
        datos = {
            "tipo": "queja",
            "asunto": "Error de horarios",
            "mensaje": "La hora de salida que se muestra no coincide con el horario.",
        }
        with (
            patch.dict(app_module.os.environ, self.CONFIGURACION_SMTP, clear=True),
            patch("app.api.buzon.smtplib.SMTP") as smtp,
        ):
            servidor = smtp.return_value.__enter__.return_value
            respuesta = self.client.post("/api/buzon", json=datos)
        self.assertEqual(respuesta.status_code, 200)
        mensaje = servidor.send_message.call_args.args[0]
        self.assertIsNone(mensaje.get("Reply-To"))

    def test_menu_incluye_buzon_con_formulario(self):
        # v2: el buzón es una vista propia (/buzon), no un modal: el
        # botón está en la barra de herramientas y el formulario se
        # pinta al navegar; envía a /api/v2/buzon.
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn('id="btn-abrir-buzon"', html)
        self.assertIn('id="form-buzon"', html)
        self.assertIn("Buzón de sugerencias y quejas", html)
        self.assertIn("fetchConTimeout('/api/v2/buzon'", html)
        self.assertIn('"/buzon"', html)
        self.assertNotIn('id="modal-buzon"', html)
        respuesta = self.client.get("/api/v2/buzon/estado")
        self.assertEqual(respuesta.status_code, 200)
        self.assertIn("disponible", respuesta.get_json())


class ValidarCoordenadasTests(unittest.TestCase):
    def test_acepta_coordenadas_cero(self):
        self.assertEqual(validar_coordenadas(0, 0), (0.0, 0.0))

    def test_acepta_limites_geograficos(self):
        self.assertEqual(validar_coordenadas(90, 180), (90.0, 180.0))
        self.assertEqual(validar_coordenadas(-90, -180), (-90.0, -180.0))

    def test_rechaza_valores_ausentes(self):
        self.assertIsNone(validar_coordenadas(None, 0))
        self.assertIsNone(validar_coordenadas(0, None))

    def test_rechaza_coordenadas_fuera_de_rango(self):
        self.assertIsNone(validar_coordenadas(91, 0))
        self.assertIsNone(validar_coordenadas(0, 181))
        self.assertIsNone(validar_coordenadas(-91, 0))
        self.assertIsNone(validar_coordenadas(0, -181))

    def test_rechaza_nan_e_infinito(self):
        self.assertIsNone(validar_coordenadas(math.nan, 0))
        self.assertIsNone(validar_coordenadas(0, math.inf))

    def test_rechaza_texto_no_numerico(self):
        self.assertIsNone(validar_coordenadas("norte", "oeste"))


class OcupacionYVelocidadGTFSRTTests(unittest.TestCase):
    def test_traduce_todos_los_estados_de_ocupacion_gtfs_rt(self):
        esperados = {
            0: "Vacío",
            1: "Asientos libres",
            2: "Pocos asientos",
            3: "Solo de pie",
            4: "Espacio muy reducido",
            5: "Lleno",
            6: "No admite pasajeros",
            7: "Sin datos",
            8: "No admite viajeros",
        }
        for valor, texto in esperados.items():
            with self.subTest(occupancy_status=valor):
                self.assertEqual(procesar_ocupacion(valor)[0], texto)

    def test_estado_ausente_no_se_confunde_con_autobus_vacio(self):
        from google.transit import gtfs_realtime_pb2

        vehiculo = gtfs_realtime_pb2.VehiclePosition()
        self.assertIsNone(leer_campo_protobuf_opcional(vehiculo, "occupancy_status"))
        vehiculo.occupancy_status = 0
        self.assertEqual(leer_campo_protobuf_opcional(vehiculo, "occupancy_status"), 0)
        self.assertEqual(procesar_ocupacion(None)[0], "Sin datos")

    def test_porcentaje_de_ocupacion_se_muestra_si_el_feed_lo_publica(self):
        self.assertEqual(
            procesar_ocupacion(7, 64),
            ("64% de ocupación", "gray"),
        )
        self.assertEqual(
            procesar_ocupacion(1, 64),
            ("Asientos libres (64%)", "green"),
        )
        self.assertEqual(procesar_ocupacion(1, -1)[0], "Asientos libres")
        self.assertEqual(procesar_ocupacion(1, 101)[0], "Asientos libres")

    def test_convierte_velocidad_de_metros_por_segundo_a_kmh(self):
        self.assertEqual(convertir_velocidad_kmh(10), 36.0)
        self.assertEqual(convertir_velocidad_kmh(0), 0.0)
        self.assertIsNone(convertir_velocidad_kmh(None))
        self.assertIsNone(convertir_velocidad_kmh(-1))
        self.assertIsNone(convertir_velocidad_kmh(float("nan")))

    def test_api_buses_incluye_ocupacion_y_velocidad_del_feed(self):
        from types import SimpleNamespace
        from google.transit import gtfs_realtime_pb2

        route_id = next(iter(GTFS_DATASETS["T05"]["map"]["routes"]))
        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        feed.header.incrementality = 0  # FULL_DATASET
        feed.header.timestamp = 1800000000
        entidad = feed.entity.add()
        entidad.id = "vehiculo-prueba"
        vehiculo = entidad.vehicle
        vehiculo.trip.route_id = route_id
        vehiculo.vehicle.id = "id-vehiculo-prueba"
        vehiculo.vehicle.label = "Coche 123"
        vehiculo.position.latitude = 41.0
        vehiculo.position.longitude = -1.0
        vehiculo.position.speed = 10.0
        vehiculo.occupancy_status = 2

        respuesta_feed = SimpleNamespace(
            status_code=200,
            content=feed.SerializeToString(),
        )
        with patch("app.gtfsrt.llegadas.obtener_estimaciones_tripupdates", return_value={}), \
             patch("app.gtfsrt.cliente.obtener_respuesta_cacheada", return_value=respuesta_feed):
            respuesta = app.test_client().get("/api/buses/t05")

        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.get_json()
        self.assertEqual(len(datos), 1)
        self.assertEqual(datos[0]["ocupacion"], "Pocos asientos")
        self.assertEqual(datos[0]["velocidad_kmh"], 36.0)

    def test_api_buses_prioriza_trip_id_si_el_id_del_vehiculo_se_repite(self):
        from types import SimpleNamespace
        from google.transit import gtfs_realtime_pb2

        route_id = next(iter(GTFS_DATASETS["T05"]["map"]["routes"]))
        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        feed.header.incrementality = 0
        feed.header.timestamp = 1800000000
        entidad = feed.entity.add()
        entidad.id = "vehiculo-trip-test"
        vehiculo = entidad.vehicle
        vehiculo.trip.route_id = route_id
        vehiculo.trip.trip_id = "trip-correcto"
        vehiculo.vehicle.id = "vehicle-compartido"
        vehiculo.position.latitude = 41.0
        vehiculo.position.longitude = -1.0

        respuesta_feed = SimpleNamespace(
            status_code=200,
            content=feed.SerializeToString(),
        )
        estimaciones = {
            "vehicle-compartido": {
                "retraso": "+99 min retraso",
                "retraso_segundos": 5940,
            },
            "trip-correcto": {
                "retraso": "+3 min retraso",
                "retraso_segundos": 180,
            },
        }
        with (
            patch("app.gtfsrt.llegadas.obtener_estimaciones_tripupdates", return_value=estimaciones),
            patch("app.gtfsrt.cliente.obtener_respuesta_cacheada", return_value=respuesta_feed),
        ):
            respuesta = app.test_client().get("/api/buses/t05")

        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.get_json()[0]["retraso"], "+3 min retraso")

    def test_api_buses_combina_autobuses_de_varios_proveedores(self):
        from types import SimpleNamespace
        from google.transit import gtfs_realtime_pb2

        route_id = next(iter(GTFS_DATASETS["T05"]["map"]["routes"]))
        respuestas = []
        for indice in range(2):
            feed = gtfs_realtime_pb2.FeedMessage()
            feed.header.gtfs_realtime_version = "2.0"
            feed.header.incrementality = 0
            feed.header.timestamp = 1800000000
            entidad = feed.entity.add()
            entidad.id = "feed-" + str(indice)
            entidad.vehicle.trip.route_id = route_id
            entidad.vehicle.trip.trip_id = "trip-" + str(indice)
            entidad.vehicle.vehicle.id = "vehicle-" + str(indice)
            entidad.vehicle.position.latitude = 41.0 + indice * 0.1
            entidad.vehicle.position.longitude = -1.0 - indice * 0.1
            respuestas.append(SimpleNamespace(
                status_code=200,
                content=feed.SerializeToString(),
            ))

        # Dos proveedores inyectados: en config solo queda GMV
        # (Sintram dejó de ser un feed el 2026-12-13), pero la
        # fusión de proveedores se conserva.
        fuentes = {"T05": {
            "vehiclepositions": ["https://a.example/vp",
                                 "https://b.example/vp"],
            "tripupdates": [],
        }}
        with (
            patch("app.gtfsrt.llegadas.obtener_estimaciones_tripupdates", return_value={}),
            patch("app.config.FUENTES_GTFSRT_POR_CONCESION", fuentes),
            patch("app.gtfsrt.cliente.obtener_respuesta_cacheada", side_effect=respuestas),
        ):
            respuesta = app.test_client().get("/api/buses/t05")

        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.get_json()
        self.assertEqual(len(datos), 2)
        self.assertEqual({bus["id"] for bus in datos}, {"vehicle-0", "vehicle-1"})

    def test_api_buses_distingue_feed_vacio_de_fallo_de_conexion(self):
        from types import SimpleNamespace

        with (
            patch("app.gtfsrt.llegadas.obtener_estimaciones_tripupdates", return_value={}),
            patch(
                "app.gtfsrt.cliente.obtener_respuesta_cacheada",
                return_value=SimpleNamespace(status_code=0, content=b""),
            ),
        ):
            respuesta = app.test_client().get("/api/buses/t05")

        self.assertEqual(respuesta.status_code, 503)
        self.assertIn("error", respuesta.get_json())

    def test_api_buses_devuelve_varios_autobuses_con_identificadores_distintos(self):
        from types import SimpleNamespace
        from google.transit import gtfs_realtime_pb2

        route_id = next(iter(GTFS_DATASETS["T05"]["map"]["routes"]))
        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        feed.header.incrementality = 0
        feed.header.timestamp = 1800000000
        ids = []
        for indice in range(3):
            entidad = feed.entity.add()
            entidad.id = "feed-vehicle-" + str(indice)
            ids.append(entidad.id)
            vehiculo = entidad.vehicle
            vehiculo.trip.route_id = route_id
            # Deliberadamente sin VehicleDescriptor.id ni label:
            # el identificador de FeedEntity debe mantenerlos separados.
            vehiculo.position.latitude = 41.0 + indice * 0.01
            vehiculo.position.longitude = -1.0 - indice * 0.01

        respuesta_feed = SimpleNamespace(
            status_code=200,
            content=feed.SerializeToString(),
        )
        with (
            patch("app.gtfsrt.llegadas.obtener_estimaciones_tripupdates", return_value={}),
            patch("app.gtfsrt.cliente.obtener_respuesta_cacheada", return_value=respuesta_feed),
        ):
            respuesta = app.test_client().get("/api/buses/t05")

        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.get_json()
        self.assertEqual(len(datos), 3)
        self.assertEqual({bus["id"] for bus in datos}, set(ids))
        self.assertEqual(len({bus["id"] for bus in datos}), 3)

    def test_api_buses_no_inventa_ocupacion_ni_velocidad_ausentes(self):
        from types import SimpleNamespace
        from google.transit import gtfs_realtime_pb2

        route_id = next(iter(GTFS_DATASETS["T05"]["map"]["routes"]))
        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        feed.header.incrementality = 0  # FULL_DATASET
        feed.header.timestamp = 1800000000
        entidad = feed.entity.add()
        entidad.id = "vehiculo-sin-datos"
        vehiculo = entidad.vehicle
        vehiculo.trip.route_id = route_id
        vehiculo.vehicle.id = "id-vehiculo-sin-datos"
        vehiculo.position.latitude = 41.0
        vehiculo.position.longitude = -1.0

        respuesta_feed = SimpleNamespace(
            status_code=200,
            content=feed.SerializeToString(),
        )
        with patch("app.gtfsrt.llegadas.obtener_estimaciones_tripupdates", return_value={}), \
             patch("app.gtfsrt.cliente.obtener_respuesta_cacheada", return_value=respuesta_feed):
            respuesta = app.test_client().get("/api/buses/t05")

        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.get_json()
        self.assertEqual(len(datos), 1)
        self.assertEqual(datos[0]["ocupacion"], "Sin datos")
        self.assertIsNone(datos[0]["velocidad_kmh"])
        self.assertEqual(datos[0]["retraso"], "Sin datos")
        self.assertIsNone(datos[0]["retraso_segundos"])


class DetalleViajeEnVivoTests(unittest.TestCase):
    """Detalle de un viaje en vivo: recorrido con horas programadas y
    estimadas, vehículo y sentido. Base del panel del autobús del mapa
    en vivo de la v2."""

    TRIP_ID = "eacf132d-b4b5-451e-aaef-b9c0b7e5444e"

    def setUp(self):
        self.client = app.test_client()

    def _viaje_t05(self):
        return [
            registro for registro in
            GTFS_DATASETS["T05"]["schedule"]["stop_times"]
            if registro["trip_id"] == self.TRIP_ID
        ]

    def _feed_vacio(self):
        from google.transit import gtfs_realtime_pb2
        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        feed.header.incrementality = 0
        feed.header.timestamp = int(time.time())
        return feed

    def _feeds_con_datos(self):
        from types import SimpleNamespace
        from google.transit import gtfs_realtime_pb2

        registros = self._viaje_t05()
        primera = registros[0]
        segunda = registros[1]
        ahora = int(time.time())
        # El viaje circula LXV (lunes/miércoles/viernes): si hoy no
        # tiene servicio, el resolutor elige el instante programado
        # activo más cercano (otro día) y el retraso sale desplazado
        # un día entero. El evento simulado se construye para el
        # próximo día con servicio del viaje (máx. 7 días).
        servicios = {r["service_id"] for r in registros}
        hoy = datetime.now(ZoneInfo("Europe/Madrid")).date()
        fecha_evento = None
        for desplazamiento in range(7):
            candidata = hoy + timedelta(days=desplazamiento)
            if any(servicio_activo_gtfs(
                    sid, candidata, GTFS_T05_SCHEDULE)
                   for sid in servicios):
                fecha_evento = candidata
                break
        self.assertIsNotNone(
            fecha_evento, "el viaje no tiene servicio en 7 días")
        programada_segunda = datetime.combine(
            fecha_evento,
            datetime.strptime(segunda["departure_time"], "%H:%M:%S").time(),
            tzinfo=ZoneInfo("Europe/Madrid"),
        )

        feed_tu = self._feed_vacio()
        entidad = feed_tu.entity.add()
        entidad.id = "tu-prueba"
        tu = entidad.trip_update
        tu.trip.trip_id = self.TRIP_ID
        tu.trip.route_id = primera["route_id"]
        # Primera parada: solo delay (+3 min) -> estimada = programada + 3.
        stu = tu.stop_time_update.add()
        stu.stop_id = primera["stop_id"]
        stu.arrival.delay = 180
        # Segunda parada: hora absoluta = programada + 5 min.
        stu2 = tu.stop_time_update.add()
        stu2.stop_id = segunda["stop_id"]
        stu2.arrival.time = int(
            (programada_segunda + timedelta(minutes=5)).timestamp()
        )

        feed_vp = self._feed_vacio()
        entidad_vp = feed_vp.entity.add()
        entidad_vp.id = "vp-prueba"
        vehiculo = entidad_vp.vehicle
        vehiculo.trip.trip_id = self.TRIP_ID
        vehiculo.trip.route_id = primera["route_id"]
        vehiculo.vehicle.id = "veh-prueba"
        vehiculo.vehicle.label = "Coche 7"
        vehiculo.position.latitude = 41.6
        vehiculo.position.longitude = -0.9
        vehiculo.position.speed = 12.0
        vehiculo.timestamp = ahora - 30

        def fake_cache(url, familia, ttl, headers, timeout, **kwargs):
            if familia == "tripupdates":
                return SimpleNamespace(
                    status_code=200,
                    content=feed_tu.SerializeToString(),
                )
            if familia == "vehiclepositions":
                return SimpleNamespace(
                    status_code=200,
                    content=feed_vp.SerializeToString(),
                )
            return SimpleNamespace(status_code=0, content=b"")

        return fake_cache

    def test_api_viaje_devuelve_recorrido_con_estimadas_y_vehiculo(self):
        with patch(
            "app.gtfsrt.cliente.obtener_respuesta_cacheada",
            side_effect=self._feeds_con_datos(),
        ):
            respuesta = self.client.get(f"/api/viaje/T05/{self.TRIP_ID}")

        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.get_json()
        self.assertEqual(datos["linea"], "T05-01")
        # El sentido es la localidad del término, nunca el headsign
        # genérico del corredor.
        self.assertIn(datos["destino"], ("Fraga", "Zaragoza"))
        self.assertNotIn("por Pueblos", datos["destino"])
        self.assertEqual(
            len(datos["paradas"]), len(self._viaje_t05())
        )
        primera = datos["paradas"][0]
        self.assertEqual(primera["programada"], "07:30")
        self.assertEqual(primera["estimada"], "07:33")
        self.assertEqual(primera["retraso_segundos"], 180)
        segunda = datos["paradas"][1]
        self.assertIsNotNone(segunda["estimada"])
        self.assertEqual(segunda["retraso_segundos"], 300)
        self.assertIsNotNone(datos["vehiculo"])
        self.assertEqual(datos["vehiculo"]["coche"], "Coche 7")
        self.assertEqual(datos["vehiculo"]["velocidad_kmh"], 43.2)
        self.assertIsNotNone(datos["vehiculo"]["timestamp"])

    def test_api_viaje_sin_datos_en_vivo_no_inventa_estimaciones(self):
        from types import SimpleNamespace

        feed_vacio = self._feed_vacio()

        def fake_cache(url, familia, ttl, headers, timeout, **kwargs):
            return SimpleNamespace(
                status_code=200, content=feed_vacio.SerializeToString()
            )

        with patch(
            "app.gtfsrt.cliente.obtener_respuesta_cacheada", side_effect=fake_cache
        ):
            respuesta = self.client.get(f"/api/viaje/T05/{self.TRIP_ID}")

        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.get_json()
        self.assertEqual(datos["retraso"], "Sin datos")
        self.assertIsNone(datos["retraso_segundos"])
        self.assertIsNone(datos["vehiculo"])
        for parada in datos["paradas"]:
            self.assertIsNotNone(parada["programada"])
            self.assertIsNone(parada["estimada"])
            self.assertIsNone(parada["retraso_segundos"])

    def test_api_viaje_marca_la_proxima_parada_con_estimacion_futura(self):
        from types import SimpleNamespace
        from google.transit import gtfs_realtime_pb2

        registros = self._viaje_t05()
        primera = registros[0]
        ahora = int(time.time())
        feed_tu = self._feed_vacio()
        entidad = feed_tu.entity.add()
        entidad.id = "tu-futura"
        tu = entidad.trip_update
        tu.trip.trip_id = self.TRIP_ID
        tu.trip.route_id = primera["route_id"]
        stu = tu.stop_time_update.add()
        stu.stop_id = primera["stop_id"]
        stu.arrival.time = ahora + 3600

        feed_vacio = self._feed_vacio()

        def fake_cache(url, familia, ttl, headers, timeout, **kwargs):
            if familia == "tripupdates":
                return SimpleNamespace(
                    status_code=200,
                    content=feed_tu.SerializeToString(),
                )
            return SimpleNamespace(
                status_code=200, content=feed_vacio.SerializeToString()
            )

        with patch(
            "app.gtfsrt.cliente.obtener_respuesta_cacheada", side_effect=fake_cache
        ):
            respuesta = self.client.get(f"/api/viaje/T05/{self.TRIP_ID}")

        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.get_json()
        self.assertEqual(datos["paradas"][0]["estado"], "proxima")
        self.assertIsNotNone(datos["paradas"][0]["estimada"])

    def test_api_viaje_404_para_viaje_y_concesion_desconocidos(self):
        respuesta = self.client.get("/api/viaje/T05/viaje-inexistente")
        self.assertEqual(respuesta.status_code, 404)
        respuesta = self.client.get(f"/api/viaje/T99/{self.TRIP_ID}")
        self.assertEqual(respuesta.status_code, 404)

    def test_api_buses_incluye_timestamp_del_feed_cuando_lo_publica(self):
        from types import SimpleNamespace
        from google.transit import gtfs_realtime_pb2

        route_id = next(iter(GTFS_DATASETS["T05"]["map"]["routes"]))
        ahora = int(time.time())
        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        feed.header.incrementality = 0
        feed.header.timestamp = ahora
        entidad = feed.entity.add()
        entidad.id = "vehiculo-con-timestamp"
        vehiculo = entidad.vehicle
        vehiculo.trip.route_id = route_id
        vehiculo.vehicle.id = "id-vehiculo-timestamp"
        vehiculo.position.latitude = 41.0
        vehiculo.position.longitude = -1.0
        vehiculo.timestamp = ahora - 45

        respuesta_feed = SimpleNamespace(
            status_code=200, content=feed.SerializeToString()
        )
        with patch("app.gtfsrt.llegadas.obtener_estimaciones_tripupdates", return_value={}), \
             patch("app.gtfsrt.cliente.obtener_respuesta_cacheada", return_value=respuesta_feed):
            respuesta = app.test_client().get("/api/buses/t05")

        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.get_json()[0]["timestamp"], ahora - 45)


class RetrasosGTFSRTTests(unittest.TestCase):
    def _horario(self, fecha, trip_ids):
        fecha_texto = fecha.strftime("%Y%m%d")
        registros = []
        for trip_id in trip_ids:
            registros.append({
                "trip_id": trip_id,
                "stop_id": "parada-prueba",
                "service_id": "servicio-prueba",
                "arrival_time": "10:00:00",
                "departure_time": "10:00:00",
                "route_id": "ruta-prueba",
            })
        return {
            "routes": {"ruta-prueba": {
                "short_name": "T05-01",
                "long_name": "Destino",
            }},
            "services": {"servicio-prueba": {
                "start_date": fecha_texto,
                "end_date": fecha_texto,
                "monday": "1", "tuesday": "1", "wednesday": "1",
                "thursday": "1", "friday": "1", "saturday": "1",
                "sunday": "1",
            }},
            "exceptions": [],
            "stop_times": registros,
        }

    def test_hora_absoluta_calcula_retraso_y_time_prevalece_sobre_delay(self):
        hoy = datetime.now(ZoneInfo("Europe/Madrid")).date()
        programada = datetime.combine(
            hoy, datetime.strptime("10:00", "%H:%M").time(),
            tzinfo=ZoneInfo("Europe/Madrid")
        )
        estimada = programada + timedelta(minutes=7)
        horario = self._horario(hoy, ["viaje-prueba"])

        instante, retraso = resolver_evento_horario_gtfs(
            horario,
            "viaje-prueba",
            "parada-prueba",
            tipo_evento="arrival",
            timestamp_evento=int(estimada.timestamp()),
            delay_evento=60,  # Si también hay time, manda la hora absoluta.
            fecha_servicio=hoy,
            ahora=programada.timestamp() - 3600,
        )

        self.assertEqual(instante, int(estimada.timestamp()))
        self.assertEqual(retraso, 420)

    def test_hora_absoluta_calcula_adelanto_con_signo_negativo(self):
        hoy = datetime.now(ZoneInfo("Europe/Madrid")).date()
        programada = datetime.combine(
            hoy, datetime.strptime("10:00", "%H:%M").time(),
            tzinfo=ZoneInfo("Europe/Madrid")
        )
        estimada = programada - timedelta(minutes=4)
        horario = self._horario(hoy, ["viaje-prueba"])

        instante, retraso = resolver_evento_horario_gtfs(
            horario,
            "viaje-prueba",
            "parada-prueba",
            timestamp_evento=int(estimada.timestamp()),
            fecha_servicio=hoy,
            ahora=programada.timestamp() - 3600,
        )

        self.assertEqual(instante, int(estimada.timestamp()))
        self.assertEqual(retraso, -240)

    def test_evento_solo_con_delay_reconstruye_la_hora_estimada(self):
        hoy = datetime.now(ZoneInfo("Europe/Madrid")).date()
        programada = datetime.combine(
            hoy, datetime.strptime("10:00", "%H:%M").time(),
            tzinfo=ZoneInfo("Europe/Madrid")
        )
        horario = self._horario(hoy, ["viaje-prueba"])

        instante, retraso = resolver_evento_horario_gtfs(
            horario,
            "viaje-prueba",
            "parada-prueba",
            tipo_evento="arrival",
            delay_evento=300,
            fecha_servicio=hoy,
            ahora=programada.timestamp() - 3600,
        )

        self.assertEqual(instante, int((programada + timedelta(minutes=5)).timestamp()))
        self.assertEqual(retraso, 300)

    def test_sin_estimacion_no_se_muestra_como_en_hora(self):
        self.assertEqual(formatear_retraso_gtfs(None), "Sin datos")
        self.assertEqual(formatear_retraso_gtfs(0), "En hora")
        self.assertEqual(formatear_retraso_gtfs(20), "En hora")
        # Criterio de Daniel (2026-12-19): en hora hasta ±2 min.
        self.assertEqual(formatear_retraso_gtfs(-120), "En hora")
        self.assertEqual(formatear_retraso_gtfs(120), "En hora")
        self.assertEqual(formatear_retraso_gtfs(-121), "-2 min adelanto")
        self.assertEqual(formatear_retraso_gtfs(121), "+2 min retraso")
        self.assertEqual(formatear_retraso_gtfs(300), "+5 min retraso")
        self.assertEqual(formatear_retraso_gtfs(-180), "-3 min adelanto")

    def test_tripupdates_asigna_retraso_adelanto_y_sin_datos_a_cada_viaje(self):
        from types import SimpleNamespace
        from google.transit import gtfs_realtime_pb2

        hoy = datetime.now(ZoneInfo("Europe/Madrid")).date()
        base = datetime.combine(
            hoy, datetime.strptime("08:00", "%H:%M").time(),
            tzinfo=ZoneInfo("Europe/Madrid")
        )
        ahora = base.timestamp()
        programada = datetime.combine(
            hoy, datetime.strptime("10:00", "%H:%M").time(),
            tzinfo=ZoneInfo("Europe/Madrid")
        )
        route_id = next(iter(GTFS_DATASETS["T05"]["map"]["routes"]))
        ids = ("viaje-tarde", "viaje-adelantado", "viaje-sin-horario")
        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        feed.header.incrementality = 0
        feed.header.timestamp = int(ahora)

        for trip_id, delta_segundos in (
            ("viaje-tarde", 420),
            ("viaje-adelantado", -240),
            ("viaje-sin-horario", 600),
        ):
            entidad = feed.entity.add()
            entidad.id = "entidad-" + trip_id
            actualizacion = entidad.trip_update
            actualizacion.trip.route_id = route_id
            actualizacion.trip.trip_id = trip_id
            actualizacion.trip.start_date = hoy.strftime("%Y%m%d")
            actualizacion.vehicle.id = "bus-" + trip_id
            parada = actualizacion.stop_time_update.add()
            parada.stop_id = "parada-prueba"
            parada.arrival.time = int(
                (programada + timedelta(seconds=delta_segundos)).timestamp()
            )
            if trip_id == "viaje-tarde":
                parada.arrival.delay = 60  # La hora absoluta (7 min) prevalece.

        dataset = {
            "map": {"routes": {route_id: {
                "short_name": "T05-01",
                "long_name": "Origen - Destino",
            }}},
            "lookup": {"trips": {}},
            "schedule": self._horario(
                hoy, ["viaje-tarde", "viaje-adelantado"]
            ),
        }
        respuesta_feed = SimpleNamespace(
            status_code=200,
            content=feed.SerializeToString(),
        )
        with (
            patch("app.state.obtener_dataset_gtfs", return_value=dataset),
            patch("app.gtfsrt.cliente.obtener_respuesta_cacheada", return_value=respuesta_feed),
            patch("app.time.time", return_value=ahora),
            patch("app.gtfsrt.cliente.resolver_destino_y_parada", return_value=("Destino", "Próxima parada")),
        ):
            estimaciones = obtener_estimaciones_tripupdates("T05")

        self.assertEqual(estimaciones["bus-viaje-tarde"]["retraso"], "+7 min retraso")
        self.assertEqual(estimaciones["bus-viaje-adelantado"]["retraso"], "-4 min adelanto")
        self.assertEqual(estimaciones["bus-viaje-sin-horario"]["retraso"], "Sin datos")
        self.assertEqual(estimaciones["viaje-tarde"]["retraso_segundos"], 420)
        self.assertEqual(estimaciones["viaje-adelantado"]["retraso_segundos"], -240)

    def test_api_llegadas_marca_como_pasado_un_viaje_adelantado(self):
        from types import SimpleNamespace
        from google.transit import gtfs_realtime_pb2

        hoy = datetime.now(ZoneInfo("Europe/Madrid")).date()
        ahora_dt = datetime.combine(
            hoy, datetime.strptime("08:10", "%H:%M").time(),
            tzinfo=ZoneInfo("Europe/Madrid")
        )
        ahora = ahora_dt.timestamp()
        salida_real = datetime.combine(
            hoy, datetime.strptime("08:05", "%H:%M").time(),
            tzinfo=ZoneInfo("Europe/Madrid")
        )
        route_id = next(iter(GTFS_DATASETS["T05"]["map"]["routes"]))
        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        feed.header.incrementality = 0
        feed.header.timestamp = int(ahora)
        entidad = feed.entity.add()
        entidad.id = "entidad-viaje-adelantado"
        actualizacion = entidad.trip_update
        actualizacion.trip.route_id = route_id
        actualizacion.trip.trip_id = "viaje-adelantado"
        actualizacion.trip.start_date = hoy.strftime("%Y%m%d")
        parada = actualizacion.stop_time_update.add()
        parada.stop_id = "parada-prueba"
        # La salida real prevalece sobre arrival para la tabla de salidas.
        parada.arrival.time = int(datetime.combine(
            hoy, datetime.strptime("08:04", "%H:%M").time(),
            tzinfo=ZoneInfo("Europe/Madrid")
        ).timestamp())
        parada.departure.time = int(salida_real.timestamp())

        horario = self._horario(hoy, ["viaje-adelantado"])
        horario["stop_times"][0]["arrival_time"] = "08:15:00"
        horario["stop_times"][0]["departure_time"] = "08:15:00"
        dataset = {
            "map": {
                "routes": {route_id: {
                    "short_name": "T05-01",
                    "long_name": "Origen - Destino",
                }},
                "stops": {"T05-01": [{"id": "parada-prueba"}]},
            },
            "lookup": {"trips": {}},
            "schedule": horario,
            "has_map": True,
            "has_schedules": True,
            "has_realtime": True,
        }
        respuesta_feed = SimpleNamespace(
            status_code=200,
            content=feed.SerializeToString(),
        )
        with (
            patch("app.state.obtener_dataset_gtfs", return_value=dataset),
            patch("app.gtfsrt.cliente.obtener_respuesta_cacheada", return_value=respuesta_feed),
            patch("app.time.time", return_value=ahora),
            patch("app.gtfsrt.cliente.resolver_destino_y_parada", return_value=("Destino", "Parada")),
        ):
            respuesta = app.test_client().get(
                "/api/paradas/parada-prueba/llegadas?concesion=T05"
            )

        self.assertEqual(respuesta.status_code, 200)
        llegadas = respuesta.get_json()["llegadas"]
        self.assertEqual(len(llegadas), 1)
        self.assertTrue(llegadas[0]["pasado"])
        self.assertEqual(llegadas[0]["timestamp"], int(salida_real.timestamp()))
        self.assertEqual(llegadas[0]["retraso_segundos"], -600)

    def test_llegadas_marca_pasada_si_el_feed_ya_solo_trae_posteriores(self):
        # GMV retira la parada al pasar: el viaje sigue en el feed
        # con la parada siguiente, pero la objetivo ya no viene.
        # Debe salir marca pasado:true para retirar la programada
        # futura de una expedición adelantada.
        from types import SimpleNamespace
        from google.transit import gtfs_realtime_pb2

        hoy = datetime.now(ZoneInfo("Europe/Madrid")).date()
        ahora_dt = datetime.combine(
            hoy, datetime.strptime("08:10", "%H:%M").time(),
            tzinfo=ZoneInfo("Europe/Madrid"))
        ahora = ahora_dt.timestamp()
        route_id = next(iter(GTFS_DATASETS["T05"]["map"]["routes"]))
        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        feed.header.incrementality = 0
        feed.header.timestamp = int(ahora)
        entidad = feed.entity.add()
        entidad.id = "entidad-ya-paso"
        actualizacion = entidad.trip_update
        actualizacion.trip.route_id = route_id
        actualizacion.trip.trip_id = "viaje-ya-paso"
        actualizacion.trip.start_date = hoy.strftime("%Y%m%d")
        posterior = actualizacion.stop_time_update.add()
        posterior.stop_id = "parada-posterior"
        posterior.stop_sequence = 3
        posterior.departure.time = int(
            (ahora_dt + timedelta(minutes=5)).timestamp())

        horario = self._horario(hoy, ["viaje-ya-paso"])
        horario["stop_times"][0].update({
            "arrival_time": "08:15:00",
            "departure_time": "08:15:00",
            "stop_sequence": 2,
        })
        horario["stop_times"].append({
            "trip_id": "viaje-ya-paso",
            "stop_id": "parada-posterior",
            "service_id": "servicio-prueba",
            "arrival_time": "08:20:00",
            "departure_time": "08:20:00",
            "route_id": "ruta-prueba",
            "stop_sequence": 3,
        })
        dataset = {
            "map": {
                "routes": {route_id: {
                    "short_name": "T05-01",
                    "long_name": "Origen - Destino",
                }},
                "stops": {"T05-01": [{"id": "parada-prueba"}]},
            },
            "lookup": {"trips": {"viaje-ya-paso": {
                "2": "parada-prueba",
                "3": "parada-posterior",
            }}},
            "schedule": horario,
            "has_map": True,
            "has_schedules": True,
            "has_realtime": True,
        }
        respuesta_feed = SimpleNamespace(
            status_code=200,
            content=feed.SerializeToString(),
        )
        with (
            patch("app.state.obtener_dataset_gtfs", return_value=dataset),
            patch("app.gtfsrt.cliente.obtener_respuesta_cacheada",
                  return_value=respuesta_feed),
            patch("app.time.time", return_value=ahora),
            patch("app.gtfsrt.cliente.resolver_destino_y_parada",
                  return_value=("Destino", "Parada")),
        ):
            respuesta = app.test_client().get(
                "/api/paradas/parada-prueba/llegadas?concesion=T05")

        self.assertEqual(respuesta.status_code, 200)
        llegadas = respuesta.get_json()["llegadas"]
        self.assertEqual(len(llegadas), 1)
        self.assertTrue(llegadas[0]["pasado"])
        self.assertEqual(llegadas[0]["trip_id"], "viaje-ya-paso")

    def test_api_llegadas_reconstruye_hora_si_el_feed_solo_envia_delay(self):
        from types import SimpleNamespace
        from google.transit import gtfs_realtime_pb2

        hoy = datetime.now(ZoneInfo("Europe/Madrid")).date()
        ahora_dt = datetime.combine(
            hoy, datetime.strptime("08:00", "%H:%M").time(),
            tzinfo=ZoneInfo("Europe/Madrid")
        )
        ahora = ahora_dt.timestamp()
        route_id = next(iter(GTFS_DATASETS["T05"]["map"]["routes"]))
        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        feed.header.incrementality = 0
        feed.header.timestamp = int(ahora)
        entidad = feed.entity.add()
        entidad.id = "entidad-delay-solo"
        actualizacion = entidad.trip_update
        actualizacion.trip.route_id = route_id
        actualizacion.trip.trip_id = "viaje-delay-solo"
        actualizacion.trip.start_date = hoy.strftime("%Y%m%d")
        parada = actualizacion.stop_time_update.add()
        parada.stop_id = "parada-prueba"
        parada.arrival.delay = 300

        dataset = {
            "map": {
                "routes": {route_id: {
                    "short_name": "T05-01",
                    "long_name": "Origen - Destino",
                }},
                "stops": {"T05-01": [{"id": "parada-prueba"}]},
            },
            "lookup": {"trips": {}},
            "schedule": self._horario(hoy, ["viaje-delay-solo"]),
            "has_map": True,
            "has_schedules": True,
            "has_realtime": True,
        }
        respuesta_feed = SimpleNamespace(
            status_code=200,
            content=feed.SerializeToString(),
        )
        with (
            patch("app.state.obtener_dataset_gtfs", return_value=dataset),
            patch("app.gtfsrt.cliente.obtener_respuesta_cacheada", return_value=respuesta_feed),
            patch("app.time.time", return_value=ahora),
            patch("app.gtfsrt.cliente.resolver_destino_y_parada", return_value=("Destino", "Próxima parada")),
        ):
            respuesta = app.test_client().get(
                "/api/paradas/parada-prueba/llegadas?concesion=T05"
            )

        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.get_json()
        self.assertEqual(len(datos["llegadas"]), 1)
        self.assertEqual(datos["llegadas"][0]["retraso_segundos"], 300)
        self.assertEqual(
            datos["llegadas"][0]["timestamp"],
            int((ahora_dt.replace(hour=10) + timedelta(minutes=5)).timestamp()),
        )


class SentidoLlegadasGTFSTests(unittest.TestCase):
    """Cada llegada debe indicar su sentido (Fraga <-> Zaragoza).

    Datos reales del GTFS 2026-12-03, línea T05-01 (Fraga - Zaragoza por
    Pueblos): la parada Candasnos. C/Zaragoza Nº83
    (61221702-ba35-4bc0-8ce7-d482343987be) la sirven los dos sentidos.
    - Sentido Fraga -> Zaragoza (direction_id 0): viaje
      eacf132d-b4b5-451e-aaef-b9c0b7e5444e, paso por Candasnos a las 07:52.
    - Sentido Zaragoza -> Fraga (direction_id 1): viaje
      c2d98e5f-cdd3-4928-b290-e1dc95be5507, paso por Candasnos a las 11:36.
    Ambos viajes usan el servicio _2325dac3-…, activo el miércoles
    2026-12-09 por excepción de calendario (tipo 1). El trip_headsign
    viene vacío en trips.txt, así que el headsign del horario es el
    long_name de la ruta: "Fraga - Zaragoza por Pueblos".
    """

    STOP_CANDASNOS = "61221702-ba35-4bc0-8ce7-d482343987be"
    ROUTE_T05_01 = "d3efc296-1916-41c3-90c2-166ff0e8e4fb"
    FECHA_SERVICIO = date(2026, 12, 9)
    VIAJES = (
        # (trip_id, direction_id, hora programada en Candasnos, destino)
        ("eacf132d-b4b5-451e-aaef-b9c0b7e5444e", 0, (7, 52), "Zaragoza"),
        ("c2d98e5f-cdd3-4928-b290-e1dc95be5507", 1, (11, 36), "Fraga"),
    )

    def _feed_dos_sentidos(self):
        from types import SimpleNamespace
        from google.transit import gtfs_realtime_pb2

        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        feed.header.incrementality = 0
        feed.header.timestamp = int(datetime.combine(
            self.FECHA_SERVICIO, datetime.strptime("07:30", "%H:%M").time(),
            tzinfo=ZoneInfo("Europe/Madrid"),
        ).timestamp())
        for trip_id, direccion, (hora, minuto), _destino in self.VIAJES:
            entidad = feed.entity.add()
            entidad.id = "entidad-" + trip_id
            actualizacion = entidad.trip_update
            actualizacion.trip.route_id = self.ROUTE_T05_01
            actualizacion.trip.trip_id = trip_id
            actualizacion.trip.direction_id = direccion
            actualizacion.trip.start_date = self.FECHA_SERVICIO.strftime("%Y%m%d")
            parada = actualizacion.stop_time_update.add()
            parada.stop_id = self.STOP_CANDASNOS
            parada.arrival.time = int(datetime.combine(
                self.FECHA_SERVICIO, datetime.strptime(
                    f"{hora:02d}:{minuto:02d}", "%H:%M"
                ).time(),
                tzinfo=ZoneInfo("Europe/Madrid"),
            ).timestamp())
        return SimpleNamespace(status_code=200, content=feed.SerializeToString())

    def _ahora(self):
        return datetime.combine(
            self.FECHA_SERVICIO, datetime.strptime("07:30", "%H:%M").time(),
            tzinfo=ZoneInfo("Europe/Madrid"),
        ).timestamp()

    def _comprobar_sentidos(self, llegadas):
        self.assertEqual(len(llegadas), 2)
        for llegada in llegadas:
            self.assertIn("sentido", llegada)
            self.assertIn("destino", llegada)
            self.assertIn("headsign", llegada)
            self.assertIn("direction_id", llegada)
            self.assertTrue(str(llegada["sentido"]).strip())
            self.assertTrue(str(llegada["destino"]).strip())
            self.assertEqual(llegada["headsign"], "Fraga - Zaragoza por Pueblos")
            self.assertIn(str(llegada["direction_id"]), {"0", "1"})
        por_direccion = {
            str(llegada["direction_id"]): llegada for llegada in llegadas
        }
        self.assertEqual(set(por_direccion), {"0", "1"})
        self.assertEqual(por_direccion["0"]["destino"], "Zaragoza")
        self.assertEqual(por_direccion["1"]["destino"], "Fraga")
        self.assertNotEqual(
            str(por_direccion["0"]["sentido"]),
            str(por_direccion["1"]["sentido"]),
        )

    def test_api_llegadas_incluye_sentido_destino_headsign_y_direction_id(self):
        with (
            patch("app.gtfsrt.cliente.obtener_respuesta_cacheada",
                  return_value=self._feed_dos_sentidos()),
            patch("app.time.time", return_value=self._ahora()),
        ):
            respuesta = app.test_client().get(
                f"/api/paradas/{self.STOP_CANDASNOS}/llegadas?concesion=T05"
            )
        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.get_json()
        self.assertTrue(datos["tiempo_real_disponible"])
        self._comprobar_sentidos(datos["llegadas"])

    def test_obtener_llegadas_en_tiempo_real_distigue_los_dos_sentidos(self):
        with (
            patch("app.gtfsrt.cliente.obtener_respuesta_cacheada",
                  return_value=self._feed_dos_sentidos()),
            patch("app.time.time", return_value=self._ahora()),
        ):
            resultado = obtener_llegadas_en_tiempo_real(
                self.STOP_CANDASNOS, "T05"
            )
        self.assertTrue(resultado["tiempo_real_disponible"])
        self._comprobar_sentidos(resultado["llegadas"])

    def test_sentido_sin_viaje_en_gtfs_no_cae_al_headsign_generico(self):
        dataset = GTFS_DATASETS["T05"]
        sentido, _, direccion = resolver_sentido_llegada_gtfs(
            dataset, "viaje-inexistente", 1, "Fraga - Zaragoza por Pueblos"
        )
        self.assertEqual(sentido, "Sentido no disponible (dirección 1)")
        self.assertEqual(direccion, 1)
        sentido, _, _ = resolver_sentido_llegada_gtfs(
            dataset, "viaje-inexistente", None, "Fraga - Zaragoza por Pueblos"
        )
        self.assertEqual(sentido, "Sentido no disponible")

    def test_sentido_sin_viaje_en_gtfs_conserva_destino_de_una_localidad(self):
        dataset = GTFS_DATASETS["T05"]
        sentido, _, _ = resolver_sentido_llegada_gtfs(
            dataset, "viaje-inexistente", 0, "Zaragoza"
        )
        self.assertEqual(sentido, "Zaragoza")


class ProximaParadaGTFSTests(unittest.TestCase):
    ROUTE_T05_01 = "d3efc296-1916-41c3-90c2-166ff0e8e4fb"

    def test_resuelve_parada_por_viaje_y_secuencia(self):
        # GTFS 2026-12-03: el viaje 0a56e2eb-… ya no existe (los trip_id se
        # regeneraron). El viaje 07b3f31e-… de T05-01 sale de Fraga. Estación
        # a las 09:00 (secuencia 0 = parada 51d66e5a-…).
        destino, parada = resolver_destino_y_parada(
            "T05", self.ROUTE_T05_01, 0, 0,
            trip_id="07b3f31e-9b24-4465-8405-f275723fb72e"
        )
        self.assertEqual(destino, "Zaragoza")
        self.assertEqual(parada, "Fraga. Estación")

    def test_resuelve_parada_por_stop_id(self):
        destino, parada = resolver_destino_y_parada(
            "T05", self.ROUTE_T05_01, 0, None,
            stop_id="51d66e5a-5e4f-45e5-96b2-da375c2ff9ee"
        )
        self.assertEqual(parada, "Fraga. Estación")

    def test_no_inventa_nombre_si_no_hay_coincidencia(self):
        _, parada = resolver_destino_y_parada(
            "T05", self.ROUTE_T05_01, 0, 999,
            trip_id="viaje-inexistente"
        )
        self.assertEqual(parada, "Parada sin identificar")


class DestinoSentidoGTFSTests(unittest.TestCase):
    def setUp(self):
        self.dataset = {
            "lookup": {
                "stops": {
                    "s1": "Teruel. Estación de Autobuses",
                    "s2": "Calamocha. Estación",
                    "s3": "Zaragoza. Estación Intermodal",
                },
                "trips": {
                    "viaje-teruel-zaragoza": {"1": "s1", "2": "s2", "3": "s3"},
                },
            }
        }

    def test_obtiene_destino_de_la_ultima_parada_del_viaje(self):
        self.assertEqual(
            obtener_destino_final_viaje_gtfs(
                self.dataset, "viaje-teruel-zaragoza"
            ),
            "Zaragoza. Estación Intermodal",
        )

    def test_sustituye_headsign_generico_por_el_sentido_del_viaje(self):
        registro = {
            "trip_id": "viaje-teruel-zaragoza",
            "headsign": "Teruel - Zaragoza",
        }
        info_ruta = {"long_name": "Teruel - Zaragoza"}
        self.assertEqual(
            resolver_destino_horario_gtfs("T11", registro, info_ruta, self.dataset),
            "Zaragoza. Estación Intermodal",
        )

    def test_conserva_headsign_especifico_de_t05(self):
        registro = {
            "trip_id": "viaje-teruel-zaragoza",
            "headsign": "Fraga",
        }
        info_ruta = {"long_name": "Zaragoza - Fraga"}
        self.assertEqual(
            resolver_destino_horario_gtfs("T05", registro, info_ruta, self.dataset),
            "Fraga",
        )

    def test_conserva_headsign_especifico_de_otra_concesion(self):
        registro = {
            "trip_id": "viaje-teruel-zaragoza",
            "headsign": "Alcañiz",
        }
        info_ruta = {"long_name": "Teruel - Zaragoza"}
        self.assertEqual(
            resolver_destino_horario_gtfs("T07", registro, info_ruta, self.dataset),
            "Alcañiz",
        )


    def test_t11_01_real_sustituye_el_nombre_generico_por_destino_del_viaje(self):
        dataset = GTFS_DATASETS["T11"]
        rutas = {
            route_id: info
            for route_id, info in dataset["schedule"].get("routes", {}).items()
            if info.get("short_name") == "T11-01"
        }
        self.assertTrue(rutas, "No se encontraron horarios de T11-01")

        registros = [
            registro
            for registro in dataset["schedule"].get("stop_times", [])
            if registro.get("route_id") in rutas
        ]
        self.assertTrue(registros, "T11-01 no contiene expediciones")

        # El GTFS incorpora el nombre de corredor como headsign genérico.
        genericos = [
            registro for registro in registros
            if str(registro.get("headsign") or "").strip().casefold()
            == str(rutas[registro["route_id"]].get("long_name") or "").strip().casefold()
        ]
        self.assertTrue(genericos, "No se encontró el headsign genérico que causa el problema")

        registro = genericos[0]
        info_ruta = rutas[registro["route_id"]]
        destino = resolver_destino_horario_gtfs("T11", registro, info_ruta, dataset)
        self.assertTrue(destino)
        self.assertNotEqual(destino.casefold(), info_ruta["long_name"].casefold())


    def test_horarios_programados_t05_01_venta_santa_lucia_distinguen_fraga_y_zaragoza(self):
        # Venta de Santa Lucía, T05-01: las salidas de las 16:46 y 18:31 van
        # a Fraga y la de las 19:42 a Zaragoza, pero el headsign es el mismo
        # en las tres («Fraga - Zaragoza por Pueblos»). Las salidas
        # programadas deben indicar el sentido por la última parada del
        # viaje, no agruparse todas bajo el nombre del corredor.
        respuesta = app.test_client().get(
            "/api/paradas/32a54237-2567-4f5a-820d-db825d26f327/horarios"
            "?concesion=T05&fecha=2026-12-10"
        )
        self.assertEqual(respuesta.status_code, 200)
        horarios = [
            item for item in respuesta.get_json()["horarios"]
            if item["linea"] == "T05-01"
        ]
        por_hora = {item["hora"]: item for item in horarios}
        self.assertIn("16:46", por_hora)
        self.assertIn("18:31", por_hora)
        self.assertIn("19:42", por_hora)
        self.assertEqual(por_hora["16:46"]["sentido"], "Fraga")
        self.assertEqual(por_hora["18:31"]["sentido"], "Fraga")
        self.assertEqual(por_hora["19:42"]["sentido"], "Zaragoza")
        self.assertEqual(por_hora["19:42"]["destino"], "Zaragoza")
        self.assertNotEqual(
            por_hora["19:42"]["destino"], "Fraga - Zaragoza por Pueblos"
        )


class FusionParadasYTerminalesTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def _paradas_por_nombre(self, concesion, nombre):
        # La puerta I1 devuelve 404 para concesiones no revisadas en
        # /api/mapa/<código> (comportamiento correcto, no se debilita):
        # la fusión de paradas es un hecho de los datos, así que se
        # verifica con la función interna que construye el payload del
        # mapa, sin pasar por HTTP.
        dataset = state.obtener_dataset_gtfs(concesion)
        _, paradas = _construir_mapa(dataset, concesion)
        return [parada for parada in paradas if parada["name"] == nombre]

    def test_huesca_estacion_es_un_solo_marcador_en_t04(self):
        # GTFS 2026-12-03: la parada 2954b4ec-… ya no existe en T04 (tampoco
        # en stops.txt del ZIP nuevo). Huesca queda con un único registro,
        # daaf50c8-…, que la fusión sigue mostrando como un solo marcador.
        paradas = self._paradas_por_nombre("T04", "Huesca. Estación de Autobuses")
        self.assertEqual(len(paradas), 1)
        self.assertEqual(
            set(paradas[0]["stop_ids"]),
            {
                "daaf50c8-4c5c-4667-955d-9f0fe0e26ade",
            },
        )

    def test_delicias_es_un_solo_marcador_en_todas_las_concesiones(self):
        # GTFS 2026-12-03: Delicias cambia de stop_id en T06
        # (61b93163-… y 321af1c6-…) y en T11 (556d02af-…), y el GTFS trae el
        # nombre con doble espacio ("Zaragoza.  Estación Intermodal"). Para
        # que sigan siendo un único marcador fusionado con el nombre
        # canónico, esos ids deben estar en GRUPOS_PARADAS_FUSIONADAS
        # (gtfs_datasets.py); si faltan, T06 y T11 devuelven 0 marcadores.
        concesiones = ("T04", "T05", "T06", "T11", "T12", "T13", "T14", "T15")
        coordenadas = []
        for concesion in concesiones:
            paradas = self._paradas_por_nombre(concesion, "Zaragoza. Estación Intermodal")
            self.assertEqual(len(paradas), 1, concesion)
            coordenadas.append((paradas[0]["lat"], paradas[0]["lon"]))
        self.assertTrue(all(punto == coordenadas[0] for punto in coordenadas))

    def test_fusiona_los_dos_registros_de_delicias_en_t06(self):
        # GTFS 2026-12-03: los registros antiguos a27f8e1d-… y c419a8d4-…
        # ya no existen. Delicias en T06 son ahora 61b93163-… (T06-01, 02,
        # 06 y 07) y 321af1c6-… (T06-09); la fusión debe agruparlos en un
        # único marcador con el nombre canónico.
        parada = self._paradas_por_nombre("T06", "Zaragoza. Estación Intermodal")[0]
        self.assertEqual(len(parada["stop_ids"]), 2)
        self.assertIn("61b93163-92e4-4a72-a9cb-3f724fa69085", parada["stop_ids"])
        self.assertIn("321af1c6-cd43-4f03-96d0-675c75666304", parada["stop_ids"])

    def test_ejea_estacion_es_un_solo_marcador_en_t15(self):
        # Reconstrucción T15 desde el PDF (2026-12-12): los dos
        # stop_id GTFS de la estación (a 146 m) se unificaron en el
        # mayoritario, así que ya es un solo marcador con un id.
        paradas = self._paradas_por_nombre(
            "T15", "Ejea de los Caballeros. Estación de Autobuses"
        )
        self.assertEqual(len(paradas), 1)
        self.assertEqual(
            paradas[0]["stop_ids"],
            ["515d948f-67a6-4fcd-898a-82a6eb23da85"])

    def test_horarios_fusionados_conservan_pasada_intermedia(self):
        parada = self._paradas_por_nombre("T04", "Huesca. Estación de Autobuses")[0]
        ids = ",".join(parada["stop_ids"])
        fecha_inicio = datetime.now(ZoneInfo("Europe/Madrid")).date() + timedelta(days=1)
        horas = []
        # Busca el siguiente día con servicio: el test no debe depender de que
        # se ejecute exactamente un día de la semana concreto.
        for desplazamiento in range(14):
            fecha = fecha_inicio + timedelta(days=desplazamiento)
            respuesta = self.client.get(
                "/api/paradas/" + parada["id"] + "/horarios"
                "?concesion=T04&fecha=" + fecha.isoformat() + "&stop_ids=" + ids
            )
            self.assertEqual(respuesta.status_code, 200)
            horas = [item["hora"] for item in respuesta.get_json()["horarios"]]
            if "08:10" in horas:
                break
        # La T04-20 dir. 1 (Huesca -> Sariñena) sale a las 08:10 según
        # el PDF oficial; el GTFS traía 08:13 (interpolada). Inicio de
        # un servicio hacia otro destino.
        self.assertIn("08:10", horas)
        self.assertNotIn("08:09", horas)  # El viaje vuelve a terminar en esta misma estación.
        self.assertNotIn("08:22", horas)  # La llamada terminal no se anuncia como llegada a sí misma.

    def test_identifica_la_terminal_y_no_una_pasada_intermedia(self):
        # Reconstrucción T15 desde el PDF (2026-12-12): la T15-50 es
        # circular con un solo stop_id de Ejea (515d948f-…): la
        # expedición de las 12:00 sale de Ejea (secuencia 1) y
        # termina en Ejea (secuencia 8). La terminal se identifica
        # por secuencia: la salida del origen no es la llegada
        # terminal y debe aparecer en las salidas de la parada
        # (antes desaparecía entera la T15-50 de Ejea).
        dataset = GTFS_DATASETS["T15"]
        trip_id = "corr-T15-T15-50-0-000-56125d12"
        ejea = "515d948f-67a6-4fcd-898a-82a6eb23da85"
        secuencias = dataset["lookup"]["trips"][trip_id]
        self.assertEqual(secuencias["1"], ejea)
        self.assertEqual(secuencias["8"], ejea)
        self.assertEqual(
            obtener_ultima_parada_id_viaje_gtfs(dataset, trip_id),
            ejea,
        )
        self.assertFalse(es_ultima_parada_viaje_gtfs(dataset, {
            "trip_id": trip_id,
            "stop_id": ejea,
            "stop_sequence": "1",
        }))
        self.assertTrue(es_ultima_parada_viaje_gtfs(dataset, {
            "trip_id": trip_id,
            "stop_id": ejea,
            "stop_sequence": "8",
        }))
        # Sin secuencia (tiempo real) se conserva el criterio por
        # stop_id: es la parada terminal del viaje.
        self.assertTrue(es_ultima_parada_viaje_gtfs(dataset, {
            "trip_id": trip_id,
            "stop_id": ejea,
        }))
        # Las cuatro salidas laborables de la circular aparecen en
        # Ejea con el rótulo completo de la línea como destino.
        fecha = _proximo_dia_semana(0)
        datos = self.client.get(
            f"/api/v2/paradas/{ejea}/salidas"
            f"?concesion=T15&fecha={fecha}").get_json()
        circulares = [s for s in datos["salidas"]
                      if s["linea"] == "T15-50"]
        self.assertEqual(
            [s["hora"] for s in circulares],
            ["07:15", "12:00", "14:15", "18:00"])
        self.assertTrue(all(
            s["destino"] == "Ejea - El Sabinar - Ejea"
            for s in circulares))

class HorariosGTFSTests(unittest.TestCase):
    def test_normaliza_destino_terminal_con_puntuacion(self):
        normalizar = app_module.normalizar_nombre_parada_gtfs
        self.assertEqual(
            normalizar("Castejón de Monegros."),
            normalizar("Castejón de Monegros"),
        )
        self.assertEqual(
            normalizar("Castejón-de Monegros"),
            normalizar("Castejón de Monegros"),
        )

    def test_se_carga_el_horario_de_las_tres_lineas(self):
        nombres = {
            info["short_name"] for info in GTFS_T05_SCHEDULE["routes"].values()
        }
        self.assertEqual(nombres, {"T05-01", "T05-20", "T05-50"})
        self.assertGreaterEqual(len(GTFS_T05_SCHEDULE["stop_times"]), 300)

    def test_respeta_excepciones_de_calendario(self):
        # GTFS 2026-12-03: el servicio bde18d92-…_22146502-… ya no existe.
        # Los servicios T05 son ahora de un solo día con excepciones en
        # calendar_dates.txt. El servicio _2325dac3-… cubre solo el
        # 2026-12-04, pero tiene una excepción de alta (tipo 1) el
        # miércoles 2026-12-09 y ninguna el jueves 2026-12-10.
        service_id = "bde18d92-f44d-45fb-8970-e4d3fbc899be_2325dac3-b96c-411e-8737-029db128ac17"
        self.assertTrue(servicio_activo_gtfs(service_id, date(2026, 12, 9)))
        self.assertFalse(servicio_activo_gtfs(service_id, date(2026, 12, 10)))

    def test_admite_horas_gtfs_superiores_a_24(self):
        self.assertEqual(segundos_horario_gtfs("25:15:00"), 90900)
        self.assertIsNone(segundos_horario_gtfs("12:75:00"))
        self.assertIsNone(segundos_horario_gtfs("hora"))

    def test_calendario_malformado_no_rompe_la_consulta_de_horarios(self):
        horario = {
            "services": {
                "servicio-malformado": {
                    "start_date": "fecha-invalida",
                    "end_date": "20261231",
                    "monday": "1",
                }
            },
            "exceptions": [],
        }
        self.assertFalse(
            servicio_activo_gtfs(
                "servicio-malformado", date(2026, 11, 3), horario
            )
        )

    def test_rechaza_parada_inexistente_en_api_de_horarios(self):
        respuesta = app.test_client().get("/api/paradas/inexistente/horarios")
        self.assertEqual(respuesta.status_code, 404)

    def test_api_de_horarios_t05_devuelve_salidas_sin_error_500(self):
        from datetime import timedelta

        fecha = date.today() + timedelta(days=1)
        dataset = {
            "map": {"stops": {"T05-01": [{"id": "parada-prueba"}]}},
            "schedule": {
                "routes": {"ruta-prueba": {"short_name": "T05-01", "long_name": "Destino"}},
                "services": {},
                "exceptions": [{
                    "service_id": "servicio-prueba",
                    "date": fecha.strftime("%Y%m%d"),
                    "exception_type": "1",
                }],
                "stop_times": [{
                    "stop_id": "parada-prueba",
                    "service_id": "servicio-prueba",
                    "departure_time": "10:00:00",
                    "route_id": "ruta-prueba",
                    "headsign": "Destino",
                    "trip_id": "viaje-prueba",
                    "direction_id": "0",
                }],
            },
            "has_map": True,
            "has_schedules": True,
            "has_realtime": True,
        }
        with patch("app.state.obtener_dataset_gtfs", return_value=dataset):
            respuesta = app.test_client().get(
                "/api/paradas/parada-prueba/horarios?concesion=T05&fecha=" + fecha.isoformat()
            )
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.get_json()["horarios"][0]["linea"], "T05-01")

    def test_salida_programada_ya_pasada_no_se_muestra_como_llegando(self):
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo

        ahora = datetime.now(ZoneInfo("Europe/Madrid"))
        fecha = ahora.date()
        pasada = (ahora - timedelta(minutes=2)).strftime("%H:%M:%S")
        futura = (ahora + timedelta(minutes=10)).strftime("%H:%M:%S")
        dataset = {
            "map": {"stops": {"T05-01": [{"id": "parada-prueba"}]}},
            "schedule": {
                "routes": {"ruta-prueba": {"short_name": "T05-01", "long_name": "Destino"}},
                "services": {},
                "exceptions": [{
                    "service_id": "servicio-prueba",
                    "date": fecha.strftime("%Y%m%d"),
                    "exception_type": "1",
                }],
                "stop_times": [
                    {
                        "stop_id": "parada-prueba",
                        "service_id": "servicio-prueba",
                        "departure_time": pasada,
                        "route_id": "ruta-prueba",
                        "headsign": "Destino",
                        "trip_id": "viaje-pasado",
                        "direction_id": "0",
                    },
                    {
                        "stop_id": "parada-prueba",
                        "service_id": "servicio-prueba",
                        "departure_time": futura,
                        "route_id": "ruta-prueba",
                        "headsign": "Destino",
                        "trip_id": "viaje-futuro",
                        "direction_id": "0",
                    },
                ],
            },
            "has_map": True,
            "has_schedules": True,
            "has_realtime": True,
        }
        with patch("app.state.obtener_dataset_gtfs", return_value=dataset):
            respuesta = app.test_client().get(
                "/api/paradas/parada-prueba/horarios?concesion=T05&fecha=" + fecha.isoformat()
            )
        self.assertEqual(respuesta.status_code, 200)
        horas = [item["hora"] for item in respuesta.get_json()["horarios"]]
        self.assertEqual(len(horas), 1)
        self.assertEqual(horas[0], futura[:5])


    def test_api_devuelve_todas_las_salidas_cuando_superan_veinte(self):
        from datetime import timedelta

        fecha = date.today() + timedelta(days=1)
        salidas = [{
            "stop_id": "parada-prueba",
            "service_id": "servicio-prueba",
            "departure_time": "10:{:02d}:00".format(minuto),
            "route_id": "ruta-prueba",
            "headsign": "Destino",
            "trip_id": "viaje-{}".format(minuto),
            "direction_id": "0",
        } for minuto in range(25)]
        dataset = {
            "map": {"stops": {"T05-01": [{
                "id": "parada-prueba",
                "name": "Parada de prueba",
            }]}},
            "lookup": {"stops": {}, "trips": {}},
            "schedule": {
                "routes": {"ruta-prueba": {
                    "short_name": "T05-01",
                    "long_name": "Destino",
                }},
                "services": {},
                "exceptions": [{
                    "service_id": "servicio-prueba",
                    "date": fecha.strftime("%Y%m%d"),
                    "exception_type": "1",
                }],
                "stop_times": salidas,
            },
            "has_map": True,
            "has_schedules": True,
            "has_realtime": True,
        }
        with patch("app.state.obtener_dataset_gtfs", return_value=dataset):
            respuesta = app.test_client().get(
                "/api/paradas/parada-prueba/horarios?concesion=T05&fecha=" + fecha.isoformat()
            )

        self.assertEqual(respuesta.status_code, 200)
        horarios = respuesta.get_json()["horarios"]
        self.assertEqual(len(horarios), 25)
        self.assertEqual(horarios[0]["hora"], "10:00")
        self.assertEqual(horarios[-1]["hora"], "10:24")


    def test_api_admite_fechas_mas_alla_de_catorce_dias_dentro_de_vigencia(self):
        from datetime import timedelta

        hoy = datetime.now(ZoneInfo("Europe/Madrid")).date()
        fecha = hoy + timedelta(days=35)
        fin = fecha + timedelta(days=30)
        dataset = {
            "map": {"stops": {"T05-01": [{"id": "parada-prueba"}]}},
            "lookup": {"stops": {}, "trips": {}},
            "schedule": {
                "routes": {"ruta-prueba": {
                    "short_name": "T05-01",
                    "long_name": "Destino",
                }},
                "services": {
                    "servicio-prueba": {
                        "start_date": fecha.strftime("%Y%m%d"),
                        "end_date": fin.strftime("%Y%m%d"),
                        "monday": "1", "tuesday": "1", "wednesday": "1",
                        "thursday": "1", "friday": "1", "saturday": "1",
                        "sunday": "1",
                    }
                },
                "exceptions": [],
                "stop_times": [{
                    "stop_id": "parada-prueba",
                    "service_id": "servicio-prueba",
                    "departure_time": "10:00:00",
                    "route_id": "ruta-prueba",
                    "headsign": "Destino",
                    "trip_id": "viaje-prueba",
                    "direction_id": "0",
                }],
            },
            "has_map": True,
            "has_schedules": True,
            "has_realtime": True,
        }
        with patch("app.state.obtener_dataset_gtfs", return_value=dataset):
            respuesta = app.test_client().get(
                "/api/paradas/parada-prueba/horarios?concesion=T05&fecha=" + fecha.isoformat()
            )

        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.get_json()["horarios"][0]["hora"], "10:00")
        self.assertEqual(respuesta.get_json()["vigencia_gtfs_hasta"], fin.isoformat())

    def test_api_sugiere_el_siguiente_dia_con_servicio_en_la_parada(self):
        from datetime import timedelta

        hoy = datetime.now(ZoneInfo("Europe/Madrid")).date()
        fecha_consultada = hoy + timedelta(days=1)
        fecha_siguiente = hoy + timedelta(days=4)
        dataset = {
            "map": {"stops": {"T05-01": [{
                "id": "parada-prueba",
                "name": "Parada de prueba",
            }]}},
            "lookup": {"stops": {}, "trips": {}},
            "schedule": {
                "routes": {"ruta-prueba": {
                    "short_name": "T05-01",
                    "long_name": "Destino",
                }},
                "services": {},
                "exceptions": [{
                    "service_id": "servicio-prueba",
                    "date": fecha_siguiente.strftime("%Y%m%d"),
                    "exception_type": "1",
                }],
                "stop_times": [{
                    "stop_id": "parada-prueba",
                    "service_id": "servicio-prueba",
                    "departure_time": "10:00:00",
                    "route_id": "ruta-prueba",
                    "headsign": "Destino",
                    "trip_id": "viaje-prueba",
                    "direction_id": "0",
                }],
            },
            "has_map": True,
            "has_schedules": True,
            "has_realtime": True,
        }
        with patch("app.state.obtener_dataset_gtfs", return_value=dataset):
            respuesta = app.test_client().get(
                "/api/paradas/parada-prueba/horarios?concesion=T05&fecha=" +
                fecha_consultada.isoformat()
            )

        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.get_json()
        self.assertEqual(datos["horarios"], [])
        self.assertEqual(datos["proxima_fecha_disponible"], fecha_siguiente.isoformat())

    def test_api_rechaza_fechas_posteriores_a_la_vigencia_gtfs(self):
        from datetime import timedelta

        hoy = datetime.now(ZoneInfo("Europe/Madrid")).date()
        vigencia = hoy + timedelta(days=20)
        fecha_solicitada = vigencia + timedelta(days=1)
        dataset = {
            "map": {"stops": {"T05-01": [{"id": "parada-prueba"}]}},
            "lookup": {"stops": {}, "trips": {}},
            "schedule": {
                "routes": {},
                "services": {
                    "servicio-prueba": {
                        "start_date": hoy.strftime("%Y%m%d"),
                        "end_date": vigencia.strftime("%Y%m%d"),
                        "monday": "1", "tuesday": "1", "wednesday": "1",
                        "thursday": "1", "friday": "1", "saturday": "1",
                        "sunday": "1",
                    }
                },
                "exceptions": [],
                "stop_times": [],
            },
            "has_map": True,
            "has_schedules": True,
            "has_realtime": False,
        }
        with patch("app.state.obtener_dataset_gtfs", return_value=dataset):
            respuesta = app.test_client().get(
                "/api/paradas/parada-prueba/horarios?concesion=T05&fecha=" +
                fecha_solicitada.isoformat()
            )

        self.assertEqual(respuesta.status_code, 400)
        self.assertEqual(
            respuesta.get_json()["vigencia_gtfs_hasta"], vigencia.isoformat()
        )

    def test_api_de_llegadas_t05_devuelve_mas_de_ocho_autobuses_simultaneos(self):
        from types import SimpleNamespace
        from google.transit import gtfs_realtime_pb2

        route_id = next(iter(GTFS_DATASETS["T05"]["map"]["routes"]))
        ahora = 1800000000
        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        feed.header.incrementality = 0
        feed.header.timestamp = ahora
        identificadores = []
        for indice in range(12):
            entidad = feed.entity.add()
            entidad.id = "entidad-" + str(indice)
            identificadores.append("viaje-" + str(indice))
            actualizacion = entidad.trip_update
            actualizacion.trip.route_id = route_id
            actualizacion.trip.trip_id = identificadores[-1]
            parada = actualizacion.stop_time_update.add()
            parada.stop_id = (
                "parada-prueba" if indice % 2 == 0 else "parada-secundaria"
            )
            parada.arrival.time = ahora + (indice + 1) * 60

        dataset = {
            "map": {
                "routes": {route_id: {"short_name": "T05-01", "long_name": "Zaragoza - Fraga"}},
                "stops": {"T05-01": [{
                    "id": "parada-prueba",
                    "stop_ids": ["parada-prueba", "parada-secundaria"],
                }]},
            },
            "lookup": {"stops": {}, "trips": {}},
            "schedule": {"routes": {}, "services": {}, "exceptions": [], "stop_times": []},
            "has_map": True,
            "has_schedules": True,
            "has_realtime": True,
        }
        respuesta_feed = SimpleNamespace(
            status_code=200,
            content=feed.SerializeToString(),
        )
        with (
            patch("app.state.obtener_dataset_gtfs", return_value=dataset),
            patch("app.gtfsrt.cliente.obtener_respuesta_cacheada", return_value=respuesta_feed),
            patch("app.time.time", return_value=ahora),
        ):
            respuesta = app.test_client().get(
                "/api/paradas/parada-prueba/llegadas?concesion=T05"
                "&stop_ids=parada-prueba,parada-secundaria"
            )

        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.get_json()
        self.assertTrue(datos["tiempo_real_disponible"])
        self.assertEqual(len(datos["llegadas"]), 12)
        self.assertEqual(
            {llegada["trip_id"] for llegada in datos["llegadas"]},
            set(identificadores),
        )
        self.assertTrue(all(llegada["minutos"] >= 0 for llegada in datos["llegadas"]))

    def test_api_de_llegadas_t05_responde_con_feed_gtfsrt_vacio(self):
        from types import SimpleNamespace

        dataset = {
            "map": {"routes": {"ruta-prueba": {"short_name": "T05-01"}} ,
                    "stops": {"T05-01": [{"id": "parada-prueba"}]}},
            "lookup": {"stops": {}, "trips": {}},
            "schedule": {"routes": {}, "services": {}, "exceptions": [], "stop_times": []},
            "has_map": True,
            "has_schedules": True,
            "has_realtime": True,
        }
        feed_vacio = SimpleNamespace(status_code=200, content=bytes([0x12, 0x00]))
        with patch("app.state.obtener_dataset_gtfs", return_value=dataset), \
             patch("app.gtfsrt.cliente.obtener_respuesta_cacheada", return_value=feed_vacio) as consulta:
            respuesta = app.test_client().get(
                "/api/paradas/parada-prueba/llegadas?concesion=T05"
            )
        self.assertEqual(respuesta.status_code, 200)
        self.assertTrue(respuesta.get_json()["tiempo_real_disponible"])
        self.assertEqual(respuesta.get_json()["llegadas"], [])
        consulta.assert_called()
        self.assertTrue(all(llamada.args[2] == 15 for llamada in consulta.call_args_list))



class CacheGTFSRTTests(unittest.TestCase):
    def test_predicciones_de_autobuses_usan_cache_tripupdates_de_quince_segundos(self):
        codigo = inspect.getsource(obtener_estimaciones_tripupdates)
        self.assertIn(
            'obtener_respuesta_cacheada(url, "tripupdates", 15, headers, 8, permitir_obsoleta=True, espera_frio=0)',
            codigo,
        )

    def test_reutiliza_respuesta_durante_ttl(self):
        url = "https://test.local/gtfsrt-cache-unittest"
        clave = ("unit-test", url)
        CACHE_RESPUESTAS_GTFSRT.pop(clave, None)
        respuesta_falsa = Mock(status_code=200, content=b"feed")

        with patch("app.state.session.get", return_value=respuesta_falsa) as get:
            primera = obtener_respuesta_cacheada(url, "unit-test", 60, {}, 1)
            segunda = obtener_respuesta_cacheada(url, "unit-test", 60, {}, 1)

        self.assertEqual(primera.content, b"feed")
        self.assertEqual(segunda.content, b"feed")
        self.assertEqual(get.call_count, 1)
        CACHE_RESPUESTAS_GTFSRT.pop(clave, None)

    def test_un_fallo_de_feed_se_cachea_brevemente_para_evitar_timeouts_en_cola(self):
        url = "https://test.local/feed-fallido-cacheado"
        clave = ("unit-test", url)
        CACHE_RESPUESTAS_GTFSRT.pop(clave, None)

        with patch("app.state.session.get", side_effect=__import__("requests").Timeout("sin respuesta")) as get:
            primera = obtener_respuesta_cacheada(url, "unit-test", 60, {}, 1)
            segunda = obtener_respuesta_cacheada(url, "unit-test", 60, {}, 1)

        self.assertEqual(primera.status_code, 0)
        self.assertEqual(segunda.status_code, 0)
        self.assertEqual(get.call_count, 1)
        CACHE_RESPUESTAS_GTFSRT.pop(clave, None)

    def test_descargas_de_urls_distintas_van_en_serie(self):
        # Modelo v1: una sola descarga del feed a la vez en todo
        # el proceso, aunque sean URLs/familias distintas; el
        # sondeo paralelo continuo colgó las descargas GMV en
        # Render (2026-12-13) mientras la v1 tardaba 1,6 s.
        import threading
        from concurrent.futures import ThreadPoolExecutor

        urls = [
            "https://test.local/feed-concurrente-1",
            "https://test.local/feed-concurrente-2",
        ]
        for url in urls:
            CACHE_RESPUESTAS_GTFSRT.pop(("unit-test", url), None)

        respuesta_falsa = Mock(status_code=200, content=b"feed")
        en_curso = 0
        maximo = 0
        bloqueo = threading.Lock()

        def obtener(*args, **kwargs):
            nonlocal en_curso, maximo
            with bloqueo:
                en_curso += 1
                maximo = max(maximo, en_curso)
            time.sleep(0.2)
            with bloqueo:
                en_curso -= 1
            return respuesta_falsa

        with patch("app.state.session.get", side_effect=obtener) as get:
            with ThreadPoolExecutor(max_workers=2) as pool:
                resultados = list(pool.map(
                    lambda url: obtener_respuesta_cacheada(
                        url, "unit-test", 60, {}, 1
                    ),
                    urls,
                ))

        self.assertEqual(get.call_count, 2)
        self.assertEqual(maximo, 1)
        self.assertTrue(all(resultado.status_code == 200 for resultado in resultados))
        for url in urls:
            CACHE_RESPUESTAS_GTFSRT.pop(("unit-test", url), None)



class CapasMapaGTFSTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_api_devuelve_las_tres_lineas_t05(self):
        respuesta = self.client.get("/api/mapa/t05")
        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.get_json()
        nombres = {ruta["short_name"] for ruta in datos["routes"]}
        self.assertEqual(nombres, {"T05-01", "T05-20", "T05-50"})

    def test_api_devuelve_paradas_con_coordenadas_y_lineas(self):
        datos = self.client.get("/api/mapa/T05").get_json()
        self.assertGreaterEqual(len(datos["stops"]), 20)
        for parada in datos["stops"]:
            self.assertTrue(-90 <= parada["lat"] <= 90)
            self.assertTrue(-180 <= parada["lon"] <= 180)
            self.assertTrue(parada["lineas"])
            self.assertTrue(set(parada["lineas"]).issubset({"T05-01", "T05-20", "T05-50"}))
        self.assertTrue(all("shapes" not in ruta for ruta in datos["routes"]))

    def test_lugarico_indica_que_lineas_paran(self):
        datos = self.client.get("/api/mapa/T05").get_json()
        lugarico = next(parada for parada in datos["stops"] if parada["name"] == "Lugarico de Cerdán")
        self.assertEqual(set(lugarico["lineas"]), {"T05-01", "T05-20"})

    def test_t13_muestra_sus_datos_sin_confundirse_con_t05(self):
        datos = self.client.get("/api/mapa/t13").get_json()
        nombres = {ruta["short_name"] for ruta in datos["routes"]}
        self.assertTrue(nombres)
        self.assertTrue(all(nombre.startswith("T13-") for nombre in nombres))
        self.assertTrue(datos["stops"])
        self.assertTrue(all(parada["concesion"] == "T13" for parada in datos["stops"]))
        self.assertTrue(datos["funciones"]["tiempo_real"])


    def test_boton_proximo_servicio_cambia_la_fecha_a_la_proxima_con_servicio(self):
        # v2: sin popups (la vista Parada es una pantalla propia en la
        # zona de contenido); el botón «Ver próximo servicio» pone la
        # fecha del selector en la próxima fecha con servicio y vuelve
        # a cargar las salidas de esa fecha.
        html = app.test_client().get("/").get_data(as_text=True)
        self.assertIn("/api/v2/paradas/", html)
        self.assertIn("/salidas", html)
        self.assertIn("stop-next-service-button", html)
        self.assertIn("selectorFecha.value = fechaSiguiente;", html)
        self.assertIn("renderParadaContenido();", html)
        self.assertNotIn("bindPopup", html)

    def test_salidas_de_otra_fecha_no_mezclan_tiempo_real(self):
        # v2: la vista Parada pide /salidas con la fecha del selector;
        # el backend solo mezcla tiempo real cuando la fecha es hoy, y
        # la vista solo muestra minutos y «Tiempo real» para hoy.
        html = app.test_client().get("/").get_data(as_text=True)
        self.assertIn("/api/v2/paradas/", html)
        self.assertIn("/salidas?concesion=", html)
        self.assertIn("esHoy", html)
        self.assertIn("fecha === fechaMadridISO()", html)
        self.assertNotIn("bindPopup", html)

    def test_el_mapa_procesa_todos_los_autobuses_devuelto_por_la_api(self):
        # v2: la flota vive en estado.buses, se pinta desde
        # /api/buses/<concesion> y los marcadores que desaparecen del
        # feed se quitan (sin duplicados ni parpadeos); sin dato, la
        # tarjeta muestra «Sin datos».
        html = app.test_client().get("/").get_data(as_text=True)
        self.assertIn('fetchConTimeout("/api/buses/"', html)
        self.assertIn("estado.buses.forEach", html)
        self.assertIn("capaBuses.removeLayer(b.marcador)", html)
        self.assertIn("Sin datos", html)
        self.assertIn("requestAnimationFrame", html)

    def test_tarjeta_de_autobus_muestra_velocidad_y_distingue_sin_dato(self):
        # v2: la velocidad va en la tarjeta de la flota y en el detalle
        # del viaje (zona de contenido, no en un popup).
        html = app.test_client().get("/").get_data(as_text=True)
        self.assertIn("velocidad_kmh", html)
        self.assertIn("Velocidad", html)
        self.assertIn("Sin datos", html)
        self.assertNotIn("bindPopup", html)

    def test_selector_de_fecha_usa_vigencia_gtfs_y_ofrece_proximo_servicio(self):
        # v2: la vista Parada lleva el selector de fecha (hoy …
        # vigencia GTFS, sin límite de 14 días) y el botón de próximo
        # servicio cuando no hay salidas ese día.
        html = app.test_client().get("/").get_data(as_text=True)
        self.assertIn('id="selectorFecha"', html)
        self.assertNotIn("selectorFecha.max = desplazarFechaISO(hoy, 14)", html)
        self.assertIn("selectorFecha.max = vigenciaHasta;", html)
        self.assertIn("datosHorario.vigencia_gtfs_hasta", html)
        self.assertIn("datosHorario.proxima_fecha_disponible", html)
        self.assertIn("stop-next-service-button", html)
        self.assertIn("selectorFecha.value = fechaSiguiente;", html)
        datos = self.client.get(
            "/api/v2/paradas/51d66e5a-5e4f-45e5-96b2-da375c2ff9ee/salidas"
            "?concesion=T05"
        ).get_json()
        self.assertIn("vigencia_gtfs_hasta", datos)
        self.assertIn("proxima_fecha_disponible", datos)

    def test_todas_las_concesiones_con_datos_se_habilitan_en_el_menu(self):
        # Solo las concesiones revisadas se pueden seleccionar en el menú:
        # T01, T02, T03, T04, T05, T12, T13 y T14. El resto queda bloqueado
        # y «En preparación» hasta que se revise (ver CONCESIONES_REVISADAS
        # en gtfs_datasets.py: basta añadir el código al revisarla). La
        # T05 sigue seleccionable aunque no tenga PDF revisado: es la de
        # tiempo real, ya en servicio. El catálogo (/api/concesiones)
        # decide; el JS cambia el icono y el estado visible según
        # configuracion.disponible y configuracion.estado.
        catalogo = self.client.get("/api/concesiones").get_json()["concesiones"]
        por_codigo = {item["codigo"]: item for item in catalogo}
        revisadas = {"T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15"}
        for numero in range(1, 16):
            codigo = "T{:02d}".format(numero)
            self.assertIn(codigo, por_codigo, codigo)
            if codigo in revisadas:
                self.assertTrue(por_codigo[codigo]["disponible"], codigo)
                self.assertNotEqual(
                    por_codigo[codigo]["estado"], "En preparación", codigo
                )
            else:
                self.assertFalse(por_codigo[codigo]["disponible"], codigo)
                self.assertEqual(
                    por_codigo[codigo]["estado"], "En preparación", codigo
                )

        # v2: el menú es la lista de Inicio, que se construye desde el
        # catálogo (/api/concesiones); las bloqueadas llevan el candado
        # y «En preparación», y solo las revisadas se pueden elegir.
        # (Sin selector en la cabecera: se cambia de concesión desde
        # esta lista o por enlace profundo /mapa/<código>.)
        html = app.test_client().get("/").get_data(as_text=True)
        self.assertNotIn('id="sel-concesion"', html)
        self.assertIn('id="lista-concesiones"', html)
        self.assertIn('fetchConTimeout("/api/concesiones"', html)
        self.assertIn("pintarConcesionesInicio", html)
        self.assertIn("fa-solid fa-lock", html)
        self.assertIn("En preparación", html)

    def test_concesiones_sin_tiempo_real_muestran_paradas_y_horarios(self):
        # Las concesiones revisadas sin feed en tiempo real ofrecen
        # mapa y horarios oficiales del GTFS estático del 2026-12-03.
        # Las no revisadas no se comprueban por HTTP: la puerta I1
        # devuelve 404 en /api/mapa/<código> (ver
        # FusionParadasYTerminalesTests, que verifica sus datos con la
        # función interna del mapa).
        manana = (date.today() + timedelta(days=1)).isoformat()
        for codigo in ("T01", "T12", "T13", "T14"):
            mapa = self.client.get(f"/api/mapa/{codigo.lower()}").get_json()
            self.assertTrue(mapa.get("routes"), codigo)
            self.assertTrue(mapa.get("stops"), codigo)
            primera = mapa["stops"][0]
            parada_id = primera.get("id") or primera.get("stop_id")
            respuesta = self.client.get(
                f"/api/paradas/{parada_id}/horarios"
                f"?concesion={codigo}&fecha={manana}"
            )
            self.assertEqual(respuesta.status_code, 200, codigo)
            self.assertIsInstance(respuesta.get_json().get("horarios"), list, codigo)

    def test_catalogo_indica_capacidades_reales_por_concesion(self):
        # GTFS 2026-12-03: las 15 concesiones tienen datos (T03 es nueva).
        # Todas ofrecen paradas, horarios y tiempo real preparado
        # (feed único; hoy GMV solo publica la T05).
        # Pero en el menú solo se pueden seleccionar las revisadas
        # (T01, T02, T03, T04, T05, T12, T13 y T14); las demás quedan
        # «En preparación».
        catalogo = self.client.get("/api/concesiones").get_json()["concesiones"]
        por_codigo = {item["codigo"]: item for item in catalogo}
        self.assertEqual(len(por_codigo), 15)
        revisadas = {"T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15"}
        for codigo in (
            "T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08",
            "T09", "T10", "T11", "T12", "T13", "T14", "T15",
        ):
            self.assertEqual(
                por_codigo[codigo]["disponible"], codigo in revisadas,
                codigo,
            )
            if codigo not in revisadas:
                self.assertEqual(
                    por_codigo[codigo]["estado"], "En preparación", codigo
                )
            self.assertTrue(por_codigo[codigo]["funciones"]["paradas"], codigo)
            self.assertTrue(por_codigo[codigo]["funciones"]["horarios"], codigo)
            self.assertTrue(
                por_codigo[codigo]["funciones"]["tiempo_real"], codigo)
        self.assertTrue(por_codigo["T05"]["disponible"])
        self.assertTrue(por_codigo["T05"]["funciones"]["paradas"])
        self.assertTrue(por_codigo["T05"]["funciones"]["horarios"])
        self.assertTrue(por_codigo["T05"]["funciones"]["tiempo_real"])
        self.assertTrue(por_codigo["T01"]["disponible"])
        self.assertTrue(por_codigo["T01"]["funciones"]["tiempo_real"])
        # La T03 está revisada desde su PDF oficial (2026-12-12):
        # seleccionable en el menú, con tiempo real preparado.
        self.assertTrue(por_codigo["T03"]["disponible"])
        self.assertNotEqual(por_codigo["T03"]["estado"], "En preparación")
        self.assertTrue(por_codigo["T03"]["funciones"]["paradas"])
        self.assertTrue(por_codigo["T03"]["funciones"]["horarios"])
        self.assertTrue(por_codigo["T03"]["funciones"]["tiempo_real"])

    def test_endpoint_de_buses_consulta_el_feed_unico_para_t13(self):
        # La T13 está preparada: se consulta el mismo feed único y,
        # si hoy no trae vehículos suyos, devuelve [] sin inventar.
        from types import SimpleNamespace
        from google.transit import gtfs_realtime_pb2

        feed = gtfs_realtime_pb2.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        with patch("app.gtfsrt.llegadas.obtener_estimaciones_tripupdates",
                   return_value={}), patch(
                "app.gtfsrt.cliente.obtener_respuesta_cacheada",
                return_value=SimpleNamespace(
                    status_code=200,
                    content=feed.SerializeToString())) as consulta:
            respuesta = self.client.get("/api/buses/t13")
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.get_json(), [])
        consulta.assert_called()

    def test_endpoint_de_buses_concesion_desconocida_devuelve_404(self):
        respuesta = self.client.get("/api/buses/t99")
        self.assertEqual(respuesta.status_code, 404)
        self.assertIn("error", respuesta.get_json())

    def test_identifica_numero_de_linea_por_route_id(self):
        self.assertEqual(len(T05_ROUTE_NAMES), 3)
        self.assertEqual(set(T05_ROUTE_NAMES.values()), {"T05-01", "T05-20", "T05-50"})


class CorreccionesCoordenadasT11Tests(unittest.TestCase):
    def test_t11_usa_las_dos_coordenadas_corregidas(self):
        # Las coordenadas corregidas son un hecho de los datos y se
        # verifican con la función interna del mapa. La parada de
        # Violante de Hungría lleva la localidad antepuesta
        # (renombres_paradas, 2026-12-12).
        dataset = state.obtener_dataset_gtfs("T11")
        _, paradas = _construir_mapa(dataset, "T11")
        por_nombre = {parada["name"]: parada for parada in paradas}

        violante = por_nombre[
            "Zaragoza. C/ Violante De Hungría (Escuela de Idiomas)"]
        self.assertEqual((violante["lat"], violante["lon"]), (41.642076, -0.905206))

        cutanda = por_nombre["Cutanda. Marquesina C/ Mayor Nº 2"]
        self.assertEqual((cutanda["lat"], cutanda["lon"]), (40.934940, -1.184232))

        self.assertTrue(violante["lineas"])
        self.assertTrue(cutanda["lineas"])


if __name__ == "__main__":
    unittest.main()


class OptimizacionesAvanzaTests(unittest.TestCase):
    def test_fusiona_un_coche_con_su_posicion_mas_reciente(self):
        flota = {
            "4809": {
                "coche": "4809",
                "lat": 41.0,
                "lon": -0.9,
                "eta_minutos": 1,
                "capturado_epoch": 100.0,
            }
        }
        app_module._fusionar_buses_avanza(flota, [{
            "coche": "4809",
            "lat": 41.1,
            "lon": -0.8,
            "eta_minutos": 8,
            "capturado_epoch": 200.0,
        }])
        self.assertEqual(flota["4809"]["lat"], 41.1)
        self.assertEqual(flota["4809"]["eta_minutos"], 8)

    def test_ignora_una_posicion_mas_antigua_que_la_ya_guardada(self):
        flota = {
            "4809": {
                "coche": "4809",
                "lat": 41.1,
                "lon": -0.8,
                "capturado_epoch": 200.0,
            }
        }
        app_module._fusionar_buses_avanza(flota, [{
            "coche": "4809",
            "lat": 41.0,
            "lon": -0.9,
            "capturado_epoch": 150.0,
        }])
        self.assertEqual(flota["4809"]["lat"], 41.1)

    def test_cache_compartida_no_duplica_el_catalogo_de_paradas(self):
        cache = {
            "timestamp": 100.0,
            "data": {
                "buses": [{"coche": "4809"}],
                "_postes_red": [{"poste": 1}, {"poste": 2}],
            },
        }
        limpia = app_module._cache_avanza_sin_catalogo(cache)
        self.assertNotIn("_postes_red", limpia["data"])
        self.assertIn("_postes_red", cache["data"])

    def test_cache_sin_catalogo_conserva_la_lista_de_autobuses(self):
        cache = {
            "timestamp": 100.0,
            "data": {
                "buses": [{"coche": "4809"}, {"coche": "4810"}],
                "_postes_red": [{"poste": 1}],
            },
        }
        limpia = app_module._cache_avanza_sin_catalogo(cache)
        self.assertEqual(
            [bus["coche"] for bus in limpia["data"]["buses"]],
            ["4809", "4810"],
        )


    def test_cache_compacta_la_lista_de_paradas_a_un_contador(self):
        cache = {
            "timestamp": 100.0,
            "data": {
                "buses": [{"coche": "4809"}],
                "paradas_consultadas": [{"poste": 10}, {"poste": 20}, {"poste": 30}],
                "_postes_red": [{"poste": 1}],
            },
        }
        limpia = app_module._cache_avanza_sin_catalogo(cache)
        datos = limpia["data"]
        self.assertNotIn("paradas_consultadas", datos)
        self.assertNotIn("_postes_red", datos)
        self.assertEqual(datos["paradas_consultadas_count"], 3)
        self.assertEqual(len(datos["buses"]), 1)

    def test_redis_guarda_estado_cache_y_catalogo_en_claves_separadas(self):
        class FakePipeline:
            def __init__(self, cliente):
                self.cliente = cliente
                self.operaciones = []

            def get(self, clave):
                self.operaciones.append(("get", clave))
                return self

            def set(self, clave, valor, ex=None):
                self.operaciones.append(("set", clave, valor))
                return self

            def delete(self, clave):
                self.operaciones.append(("delete", clave))
                return self

            def execute(self):
                resultados = []
                for operacion in self.operaciones:
                    if operacion[0] == "get":
                        resultados.append(self.cliente.datos.get(operacion[1]))
                    elif operacion[0] == "set":
                        self.cliente.datos[operacion[1]] = operacion[2]
                        resultados.append(True)
                    else:
                        self.cliente.datos.pop(operacion[1], None)
                        resultados.append(1)
                return resultados

        class FakeRedis:
            def __init__(self):
                self.datos = {}

            def pipeline(self, transaction=False):
                return FakePipeline(self)

        cliente = FakeRedis()
        estado = {"fase": "completado", "escaneo_en_curso": False}
        cache = {
            "timestamp": 123.0,
            "data": {
                "buses": [{"coche": "4809"}],
                "paradas_consultadas": [{"poste": 10}, {"poste": 20}],
                "_postes_red": [{"poste": 1}, {"poste": 2}],
            },
        }
        catalogo = {"postes": [{"poste": 10}, {"poste": 20}]}

        with (
            patch("app.state.AVANZA_REDIS_CLIENT", cliente),
            patch("app.state.AVANZA_REDIS_MIGRATED", False),
            patch("app.state.AVANZA_REDIS_ACTIVE_LOCK_TOKEN", None),
        ):
            app_module._guardar_avanza_estado_compartido(
                estado=estado,
                cache=cache,
                actualizar_cache=True,
                catalogo=catalogo,
            )
            contenido = app_module._leer_avanza_estado_compartido()

        self.assertEqual(contenido["state"], estado)
        self.assertEqual(contenido["catalogo"], catalogo)
        self.assertEqual(
            contenido["cache"]["data"]["paradas_consultadas_count"], 2
        )
        self.assertNotIn(
            "paradas_consultadas", contenido["cache"]["data"]
        )
        self.assertNotIn(
            "paradas_gps_completadas", contenido["cache"]["data"]
        )
        self.assertNotIn(app_module.AVANZA_REDIS_STATE_KEY, cliente.datos)
        self.assertIn(app_module.AVANZA_REDIS_STATE_DATA_KEY, cliente.datos)
        self.assertIn(app_module.AVANZA_REDIS_CACHE_DATA_KEY, cliente.datos)
        self.assertIn(app_module.AVANZA_REDIS_CATALOG_DATA_KEY, cliente.datos)

    def test_endpoint_avanza_devuelve_contador_sin_array_de_paradas(self):
        datos = {
            "buses": [{"coche": "4809"}],
            "paradas_consultadas": [{"poste": 10}, {"poste": 20}],
            "total_paradas": 4,
            "actualizado": "2026-11-23T20:00:00+01:00",
        }
        estado = {
            "fase": "completado",
            "escaneo_en_curso": False,
            "seguimiento_en_curso": True,
            "coches_unicos_detectados": 1,
        }
        with (
            patch("app.avanza.orquestador.iniciar_barrido_avanza_si_necesario"),
            patch("app.avanza.estado._sincronizar_avanza_estado_compartido",
                return_value=(datos, estado, time.time()),
            ),
        ):
            cliente = app.test_client()
            cliente.post(
                "/api/avanza/login",
                json={
                    "usuario": app_module.AVANZA_LOGIN_USER,
                    "password": app_module.AVANZA_LOGIN_PASSWORD,
                },
            )
            respuesta = cliente.get("/api/avanza/urbanos")

        self.assertEqual(respuesta.status_code, 200)
        payload = respuesta.get_json()
        self.assertEqual(payload["paradas_consultadas_count"], 2)
        self.assertEqual(payload["paradas_sin_respuesta_count"], 2)
        self.assertNotIn("paradas_consultadas", payload)
        self.assertEqual(len(payload["buses"]), 1)

    def test_endpoint_avanza_usa_el_progreso_actual_durante_el_escaneo(self):
        datos = {
            "buses": [{"coche": "4809"}],
            "paradas_consultadas": [{"poste": 1}, {"poste": 2}, {"poste": 3}],
            "total_paradas": 3,
        }
        estado = {
            "fase": "consultando_gps",
            "escaneo_en_curso": True,
            "paradas_descubiertas": 5,
            "paradas_gps_consultadas": [{"poste": 10}, {"poste": 20}],
            "buses_parciales": [{"coche": "4810"}],
        }
        with (
            patch("app.avanza.orquestador.iniciar_barrido_avanza_si_necesario"),
            patch("app.avanza.estado._sincronizar_avanza_estado_compartido",
                return_value=(datos, estado, 100.0),
            ),
        ):
            cliente = app.test_client()
            cliente.post(
                "/api/avanza/login",
                json={
                    "usuario": app_module.AVANZA_LOGIN_USER,
                    "password": app_module.AVANZA_LOGIN_PASSWORD,
                },
            )
            respuesta = cliente.get("/api/avanza/urbanos")

        payload = respuesta.get_json()
        self.assertEqual(payload["paradas_consultadas_count"], 2)
        self.assertEqual(payload["total_paradas"], 5)
        self.assertEqual(payload["buses"][0]["coche"], "4810")
        self.assertNotIn("paradas_gps_consultadas", payload)
        self.assertNotIn("buses_parciales", payload)


class CorreccionesPdfT01T13Tests(unittest.TestCase):
    """Horarios oficiales en PDF (T01 y T13) frente al GTFS 2026-12-03.

    Las correcciones viven en data/correcciones_gtfs.json y las aplica
    scripts/importar_gtfs.py al regenerar los .b64; el PDF oficial manda
    sobre el GTFS. Las horas citadas son las del PDF.
    """

    def setUp(self):
        self.client = app.test_client()

    def _horario(self, codigo):
        return GTFS_DATASETS[codigo]["schedule"]

    def _etiquetas(self, codigo):
        horario = self._horario(codigo)
        calendario = [
            {"service_id": sid, **servicio}
            for sid, servicio in horario["services"].items()
        ]
        excepciones = [
            {
                "service_id": e["service_id"],
                "date": e["date"],
                "exception_type": e["exception_type"],
            }
            for e in horario["exceptions"]
        ]
        return etiquetas_de_servicio(calendario, excepciones)

    def _viajes_ruta(self, codigo, short, direction_id=None, etiqueta=None):
        """Pasos ordenados de cada viaje de una ruta en un servicio dado."""
        horario = self._horario(codigo)
        route_id = next(
            rid
            for rid, info in horario["routes"].items()
            if info["short_name"] == short
        )
        service_ids = None
        if etiqueta:
            etiquetas = self._etiquetas(codigo)
            service_ids = {
                sid for sid, lab in etiquetas.items() if lab == etiqueta
            }
        viajes = {}
        for registro in horario["stop_times"]:
            if registro["route_id"] != route_id:
                continue
            if service_ids is not None and registro["service_id"] not in service_ids:
                continue
            if direction_id is not None and str(
                registro.get("direction_id")
            ) != str(direction_id):
                continue
            viajes.setdefault(registro["trip_id"], []).append(registro)
        resultado = []
        for pasos in viajes.values():
            pasos.sort(key=lambda r: int(r.get("stop_sequence") or 0))
            resultado.append(pasos)
        nombres = GTFS_DATASETS[codigo]["lookup"]["stops"]
        return resultado, nombres

    def _horas(self, pasos, nombres):
        # El GTFS trae algunos nombres con doble espacio (p. ej.
        # "Zaragoza.  Estación Intermodal"); se colapsan para comparar.
        return [
            (
                " ".join((nombres.get(p["stop_id"]) or "").split()),
                p["departure_time"],
            )
            for p in pasos
        ]

    def _viaje_por_salida(self, codigo, short, direction_id, etiqueta, salida):
        viajes, nombres = self._viajes_ruta(
            codigo, short, direction_id=direction_id, etiqueta=etiqueta
        )
        for pasos in viajes:
            if pasos and pasos[0]["departure_time"] == salida:
                return pasos, nombres
        self.fail(
            f"No hay viaje {short} dir {direction_id} {etiqueta} "
            f"con salida {salida}"
        )

    # ---- T01-12: ruta que no existía en el GTFS ----

    def test_t01_12_existe_con_sus_horarios_del_pdf(self):
        nombres = {
            info["short_name"]
            for info in self._horario("T01")["routes"].values()
        }
        self.assertIn("T01-12", nombres)
        # Ida LMXJV 7:20 Tiermas - Jaca (PDF, pág. 24).
        pasos, lookup = self._viaje_por_salida(
            "T01", "T01-12", "0", "L", "07:20:00"
        )
        self.assertEqual(len(pasos), 12)
        self.assertEqual(
            self._horas(pasos, lookup),
            [
                ("Tiermas", "07:20:00"),
                ("Esco", "07:27:00"),
                ("Salvatierra de Esca", "07:30:00"),
                ("Sigüés", "07:35:00"),
                ("Sigües (Venta Carrica) - cruce", "07:39:00"),
                ("Asso-Veral", "07:47:00"),
                ("Venta del Veral", "07:53:00"),
                ("Berdún", "08:00:00"),
                ("Puente La Reina de Jaca. Mesón La Reina N-240", "08:11:00"),
                ("Santa Cilia de Jaca. Marquesina", "08:20:00"),
                ("Santa Cruz de la Seros - Rotonda", "08:27:00"),
                ("Jaca. Estación de autobuses", "08:47:00"),
            ],
        )
        # Ida LMXJV 15:35 y Vuelta LMXJV 14:05 (PDF, págs. 24-25).
        pasos, _ = self._viaje_por_salida(
            "T01", "T01-12", "0", "L", "15:35:00"
        )
        self.assertEqual(pasos[-1]["departure_time"], "17:02:00")
        pasos, _ = self._viaje_por_salida(
            "T01", "T01-12", "1", "L", "14:05:00"
        )
        self.assertEqual(pasos[-1]["departure_time"], "15:32:00")
        self.assertEqual(pasos[-1]["stop_id"], "corr-t01-tiermas")
        # La parada nueva de Tiermas está en el mapa con sus coordenadas.
        datos = self.client.get("/api/mapa/t01").get_json()
        tiermas = next(
            p for p in datos["stops"] if p["name"] == "Tiermas"
        )
        self.assertEqual(tiermas["lineas"], ["T01-12"])
        self.assertAlmostEqual(tiermas["lat"], 42.6150615, places=4)
        self.assertAlmostEqual(tiermas["lon"], -1.1162823, places=4)

    # ---- Correcciones concretas T01 ----

    def test_t01_01_horas_intermedias_son_las_del_pdf(self):
        # Ida LMXJV 9:00 Jaca - Zaragoza (PDF, pág. 2): el GTFS ponía
        # Sabiñánigo Est 09:16, Hostal 09:27, Huesca 10:10 e Intermodal
        # 11:25; el PDF dice 09:19, 09:40, 10:15 y 11:30.
        pasos, lookup = self._viaje_por_salida(
            "T01", "T01-01", "0", "L", "09:00:00"
        )
        horas = dict(self._horas(pasos, lookup))
        self.assertEqual(horas["Sabiñánigo. Estación (C/ Serrablo nº 4)"], "09:19:00")
        self.assertEqual(horas["Hostal de Ipiés"], "09:40:00")
        self.assertEqual(horas["Huesca. Estación de autobuses"], "10:15:00")
        self.assertEqual(horas["Zaragoza. Intercambiador Actur"], "11:14:00")
        self.assertEqual(horas["Zaragoza. Estación Intermodal"], "11:30:00")

    def test_t01_06_servicios_s_y_df_ya_no_estan_intercambiados(self):
        # Ida: el PDF (pág. 12) da S 08:25 y DF 08:35; el GTFS los tenía
        # al revés (S 08:35, DF 08:25).
        viajes_s, _ = self._viajes_ruta("T01", "T01-06", direction_id="0", etiqueta="S")
        salidas_s = {p[0]["departure_time"] for p in viajes_s}
        self.assertIn("08:25:00", salidas_s)
        self.assertNotIn("08:35:00", salidas_s)
        viajes_df, _ = self._viajes_ruta(
            "T01", "T01-06", direction_id="0", etiqueta="DF"
        )
        salidas_df = {p[0]["departure_time"] for p in viajes_df}
        self.assertIn("08:35:00", salidas_df)
        self.assertNotIn("08:25:00", salidas_df)

    def test_t01_09_sin_expedicion_fantasma_de_las_16_15(self):
        # El GTFS tenía una salida DF/S 16:15 Panticosa - Jaca que el PDF
        # (pág. 15) no recoge: esa expedición es a las 15:45 (LMXJV+S+DF).
        viajes, _ = self._viajes_ruta("T01", "T01-09", direction_id="0", etiqueta="DF")
        salidas = {p[0]["departure_time"] for p in viajes}
        self.assertNotIn("16:15:00", salidas)
        self.assertIn("15:45:00", salidas)

    # ---- Correcciones concretas T13 ----

    def test_t13_01_vuelta_paradas_de_zaragoza_segun_pdf(self):
        # Vuelta LMXJV 7:05 (PDF, pág. 21): Pº María Agustín 7:00,
        # Intermodal 7:05 y Calatayud 8:15, sin pasar por La Muela ni
        # La Almunia; el GTFS ponía un 07:10 por La Muela y La Almunia.
        pasos, lookup = self._viaje_por_salida(
            "T13", "T13-01", "1", "L", "07:00:00"
        )
        self.assertEqual(
            self._horas(pasos, lookup),
            [
                ("Zaragoza. María Agustín 37 (frente Museo)", "07:00:00"),
                ("Zaragoza. Estación Intermodal", "07:05:00"),
                ("Calatayud. Estación de autobuses", "08:15:00"),
            ],
        )

    def test_t13_56_reconstruida_segun_pdf(self):
        # Ida LMXJV 8:00 Aguarón - La Almunia (PDF, pág. 55): el GTFS
        # tenía un horario completamente distinto para esta línea.
        pasos, lookup = self._viaje_por_salida(
            "T13", "T13-56", "0", "L", "08:00:00"
        )
        self.assertEqual(
            self._horas(pasos, lookup),
            [
                ("Aguarón. Ctra. esquina Marin Bosqued", "08:00:00"),
                ("Cariñena. Avda. Ribo Lahoz", "08:08:00"),
                ("Almonacid de la Sierra. Plaza", "08:20:00"),
                ("Alpartir. Paseo Ramón y Cajal S/N", "08:40:00"),
                ("La Almunia de Doña Godina. Carretera de Alpartir (Marquesina)", "08:50:00"),
                ("La Almunia de Doña Godina. Avda. Corazón de Jesús (Matadero)", "08:52:00"),
                ("La Almunia de Doña Godina. Avda. San Juan Bosco (Marquesina EUPLA)", "08:55:00"),
            ],
        )
        # Todos los viajes de T13-56 son los reconstruidos desde el PDF.
        horario = self._horario("T13")
        route_id = next(
            rid
            for rid, info in horario["routes"].items()
            if info["short_name"] == "T13-56"
        )
        viajes = {
            r["trip_id"] for r in horario["stop_times"]
            if r["route_id"] == route_id
        }
        self.assertTrue(viajes)
        self.assertTrue(all(t.startswith("corr-") for t in viajes))

    def test_t13_25_y_t13_59_eliminadas_por_no_estar_en_pdf(self):
        # T13-25 y T13-59 no están en el PDF oficial: ya no existen y se
        # eliminan de la plataforma (rutas, viajes y paradas). Quedan
        # registradas en correcciones_gtfs.json ("eliminadas") para que una
        # futura reimportación del GTFS no las resucite.
        horario = self._horario("T13")
        self.assertNotIn("T13-25", [
            info["short_name"] for info in horario["routes"].values()
        ])
        self.assertNotIn("T13-59", [
            info["short_name"] for info in horario["routes"].values()
        ])
        self.assertEqual(
            {r["route_id"] for r in horario["stop_times"]}
            & set(horario["routes"]),
            set(horario["routes"]),
        )
        self.assertEqual(len(horario["routes"]), 34)
        # Ningún viaje servido es ya de esas rutas.
        self.assertFalse([
            r for r in horario["stop_times"]
            if r.get("route_id") not in horario["routes"]
        ])

        datos = self.client.get("/api/mapa/t13").get_json()
        rutas = {r["short_name"]: r for r in datos["routes"]}
        self.assertEqual(len(rutas), 34)
        self.assertNotIn("T13-25", rutas)
        self.assertNotIn("T13-59", rutas)
        # Peramán solo la servía la T13-59: ya no aparece en el mapa.
        nombres = [p["name"] for p in datos["stops"]]
        self.assertNotIn("Peramán", nombres)
        # Bijuesca sigue, pero solo por la T13-23 del PDF.
        bijuesca = [p for p in datos["stops"] if p["name"].startswith("Bijuesca")]
        self.assertEqual(len(bijuesca), 1)
        self.assertEqual(bijuesca[0]["lineas"], ["T13-23"])

    # ---- Servicio a la demanda ----

    def test_registro_de_correcciones_cubre_t01_y_t13(self):
        import json

        with open("data/correcciones_gtfs.json", encoding="utf-8") as fichero:
            correcciones = json.load(fichero)
        self.assertEqual(len(correcciones["a_demanda"]["T01"]), 28)
        # La T13 ya no es a la demanda por línea: la demanda es por parada
        # (punto rojo del esquema del PDF) y vive en a_demanda_paradas.
        self.assertNotIn("T13", correcciones["a_demanda"])
        self.assertEqual(correcciones["telefonos_demanda"]["T01"], "607.361.730")
        self.assertEqual(correcciones["telefonos_demanda"]["T13"], "976 21 93 20")
        self.assertIn("T01-12", correcciones["horarios"]["T01"])
        self.assertIn("T13-56", correcciones["horarios"]["T13"])
        # Rutas del GTFS que no están en el PDF oficial: eliminadas
        # (la T03-11 tampoco está en el PDF T03, 2026-12-12; la
        # T06-23 y la T06-62 no están en el PDF T06. T07/T08/T09/
        # T10/T11/T15 no eliminan ninguna: lista vacía explícita).
        self.assertEqual(
            correcciones["eliminadas"],
            {
                "T12": ["T12-04", "T12-21", "T12-22", "T12-52", "T12-54", "T12-55"],
                "T13": ["T13-25", "T13-59"],
                "T03": ["T03-11"],
                "T06": ["T06-23", "T06-62"],
                "T07": [],
                "T08": [],
                "T09": [],
                "T10": [],
                "T11": [],
                "T15": [],
            },
        )
        # Demanda por parada de la T13: 21 líneas y 80 pares (línea, parada).
        demanda_paradas = correcciones["a_demanda_paradas"]["T13"]
        self.assertEqual(len(demanda_paradas), 21)
        self.assertEqual(
            sum(len(paradas) for paradas in demanda_paradas.values()), 80
        )
        # T13-07: solo Purujosa, Calcena, Trasobares y Tierga.
        self.assertEqual(
            set(demanda_paradas["T13-07"]),
            {
                "95829155-cb7e-463e-b07e-c4fa628accce",  # Purujosa
                "9ab0f25e-a66f-4226-98fe-cbde20da7507",  # Calcena
                "489f4158-5e15-4fd4-8b93-bc321e520c87",  # Trasobares
                "820f7ed5-8ef5-469e-8dbd-c21f28e6add2",  # Tierga
            },
        )
        # T13-57: todas sus paradas son a la demanda.
        self.assertEqual(len(demanda_paradas["T13-57"]), 5)
        # T13-01 no tiene ninguna parada a la demanda.
        self.assertNotIn("T13-01", demanda_paradas)

    def test_lineas_a_la_demanda_t01_en_api_mapa(self):
        datos = self.client.get("/api/mapa/t01").get_json()
        rutas = {r["short_name"]: r for r in datos["routes"]}
        self.assertEqual(len(rutas), 55)
        for short in ("T01-12", "T01-25", "T01-32", "T01-80"):
            self.assertTrue(rutas[short]["a_demanda"], short)
            self.assertEqual(rutas[short]["telefono_reserva"], "607.361.730")
        for short in ("T01-01", "T01-06", "T01-09"):
            self.assertFalse(rutas[short]["a_demanda"], short)
            self.assertEqual(rutas[short]["telefono_reserva"], "")

    def test_lineas_a_la_demanda_t13_en_api_mapa(self):
        datos = self.client.get("/api/mapa/t13").get_json()
        rutas = {r["short_name"]: r for r in datos["routes"]}
        # Ninguna línea de la T13 es ya a la demanda entera: la demanda
        # es por parada (punto rojo del esquema del PDF oficial).
        self.assertFalse(any(r["a_demanda"] for r in rutas.values()))
        # T13-07: solo sus 4 paradas con punto rojo.
        self.assertEqual(
            set(rutas["T13-07"]["paradas_a_demanda"]),
            {
                "95829155-cb7e-463e-b07e-c4fa628accce",  # Purujosa
                "9ab0f25e-a66f-4226-98fe-cbde20da7507",  # Calcena
                "489f4158-5e15-4fd4-8b93-bc321e520c87",  # Trasobares
                "820f7ed5-8ef5-469e-8dbd-c21f28e6add2",  # Tierga
            },
        )
        self.assertEqual(rutas["T13-07"]["telefono_reserva"], "976 21 93 20")
        # T13-57: todas sus paradas son a la demanda.
        paradas_t13_57 = {
            p["id"] for p in datos["stops"] if "T13-57" in p["lineas"]
        }
        self.assertTrue(paradas_t13_57)
        self.assertEqual(
            set(rutas["T13-57"]["paradas_a_demanda"]), paradas_t13_57
        )
        # T13-01 no tiene ninguna parada a la demanda.
        self.assertEqual(rutas["T13-01"]["paradas_a_demanda"], [])
        self.assertEqual(rutas["T13-01"]["telefono_reserva"], "")
        # Las dos rutas eliminadas ya no existen.
        self.assertNotIn("T13-25", rutas)
        self.assertNotIn("T13-59", rutas)

    def test_api_horarios_incluye_flag_a_la_demanda(self):
        fecha = date.today() + timedelta(days=1)
        dataset = {
            "map": {"stops": {"T01-12": [{"id": "parada-prueba"}]}},
            "schedule": {
                "routes": {
                    "ruta-demanda": {
                        "short_name": "T01-12",
                        "long_name": "Tiermas - Jaca",
                        "a_demanda": True,
                        "telefono_reserva": "607.361.730",
                    },
                    "ruta-normal": {
                        "short_name": "T01-01",
                        "long_name": "Jaca - Zaragoza",
                    },
                    "ruta-parcial": {
                        "short_name": "T13-07",
                        "long_name": "Calcena - Zaragoza",
                        "a_demanda_paradas": ["parada-prueba"],
                        "telefono_reserva": "976 21 93 20",
                    },
                    "ruta-parcial-otra": {
                        "short_name": "T13-08",
                        "long_name": "Calcena - Zaragoza",
                        "a_demanda_paradas": ["otra-parada"],
                        "telefono_reserva": "976 21 93 20",
                    },
                },
                "services": {},
                "exceptions": [{
                    "service_id": "servicio-prueba",
                    "date": fecha.strftime("%Y%m%d"),
                    "exception_type": "1",
                }],
                "stop_times": [
                    {
                        "stop_id": "parada-prueba",
                        "service_id": "servicio-prueba",
                        "departure_time": "10:00:00",
                        "route_id": "ruta-demanda",
                        "headsign": "Jaca",
                        "trip_id": "viaje-demanda",
                        "direction_id": "0",
                    },
                    {
                        "stop_id": "parada-prueba",
                        "service_id": "servicio-prueba",
                        "departure_time": "11:00:00",
                        "route_id": "ruta-normal",
                        "headsign": "Zaragoza",
                        "trip_id": "viaje-normal",
                        "direction_id": "0",
                    },
                    {
                        "stop_id": "parada-prueba",
                        "service_id": "servicio-prueba",
                        "departure_time": "12:00:00",
                        "route_id": "ruta-parcial",
                        "headsign": "Zaragoza",
                        "trip_id": "viaje-parcial",
                        "direction_id": "0",
                    },
                    {
                        "stop_id": "parada-prueba",
                        "service_id": "servicio-prueba",
                        "departure_time": "13:00:00",
                        "route_id": "ruta-parcial-otra",
                        "headsign": "Zaragoza",
                        "trip_id": "viaje-parcial-otra",
                        "direction_id": "0",
                    },
                ],
            },
            "has_map": True,
            "has_schedules": True,
            "has_realtime": False,
        }
        with patch("app.state.obtener_dataset_gtfs", return_value=dataset):
            respuesta = self.client.get(
                "/api/paradas/parada-prueba/horarios?concesion=T01&fecha="
                + fecha.isoformat()
            )
        self.assertEqual(respuesta.status_code, 200)
        horarios = {
            h["linea"]: h for h in respuesta.get_json()["horarios"]
        }
        self.assertTrue(horarios["T01-12"]["a_demanda"])
        self.assertEqual(horarios["T01-12"]["telefono_reserva"], "607.361.730")
        self.assertFalse(horarios["T01-01"]["a_demanda"])
        self.assertEqual(horarios["T01-01"]["telefono_reserva"], "")
        # Demanda por parada (T13): la parada sí está en la lista de la
        # línea -> a la demanda; si no está -> no, aunque la línea tenga
        # otras paradas a la demanda.
        self.assertTrue(horarios["T13-07"]["a_demanda"])
        self.assertEqual(horarios["T13-07"]["telefono_reserva"], "976 21 93 20")
        self.assertFalse(horarios["T13-08"]["a_demanda"])
        self.assertEqual(horarios["T13-08"]["telefono_reserva"], "976 21 93 20")

    def test_horarios_parada_sin_rutas_eliminadas_y_con_rutas_pdf(self):
        # Malanquilla la servían la T13-24 (PDF, sigue) y la T13-25
        # (eliminada). Se busca la primera fecha con servicio dentro de
        # la vigencia del GTFS.
        stop_id = "07c328bd-dd8a-4148-bb54-bd4f15d10d2d"  # Malanquilla
        fecha = date.today() + timedelta(days=1)
        lineas = set()
        while fecha <= date(2026, 12, 24):
            respuesta = self.client.get(
                "/api/paradas/" + stop_id + "/horarios?concesion=T13&fecha="
                + fecha.isoformat()
            )
            self.assertEqual(respuesta.status_code, 200)
            horarios = respuesta.get_json()["horarios"]
            if horarios:
                lineas = {h["linea"] for h in horarios}
                break
            fecha += timedelta(days=1)
        self.assertIn("T13-24", lineas)
        self.assertNotIn("T13-25", lineas)
        self.assertNotIn("T13-59", lineas)

    def test_horarios_parada_demanda_por_parada_t13_07(self):
        # Purujosa tiene el punto rojo en la T13-07 (a la demanda) y
        # Mesones de Isuela no: el flag depende de la parada, no de la
        # línea. Se busca la primera fecha con servicio de la T13-07.
        fecha = date.today() + timedelta(days=1)
        while fecha <= date(2026, 12, 24):
            respuesta = self.client.get(
                "/api/paradas/95829155-cb7e-463e-b07e-c4fa628accce"
                "/horarios?concesion=T13&fecha=" + fecha.isoformat()
            )
            self.assertEqual(respuesta.status_code, 200)
            purujosa = [
                h for h in respuesta.get_json()["horarios"]
                if h["linea"] == "T13-07"
            ]
            if purujosa:
                break
            fecha += timedelta(days=1)
        self.assertTrue(purujosa)
        self.assertTrue(all(h["a_demanda"] for h in purujosa))
        self.assertTrue(all(
            h["telefono_reserva"] == "976 21 93 20" for h in purujosa
        ))
        respuesta = self.client.get(
            "/api/paradas/2fd33947-f877-4b15-8daf-bbb2b7994e9f"
            "/horarios?concesion=T13&fecha=" + fecha.isoformat()
        )
        self.assertEqual(respuesta.status_code, 200)
        mesones = [
            h for h in respuesta.get_json()["horarios"]
            if h["linea"] == "T13-07"
        ]
        self.assertTrue(mesones)
        self.assertFalse(any(h["a_demanda"] for h in mesones))

    def test_parada_hispanidad_con_nombre_del_pdf(self):
        # El nombre GTFS "Vía Hispanidad, 80" no existe como parada; el
        # PDF oficial de la T13 la llama "Zaragoza. Vía Hispanidad (NII
        # - CEIP Hispanidad)". El renombre vive en
        # data/correcciones_gtfs.json (renombres_paradas) y lo aplica el
        # importador; cambia el nombre y las coordenadas (las del GTFS,
        # 41.6474829, -0.9174902, tampoco eran correctas: la ubicación
        # correcta es 41.646449, -0.922940), no los horarios. La parada
        # de Enlaces es otra distinta y no se toca.
        stop_id = "e57975a6-1f9f-429c-a6b0-e998dc9608da"
        nombre = "Zaragoza. Vía Hispanidad (NII - CEIP Hispanidad)"
        nombres = GTFS_DATASETS["T13"]["lookup"]["stops"]
        self.assertEqual(nombres.get(stop_id), nombre)
        self.assertNotIn("Vía Hispanidad, 80", nombres.values())
        paradas_mapa = [
            parada
            for lista in GTFS_DATASETS["T13"]["map"]["stops"].values()
            for parada in lista
            if parada["id"] == stop_id
        ]
        self.assertTrue(paradas_mapa)
        self.assertTrue(all(p["name"] == nombre for p in paradas_mapa))
        self.assertTrue(all(
            (p["lat"], p["lon"]) == (41.646449, -0.92294)
            for p in paradas_mapa
        ))
        # /api/mapa/T13 la sirve con el nombre del PDF.
        respuesta = self.client.get("/api/mapa/T13")
        self.assertEqual(respuesta.status_code, 200)
        paradas_api = [
            p for p in respuesta.get_json()["stops"] if p["id"] == stop_id
        ]
        self.assertTrue(paradas_api)
        self.assertEqual(paradas_api[0]["name"], nombre)
        self.assertNotIn(
            "Vía Hispanidad, 80",
            [p["name"] for p in respuesta.get_json()["stops"]],
        )
        # /api/paradas/<id>/horarios sigue sirviendo la parada con sus
        # horarios: la T13-01 ida 06:30 pasa a las 07:25 (PDF).
        fecha = date.today() + timedelta(days=1)
        salidas = []
        while fecha <= date(2026, 12, 24):
            respuesta = self.client.get(
                "/api/paradas/" + stop_id + "/horarios?concesion=T13&fecha="
                + fecha.isoformat()
            )
            self.assertEqual(respuesta.status_code, 200)
            salidas = [
                h for h in respuesta.get_json()["horarios"]
                if h["linea"] == "T13-01"
            ]
            if salidas:
                break
            fecha += timedelta(days=1)
        self.assertTrue(salidas)
        self.assertIn("07:25", {h["hora"] for h in salidas})

    def test_interfaz_muestra_la_nota_a_la_demanda(self):
        # v2: la demanda se ve parada a parada — etiqueta «a demanda»
        # en salidas y detalle del viaje, y marcador rojo solo si la
        # parada es exclusivamente a la demanda. La nota de reserva y
        # los textos resumen del tramo van en la vista de línea y en la
        # de parada (nota_reserva y tramo_a_demanda de la API v2).
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn("a_demanda_exclusiva", html)
        self.assertIn("a-demanda", html)
        self.assertIn("a demanda", html)
        self.assertIn("solo a la demanda", html)
        self.assertIn("nota_reserva", html)
        self.assertIn("telefono_reserva", html)
        self.assertIn("Tramo a la demanda", html)
        self.assertIn("textoTramoDemanda(tramo)", html)


class CorreccionesPdfT12Tests(unittest.TestCase):
    """Horarios oficiales en PDF de la T12 (6 de noviembre de 2026).

    Las correcciones viven en data/correcciones_gtfs.json y las aplica
    scripts/importar_gtfs.py al regenerar los .b64; el PDF oficial manda
    sobre el GTFS. Las horas citadas son las del PDF (páginas 2-14).
    El PDF no tiene capa de texto: se extrajo por OCR y se verificó
    página a página; los puntos de color, con PyMuPDF.
    """

    def setUp(self):
        self.client = app.test_client()

    def _horario(self, codigo):
        return GTFS_DATASETS[codigo]["schedule"]

    def _etiquetas(self, codigo):
        horario = self._horario(codigo)
        calendario = [
            {"service_id": sid, **servicio}
            for sid, servicio in horario["services"].items()
        ]
        excepciones = [
            {
                "service_id": e["service_id"],
                "date": e["date"],
                "exception_type": e["exception_type"],
            }
            for e in horario["exceptions"]
        ]
        return etiquetas_de_servicio(calendario, excepciones)

    def _viajes_ruta(self, codigo, short, direction_id=None, etiqueta=None):
        horario = self._horario(codigo)
        route_id = next(
            rid
            for rid, info in horario["routes"].items()
            if info["short_name"] == short
        )
        service_ids = None
        if etiqueta:
            etiquetas = self._etiquetas(codigo)
            service_ids = {
                sid for sid, lab in etiquetas.items() if lab == etiqueta
            }
        viajes = {}
        for registro in horario["stop_times"]:
            if registro["route_id"] != route_id:
                continue
            if service_ids is not None and registro["service_id"] not in service_ids:
                continue
            if direction_id is not None and str(
                registro.get("direction_id")
            ) != str(direction_id):
                continue
            viajes.setdefault(registro["trip_id"], []).append(registro)
        resultado = []
        for pasos in viajes.values():
            pasos.sort(key=lambda r: int(r.get("stop_sequence") or 0))
            resultado.append(pasos)
        nombres = GTFS_DATASETS[codigo]["lookup"]["stops"]
        return resultado, nombres

    def _horas(self, pasos, nombres):
        return [
            (
                " ".join((nombres.get(p["stop_id"]) or "").split()),
                p["departure_time"],
            )
            for p in pasos
        ]

    def _viaje_por_salida(self, codigo, short, direction_id, etiqueta, salida):
        viajes, nombres = self._viajes_ruta(
            codigo, short, direction_id=direction_id, etiqueta=etiqueta
        )
        for pasos in viajes:
            if pasos and pasos[0]["departure_time"] == salida:
                return pasos, nombres
        self.fail(
            f"No hay viaje {short} dir {direction_id} {etiqueta} "
            f"con salida {salida}"
        )

    # ---- Rutas reconstruidas desde el PDF ----

    def test_t12_01_horas_intermedias_son_las_del_pdf(self):
        # Ida LMXJV 6:45 Utrillas - Zaragoza (PDF, pág. 2): el GTFS
        # interpolaba las intermedias (Montalbán 06:51, Lécera 07:45,
        # Belchite 07:59); el PDF dice 06:50, 07:39 y 07:52.
        pasos, lookup = self._viaje_por_salida(
            "T12", "T12-01", "0", "L", "06:45:00"
        )
        self.assertEqual(
            self._horas(pasos, lookup),
            [
                ("Utrillas. C/ San Vicente de Paúl", "06:45:00"),
                ("Montalbán", "06:50:00"),
                ("Armillas. Cruce", "06:59:00"),
                ("La Hoz de la Vieja", "07:05:00"),
                ("Cortes de Aragón. Carretera A-2514", "07:11:00"),
                ("Muniesa. Marquesina C/Los Muros 35", "07:18:00"),
                ("Lécera", "07:39:00"),
                ("Belchite. Marquesinas", "07:52:00"),
                ("Belchite C/Mayor 78", "07:52:00"),
                ("El Burgo de Ebro. Avda. Ramón y Cajal, 58", "08:26:00"),
                ("Cartuja Baja", "08:34:00"),
                ("Zaragoza. Av. Cesáreo Alierta, 95", "08:43:00"),
                ("Zaragoza. Av. Cesáreo Alierta, 15", "08:45:00"),
                ("Zaragoza. Estación Intermodal", "08:55:00"),
            ],
        )

    def test_t12_02_cambia_el_orden_en_la_expedicion_de_las_11_45(self):
        # Ida LMXJV 11:45 Lécera - Zaragoza (PDF, pág. 4): la nota (*)
        # dice que en esta expedición cambia el orden de tránsito de
        # Belchite y Codo: Belchite 78 a las 11:55, Belchite 18 a las
        # 11:56 y Codo a las 12:02. El GTFS ponía Codo antes.
        pasos, lookup = self._viaje_por_salida(
            "T12", "T12-02", "0", "L", "11:45:00"
        )
        self.assertEqual(
            self._horas(pasos, lookup),
            [
                ("Lécera", "11:45:00"),
                ("Belchite C/Mayor 78", "11:55:00"),
                ("Belchite. Marquesinas", "11:56:00"),
                ("Codo. Marquesina", "12:02:00"),
                ("El Burgo de Ebro. Avda. Ramón y Cajal, 58", "12:25:00"),
                ("Cartuja Baja", "12:32:00"),
                ("Zaragoza. Av. Cesáreo Alierta, 95", "12:40:00"),
                ("Zaragoza. Av. Cesáreo Alierta, 15", "12:43:00"),
                ("Zaragoza. Estación Intermodal", "13:00:00"),
            ],
        )
        # La parada del IES (**) solo se sirve en la expedición de las
        # 7:45 (8:15) y en la vuelta de las 13:20 (14:15): días lectivos.
        pasos, lookup = self._viaje_por_salida(
            "T12", "T12-02", "0", "L", "07:45:00"
        )
        horas = dict(self._horas(pasos, lookup))
        self.assertEqual(
            horas["Belchite. C/ Mayor, 134 (IES Benjamín Jarnés)"], "08:15:00"
        )
        pasos, lookup = self._viaje_por_salida(
            "T12", "T12-02", "1", "L", "13:20:00"
        )
        horas = dict(self._horas(pasos, lookup))
        self.assertEqual(
            horas["Belchite. C/ Mayor, 134 (IES Benjamín Jarnés)"], "14:15:00"
        )

    def test_t12_20_desvios_por_moneva_y_por_plenas_segun_el_dia(self):
        # La tabla T12-20 (PDF, pág. 8) funde en una sola línea los
        # desvíos: el lunes la expedición de las 6:45 pasa por Plenas
        # (7:15); L/X/V la de las 14:00 pasa por Moneva (14:27) y M/J
        # por Plenas (14:30). El GTFS los tenía en rutas separadas
        # (T12-21/T12-22) y con las horas interpoladas.
        pasos, lookup = self._viaje_por_salida(
            "T12", "T12-20", "0", "L", "06:45:00"
        )
        horas = dict(self._horas(pasos, lookup))
        self.assertEqual(horas["Plenas. Marquesina carretera de entrada"], "07:15:00")
        self.assertNotIn("Moneva. C/ Tablao", horas)
        pasos, lookup = self._viaje_por_salida(
            "T12", "T12-20", "0", "X", "14:00:00"
        )
        horas = dict(self._horas(pasos, lookup))
        self.assertEqual(horas["Moneva. C/ Tablao"], "14:27:00")
        self.assertNotIn("Plenas. Marquesina carretera de entrada", horas)
        pasos, lookup = self._viaje_por_salida(
            "T12", "T12-20", "0", "J", "14:00:00"
        )
        horas = dict(self._horas(pasos, lookup))
        self.assertEqual(horas["Plenas. Marquesina carretera de entrada"], "14:30:00")
        self.assertNotIn("Moneva. C/ Tablao", horas)

    def test_t12_51_fusiona_las_variantes_del_gtfs(self):
        # Fuendetodos - Zaragoza (PDF, pág. 10) es una sola línea: el
        # GTFS la partía en T12-52 (LMXJV), T12-54 (mañana, con IES) y
        # T12-55 (SDF). Las SDF salen de Azuara (8:15), no de Fuendetodos.
        pasos, lookup = self._viaje_por_salida(
            "T12", "T12-51", "0", "S", "08:15:00"
        )
        horas = self._horas(pasos, lookup)
        self.assertEqual(horas[0], ("Azuara. Marquesina Ctra. Zaragoza (El Portal)", "08:15:00"))
        self.assertEqual(horas[-1], ("Zaragoza. Estación Intermodal", "09:45:00"))
        self.assertNotIn("Fuendetodos", dict(horas))
        # La LMXJV de las 7:25 sí sale de Fuendetodos y para en el IES.
        pasos, lookup = self._viaje_por_salida(
            "T12", "T12-51", "0", "L", "07:25:00"
        )
        horas = dict(self._horas(pasos, lookup))
        self.assertEqual(horas["Fuendetodos"], "07:25:00")
        self.assertEqual(
            horas["Belchite. C/ Mayor, 134 (IES Benjamín Jarnés)"], "08:14:00"
        )

    def test_t12_53_y_t12_56_rutas_del_pdf(self):
        # T12-53 Blesa - Muniesa (PDF, pág. 12): solo los jueves, ida
        # 8:30 y vuelta 14:00. T12-56 Belchite - Codo (PDF, pág. 14):
        # solo ida LMXJV 19:45, con vehículo VTC; no existía en el GTFS.
        pasos, lookup = self._viaje_por_salida(
            "T12", "T12-53", "0", "J", "08:30:00"
        )
        self.assertEqual(
            self._horas(pasos, lookup),
            [
                ("Blesa", "08:30:00"),
                ("Muniesa. Marquesina C/Los Muros 35", "08:39:00"),
            ],
        )
        pasos, lookup = self._viaje_por_salida(
            "T12", "T12-53", "1", "J", "14:00:00"
        )
        self.assertEqual(
            self._horas(pasos, lookup),
            [
                ("Muniesa. Marquesina C/Los Muros 35", "14:00:00"),
                ("Blesa", "14:09:00"),
            ],
        )
        pasos, lookup = self._viaje_por_salida(
            "T12", "T12-56", "0", "L", "19:45:00"
        )
        self.assertEqual(
            self._horas(pasos, lookup),
            [
                ("Belchite. Marquesinas", "19:45:00"),
                ("Codo. Marquesina", "20:00:00"),
            ],
        )
        # Todos los viajes de T12-51 y T12-56 son los reconstruidos
        # desde el PDF (no quedan viajes GTFS con sus horas viejas).
        horario = self._horario("T12")
        for short in ("T12-51", "T12-56"):
            route_id = next(
                rid
                for rid, info in horario["routes"].items()
                if info["short_name"] == short
            )
            viajes = {
                r["trip_id"] for r in horario["stop_times"]
                if r["route_id"] == route_id
            }
            self.assertTrue(viajes, short)
            self.assertTrue(all(t.startswith("corr-") for t in viajes), short)

    # ---- Rutas eliminadas: no están en el PDF ----

    def test_rutas_sin_pdf_eliminadas_de_la_t12(self):
        # El GTFS partía el servicio en rutas que el PDF no recoge como
        # líneas propias: T12-04 (Lécera, duplicado de T12-02 con IES),
        # T12-21/T12-22 (variantes de Muniesa, fundidas en T12-20) y
        # T12-52/T12-54/T12-55 (variantes de Fuendetodos, fundidas en
        # T12-51). Quedan registradas en correcciones_gtfs.json.
        horario = self._horario("T12")
        rutas = {info["short_name"] for info in horario["routes"].values()}
        self.assertEqual(
            rutas,
            {"T12-01", "T12-02", "T12-03", "T12-20", "T12-51", "T12-53", "T12-56"},
        )
        self.assertFalse([
            r for r in horario["stop_times"]
            if r.get("route_id") not in horario["routes"]
        ])
        datos = self.client.get("/api/mapa/t12").get_json()
        rutas_api = {r["short_name"]: r for r in datos["routes"]}
        self.assertEqual(set(rutas_api), rutas)
        for eliminada in ("T12-04", "T12-21", "T12-22", "T12-52", "T12-54", "T12-55"):
            self.assertNotIn(eliminada, rutas_api)
        # Moneva y Plenas siguen, pero solo por la T12-20 del PDF.
        for nombre in ("Moneva. C/ Tablao", "Plenas. Marquesina carretera de entrada"):
            paradas = [p for p in datos["stops"] if p["name"] == nombre]
            self.assertEqual(len(paradas), 1, nombre)
            self.assertEqual(paradas[0]["lineas"], ["T12-20"], nombre)
        # Blesa la sirven la T12-20 y la T12-53.
        blesa = [p for p in datos["stops"] if p["name"] == "Blesa"]
        self.assertEqual(len(blesa), 1)
        self.assertEqual(blesa[0]["lineas"], ["T12-20", "T12-53"])

    # ---- Servicio a la demanda ----

    def test_registro_de_correcciones_cubre_la_t12(self):
        import json

        with open("data/correcciones_gtfs.json", encoding="utf-8") as fichero:
            correcciones = json.load(fichero)
        self.assertEqual(
            sorted(correcciones["horarios"]["T12"]),
            ["T12-01", "T12-02", "T12-03", "T12-20", "T12-51", "T12-53", "T12-56"],
        )
        self.assertEqual(
            correcciones["eliminadas"]["T12"],
            ["T12-04", "T12-21", "T12-22", "T12-52", "T12-54", "T12-55"],
        )
        self.assertEqual(correcciones["telefonos_demanda"]["T12"], "976 43 43 04")
        self.assertEqual(
            correcciones["fuentes"]["T12"]["titulo"],
            "Horarios oficiales a 6 de noviembre de 2026",
        )
        # Demanda por parada: solo Blesa en la T12-53 (punto rojo en la
        # tabla Blesa - Muniesa; la vuelta y el resto, amarillos).
        self.assertEqual(
            correcciones["a_demanda_paradas"]["T12"],
            {"T12-53": ["7b38f4ef-3681-46bb-b54f-cfa6259869e2"]},
        )
        self.assertNotIn("T12", correcciones["a_demanda"])

    def test_lineas_a_la_demanda_t12_en_api_mapa(self):
        datos = self.client.get("/api/mapa/t12").get_json()
        rutas = {r["short_name"]: r for r in datos["routes"]}
        # Ninguna línea de la T12 es a la demanda entera.
        self.assertFalse(any(r["a_demanda"] for r in rutas.values()))
        self.assertEqual(
            rutas["T12-53"]["paradas_a_demanda"],
            ["7b38f4ef-3681-46bb-b54f-cfa6259869e2"],  # Blesa
        )
        self.assertEqual(rutas["T12-53"]["telefono_reserva"], "976 43 43 04")
        for short in ("T12-01", "T12-02", "T12-03", "T12-20", "T12-51", "T12-56"):
            self.assertEqual(rutas[short]["paradas_a_demanda"], [], short)
            self.assertEqual(rutas[short]["telefono_reserva"], "", short)

    def test_horarios_parada_demanda_por_parada_t12_53(self):
        # Blesa tiene el punto rojo en la T12-53 (a la demanda) y
        # Muniesa no: el flag depende de la parada, no de la línea.
        # La T12-53 solo circula los jueves: se busca el primer jueves
        # con servicio dentro de la vigencia del GTFS.
        blesa_id = "7b38f4ef-3681-46bb-b54f-cfa6259869e2"
        muniesa_id = "a2beda4c-a111-48f0-840c-527a9ca63f4f"
        fecha = date.today() + timedelta(days=1)
        while fecha <= date(2026, 12, 24):
            respuesta = self.client.get(
                "/api/paradas/" + blesa_id +
                "/horarios?concesion=T12&fecha=" + fecha.isoformat()
            )
            self.assertEqual(respuesta.status_code, 200)
            blesa = [
                h for h in respuesta.get_json()["horarios"]
                if h["linea"] == "T12-53"
            ]
            if blesa:
                break
            fecha += timedelta(days=1)
        self.assertTrue(blesa)
        self.assertTrue(all(h["a_demanda"] for h in blesa))
        self.assertTrue(all(
            h["telefono_reserva"] == "976 43 43 04" for h in blesa
        ))
        respuesta = self.client.get(
            "/api/paradas/" + muniesa_id +
            "/horarios?concesion=T12&fecha=" + fecha.isoformat()
        )
        self.assertEqual(respuesta.status_code, 200)
        muniesa = [
            h for h in respuesta.get_json()["horarios"]
            if h["linea"] == "T12-53"
        ]
        self.assertTrue(muniesa)
        self.assertFalse(any(h["a_demanda"] for h in muniesa))


class RecorridoLineaTests(unittest.TestCase):
    """Vista de la línea: recorrido ordenado con el tramo a la demanda.

    /api/recorrido sirve las paradas en el orden del itinerario (no
    alfabético), por sentido, con el flag a la demanda por parada y el
    teléfono de reserva; la interfaz lo muestra cuando hay una sola
    línea activa, marcando el tramo parada a parada.
    """

    def setUp(self):
        self.client = app.test_client()

    def test_recorrido_t13_07_muestra_tramo_a_la_demanda_en_orden(self):
        datos = self.client.get("/api/recorrido/t13/T13-07").get_json()
        self.assertEqual(datos["linea"], "T13-07")
        self.assertFalse(datos["a_demanda"])
        self.assertEqual(datos["telefono_reserva"], "976 21 93 20")
        ida = next(s for s in datos["sentidos"] if s["direccion"] == 0)
        self.assertEqual(ida["destino"], "Zaragoza. Estación Intermodal")
        nombres = [p["name"] for p in ida["paradas"]]
        self.assertEqual(
            nombres[:4],
            [
                "Purujosa",
                "Calcena. A-2302 P.K. 63",
                "Trasobares. Parada bus A-2302",
                "Tierga. A-2302 P.K. 47+500",
            ],
        )
        # El tramo a la demanda son las 4 primeras paradas; el resto no.
        self.assertEqual(
            [p["a_demanda"] for p in ida["paradas"]],
            [True, True, True, True] + [False] * 9,
        )
        self.assertEqual(nombres[4], "Mesones de Isuela. A-2302 P.K. 57")
        # En la vuelta, el mismo tramo queda al final, en orden inverso.
        vuelta = next(s for s in datos["sentidos"] if s["direccion"] == 1)
        self.assertEqual(vuelta["destino"], "Purujosa")
        self.assertEqual(
            [p["a_demanda"] for p in vuelta["paradas"]],
            [False] * 9 + [True, True, True, True],
        )
        self.assertEqual(
            [p["name"] for p in vuelta["paradas"]][-4:],
            [
                "Tierga. A-2302 P.K. 47+500",
                "Trasobares. Parada bus A-2302",
                "Calcena. A-2302 P.K. 63",
                "Purujosa",
            ],
        )

    def test_recorrido_t12_53_solo_blesa_a_la_demanda(self):
        datos = self.client.get("/api/recorrido/t12/T12-53").get_json()
        self.assertEqual(datos["linea"], "T12-53")
        self.assertFalse(datos["a_demanda"])
        self.assertEqual(datos["telefono_reserva"], "976 43 43 04")
        ida = next(s for s in datos["sentidos"] if s["direccion"] == 0)
        self.assertEqual(
            [(p["name"], p["a_demanda"]) for p in ida["paradas"]],
            [
                ("Blesa", True),
                ("Muniesa. Marquesina C/Los Muros 35", False),
            ],
        )
        vuelta = next(s for s in datos["sentidos"] if s["direccion"] == 1)
        self.assertEqual(
            [(p["name"], p["a_demanda"]) for p in vuelta["paradas"]],
            [
                ("Muniesa. Marquesina C/Los Muros 35", False),
                ("Blesa", True),
            ],
        )

    def test_recorrido_t01_12_linea_entera_a_la_demanda(self):
        datos = self.client.get("/api/recorrido/t01/T01-12").get_json()
        self.assertTrue(datos["a_demanda"])
        self.assertEqual(datos["telefono_reserva"], "607.361.730")
        for sentido in datos["sentidos"]:
            self.assertTrue(sentido["paradas"])
            self.assertTrue(all(p["a_demanda"] for p in sentido["paradas"]))

    def test_recorrido_linea_o_concesion_desconocida_404(self):
        self.assertEqual(
            self.client.get("/api/recorrido/t13/T13-99").status_code, 404
        )
        self.assertEqual(
            self.client.get("/api/recorrido/t99/T13-07").status_code, 404
        )

    def test_interfaz_muestra_recorrido_y_marca_demanda_en_mapa(self):
        # v2: la vista Línea es el panel del recorrido (una vista propia,
        # sin popups ni paneles apilados), servida por
        # /api/v2/lineas/.../recorrido; marca la demanda parada a parada.
        # El mapa sigue en rojo solo las paradas exclusivamente a la demanda.
        html = self.client.get("/").get_data(as_text=True)
        # Panel del recorrido, visible como vista propia.
        self.assertIn('id="recorrido-linea"', html)
        self.assertIn("actualizarRecorridoLinea", html)
        self.assertIn("mostrarRecorridoLinea", html)
        self.assertIn("/api/v2/lineas/", html)
        self.assertIn("/recorrido", html)
        # El tramo a la demanda se marca parada a parada y se nombra.
        self.assertIn("Tramo a la demanda", html)
        self.assertIn("recorrido-marca-demanda", html)
        self.assertIn("recorrido-parada-demanda", html)
        # Las paradas exclusivamente a la demanda se marcan en rojo en
        # el mapa (las mixtas, no).
        self.assertIn("a_demanda_exclusiva", html)
        self.assertIn("Parada a la demanda", html)


class NotasReservaYTramoDemandaTests(unittest.TestCase):
    """Notas de reserva por línea, rojo solo exclusivo y tramo por sentido.

    - La T12-53 exige reservar hasta las 13:00 h del miércoles anterior
      (leyenda del PDF, pág. 13), no 24 h genéricas: su nota exacta va
      en data/correcciones_gtfs.json ("notas_reserva") y se sirve en
      /api/mapa, /api/recorrido y /api/paradas/.../horarios. Las demás
      líneas (T01 y T13: leyenda genérica de 24 h en sus PDF) no llevan
      nota y la web muestra el aviso genérico con su teléfono.
    - En el mapa, en rojo solo las paradas exclusivamente a la demanda:
      todas las líneas que paran en ellas son a la demanda para esa
      parada. Una parada mixta no va en rojo.
    - El tramo a la demanda se indica por sentido, también en el popup
      aunque la parada pulsada no sea a la demanda (p. ej. T13-08
      desde Calatayud: Tierga–Purujosa).
    """

    def setUp(self):
        self.client = app.test_client()

    def _mapa(self, codigo):
        return self.client.get("/api/mapa/" + codigo).get_json()

    def _parada(self, datos, nombre):
        return next(p for p in datos["stops"] if p["name"] == nombre)

    def test_nota_reserva_t12_53_exacta_del_pdf(self):
        import json

        with open("data/correcciones_gtfs.json", encoding="utf-8") as fichero:
            correcciones = json.load(fichero)
        nota = correcciones["notas_reserva"]["T12"]["T12-53"]
        self.assertIn("miércoles", nota)
        self.assertIn("13:00", nota)
        self.assertIn("976 43 43 04", nota)
        self.assertIn("976 43 43 91", nota)
        self.assertIn("tad@autobusescampodebelchite.es", nota)
        # Tienen nota la T12-53, la T14 (T14-53 y T14-60), la T02
        # (nota literal del PDF en sus 40 líneas con demanda) y las
        # concesiones reconstruidas el 2026-12-12 con nota impresa
        # (T08 retraso de 15-20 min, T09-20 Puertomingalvo, T10
        # atención telefónica, T11 y T15 reserva con 48 h). T06 y
        # T07 van con lista vacía: su PDF solo imprime el aviso
        # genérico. T01 y T13 usan el aviso genérico.
        self.assertEqual(
            sorted(correcciones["notas_reserva"].keys()),
            ["T02", "T06", "T07", "T08", "T09", "T10", "T11", "T12",
             "T14", "T15"],
        )
        self.assertEqual(correcciones["notas_reserva"]["T06"], {})
        self.assertEqual(correcciones["notas_reserva"]["T07"], {})
        self.assertEqual(len(correcciones["notas_reserva"]["T08"]), 11)
        self.assertIn(
            "retraso de 15 a 20 minutos",
            correcciones["notas_reserva"]["T08"]["T08-02"])
        self.assertEqual(
            list(correcciones["notas_reserva"]["T09"].keys()),
            ["T09-20"])
        self.assertEqual(len(correcciones["notas_reserva"]["T10"]), 9)
        self.assertEqual(
            sorted(correcciones["notas_reserva"]["T11"].keys()),
            ["T11-62", "T11-71", "T11-73"])
        self.assertEqual(len(correcciones["notas_reserva"]["T15"]), 6)
        self.assertIn(
            "48 horas antes",
            correcciones["notas_reserva"]["T15"]["T15-51"])
        self.assertIn(
            "976660980",
            correcciones["notas_reserva"]["T15"]["T15-51"])
        self.assertEqual(len(correcciones["notas_reserva"]["T02"]), 40)
        self.assertIn(
            "reservas@autocaresbergua.com",
            correcciones["notas_reserva"]["T02"]["T02-51"])
        self.assertEqual(
            list(correcciones["notas_reserva"]["T12"].keys()), ["T12-53"]
        )
        self.assertEqual(
            list(correcciones["notas_reserva"]["T14"].keys()),
            ["T14-53", "T14-60"],
        )

        datos = self._mapa("t12")
        ruta = next(r for r in datos["routes"] if r["short_name"] == "T12-53")
        self.assertEqual(ruta["nota_reserva"], nota)
        self.assertEqual(ruta["telefono_reserva"], "976 43 43 04")
        for r in datos["routes"]:
            if r["short_name"] != "T12-53":
                self.assertEqual(r["nota_reserva"], "", r["short_name"])
        for codigo in ("t01", "t13"):
            for r in self._mapa(codigo)["routes"]:
                self.assertEqual(r["nota_reserva"], "", (codigo, r["short_name"]))

        recorrido = self.client.get("/api/recorrido/t12/T12-53").get_json()
        self.assertEqual(recorrido["nota_reserva"], nota)

    def test_demanda_t14_por_linea_telefono_y_notas(self):
        # T14 (PDF oficial a 19 de octubre de 2026): la demanda es por
        # línea entera en T14-50, T14-51, T14-58, T14-59 y T14-60
        # (teléfono 976 909 147, reservas con 24 h de antelación y
        # atención L–V 9h–20h). En la T14-53 solo es a la demanda la
        # expedición de las 6:23 desde Añón de Moncayo: la línea no se
        # marca entera, pero lleva su nota exacta; y la T14-60 exige
        # reservar los Domingos y Festivos antes del jueves a las 20:00.
        datos = self._mapa("t14")
        self.assertEqual(len(datos["routes"]), 16)
        a_demanda = {
            r["short_name"] for r in datos["routes"] if r["a_demanda"]
        }
        self.assertEqual(
            a_demanda, {"T14-50", "T14-51", "T14-58", "T14-59", "T14-60"}
        )
        for ruta in datos["routes"]:
            if ruta["short_name"] in a_demanda:
                self.assertEqual(
                    ruta["telefono_reserva"], "976 909 147",
                    ruta["short_name"],
                )
                self.assertEqual(
                    ruta["paradas_a_demanda"], [], ruta["short_name"]
                )
        ruta_53 = next(
            r for r in datos["routes"] if r["short_name"] == "T14-53"
        )
        self.assertFalse(ruta_53["a_demanda"])
        self.assertEqual(ruta_53["telefono_reserva"], "")
        self.assertIn("6:23", ruta_53["nota_reserva"])
        self.assertIn("Añón de Moncayo", ruta_53["nota_reserva"])
        self.assertIn("976 909 147", ruta_53["nota_reserva"])
        self.assertIn("24h", ruta_53["nota_reserva"])
        ruta_60 = next(
            r for r in datos["routes"] if r["short_name"] == "T14-60"
        )
        self.assertIn("Jueves a las 20:00h", ruta_60["nota_reserva"])
        self.assertIn("976 909 147", ruta_60["nota_reserva"])
        for ruta in datos["routes"]:
            if ruta["short_name"] not in ("T14-53", "T14-60"):
                self.assertEqual(
                    ruta["nota_reserva"], "", ruta["short_name"]
                )
        recorrido_53 = self.client.get("/api/recorrido/t14/T14-53").get_json()
        self.assertFalse(recorrido_53["a_demanda"])
        self.assertEqual(
            recorrido_53["nota_reserva"], ruta_53["nota_reserva"]
        )
        recorrido_60 = self.client.get("/api/recorrido/t14/T14-60").get_json()
        self.assertTrue(recorrido_60["a_demanda"])
        self.assertEqual(
            recorrido_60["nota_reserva"], ruta_60["nota_reserva"]
        )
        # En rojo solo las paradas exclusivamente a la demanda:
        # Torres de Montecierzo solo la sirve la T14-50; la Estación
        # de Tarazona es mixta y Añón de Moncayo también (T14-53
        # normal y T14-60 a la demanda).
        self.assertTrue(
            self._parada(datos, "Torres de Montecierzo")[
                "a_demanda_exclusiva"
            ]
        )
        self.assertFalse(
            self._parada(datos, "Tarazona. Avenida de Ciudad de Teruel")[
                "a_demanda_exclusiva"
            ]
        )
        self.assertFalse(
            self._parada(datos, "Añón de Moncayo. Plaza de la Cochera")[
                "a_demanda_exclusiva"
            ]
        )
        # El aviso de reserva de la línea (nota exacta de la T14-53)
        # lo sirve el backend en /api/recorrido y /api/mapa, y la vista
        # de línea lo muestra inline con su teléfono.
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn("a_demanda_exclusiva", html)
        self.assertIn("solo a la demanda", html)
        self.assertIn("nota_reserva", html)
        self.assertIn("telefono_reserva", html)

    def test_horarios_t14_del_pdf_pradilla_y_dias(self):
        # Pradilla de Ebro (C/Costa), parada nueva del PDF: un jueves
        # la T14-05 pasa a las 9:28 y 16:32 hacia Zaragoza
        # y a las 13:53 y 20:23 hacia Novillas.
        respuesta = self.client.get(
            "/api/paradas/corr-t14-pradilla-costa/horarios"
            f"?concesion=T14&fecha={JUEVES}"
        )
        self.assertEqual(respuesta.status_code, 200)
        salidas = [
            h for h in respuesta.get_json()["horarios"]
            if h["linea"] == "T14-05"
        ]
        self.assertEqual(
            {h["hora"] for h in salidas},
            {"09:28", "13:53", "16:32", "20:23"},
        )
        # T14-02, un domingo: la DF de las 14:45 del PDF (el
        # GTFS trae 15:00) y no la de las 15:00.
        respuesta = self.client.get(
            "/api/paradas/ec38688e-1814-4323-a1d9-1063e734143e/horarios"
            f"?concesion=T14&fecha={DOMINGO}"
        )
        self.assertEqual(respuesta.status_code, 200)
        horas_t14_02 = {
            h["hora"]
            for h in respuesta.get_json()["horarios"]
            if h["linea"] == "T14-02"
        }
        self.assertIn("14:45", horas_t14_02)
        self.assertNotIn("15:00", horas_t14_02)
        # T14-04: un viernes sí hay servicio (7:15 desde
        # Tabuenca, 18:30 desde Zaragoza); un jueves no.
        tabuenca = "4a41a42e-fc49-4428-a3c6-e600578106cc"
        respuesta = self.client.get(
            "/api/paradas/" + tabuenca + "/horarios"
            f"?concesion=T14&fecha={VIERNES}"
        )
        self.assertEqual(
            {h["hora"] for h in respuesta.get_json()["horarios"]
             if h["linea"] == "T14-04"},
            {"07:15"},
        )
        respuesta = self.client.get(
            "/api/paradas/" + tabuenca + "/horarios"
            f"?concesion=T14&fecha={JUEVES}"
        )
        self.assertEqual(
            [h for h in respuesta.get_json()["horarios"]
             if h["linea"] == "T14-04"],
            [],
        )
        # La T14-53 en el popup lleva su nota (6:23 desde Añón) SOLO
        # en la expedición de las 6:23 (martes 2026-12-15: 06:23 a la
        # demanda y 07:45 normal); la T14-60, en domingo, lleva la
        # suya (jueves 20:00) y sí es a la demanda.
        anon = "06916c57-cc6b-49c3-8e77-007d2a38674c"
        respuesta = self.client.get(
            "/api/paradas/" + anon + "/horarios"
            f"?concesion=T14&fecha={MARTES}"
        )
        salidas_53 = [
            h for h in respuesta.get_json()["horarios"]
            if h["linea"] == "T14-53"
        ]
        self.assertEqual(
            {h["hora"] for h in salidas_53}, {"06:23", "07:45"})
        seis = next(h for h in salidas_53 if h["hora"] == "06:23")
        self.assertTrue(seis["a_demanda"])
        self.assertEqual(seis["telefono_reserva"], "976 909 147")
        self.assertIn("6:23", seis["nota_reserva"])
        self.assertEqual(seis["tramo_a_demanda"], [])
        siete = next(h for h in salidas_53 if h["hora"] == "07:45")
        self.assertFalse(siete["a_demanda"])
        self.assertEqual(siete["telefono_reserva"], "")
        self.assertEqual(siete["nota_reserva"], "")
        self.assertEqual(siete["tramo_a_demanda"], [])

    def test_mapa_rojo_solo_paradas_exclusivamente_a_la_demanda(self):
        # T12: Blesa es mixta (T12-20 normal, T12-53 a la demanda) y es
        # la única parada con demanda: en la T12 no hay ninguna roja.
        datos = self._mapa("t12")
        blesa = self._parada(datos, "Blesa")
        self.assertEqual(blesa["lineas"], ["T12-20", "T12-53"])
        self.assertFalse(blesa["a_demanda_exclusiva"])
        self.assertFalse(
            any(p["a_demanda_exclusiva"] for p in datos["stops"])
        )
        # T13: Purujosa solo la sirven líneas a la demanda para ella;
        # Calatayud Estación es a la demanda solo en la T13-68.
        datos = self._mapa("t13")
        purujosa = self._parada(datos, "Purujosa")
        self.assertTrue(purujosa["a_demanda_exclusiva"])
        self.assertEqual(
            purujosa["lineas"], ["T13-07", "T13-08", "T13-57"]
        )
        calatayud = self._parada(datos, "Calatayud. Estación de autobuses")
        self.assertFalse(calatayud["a_demanda_exclusiva"])
        self.assertIn("T13-68", calatayud["lineas"])
        # T01: Tiermas solo la sirve la T01-12 (línea entera a la
        # demanda); Huesca Estación es mixta.
        datos = self._mapa("t01")
        self.assertTrue(
            self._parada(datos, "Tiermas")["a_demanda_exclusiva"]
        )
        self.assertFalse(
            self._parada(datos, "Huesca. Estación de autobuses")[
                "a_demanda_exclusiva"
            ]
        )

    def test_tramo_a_la_demanda_por_sentido_t13_08_y_t13_07(self):
        datos = self.client.get("/api/recorrido/t13/T13-08").get_json()
        ida = next(s for s in datos["sentidos"] if s["direccion"] == 0)
        self.assertEqual(
            [(t["desde"], t["hasta"]) for t in ida["tramos_a_demanda"]],
            [("Purujosa", "Tierga. A-2302 P.K. 47+500")],
        )
        vuelta = next(s for s in datos["sentidos"] if s["direccion"] == 1)
        self.assertEqual(
            [(t["desde"], t["hasta"]) for t in vuelta["tramos_a_demanda"]],
            [("Tierga. A-2302 P.K. 47+500", "Purujosa")],
        )
        # La T13-07 tiene el mismo tramo en ambos sentidos.
        datos = self.client.get("/api/recorrido/t13/T13-07").get_json()
        ida = next(s for s in datos["sentidos"] if s["direccion"] == 0)
        self.assertEqual(
            [(t["desde"], t["hasta"]) for t in ida["tramos_a_demanda"]],
            [("Purujosa", "Tierga. A-2302 P.K. 47+500")],
        )
        vuelta = next(s for s in datos["sentidos"] if s["direccion"] == 1)
        self.assertEqual(
            [(t["desde"], t["hasta"]) for t in vuelta["tramos_a_demanda"]],
            [("Tierga. A-2302 P.K. 47+500", "Purujosa")],
        )

    def test_horarios_calatayud_t13_08_indican_tramo_aunque_no_sea_a_la_demanda(self):
        # Desde Calatayud, la T13-08 no es a la demanda, pero el viaje
        # hacia Purujosa sí tiene tramo a la demanda (Tierga–Purujosa):
        # el popup debe indicarlo aunque la parada pulsada no lo sea.
        stop_id = "2e9df172-3660-40db-83fa-a03da770073c"  # Calatayud Estación
        fecha = date.today() + timedelta(days=1)
        salidas = []
        while fecha <= date(2026, 12, 24) and not salidas:
            respuesta = self.client.get(
                "/api/paradas/" + stop_id + "/horarios?concesion=T13&fecha="
                + fecha.isoformat()
            )
            self.assertEqual(respuesta.status_code, 200)
            salidas = [
                h for h in respuesta.get_json()["horarios"]
                if h["linea"] == "T13-08"
            ]
            fecha += timedelta(days=1)
        self.assertTrue(salidas)
        for salida in salidas:
            self.assertFalse(salida["a_demanda"])
            self.assertEqual(salida["nota_reserva"], "")
            self.assertEqual(
                [(t["desde"], t["hasta"]) for t in salida["tramo_a_demanda"]],
                [("Tierga. A-2302 P.K. 47+500", "Purujosa")],
            )

    def test_horarios_blesa_t12_53_con_nota_exacta(self):
        # Blesa, un jueves: la T12-53 es a la demanda y lleva la
        # nota exacta del PDF; la T12-20, en la misma parada, no.
        stop_id = "7b38f4ef-3681-46bb-b54f-cfa6259869e2"  # Blesa
        respuesta = self.client.get(
            "/api/paradas/" + stop_id + "/horarios"
            f"?concesion=T12&fecha={JUEVES}"
        )
        self.assertEqual(respuesta.status_code, 200)
        horarios = respuesta.get_json()["horarios"]
        demanda = [h for h in horarios if h["linea"] == "T12-53"]
        self.assertTrue(demanda)
        for salida in demanda:
            self.assertTrue(salida["a_demanda"])
            self.assertIn("miércoles", salida["nota_reserva"])
            self.assertIn("976 43 43 91", salida["nota_reserva"])
            self.assertEqual(
                [(t["desde"], t["hasta"]) for t in salida["tramo_a_demanda"]],
                [("Blesa", "Blesa")],
            )
        normal = [h for h in horarios if h["linea"] == "T12-20"]
        self.assertTrue(normal)
        for salida in normal:
            self.assertFalse(salida["a_demanda"])
            self.assertEqual(salida["nota_reserva"], "")
            self.assertEqual(salida["tramo_a_demanda"], [])

    def test_horarios_simulados_incluyen_tramo_y_nota(self):
        fecha = date.today() + timedelta(days=1)
        dataset = {
            "map": {"stops": {
                "T13-08": [
                    {"id": "p-calatayud", "name": "Calatayud. Estación de autobuses"},
                    {"id": "p-mesones", "name": "Mesones de Isuela. A-2302 P.K. 57"},
                    {"id": "p-tierga", "name": "Tierga. A-2302 P.K. 47+500"},
                    {"id": "p-purujosa", "name": "Purujosa"},
                ],
                "T12-53": [
                    {"id": "p-blesa", "name": "Blesa"},
                    {"id": "p-muniesa", "name": "Muniesa.  Marquesina C/Los Muros 35"},
                ],
            }},
            "schedule": {
                "routes": {
                    "ruta-parcial": {
                        "short_name": "T13-08",
                        "long_name": "Calatayud - Tierga",
                        "a_demanda_paradas": ["p-tierga", "p-purujosa"],
                        "telefono_reserva": "976 21 93 20",
                    },
                    "ruta-nota": {
                        "short_name": "T12-53",
                        "long_name": "Blesa - Muniesa",
                        "a_demanda_paradas": ["p-blesa"],
                        "telefono_reserva": "976 43 43 04",
                        "nota_reserva": "Reserva hasta las 13:00 h del miércoles anterior · Tels. 976 43 43 04 / 976 43 43 91",
                    },
                },
                "services": {},
                "exceptions": [{
                    "service_id": "servicio-prueba",
                    "date": fecha.strftime("%Y%m%d"),
                    "exception_type": "1",
                }],
                "stop_times": [
                    {
                        "stop_id": "p-calatayud",
                        "service_id": "servicio-prueba",
                        "departure_time": "14:00:00",
                        "arrival_time": "14:00:00",
                        "route_id": "ruta-parcial",
                        "headsign": "Purujosa",
                        "trip_id": "viaje-parcial",
                        "direction_id": "1",
                        "stop_sequence": "0",
                    },
                    {
                        "stop_id": "p-mesones",
                        "service_id": "servicio-prueba",
                        "departure_time": "14:10:00",
                        "arrival_time": "14:10:00",
                        "route_id": "ruta-parcial",
                        "headsign": "Purujosa",
                        "trip_id": "viaje-parcial",
                        "direction_id": "1",
                        "stop_sequence": "1",
                    },
                    {
                        "stop_id": "p-tierga",
                        "service_id": "servicio-prueba",
                        "departure_time": "14:20:00",
                        "arrival_time": "14:20:00",
                        "route_id": "ruta-parcial",
                        "headsign": "Purujosa",
                        "trip_id": "viaje-parcial",
                        "direction_id": "1",
                        "stop_sequence": "2",
                    },
                    {
                        "stop_id": "p-purujosa",
                        "service_id": "servicio-prueba",
                        "departure_time": "14:30:00",
                        "arrival_time": "14:30:00",
                        "route_id": "ruta-parcial",
                        "headsign": "Purujosa",
                        "trip_id": "viaje-parcial",
                        "direction_id": "1",
                        "stop_sequence": "3",
                    },
                    {
                        "stop_id": "p-blesa",
                        "service_id": "servicio-prueba",
                        "departure_time": "08:30:00",
                        "arrival_time": "08:30:00",
                        "route_id": "ruta-nota",
                        "headsign": "Muniesa",
                        "trip_id": "viaje-nota",
                        "direction_id": "0",
                        "stop_sequence": "0",
                    },
                    {
                        "stop_id": "p-muniesa",
                        "service_id": "servicio-prueba",
                        "departure_time": "08:39:00",
                        "arrival_time": "08:39:00",
                        "route_id": "ruta-nota",
                        "headsign": "Muniesa",
                        "trip_id": "viaje-nota",
                        "direction_id": "0",
                        "stop_sequence": "1",
                    },
                ],
            },
            "has_map": True,
            "has_schedules": True,
            "has_realtime": False,
        }
        with patch("app.state.obtener_dataset_gtfs", return_value=dataset):
            respuesta = self.client.get(
                "/api/paradas/p-calatayud/horarios?concesion=T13&fecha="
                + fecha.isoformat()
            )
        self.assertEqual(respuesta.status_code, 200)
        horarios = respuesta.get_json()["horarios"]
        self.assertEqual(len(horarios), 1)
        salida = horarios[0]
        self.assertEqual(salida["linea"], "T13-08")
        self.assertFalse(salida["a_demanda"])
        self.assertEqual(salida["nota_reserva"], "")
        self.assertEqual(
            [(t["desde"], t["hasta"]) for t in salida["tramo_a_demanda"]],
            [("Tierga. A-2302 P.K. 47+500", "Purujosa")],
        )
        with patch("app.state.obtener_dataset_gtfs", return_value=dataset):
            respuesta = self.client.get(
                "/api/paradas/p-blesa/horarios?concesion=T12&fecha="
                + fecha.isoformat()
            )
        self.assertEqual(respuesta.status_code, 200)
        horarios = respuesta.get_json()["horarios"]
        self.assertEqual(len(horarios), 1)
        salida = horarios[0]
        self.assertEqual(salida["linea"], "T12-53")
        self.assertTrue(salida["a_demanda"])
        self.assertIn("miércoles", salida["nota_reserva"])
        self.assertIn("976 43 43 91", salida["nota_reserva"])

    def test_t01_sin_tramos_parciales_demanda_por_linea_entera(self):
        # En la T01 la demanda es por línea entera: ninguna ruta tiene
        # paradas_a_demanda parciales. El PDF de la T01 no tiene esquema
        # de puntos por parada: la leyenda "Parada a la demanda" (24 h,
        # teléfono 607.361.730) aparece en las 2 páginas de cada una de
        # las 28 líneas, sin ningún tramo parcial.
        datos = self._mapa("t01")
        self.assertEqual(
            len([r for r in datos["routes"] if r["a_demanda"]]), 28
        )
        for ruta in datos["routes"]:
            self.assertEqual(
                ruta["paradas_a_demanda"], [], ruta["short_name"]
            )
            self.assertEqual(ruta["nota_reserva"], "", ruta["short_name"])

    def test_nombre_corto_localidad_solo_el_pueblo(self):
        # El acortado es general, no casos particulares: vale para todos
        # los pueblos y concesiones (T01, T12, T13 y las que vengan).
        from app import nombre_corto_localidad

        casos = [
            ("Oseja. Marquesina A-2302", "Oseja"),
            ("Pomer.", "Pomer"),
            ("Tierga. A-2302 P.K. 47+500", "Tierga"),
            ("Calcena. A-2302 P.K. 63", "Calcena"),
            ("Trasobares. Parada bus A-2302", "Trasobares"),
            ("Mesones de Isuela. A-2302 P.K. 57", "Mesones de Isuela"),
            ("Purujosa", "Purujosa"),
            ("Calatayud. Estación de autobuses", "Calatayud"),
            (
                "La Almunia de Doña Godina. Avda. Corazón de Jesús (Matadero)",
                "La Almunia de Doña Godina",
            ),
            (
                "Alagón. Marquesina Esq. C/ Mayor con C/ Fernando el Católico.",
                "Alagón",
            ),
            ("Alagón. Plaza Fueros de Aragón", "Alagón"),
            ("Illueca.  Marquesina Avenida Diagonal 1L", "Illueca"),
            ("Blesa", "Blesa"),
            ("Tiermas", "Tiermas"),
            ("Sabiñánigo. Avenida Huesca, nº 1", "Sabiñánigo"),
            ("Jaca. Estación de autobuses.", "Jaca"),
            ("Santa Cruz de la Seros - Rotonda", "Santa Cruz de la Seros"),
            ("Sigües (Venta Carrica) - cruce", "Sigües"),
            ("San Jorge.N-330 PK 545+600 (Cruce)", "San Jorge"),
            ("Asso-Veral , cruce", "Asso-Veral"),
            ("", ""),
        ]
        for completo, corto in casos:
            self.assertEqual(
                nombre_corto_localidad(completo), corto, completo
            )
        # De un nombre que es solo una calle no se deduce ningún pueblo:
        # se devuelve completo en vez de inventar una localidad.
        self.assertEqual(
            nombre_corto_localidad("Avda. Pirineos, 13"),
            "Avda. Pirineos, 13",
        )

    def test_tramos_sirven_extremos_cortos_sin_detalles(self):
        # T13-07: «Purujosa – Tierga», sin A-2302 ni P.K. Los nombres
        # completos se conservan en desde/hasta y en el listado.
        datos = self.client.get("/api/recorrido/t13/T13-07").get_json()
        ida = next(s for s in datos["sentidos"] if s["direccion"] == 0)
        self.assertEqual(
            [(t["desde_corto"], t["hasta_corto"])
             for t in ida["tramos_a_demanda"]],
            [("Purujosa", "Tierga")],
        )
        self.assertEqual(
            [(t["desde"], t["hasta"]) for t in ida["tramos_a_demanda"]],
            [("Purujosa", "Tierga. A-2302 P.K. 47+500")],
        )
        # El ejemplo del usuario: T13-06 muestra «Oseja; Pomer».
        datos = self.client.get("/api/recorrido/t13/T13-06").get_json()
        ida = next(s for s in datos["sentidos"] if s["direccion"] == 0)
        self.assertEqual(
            [(t["desde_corto"], t["hasta_corto"])
             for t in ida["tramos_a_demanda"]],
            [("Pomer", "Pomer"), ("Oseja", "Oseja")],
        )
        # T12-53: solo Blesa. T01-12: línea entera, sin tramos.
        datos = self.client.get("/api/recorrido/t12/T12-53").get_json()
        ida = next(s for s in datos["sentidos"] if s["direccion"] == 0)
        self.assertEqual(
            [(t["desde_corto"], t["hasta_corto"])
             for t in ida["tramos_a_demanda"]],
            [("Blesa", "Blesa")],
        )
        datos = self.client.get("/api/recorrido/t01/T01-12").get_json()
        self.assertTrue(datos["a_demanda"])
        for sentido in datos["sentidos"]:
            self.assertEqual(sentido["tramos_a_demanda"], [])

    def test_ningun_texto_resumen_de_demanda_lleva_detalles(self):
        # Barrido general por todas las líneas de T01, T12 y T13: ningún
        # extremo corto lleva carretera, P.K., marquesina, estación ni
        # calle. Las líneas enteras a la demanda no tienen texto de
        # tramo y se saltan.
        prohibidos = (
            "A-2302", "P.K.", "Marquesina", "Estación", "Parada bus",
            "Carretera", "Calle", "C/", "Avda",
        )
        for codigo in ("t01", "t12", "t13"):
            for ruta in self._mapa(codigo)["routes"]:
                if ruta.get("a_demanda"):
                    continue
                datos = self.client.get(
                    "/api/recorrido/" + codigo + "/" + ruta["short_name"]
                ).get_json()
                for sentido in datos["sentidos"]:
                    for tramo in sentido["tramos_a_demanda"]:
                        for campo in ("desde_corto", "hasta_corto"):
                            for prohibido in prohibidos:
                                self.assertNotIn(
                                    prohibido, tramo[campo],
                                    (codigo, ruta["short_name"], campo,
                                     tramo[campo]),
                                )

    def test_extremos_mismo_pueblo_se_distinguen_con_detalle_minimo(self):
        # Dos paradas distintas del mismo pueblo en un tramo no repiten
        # el nombre: se añade el mínimo detalle para distinguirlas.
        from app import tramos_a_demanda_recorrido

        tramos = tramos_a_demanda_recorrido([
            {"name": "Valtorres", "a_demanda": True},
            {"name": "Valtorres. Marquesina", "a_demanda": True},
            {"name": "Calatayud. Estación de autobuses", "a_demanda": False},
        ])
        self.assertEqual(len(tramos), 1)
        self.assertEqual(tramos[0]["desde_corto"], "Valtorres")
        self.assertEqual(
            tramos[0]["hasta_corto"], "Valtorres (Marquesina)"
        )
        self.assertEqual(tramos[0]["desde"], "Valtorres")
        self.assertEqual(tramos[0]["hasta"], "Valtorres. Marquesina")
        tramos = tramos_a_demanda_recorrido([
            {"name": "Alagón. Plaza Fueros de Aragón", "a_demanda": True},
            {"name": "Alagón. Marquesina Esq. C/ Mayor", "a_demanda": True},
            {"name": "Zaragoza. Estación Intermodal", "a_demanda": False},
        ])
        self.assertEqual(
            (tramos[0]["desde_corto"], tramos[0]["hasta_corto"]),
            ("Alagón (Plaza)", "Alagón (Marquesina)"),
        )

    def test_horarios_sirven_tramo_corto_y_nombres_completos(self):
        # El popup de Calatayud (T13-08) lleva el tramo corto
        # Tierga–Purujosa, y los nombres completos siguen en el
        # recorrido y en el mapa.
        stop_id = "2e9df172-3660-40db-83fa-a03da770073c"  # Calatayud Estación
        fecha = date.today() + timedelta(days=1)
        salidas = []
        while fecha <= date(2026, 12, 24) and not salidas:
            respuesta = self.client.get(
                "/api/paradas/" + stop_id + "/horarios?concesion=T13&fecha="
                + fecha.isoformat()
            )
            self.assertEqual(respuesta.status_code, 200)
            salidas = [
                h for h in respuesta.get_json()["horarios"]
                if h["linea"] == "T13-08"
            ]
            fecha += timedelta(days=1)
        self.assertTrue(salidas)
        for salida in salidas:
            self.assertEqual(
                [(t["desde_corto"], t["hasta_corto"])
                 for t in salida["tramo_a_demanda"]],
                [("Tierga", "Purujosa")],
            )
            self.assertEqual(
                [(t["desde"], t["hasta"])
                 for t in salida["tramo_a_demanda"]],
                [("Tierga. A-2302 P.K. 47+500", "Purujosa")],
            )
        # Nombres completos en el listado del recorrido y en el mapa.
        datos = self.client.get("/api/recorrido/t13/T13-07").get_json()
        ida = next(s for s in datos["sentidos"] if s["direccion"] == 0)
        self.assertIn(
            "Tierga. A-2302 P.K. 47+500", [p["name"] for p in ida["paradas"]]
        )
        self.assertIn(
            "Tierga. A-2302 P.K. 47+500",
            [p["name"] for p in self._mapa("t13")["stops"]],
        )

    def test_interfaz_usa_nombres_cortos_en_los_textos_de_demanda(self):
        # La regla «solo el nombre del pueblo» vive en el backend: el
        # recorrido sirve el tramo con paradas_cortas. La vista de línea
        # pinta los textos resumen con esa lista (nunca el nombre
        # completo con calle o P.K. en el texto del tramo).
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn("paradas_cortas", html)
        # Los dos textos resumen listan el tramo completo, no solo los
        # extremos, con la misma función.
        self.assertIn("textoTramoDemanda(tramo)", html)
        self.assertIn(
            "'<div>Tramo a la demanda: ' +\n"
            "        esc(sinPuntoFinal(textoTramoDemanda(tramo)))",
            html,
        )
        self.assertNotIn(
            "Tramo a la demanda: ' + esc(paradas[i].name)", html
        )
        # El contrato del backend se verifica aquí para que no se pierda.
        recorrido = self.client.get("/api/v2/lineas/T13/T13-08/recorrido").get_json()
        tramos = [
            tramo
            for sentido in recorrido["sentidos"]
            for tramo in sentido["tramos_a_demanda"]
        ]
        self.assertTrue(tramos)
        self.assertIn(
            ["Tierga", "Trasobares", "Calcena", "Purujosa"],
            [tramo["paradas_cortas"] for tramo in tramos],
        )
        for tramo in tramos:
            self.assertIn("desde_corto", tramo)
            self.assertIn("hasta_corto", tramo)
            for corto in tramo["paradas_cortas"]:
                for prohibido in ("Carretera", "Calle", "C/", "Avda"):
                    self.assertNotIn(prohibido, corto, corto)


class TramoCompletoDemandaTests(unittest.TestCase):
    """El tramo a la demanda enumera TODAS sus paradas, no solo los extremos.

    Caso del usuario: la T13-08 sentido a Purujosa mostraba «Tierga –
    Purujosa» y faltaban Trasobares y Calcena, paradas intermedias del
    tramo que también son a la demanda. Los textos resumen (popup y
    panel de recorrido) listan ahora todas las paradas del tramo, en
    orden según el sentido y solo con el pueblo.
    """

    def setUp(self):
        self.client = app.test_client()

    def _recorrido(self, codigo, linea):
        return self.client.get(
            "/api/recorrido/" + codigo + "/" + linea
        ).get_json()

    def test_t13_08_tramo_lista_las_cuatro_paradas_por_sentido(self):
        datos = self._recorrido("t13", "T13-08")
        ida = next(s for s in datos["sentidos"] if s["direccion"] == 0)
        self.assertEqual(
            [t["paradas_cortas"] for t in ida["tramos_a_demanda"]],
            [["Purujosa", "Calcena", "Trasobares", "Tierga"]],
        )
        vuelta = next(s for s in datos["sentidos"] if s["direccion"] == 1)
        self.assertEqual(
            [t["paradas_cortas"] for t in vuelta["tramos_a_demanda"]],
            [["Tierga", "Trasobares", "Calcena", "Purujosa"]],
        )

    def test_t13_07_tramo_lista_las_cuatro_paradas_por_sentido(self):
        datos = self._recorrido("t13", "T13-07")
        ida = next(s for s in datos["sentidos"] if s["direccion"] == 0)
        self.assertEqual(
            [t["paradas_cortas"] for t in ida["tramos_a_demanda"]],
            [["Purujosa", "Calcena", "Trasobares", "Tierga"]],
        )
        vuelta = next(s for s in datos["sentidos"] if s["direccion"] == 1)
        self.assertEqual(
            [t["paradas_cortas"] for t in vuelta["tramos_a_demanda"]],
            [["Tierga", "Trasobares", "Calcena", "Purujosa"]],
        )

    def test_t12_53_tramo_de_una_sola_parada(self):
        datos = self._recorrido("t12", "T12-53")
        for sentido in datos["sentidos"]:
            self.assertEqual(
                [t["paradas_cortas"] for t in sentido["tramos_a_demanda"]],
                [["Blesa"]],
            )

    def test_ningun_texto_resumen_se_limita_a_los_extremos(self):
        # Barrido general por todas las líneas de T01, T12 y T13: cada
        # tramo enumera todas sus paradas (mismo número de pueblos que
        # de paradas, contando cada pueblo una vez) y ninguna lleva
        # carretera, P.K., marquesina, estación ni calle.
        from app import nombre_corto_localidad

        prohibidos = (
            "A-2302", "P.K.", "Marquesina", "Estación", "Parada bus",
            "Carretera", "Calle", "C/", "Avda",
        )
        for codigo in ("t01", "t12", "t13"):
            mapa = self.client.get("/api/mapa/" + codigo).get_json()
            for ruta in mapa["routes"]:
                if ruta.get("a_demanda"):
                    continue
                datos = self._recorrido(codigo, ruta["short_name"])
                for sentido in datos["sentidos"]:
                    for tramo in sentido["tramos_a_demanda"]:
                        pueblos = []
                        for nombre in tramo["paradas"]:
                            pueblo = nombre_corto_localidad(nombre).split(
                                " (", 1
                            )[0]
                            if pueblo not in pueblos:
                                pueblos.append(pueblo)
                        cortos = [
                            corto.split(" (", 1)[0]
                            for corto in tramo["paradas_cortas"]
                        ]
                        self.assertEqual(
                            cortos, pueblos,
                            (codigo, ruta["short_name"], tramo),
                        )
                        for corto in tramo["paradas_cortas"]:
                            for prohibido in prohibidos:
                                self.assertNotIn(
                                    prohibido, corto,
                                    (codigo, ruta["short_name"], corto),
                                )

    def test_horarios_calatayud_t13_08_tramo_completo(self):
        # El popup de Calatayud (T13-08) lleva el tramo completo en
        # orden de la vuelta: Tierga, Trasobares, Calcena, Purujosa.
        stop_id = "2e9df172-3660-40db-83fa-a03da770073c"  # Calatayud Estación
        fecha = date.today() + timedelta(days=1)
        salidas = []
        while fecha <= date(2026, 12, 24) and not salidas:
            respuesta = self.client.get(
                "/api/paradas/" + stop_id + "/horarios?concesion=T13&fecha="
                + fecha.isoformat()
            )
            self.assertEqual(respuesta.status_code, 200)
            salidas = [
                h for h in respuesta.get_json()["horarios"]
                if h["linea"] == "T13-08"
            ]
            fecha += timedelta(days=1)
        self.assertTrue(salidas)
        for salida in salidas:
            self.assertEqual(
                [t["paradas_cortas"] for t in salida["tramo_a_demanda"]],
                [["Tierga", "Trasobares", "Calcena", "Purujosa"]],
            )

    def test_acortar_lista_paradas_mismo_pueblo(self):
        # Dos paradas distintas del mismo pueblo en un tramo se
        # distinguen con el mínimo detalle, como en los extremos.
        from app import tramos_a_demanda_recorrido

        tramos = tramos_a_demanda_recorrido([
            {"name": "Valtorres", "a_demanda": True},
            {"name": "Valtorres. Marquesina", "a_demanda": True},
            {"name": "Calatayud. Estación de autobuses", "a_demanda": False},
        ])
        self.assertEqual(len(tramos), 1)
        self.assertEqual(
            tramos[0]["paradas_cortas"],
            ["Valtorres", "Valtorres (Marquesina)"],
        )
        tramos = tramos_a_demanda_recorrido([
            {"name": "Alagón. Plaza Fueros de Aragón", "a_demanda": True},
            {"name": "Alagón. Marquesina Esq. C/ Mayor", "a_demanda": True},
            {"name": "Zaragoza. Estación Intermodal", "a_demanda": False},
        ])
        self.assertEqual(
            tramos[0]["paradas_cortas"],
            ["Alagón (Plaza)", "Alagón (Marquesina)"],
        )


class MapaEnVivoInterfazTests(unittest.TestCase):
    """Página principal v2: mapa en vivo de la T05 sin capas apiladas.

    Una sola zona de contenido (lista de buses, detalle de un bus o
    salidas de una parada), leyenda en vivo visible, botones de centrar
    y seguir, y controles táctiles de al menos 44 px.
    """

    def setUp(self):
        self.client = app.test_client()
        ruta = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "..",
            "templates",
            "index.html",
        )
        with open(ruta, encoding="utf-8") as fichero:
            self.html = fichero.read()

    def test_pagina_principal_responde_sin_rotulo_en_vivo(self):
        # Daniel pidió quitar el rótulo «EN VIVO · Solo T05» de la
        # cabecera (2026-12-13); no debe reaparecer.
        respuesta = self.client.get("/")
        self.assertEqual(respuesta.status_code, 200)
        cuerpo = respuesta.get_data(as_text=True)
        self.assertNotIn("EN VIVO · Solo T05", cuerpo)
        self.assertNotIn("insignia-vivo", cuerpo)

    def test_pagina_contiene_controles_del_mapa_en_vivo(self):
        self.assertIn("Centrar en los autobuses", self.html)
        self.assertIn("Dejar de seguir", self.html)
        self.assertIn("Volver", self.html)

    def test_pagina_sin_popups_de_leaflet_apilados(self):
        # Nada flotante sobre el mapa: la información se muestra en la
        # zona de contenido, no en ventanas emergentes.
        for prohibido in ("bindPopup", "openPopup", "L.popup"):
            self.assertNotIn(prohibido, self.html)

    def test_pagina_refresca_buses_y_anima_el_movimiento(self):
        self.assertIn("/api/buses/", self.html)
        self.assertIn("5000", self.html)
        self.assertIn("requestAnimationFrame", self.html)

    def test_pagina_usa_detalle_de_viaje_en_vivo(self):
        self.assertIn("/api/viaje/", self.html)

    def test_t05_es_la_concesion_inicial(self):
        self.assertIn('concesion: "T05"', self.html)

    def test_controles_nuevos_miden_al_menos_44px(self):
        self.assertIn("min-height: 44px", self.html)
