"""Fase 5: Favoritos y alertas (P7), Avanza como vista propia (P8) y
repaso de Linea/Parada y demanda.

- Favoritos: mismo formato y clave que la v1
  (``mapa-tpa-favoritos-v1``) para no perder los favoritos ya
  guardados; migracion desde la clave provisional de la v2;
  guardar/quitar parada y linea; persistencia; limite 50.
- Alertas: sondeo cada 60 s, ventana <= 10 min, anti-duplicado por
  clave estable (trip_id, o linea + sentido + hora), solo T05 y solo
  con la app abierta; permiso denegado con aviso inline.
- Avanza: mismos endpoints que la v1 (login/logout/urbanos, sin
  versionar); solo cambia el contenedor (vista propia).
- Demanda: repaso T13-07, T14-53/T14-60, T01 entera, rojo en mapa.
- Delicias T01: en la fase 5 se confirmo la nota de la fase 4 (101 m
  entre las dos paradas); la fusion se hizo en la fase 6 (auditoria),
  ver ``DeliciasT01FusionTests``.

La logica JS de favoritos/alertas/Avanza se verifica leyendo el
template (como hacen los tests de vistas de la fase 4) y, ademas,
ejecutando sus funciones puras en Node es parte de la revision
manual de la fase (ver PROGRESS.md). Estilo unittest.
"""
import math
import unittest
from unittest.mock import patch

from app import app

ANON = "06916c57-cc6b-49c3-8e77-007d2a38674c"  # Añón de Moncayo
BLESA = "7b38f4ef-3681-46bb-b54f-cfa6259869e2"
DELICIAS_T01 = "77159a86-d1bd-4527-9c6b-272795da770b"
DELICIAS_T13 = "0b291231-f435-4bf6-8cf5-1ba10cab0e78"
TIERMAS = "corr-t01-tiermas"
NOTA_T14_53 = (
    "La expedición con salida a las 6:23 desde Añón de Moncayo es un "
    "servicio a la demanda · Tel. 976 909 147 · Atención: L–V 9h–20h · "
    "Reservas con al menos 24h de antelación")
NOTA_T14_60 = (
    "Las reservas de plaza del transporte a la demanda de Domingos y "
    "Festivos deben hacerse antes del Jueves a las 20:00h, llamando al "
    "teléfono 976 909 147")


def _shell(client, ruta):
    return client.get(ruta).get_data(as_text=True)


class FavoritosFormatoTests(unittest.TestCase):
    """Mismo formato que la v1: clave, campos, limite y migracion."""

    def setUp(self):
        self.client = app.test_client()
        self.html = _shell(self.client, "/")

    def test_clave_y_formato_iguales_que_la_v1(self):
        self.assertIn('CLAVE_FAVORITOS = "mapa-tpa-favoritos-v1"', self.html)
        self.assertIn(
            'CLAVE_FAVORITOS_CORRUPTOS = "mapa-tpa-favoritos-v1-corrupto"',
            self.html)
        # Campos v1: id, concesion, nombre, avisos, notificados.
        self.assertIn("id: id,", self.html)
        self.assertIn("notificados", self.html)
        self.assertIn(".slice(-30)", self.html)
        self.assertIn("LIMITE_FAVORITOS = 50", self.html)

    def test_migracion_desde_la_clave_provisional_de_la_v2(self):
        self.assertIn('CLAVE_FAVORITOS_V2 = "mapatpa-favoritos"', self.html)
        self.assertIn("Migración única desde la clave", self.html)
        # La forma antigua {stop_id, name} se normaliza a {id, nombre}.
        self.assertIn("entrada.stop_id", self.html)
        self.assertIn("entrada.name", self.html)

    def test_json_corrupto_se_rescata_y_se_conserva_la_copia(self):
        self.assertIn("recuperarFavoritosCorruptos", self.html)
        self.assertIn("se han recuperado", self.html)
        self.assertIn("La copia original se ha conservado", self.html)

    def test_guardar_quitar_desde_parada_y_desde_linea(self):
        self.assertIn("alternarFavoritoParada", self.html)
        self.assertIn("alternarFavoritoLinea", self.html)
        self.assertIn("quitarFavorito", self.html)
        self.assertIn('data-accion="favorito-parada"', self.html)
        self.assertIn('data-accion="favorito-linea"', self.html)
        self.assertIn("Guardar en favoritos", self.html)
        self.assertIn("Guardar línea en favoritos", self.html)

    def test_vista_favoritos_con_paradas_lineas_y_proximas(self):
        html = _shell(self.client, "/favoritos")
        self.assertIn("renderFavoritosContenido", html)
        self.assertIn("Paradas favoritas", html)
        self.assertIn("Líneas favoritas", html)
        self.assertIn("data-proxima", html)
        self.assertIn('data-fav-quitar', html)
        self.assertIn('data-fav-avisos', html)
        self.assertIn("Últimos avisos", html)

    def test_resumen_de_inicio_usa_el_formato_v1(self):
        self.assertIn("f.id", self.html)
        self.assertIn("f.nombre", self.html)
        self.assertIn('data-accion="ver-favoritos"', self.html)
        # La vista Favoritos existe en el router (no es "preparación").
        router = self.client.get("/static/js/router.js").get_data(as_text=True)
        self.assertIn("favoritos", router)
        self.assertNotIn("llegan en la fase 5", self.html)

    def test_rutas_de_vista_devuelven_la_shell(self):
        for ruta in ("/favoritos", "/avanza"):
            r = self.client.get(ruta)
            self.assertEqual(r.status_code, 200)
            self.assertIn("Mapa TPA", r.get_data(as_text=True))

    def test_css_dentro_de_style_y_no_como_texto_visible(self):
        """Regresión: el CSS debe ir dentro de <style>, nunca como texto.

        Sin la etiqueta <style> el navegador enseña el CSS en crudo
        en vez de la app (visto en la prueba el 2026-12-09).
        """
        from html.parser import HTMLParser

        class _Parser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.en_style = False
                self.num_style = 0
                self.texto_visible = []

            def handle_starttag(self, tag, attrs):
                if tag == "style":
                    self.num_style += 1
                    self.en_style = True

            def handle_endtag(self, tag):
                if tag == "style":
                    self.en_style = False

            def handle_data(self, data):
                if not self.en_style and data.strip():
                    self.texto_visible.append(data)

        parser = _Parser()
        parser.feed(self.html)
        self.assertEqual(parser.num_style, 1)
        self.assertIn("<style>", self.html)
        self.assertIn("</style>", self.html)
        self.assertIn(":root {", self.html)
        self.assertIn("--tinta: #0d1330;", self.html)
        visible = " ".join(parser.texto_visible)
        self.assertNotIn(":root {", visible)
        self.assertNotIn("--tinta:", visible)
        self.assertNotIn("Mapa TPA — identidad visual", visible)

    def test_resultado_busqueda_en_dos_lineas_en_movil(self):
        """Regresión: el detalle de un resultado no debe aplastar el nombre.

        Con el detalle en una sola fila y `white-space: nowrap`, en el
        móvil el nombre quedaba en una columna estrecha palabra por
        palabra y el detalle se solapaba (visto el 2026-12-09). Ahora
        la tarjeta envuelve y el detalle va en su propia línea.
        """
        self.assertIn(".resultado {", self.html)
        self.assertIn("flex-wrap: wrap", self.html)
        self.assertIn(".resultado .detalle { flex: 1 1 100%", self.html)
        self.assertNotIn(
            ".resultado .detalle { font-size: 12px; color: "
            "var(--texto-sec); white-space: nowrap; }", self.html)

    def test_filtro_localidad_sobrevive_al_rebuscar(self):
        """Regresión: pulsar una localidad debe filtrar los resultados.

        `buscarInicio` borraba `localidadFiltro` siempre, así que al
        pulsar «Alagón» en Localidades no pasaba nada visible
        (visto el 2026-12-09). Solo se borra si cambia el texto.
        """
        self.assertIn(
            "if (texto !== estado.busquedaUltima) "
            "estado.localidadFiltro = null;", self.html)
        self.assertIn('data-localidad="', self.html)

    def test_buzon_y_preparacion_sin_mapa(self):
        """Regresión: Buzón y En preparación son a pantalla completa.

        Si la vista no está en la lista de `actualizarLayoutMapa`, el
        mapa queda visible encima del contenido: al abrir el Buzón se
        veía el mapa de la T05 encima del formulario (visto el
        2026-12-09). Las vistas con mapa son solo lista, detalle,
        parada y línea.
        """
        self.assertIn('estado.vista === "buzon"', self.html)
        self.assertIn('estado.vista === "preparacion"', self.html)
        self.assertIn("function actualizarLayoutMapa()", self.html)
        self.assertIn('main.sin-mapa #mapa { display: none; }', self.html)

    def test_vista_parada_sin_barras_de_concesion(self):
        """Regresión: en la vista Parada solo se ve la parada.

        Al pulsar una parada no deben verse la barra de estado
        («Horarios programados…») ni la barra de herramientas de la
        concesión («Centrar en los buses», chips T13-01, T13-02…):
        solo la parada, sus líneas y sus salidas (visto el 2026-12-09).
        El mapa se queda, porque muestra dónde está la parada.
        """
        self.assertIn(
            'body.sin-barras #barra-herramientas, '
            'body.sin-barras #barra-estado { display: none; }', self.html)
        self.assertIn(
            'document.body.classList.toggle("sin-barras",', self.html)
        self.assertIn('estado.vista === "parada"', self.html)

    def test_mapa_pequeno_en_parada_y_detalle_y_linea_sin_mapa(self):
        """Regresión: el mapa no debe tapar las salidas ni el recorrido.

        En móvil el mapa ocupaba el 52 % de la pantalla y las salidas
        de la parada casi no se veían; al pulsar una salida, el
        recorrido entero no cabía y no se veía nada (visto el
        2026-12-09). En Parada y Detalle el mapa es una tira de
        170 px; en Línea el mapa se va del todo, a pantalla completa.
        """
        self.assertIn("main.mapa-pequeno #mapa { flex: 0 0 170px;", self.html)
        self.assertIn('classList.toggle("mapa-pequeno",', self.html)
        self.assertIn('estado.vista === "preparacion" || estado.vista === "linea");',
                      self.html)
        self.assertIn('estado.vista === "detalle"', self.html)

    def test_volver_vuelve_donde_estaba(self):
        """Regresión: «Volver» vuelve a donde estaba el usuario.

        Antes todos los botones Volver llamaban a `volverALista` y
        saltaban siempre al mapa de la concesión, aunque se viniera de
        una parada o de Inicio (visto el 2026-12-09). Ahora usan el
        historial del navegador; solo si la vista se abrió por enlace
        directo, sin navegación interna, van al mapa.
        """
        self.assertIn("function volverAtras(", self.html)
        self.assertIn("window.history.back();", self.html)
        self.assertIn("hayHistorialInterno", self.html)
        self.assertEqual(
            self.html.count('addEventListener("click", volverAtras)'), 7)
        self.assertEqual(
            self.html.count('addEventListener("click", volverALista)'), 0)
        router = open("static/js/router.js", encoding="utf-8").read()
        self.assertIn("resuelta.interno = true;", router)

    def test_salida_lleva_su_propia_concesion(self):
        """Regresión: una salida T14 desde una parada fusionada no
        debe abrirse como T13.

        En una parada fusionada (Alagón: T13 y T14) las salidas
        llevan su concesión, pero el botón de salida navegaba con la
        concesión de la vista y una T14-03 se abría como
        «Línea no encontrada en la T13» (visto el 2026-12-09).
        """
        self.assertIn('data-concesion-salida="', self.html)
        self.assertIn(
            'el.getAttribute("data-concesion-salida") || estado.concesion',
            self.html)

    def test_planificador_sin_hora_todo_el_dia(self):
        """Regresión: el planificador ya no pide hora y enseña todas
        las salidas del día (desde ahora si la fecha es hoy).

        Antes el formulario pedía «Hora de salida» y solo devolvía
        las 3 primeras opciones desde esa hora (visto el 2026-12-09).
        """
        self.assertNotIn('id="campo-hora"', self.html)
        self.assertNotIn("hora: form.hora", self.html)
        self.assertIn("Salidas de todo el día", self.html)
        self.assertIn("Salidas desde ahora", self.html)

    def test_inicio_sin_bloque_de_estadisticas(self):
        """Inicio sin las 4 tarjetas de estadísticas (pedido 2026-12-09)."""
        self.assertNotIn("estadisticas-inicio", self.html)
        self.assertNotIn("vigencia-inicio", self.html)
        self.assertNotIn("revisadas con horarios oficiales", self.html)
        # La lista de concesiones y el resto de Inicio siguen estando.
        self.assertIn("lista-concesiones", self.html)
        self.assertIn("resultados-busqueda", self.html)

    def test_fusion_de_paradas_por_coordenadas_redondeadas(self):
        """La fusión del buscador usa coordenadas redondeadas (Alagón)."""
        self.assertIn("fusionarParadasBusqueda", self.html)
        self.assertIn("toFixed(4)", self.html)

    def test_vista_parada_pide_el_grupo_fusionado(self):
        """La vista de parada completa el grupo y pide salidas con grupo=1."""
        self.assertIn("completarGrupoParada", self.html)
        self.assertIn("paradas_fisicas", self.html)
        self.assertIn("&grupo=1", self.html)
        self.assertIn("data-concesion-linea", self.html)


class AlertasTests(unittest.TestCase):
    """Sondeo 60 s, ventana <= 10 min, anti-duplicado, solo T05."""

    def setUp(self):
        self.client = app.test_client()
        self.html = _shell(self.client, "/")

    def test_sondeo_cada_60_segundos_desde_el_arranque(self):
        self.assertIn("setInterval(comprobarAlertasFavoritos, 60000)", self.html)
        self.assertIn("iniciarSondeoAlertasFavoritos();", self.html)
        # Con la pestaña oculta se pausa; al volver se reanuda.
        self.assertIn("visibilitychange", self.html)
        self.assertIn("detenerSondeoAlertasFavoritos", self.html)

    def test_ventana_de_10_minutos_y_anti_duplicado_por_trip_id(self):
        self.assertIn("minutos > 10", self.html)
        self.assertIn("minutos < 0", self.html)
        self.assertIn('":trip:"', self.html)
        self.assertIn('":servicio:"', self.html)
        self.assertIn("notificados.indexOf(clave)", self.html)
        # La clave nunca usa el timestamp predicho (cambia en cada sondeo).
        self.assertIn("timestamp predicho", self.html)

    def test_solo_t05_y_solo_con_permiso(self):
        self.assertIn("concesionTieneTiempoReal", self.html)
        self.assertIn('return codigo === "T05";', self.html)
        self.assertIn('Notification.permission !== "granted"', self.html)
        self.assertIn("new Notification(", self.html)
        # El aviso en la vista es inline, sin popups ni paneles.
        self.assertIn("Últimos avisos", self.html)
        self.assertIn("alertasSesion", self.html)

    def test_permiso_denegado_con_aviso_visible_inline(self):
        self.assertIn('Notification.permission === "denied"', self.html)
        self.assertIn("Notificaciones bloqueadas", self.html)
        self.assertIn("se han desactivado los avisos", self.html)
        self.assertIn("Reactívalas en los ajustes del navegador", self.html)

    def test_sondeo_usa_llegadas_v2_de_la_parada(self):
        self.assertIn('/api/v2/paradas/" + encodeURIComponent(favorito.id) +\n          "/llegadas?concesion="', self.html)
        # El endpoint existe y responde con la forma de la v1.
        r = self.client.get(
            "/api/v2/paradas/8ddaeb32-d3d4-4d85-85b9-b553093d0507"
            "/llegadas?concesion=T05")
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertIn("llegadas", d)
        self.assertIn("tiempo_real_disponible", d)
        self.assertEqual(
            self.client.get("/api/v2/paradas/no-existe/llegadas"
                            "?concesion=T05").status_code, 404)


class AvanzaVistaTests(unittest.TestCase):
    """Avanza como vista propia: mismos endpoints que la v1."""

    def setUp(self):
        self.client = app.test_client()
        self.html = _shell(self.client, "/avanza")

    def test_vista_avanza_con_login_y_lista(self):
        self.assertIn("renderAvanzaContenido", self.html)
        self.assertIn("pintarLoginAvanza", self.html)
        self.assertIn('id="form-login-avanza"', self.html)
        self.assertIn('id="avanza-bus-list"', self.html)
        self.assertIn('id="avanza-bus-search"', self.html)
        self.assertIn("actualizarAvanzaUrbanos", self.html)
        self.assertIn("setInterval(function () { actualizarAvanzaUrbanos(false); }, 3000)", self.html)
        self.assertIn("Avanza · Urbanos", self.html)
        # Entrada desde Inicio (menú) y desde el router.
        inicio = _shell(self.client, "/")
        self.assertIn('data-accion="ir-avanza"', inicio)
        router = self.client.get("/static/js/router.js").get_data(as_text=True)
        self.assertIn("avanza", router)

    def test_mismos_endpoints_que_la_v1_sin_versionar(self):
        self.assertIn('"/api/avanza/login"', self.html)
        self.assertIn('"/api/avanza/logout"', self.html)
        self.assertIn('"/api/avanza/urbanos"', self.html)
        self.assertNotIn("/api/v2/avanza", self.html)

    def test_login_por_formulario_y_sin_filtrar_credenciales(self):
        import app as app_module
        respuesta = self.client.post(
            "/api/avanza/login",
            data={"usuario": app_module.AVANZA_LOGIN_USER,
                  "password": app_module.AVANZA_LOGIN_PASSWORD},
        )
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.get_json(), {"ok": True})
        self.assertNotIn("busero", respuesta.get_data(as_text=True))

    def test_urbanos_con_sesion_sin_claves_internas_y_sin_cache(self):
        import app as app_module
        self.client.post(
            "/api/avanza/login",
            json={"usuario": app_module.AVANZA_LOGIN_USER,
                  "password": app_module.AVANZA_LOGIN_PASSWORD},
        )
        datos_anteriores = {"buses": [], "actualizado": None,
                            "actualizado_epoch": None}
        estado = {"escaneo_en_curso": False, "fase": "completado"}
        with patch("app.avanza.orquestador.iniciar_barrido_avanza_si_necesario"), \
                patch("app.avanza.estado._sincronizar_avanza_estado_compartido",
                      return_value=(datos_anteriores, estado, 0)):
            respuesta = self.client.get("/api/avanza/urbanos")
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.headers.get("Cache-Control"), "no-store")
        datos = respuesta.get_json()
        self.assertIn("buses", datos)
        for clave_interna in ("_postes_red", "paradas_consultadas",
                              "buses_parciales"):
            self.assertNotIn(clave_interna, datos)

    def test_urbanos_tras_logout_vuelve_a_ser_401(self):
        import app as app_module
        self.client.post(
            "/api/avanza/login",
            json={"usuario": app_module.AVANZA_LOGIN_USER,
                  "password": app_module.AVANZA_LOGIN_PASSWORD},
        )
        self.assertEqual(self.client.post("/api/avanza/logout").status_code, 200)
        self.assertEqual(self.client.get("/api/avanza/urbanos").status_code, 401)


class DemandaRepasoTests(unittest.TestCase):
    """Repaso de Linea/Parada y demanda (fase 5)."""

    def setUp(self):
        self.client = app.test_client()

    def test_recorrido_t13_07_tramos_por_sentido_completos(self):
        d = self.client.get("/api/v2/lineas/T13/T13-07/recorrido").get_json()
        self.assertFalse(d["a_demanda"])
        self.assertEqual(d["telefono_reserva"], "976 21 93 20")
        hacia_purujosa = next(
            s for s in d["sentidos"] if s["destino"] == "Purujosa")
        self.assertEqual(
            hacia_purujosa["tramos_a_demanda"][0]["paradas_cortas"],
            ["Tierga", "Trasobares", "Calcena", "Purujosa"])
        hacia_zaragoza = next(
            s for s in d["sentidos"] if "Intermodal" in s["destino"])
        self.assertEqual(
            hacia_zaragoza["tramos_a_demanda"][0]["paradas_cortas"],
            ["Purujosa", "Calcena", "Trasobares", "Tierga"])

    def test_salidas_t14_53_llevan_la_nota_exacta(self):
        # La T14-53 es a la demanda solo en la expedicion de las 6:23;
        # la nota viaja en cada salida de la linea para que la vista
        # Parada la ensene (bloque de nota de reserva).
        d = self.client.get(
            f"/api/v2/paradas/{ANON}/salidas"
            "?concesion=T14&fecha=2026-12-10").get_json()
        t53 = [s for s in d["salidas"] if s["linea"] == "T14-53"]
        self.assertTrue(t53)
        for salida in t53:
            self.assertEqual(salida["nota_reserva"], NOTA_T14_53)
        self.assertTrue(any(s["hora"] == "06:23" for s in t53))

    def test_recorrido_t14_60_nota_de_domingo_y_linea_entera(self):
        d = self.client.get("/api/v2/lineas/T14/T14-60/recorrido").get_json()
        self.assertTrue(d["a_demanda"])
        self.assertEqual(d["telefono_reserva"], "976 909 147")
        self.assertEqual(d["nota_reserva"], NOTA_T14_60)

    def test_t01_entera_a_la_demanda_en_salidas(self):
        d = self.client.get(
            f"/api/v2/paradas/{TIERMAS}/salidas"
            "?concesion=T01&fecha=2026-12-10").get_json()
        t12 = [s for s in d["salidas"] if s["linea"] == "T01-12"]
        self.assertTrue(t12)
        for salida in t12:
            self.assertTrue(salida["a_demanda"])
            self.assertEqual(salida["telefono_reserva"], "607.361.730")

    def test_blesa_es_mixta_y_no_va_en_rojo(self):
        # Blesa solo es a la demanda en la T12-53; la T12-20 tambien
        # para alli sin ser a la demanda, asi que no es exclusiva.
        d = self.client.get("/api/v2/concesiones/T12/mapa").get_json()
        blesa = next(p for p in d["stops"] if p["id"] == BLESA)
        self.assertFalse(blesa["a_demanda_exclusiva"])

    def test_vista_linea_usa_telefono_de_la_nota_si_falta(self):
        # T14-53 no tiene telefono_reserva propio: el telefono vive
        # dentro de la nota. La vista extrae el telefono de la nota
        # para el enlace tel: (la nota se muestra tal cual).
        d = self.client.get("/api/v2/lineas/T14/T14-53/recorrido").get_json()
        self.assertEqual(d["telefono_reserva"], "")
        self.assertEqual(d["nota_reserva"], NOTA_T14_53)
        self.assertIn("telefonoDeTexto", _shell(self.client, "/"))


class DeliciasT01FusionTests(unittest.TestCase):
    """Fase 6: la parada T01 de Delicias esta fusionada con la de la T13.

    Misma parada fisica (mismo nombre, «Zaragoza. Estación
    Intermodal», y mismas coordenadas exactas que dos miembros ya
    fusionados del grupo): la T01 (77159a86...) entra en el grupo
    ``zaragoza-delicias`` de ``correcciones_runtime.json`` y se sirve
    con sus coordenadas canonicas, asi que el planificador ya no
    anade el tramo a pie de 101 m. Mejora deliberada sobre la v1, no
    un cambio de horarios.
    """

    def setUp(self):
        self.client = app.test_client()

    def test_delicias_t01_fusionada_con_la_t13_en_el_mapa(self):
        t01 = self.client.get("/api/v2/concesiones/T01/mapa").get_json()
        t13 = self.client.get("/api/v2/concesiones/T13/mapa").get_json()
        p01 = next(p for p in t01["stops"] if p["id"] == DELICIAS_T01)
        p13 = next(p for p in t13["stops"] if p["id"] == DELICIAS_T13)
        self.assertEqual(p01["name"], "Zaragoza. Estación Intermodal")
        # Misma ubicacion servida: 0 m entre ambas.
        self.assertEqual((p01["lat"], p01["lon"]),
                         (p13["lat"], p13["lon"]))
        self.assertEqual((p01["lat"], p01["lon"]),
                         (41.659593, -0.910664))
        self.assertIn(DELICIAS_T01, p01.get("stop_ids") or [])


if __name__ == "__main__":
    unittest.main()
