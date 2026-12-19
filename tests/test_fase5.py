"""Fase 5: Favoritos y alertas (P7), Avanza como vista propia (P8) y
repaso de Linea/Parada y demanda.

- Favoritos: mismo formato y clave que la v1
  (``mapa-tpa-favoritos-v1``) para no perder los favoritos ya
  guardados; migracion desde la clave provisional de la v2;
  guardar/quitar parada y linea; persistencia; limite 50.
- Alertas: sondeo cada 60 s, ventana <= 10 min, anti-duplicado por
  clave estable (trip_id, o linea + sentido + hora) y solo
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
from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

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
        concesión («Centrar en los autobuses», chips T13-01, T13-02…):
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
        # B1: nunca cablear el MouseEvent como ruta: los 7 Volver van
        # envueltos en function(){volverAtras();} y volverAtras ignora
        # cualquier argumento que no sea una ruta (string).
        self.assertEqual(
            self.html.count('addEventListener("click", volverAtras)'), 0)
        self.assertEqual(
            self.html.count(
                'addEventListener("click", function () { volverAtras(); })'),
            9)  # los 7 Volver de vista + Volver de error de mapa (M2)
        # y de línea no encontrada (recorrido)
        self.assertIn(
            'if (typeof rutaSiNoHayHistorial !== "string") '
            "rutaSiNoHayHistorial = null;", self.html)
        # B1: entrar a una vista raíz por enlace directo resetea el
        # historial interno (si no, Volver haría history.back() y
        # sacaría de la app); además Volver solo usa history.back()
        # si la entrada actual la creó el router (history.state).
        self.assertIn(
            'if ((vista === "inicio" || vista === "mapa") && !resuelta.interno) {',
            self.html)
        self.assertIn(
            "if (estado.hayHistorialInterno && window.history.state) { "
            "window.history.back(); return; }",
            self.html)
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
    """Sondeo 60 s, ventana <= 10 min, anti-duplicado."""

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

    def test_avisos_cualquier_concesion_solo_con_permiso(self):
        self.assertIn("concesionTieneTiempoReal", self.html)
        self.assertIn("CONCESIONES_REVISADAS.indexOf(codigo)", self.html)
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

    def test_recorrido_t15_04_solo_alera_un_aviso(self):
        # Daniel 2026-12-16: la T15-04 del jueves 06:45 Alera ->
        # Zaragoza salía con dos cajas iguales («Tramo a la demanda:
        # Alera» y «Expedición de las 06:45 a la demanda»). El PDF
        # oficial dice «Con parada a la demanda*» y solo Alera lleva
        # el asterisco: la expedición NO es entera a la demanda. La
        # API lo dice así (a_demanda false, solo Alera en
        # a_demanda_paradas y en el tramo) y la vista debe pintar un
        # solo aviso, el de tramo: la caja de expedición entera solo
        # sale si mostrada.a_demanda, no por tener paradas a demanda.
        d = self.client.get(
            "/api/v2/lineas/T15/T15-04/recorrido?fecha=2026-12-17"
        ).get_json()
        self.assertFalse(d["a_demanda"])
        self.assertEqual(d["telefono_reserva"], "976660980")
        self.assertIn("48 horas", d["nota_reserva"])
        hacia_zaragoza = next(
            s for s in d["sentidos"] if s["direccion"] == 0)
        mostrada = hacia_zaragoza["expedicion_mostrada"]
        self.assertEqual(mostrada["hora_salida"], "06:45")
        self.assertFalse(mostrada["a_demanda"])
        self.assertEqual(len(mostrada["a_demanda_paradas"]), 1)
        self.assertEqual(
            hacia_zaragoza["tramos_a_demanda"][0]["paradas_cortas"],
            ["Alera"])
        html = _shell(self.client, "/")
        self.assertIn("var mostradaEntera = !sinServicio && mostrada && "
                      "mostrada.a_demanda;", html)
        self.assertIn("Paradas a la demanda en esta expedición", html)
        self.assertNotIn("(mostrada.a_demanda ||\n"
                         "              (mostrada.a_demanda_paradas", html)

    def test_salidas_t14_53_solo_0623_a_la_demanda(self):
        # La T14-53 es a la demanda SOLO en la expedición de las 6:23
        # (martes 2026-12-15: 06:23 a la demanda y 07:45 normal, por
        # las mismas paradas). Solo la fila de las 06:23 lleva
        # a_demanda, teléfono y nota exacta; la de las 07:45 no lleva
        # nada de eso. La vista Parada enseña el bloque de reserva
        # solo para esa salida (demandaParadaHTML).
        d = self.client.get(
            f"/api/v2/paradas/{ANON}/salidas"
            "?concesion=T14&fecha=2026-12-15").get_json()
        t53 = [s for s in d["salidas"] if s["linea"] == "T14-53"]
        self.assertEqual(
            {s["hora"] for s in t53}, {"06:23", "07:45"})
        seis = next(s for s in t53 if s["hora"] == "06:23")
        self.assertTrue(seis["a_demanda"])
        self.assertEqual(seis["telefono_reserva"], "976 909 147")
        self.assertEqual(seis["nota_reserva"], NOTA_T14_53)
        siete = next(s for s in t53 if s["hora"] == "07:45")
        self.assertFalse(siete["a_demanda"])
        self.assertEqual(siete["telefono_reserva"], "")
        self.assertEqual(siete["nota_reserva"], "")

    def test_recorrido_t14_53_solo_0623_a_la_demanda(self):
        # Recorrido (martes 2026-12-15): la próxima expedición del
        # sentido a Tarazona es la de las 06:23, a la demanda; la del
        # sentido a Añón es la de las 13:50, normal. La línea no es a
        # la demanda entera y su teléfono sigue vacío a nivel de
        # línea (el teléfono es de la expedición, no de la línea).
        d = self.client.get(
            "/api/v2/lineas/T14/T14-53/recorrido?fecha=2026-12-15"
        ).get_json()
        self.assertFalse(d["a_demanda"])
        self.assertEqual(d["telefono_reserva"], "")
        self.assertEqual(d["nota_reserva"], NOTA_T14_53)
        self.assertEqual(d["a_demanda_expediciones"], [
            {"direccion": 0, "hora_salida": "06:23",
             "telefono": "976 909 147"}])
        hacia_tarazona = next(
            s for s in d["sentidos"] if s["direccion"] == 0)
        self.assertTrue(hacia_tarazona["proxima_expedicion_a_demanda"])
        self.assertEqual(
            hacia_tarazona["proxima_expedicion_hora"], "06:23")
        self.assertEqual(
            hacia_tarazona["telefono_reserva"], "976 909 147")
        self.assertEqual(
            hacia_tarazona["nota_reserva"], NOTA_T14_53)
        con_hora = [p for p in hacia_tarazona["paradas"]
                    if p.get("hora_proxima")]
        self.assertTrue(con_hora)
        self.assertTrue(all(p["a_demanda_expedicion"] for p in con_hora))
        hacia_anon = next(
            s for s in d["sentidos"] if s["direccion"] == 1)
        self.assertFalse(hacia_anon["proxima_expedicion_a_demanda"])
        self.assertFalse(any(p["a_demanda_expedicion"]
                             for p in hacia_anon["paradas"]))
        # La vista de línea enseña el aviso en el sentido de las
        # 06:23 (no a nivel de línea) y marca sus filas.
        html = _shell(self.client, "/")
        self.assertIn("proxima_expedicion_a_demanda", html)
        self.assertIn("a_demanda_expedicion", html)
        self.assertIn("Expedición de las ", html)

    def test_recorrido_t14_60_nota_de_domingo_y_linea_entera(self):
        d = self.client.get("/api/v2/lineas/T14/T14-60/recorrido").get_json()
        self.assertTrue(d["a_demanda"])
        self.assertEqual(d["telefono_reserva"], "976 909 147")
        self.assertEqual(d["nota_reserva"], NOTA_T14_60)

    def test_t01_entera_a_la_demanda_en_salidas(self):
        # Fecha = mañana (Europe/Madrid, como la app), no hoy: el
        # endpoint filtra las salidas ya pasadas solo cuando
        # fecha==hoy, así que con la fecha fija 2026-12-10 el test
        # fallaba a partir de las 15:35 (última T01-12 desde
        # Tiermas entre semana). Todos los días de la semana tienen
        # salidas T01-12 desde Tiermas (07:20/15:35 entre semana,
        # 09:50/15:00 sáb/dom), así que mañana siempre funciona.
        manana = (datetime.now(ZoneInfo("Europe/Madrid")).date()
                  + timedelta(days=1)).isoformat()
        d = self.client.get(
            f"/api/v2/paradas/{TIERMAS}/salidas"
            f"?concesion=T01&fecha={manana}").get_json()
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


class CorreccionInterfazTests(unittest.TestCase):
    """Revisión de interfaz 2026-12-09 (B1, I1/I8/I12/I13/I15/I16/I18/
    I19, M2/M3/M5/M6/M7/M11/M14/M15/M16/M17): cada hallazgo se verifica
    leyendo el template, como el resto de tests de este fichero, y con
    el contrato del backend cuando ya existe en vivo."""

    def setUp(self):
        self.client = app.test_client()
        self.html = _shell(self.client, "/")

    def _regla_css(self, selector):
        import re
        m = re.search(re.escape(selector) + r" \{(.*?)\}",
                      self.html, re.S)
        self.assertIsNotNone(m, "falta la regla CSS " + selector)
        return m.group(1)

    # B1 (ver test_volver_vuelve_donde_estaba, actualizado arriba).

    def test_i1_concesion_desconocida_va_a_en_preparacion(self):
        self.assertIn('CONCESIONES_REVISADAS = ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15"]',
                      self.html)
        self.assertIn("function concesionRevisada(", self.html)
        self.assertIn("function mostrarPreparacionConcesion(", self.html)
        for llamada in ("mostrarPreparacionConcesion(codigoMapa)",
                        "mostrarPreparacionConcesion(codigoParada)",
                        "mostrarPreparacionConcesion(codigoLinea)",
                        "mostrarPreparacionConcesion(codigoBus)"):
            self.assertIn(llamada, self.html)
        self.assertIn("Concesión en preparación", self.html)
        # Ya están revisadas las 15 concesiones (T06/T07/T08/T09/
        # T10/T11/T15 desde sus PDF, 2026-12-12): la vista «En
        # preparación» queda para códigos desconocidos y el backend
        # sirve la T06 y devuelve 404 para la T99.
        self.assertEqual(self.client.get("/api/mapa/T06").status_code, 200)
        self.assertEqual(
            self.client.get("/api/v2/lineas/T06/T06-01/recorrido").status_code,
            200)
        self.assertEqual(self.client.get("/api/mapa/T99").status_code, 404)
        self.assertEqual(
            self.client.get("/api/v2/lineas/T99/T99-01/recorrido").status_code,
            404)
        self.assertEqual(self.client.get("/api/mapa/T02").status_code, 200)
        self.assertEqual(
            self.client.get("/api/v2/estado").get_json()["concesiones_revisadas"],
            ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15"])

    def test_i8_servicio_terminado_frente_a_sin_servicio(self):
        self.assertIn("El servicio de hoy ya ha terminado.", self.html)
        self.assertIn("Sin servicio en esta fecha.", self.html)
        self.assertIn("datos.terminado", self.html)
        # Contrato del backend: el recorrido trae servicio_hoy y
        # terminado; para el 2026-12-10 la T13-07 no tiene servicio.
        d = self.client.get(
            "/api/v2/lineas/T13/T13-07/recorrido?fecha=2026-12-10").get_json()
        for campo in ("servicio_hoy", "terminado", "proxima_fecha_disponible",
                      "vigencia_gtfs_hasta"):
            self.assertIn(campo, d)
        self.assertFalse(d["servicio_hoy"])
        self.assertEqual(d["proxima_fecha_disponible"], "2026-12-11")

    def test_i12_linea_con_max_vigencia_y_proximo_servicio(self):
        self.assertIn('id="selectorFechaLinea"', self.html)
        self.assertIn("vigencia-horarios-linea", self.html)
        self.assertIn("Horarios oficiales hasta", self.html)
        self.assertIn("datos.proxima_fecha_disponible", self.html)
        self.assertIn("Ver próximo servicio", self.html)
        self.assertIn("sel.max = d.vigencia_gtfs_hasta", self.html)
        d = self.client.get(
            "/api/v2/lineas/T13/T13-07/recorrido?fecha=2026-12-10").get_json()
        self.assertEqual(d["vigencia_gtfs_hasta"], "2027-01-03")

    def test_i13_ruta_por_enlace_directo_re_ejecuta_la_busqueda(self):
        self.assertIn(
            'CLAVE_ULTIMA_PLANIFICACION = "mapa-tpa-ultima-planificacion-v1"',
            self.html)
        self.assertIn("function guardarUltimaPlanificacion(", self.html)
        self.assertIn("function leerUltimaPlanificacion(", self.html)
        self.assertIn("function reejecutarPlanificacionGuardada(", self.html)
        self.assertIn("Buscando la ruta de nuevo", self.html)
        self.assertIn('data-accion="reintentar-ruta"', self.html)
        # La búsqueda re-ejecutable existe: el endpoint admite la
        # petición que se reconstruye desde el formulario guardado.
        calatayud = self.client.get(
            "/api/v2/paradas?q=Calatayud&limite=1").get_json()["paradas"][0]
        r = self.client.post("/api/v2/rutas/planificar", json={
            "origen": {"stop_id": "0b291231-f435-4bf6-8cf5-1ba10cab0e78",
                       "concesion": "T13"},
            "destino": {"stop_id": calatayud["stop_id"],
                        "concesion": calatayud["concesion"]},
            "fecha": "2026-12-10",
            "criterios": {"max_transbordos": 2, "evitar_a_demanda": False}})
        self.assertEqual(r.status_code, 200)
        self.assertIn("opciones", r.get_json())

    def test_i15_marcadores_grandes_y_con_teclado(self):
        # 44 px en móvil, 36 en ordenador (ladoMarcador).
        self.assertIn("? 44 : 36", self.html)
        self.assertIn("iconSize: [ladoMarcador, ladoMarcador]", self.html)
        self.assertIn("iconAnchor: [ladoMarcador / 2, ladoMarcador / 2]",
                      self.html)
        self.assertIn("marcador-parada-contenedor", self.html)
        self.assertNotIn("keyboard: false", self.html)
        self.assertNotIn("iconSize: [14, 14]", self.html)
        self.assertIn("title: p.name", self.html)

    def test_marcador_bus_es_dibujo(self):
        """El autobús en el mapa es un dibujito de autobús, no una
        pastilla con el número de línea (petición de Daniel,
        2026-12-10). Al pulsarlo se sigue abriendo su detalle. El
        dibujo es un SVG incrustado, no un icono de fuente externa,
        para que se vea aunque el móvil no cargue la fuente. El
        refresco de buses (cada 5 s) NO debe reescribir el contenido
        del marcador con el texto de la línea: ese era el fallo que
        hacía que al hacer zoom apareciera «T05» / «01» en vez del
        dibujo (2026-12-10). El marcador es de 36 px en ordenador
        y 44 px en móvil como objetivo táctil (auditoría móvil
        2026-12-19)."""
        inicio = self.html.index("function crearMarcadorBus")
        trozo = self.html[inicio:inicio + 2400]
        self.assertIn("<svg", trozo)
        self.assertIn('viewBox="0 0 24 24"', trozo)
        self.assertNotIn("fa-solid fa-bus", trozo)
        self.assertNotIn("esc(bus.linea)", trozo)
        self.assertIn("var ladoMarcador", trozo)
        self.assertIn("? 44 : 36", trozo)
        self.assertIn("iconSize: [ladoMarcador, ladoMarcador]", trozo)
        self.assertIn("iconAnchor: [ladoMarcador / 2, ladoMarcador / 2]", trozo)
        self.assertIn('m.on("click", function () { seleccionarBus(bus.id, true); });',
                      trozo)
        self.assertNotIn("inner.textContent = bus.linea", self.html)
        # Sin escalado de marcadores en la animación de zoom: con el
        # defecto de Leaflet el icono se veía enorme y aclarado al
        # hacer zoom (Daniel, 2026-12-10, tras el SVG incrustado).
        self.assertIn("markerZoomAnimation: false", self.html)
        # ultimoDato es la hora del último refresco con éxito, no el
        # timestamp GPS de los autobuses: con el GPS (que viene con
        # retraso) datosObsoletos() era casi siempre true y los
        # marcadores quedaban atenuados/aclarados de forma
        # permanente aunque el refresco funcionara.
        self.assertNotIn("estado.ultimoDato = tsMax", self.html)

    def test_bus_solo_posiciones_reales_sin_interpolar(self):
        """El autobús del mapa solo está donde dice el feed: al
        refrescar salta a la posición real, sin deslizarse por
        posiciones inventadas entre refrescos (petición de Daniel,
        2026-12-10: que no se inventen movimientos)."""
        self.assertNotIn("reg.actual.lat = reg.desde.lat", self.html)
        self.assertNotIn("reg.actual.lon = reg.desde.lon", self.html)
        self.assertNotIn("inicioAnim", self.html)
        self.assertNotIn("Movimiento suave: interpolar", self.html)
        self.assertIn("reg.marcador.setLatLng([bus.lat, bus.lon])",
                      self.html)

    def test_salidas_mas_de_60_min_en_horas(self):
        """Las salidas a más de 60 min se enseñan en horas y minutos
        (85 -> «1 h 25 min»), no como «85 min» (petición de Daniel,
        2026-12-10). Se aplica a salidas de parada, favoritos, avisos
        y duraciones del planificador."""
        self.assertIn("function formatoMinutos(min)", self.html)
        self.assertIn('return resto === 0 ? h + " h" : h + " h " + resto + " min";',
                      self.html)
        self.assertIn('"en " + formatoMinutos(min)', self.html)
        self.assertIn('" · en " + formatoMinutos(min)', self.html)
        self.assertIn('"Llega en " + formatoMinutos(a.minutos)', self.html)
        self.assertIn('"llega en " + formatoMinutos(minutos)', self.html)
        self.assertIn("esc(formatoMinutos(op.duracion_min))", self.html)
        self.assertIn("esc(formatoMinutos(opcion.duracion_min))", self.html)
        self.assertIn("esc(formatoMinutos(tramo.duracion_min))", self.html)
        self.assertNotIn('"en " + min + " min"', self.html)
        self.assertNotIn('" · en " + min + " min"', self.html)

    def test_shell_sin_cache(self):
        """La shell no se guarda en caché: tras publicar, el móvil
        recibe la versión nueva (el icono del autobús se veía mal
        por una versión antigua en caché, 2026-12-10)."""
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("no-store", r.headers.get("Cache-Control", ""))

    def test_i16_sin_leaflet_no_queda_en_blanco(self):
        self.assertIn('typeof L === "undefined"', self.html)
        self.assertIn("mapaSinLeaflet", self.html)
        self.assertIn("No se pudo cargar el mapa.", self.html)
        self.assertIn("<noscript>", self.html)
        self.assertIn("necesita JavaScript", self.html)

    def test_raiz_muestra_inicio_desde_la_primera_pintura(self):
        # Diciembre 2026: al abrir / lo primero que se veía era el
        # mapa de la T05 con «Conectando con el mapa en vivo de la
        # T05», porque la shell nacía con el mapa visible y el
        # arranque cargaba la T05 antes de resolver la ruta. Ahora
        # la shell ya nace con la vista que toca: en / es Inicio
        # (sin mapa, con el héroe del buscador en el HTML), y en
        # /mapa/T05 sigue siendo el mapa.
        raiz = self.client.get("/").get_data(as_text=True)
        self.assertIn('<body class="sin-mapa">', raiz)
        self.assertIn('<main class="sin-mapa">', raiz)
        self.assertIn(
            '<section id="contenido" aria-live="polite"><div class="hero-inicio">', raiz)
        self.assertNotIn("Conectando con el mapa en vivo de la T05", raiz)
        mapa = self.client.get("/mapa/T05").get_data(as_text=True)
        self.assertNotIn('<body class="sin-mapa">', mapa)
        self.assertNotIn('<main class="sin-mapa">', mapa)
        self.assertIn("Cargando paradas y líneas…", mapa)
        self.assertNotIn(
            '<section id="contenido" aria-live="polite"><div class="hero-inicio">', mapa)
        mapa_t12 = self.client.get("/mapa/T12").get_data(as_text=True)
        self.assertNotIn('<body class="sin-mapa">', mapa_t12)
        planificar = self.client.get("/planificar").get_data(as_text=True)
        self.assertIn('<body class="sin-mapa">', planificar)
        self.assertNotIn(
            '<section id="contenido" aria-live="polite"><div class="hero-inicio">',
            planificar)
        linea = self.client.get("/linea/T13/T13-01").get_data(as_text=True)
        self.assertIn('<body class="sin-mapa">', linea)
        desconocida = self.client.get("/noexiste").get_data(as_text=True)
        self.assertIn('<body class="sin-mapa">', desconocida)
        self.assertIn(
            '<section id="contenido" aria-live="polite"><div class="hero-inicio">',
            desconocida)

    def test_arranque_resuelve_la_ruta_antes_de_cargar_el_mapa(self):
        # El arranque ya no carga el mapa de la T05 por defecto: en
        # Inicio no se pide /api/mapa/T05 y en un enlace profundo se
        # carga la concesión de la ruta.
        self.assertIn("Resolver la ruta ANTES de cargar nada", self.html)
        self.assertIn("var rutaInicial", self.html)
        self.assertIn("var usaMapaInicial", self.html)
        # Integración 2026-12-13: la vista arranca ya sin esperar al
        # catálogo ni al mapa; el catálogo repinta al llegar.
        self.assertIn("arrancarRutaInicial();", self.html)
        self.assertIn("cargarConcesiones().then(function () {", self.html)
        self.assertIn(
            "estado.concesion = String(rutaInicial.params[0]).toUpperCase();",
            self.html)
        self.assertNotIn(
            "return cargarMapaConcesion().then(arrancarRutaInicial);",
            self.html)
        self.assertNotIn(
            "return cargarMapaConcesion();\n  }).then(function () {",
            self.html)

    def test_i18_salida_con_rejilla_fija(self):
        # Diciembre 2026: la plantilla flex con `flex-wrap` dejaba la
        # insignia «Horario oficial» y la cuenta atrás cada una en un
        # sitio distinto según lo largo que fuera el destino (T14-02
        # a «Tarazona Avenida de Ciudad de Teruel» dejaba el «en 36
        # min» en una tercera línea). Ahora es una rejilla fija: hora
        # y línea con ancho fijo, destino flexible y columna derecha
        # fija con insignia, retraso y cuenta atrás.
        regla = self._regla_css(".salida")
        self.assertIn("display: grid", regla)
        self.assertIn(
            "grid-template-columns: 50px 54px minmax(0, 1fr) 150px", regla)
        self.assertNotIn("flex-wrap: wrap", regla)
        self.assertIn("salida-derecha", self.html)
        self.assertIn("width: 112px", self._regla_css(".salida .salida-derecha .fuente"))

    def test_zoom_inicial_en_zaragoza_y_carga_con_limite(self):
        # Diciembre 2026: al abrir la app el mapa arrancaba con zoom
        # 9 sobre [41.60, -0.30] (toda Cataluña y Aragón) atascado en
        # «Cargando… Conectando con el mapa en vivo de la T05».
        # Ahora arranca en Zaragoza de cerca y la carga tiene límite
        # de 30 s (si cuelga, error con reintento) y aviso a los 8 s.
        self.assertIn("setView([41.65, -0.88], 11)", self.html)
        self.assertNotIn("setView([41.60, -0.30], 9)", self.html)
        self.assertIn("AbortController", self.html)
        self.assertIn("30000", self.html)
        self.assertIn("avisoArranqueLento", self.html)
        self.assertIn("La primera carga puede tardar unos segundos",
                      self.html)

    def test_marcadores_parada_iguales_en_tamano_y_color(self):
        # Diciembre 2026 (Daniel): todos los puntos de parada iguales
        # en tamaño y color: un solo estilo neutro, sin el rojo de
        # demanda ni el color de la línea en el punto. La demanda se
        # sigue indicando al pulsar la parada y en el recorrido.
        regla = self._regla_css(".marcador-parada")
        self.assertIn("width: 14px", regla)
        self.assertIn("border: 3px solid #475569", regla)
        self.assertNotIn("--color-linea", regla)
        self.assertNotIn(".marcador-parada.a-demanda", self.html)
        self.assertNotIn("a_demanda_exclusiva ? \" a-demanda\"", self.html)
        # La demanda sigue en la parada y en el recorrido.
        self.assertIn("demandaParadaHTML", self.html)
        self.assertIn("tramos_a_demanda", self.html)

    def test_i19_recorrido_y_titulo_con_semantica(self):
        self.assertIn('tabindex="0" role="button" data-parada="', self.html)
        self.assertIn('evento.key === "Enter"', self.html)
        self.assertIn('id="titulo-inicio"', self.html)
        self.assertIn('<a href="/" id="titulo-inicio">', self.html)
        self.assertIn("evento.preventDefault();", self.html)
        self.assertNotIn("header h1 { cursor: pointer; }", self.html)

    def test_m2_fallo_de_carga_limpia_el_estado_y_ofrece_volver(self):
        self.assertIn("function limpiarEstadoMapaFallido(", self.html)
        self.assertIn("limpiarEstadoMapaFallido();", self.html)
        self.assertIn('data-accion="volver-mapa"', self.html)
        self.assertEqual(self.client.get("/api/mapa/T99").status_code, 404)

    def test_m3_bus_fuera_del_feed_avisa_y_conserva_el_recorrido(self):
        self.assertIn("Este servicio ha terminado", self.html)
        self.assertIn("renderBusSinVivo(reg.datos.trip_id", self.html)
        self.assertNotIn("volver al mapa de la concesión", self.html)

    def test_m5_sentido_alternativo_por_localidad_o_direccion(self):
        self.assertIn("function sentidoEsDestino(", self.html)
        self.assertIn("function localidadCorta(", self.html)
        self.assertIn("sentidoEsDestino(sentidos[i], b)", self.html)
        self.assertNotIn("sentidos[i].destino === b.destino", self.html)

    def test_m6_sondeo_de_buses_se_pausa_fuera_del_mapa(self):
        self.assertIn("function gestionarTimerRefresco(", self.html)
        self.assertIn(
            'if (estado.vista !== "lista" && estado.vista !== "parada" &&',
            self.html)
        self.assertIn("if (document.hidden) return;", self.html)
        self.assertIn("gestionarTimerRefresco();", self.html)

    def test_bus_en_parada_se_refresca_sin_clic(self):
        """En la vista Parada el autobús del mapa se refresca solo,
        cada 5 s como en la lista, sin pulsar el marcador (Daniel,
        2026-12-16: «hasta que no le doy click al bus no actualiza»
        y el bus se veía gris). Antes el sondeo excluía la parada:
        el marcador quedaba congelado en la posición de entrada y,
        al pasar 30 s sin refresco, marcarAtenuados lo dejaba a
        opacity .45 como dato obsoleto, mientras la tarjeta de
        salidas sí se actualizaba. Solo se movía al pulsar el bus
        e ir a su detalle, donde el sondeo sí vivía."""
        inicio = self.html.index("function gestionarTimerRefresco()")
        trozo = self.html[inicio:inicio + 900]
        self.assertIn('estado.vista === "parada"', trozo)
        inicio = self.html.index("function refrescarBuses()")
        trozo = self.html[inicio:inicio + 700]
        self.assertIn('estado.vista !== "parada"', trozo)
        # Con datos frescos no hay atenuado: solo obsoleto (>30 s sin
        # refresco bueno) o error del feed, y en la parada el motivo
        # se dice junto a las salidas porque la barra de estado está
        # oculta en esa vista (sin-barras).
        self.assertIn('id="aviso-posicion-bus"', self.html)
        self.assertIn("function actualizarAvisoPosicionParada(obsoleto)",
                      self.html)
        self.assertIn(
            '"Posición del autobús sin actualizar desde las "',
            self.html)
        self.assertIn("actualizarAvisoPosicionParada(obsoleto);",
                      self.html)

    def test_m7_cuentas_atras_a_5_segundos_si_falta_poco(self):
        self.assertIn("function intervaloRefrescoParada(", self.html)
        self.assertIn("return cerca ? 5000 : 30000;", self.html)
        self.assertIn("reprogramarTimerParada(salidas);", self.html)

    def test_m11_localidades_sobre_mas_paradas(self):
        # El buscador pide el máximo real de la API (50, M12).
        self.assertIn('"&limite=50"', self.html)
        self.assertNotIn('"&limite=100"', self.html)
        def localidades(limite):
            d = self.client.get(
                f"/api/v2/paradas?q=T01-02&limite={limite}").get_json()
            return {p.get("localidad") for p in d.get("paradas", [])}
        self.assertNotIn("Zaragoza", localidades(20))
        self.assertIn("Zaragoza", localidades(100))

    def test_m14_transbordos_hasta_3(self):
        self.assertIn('<option value="3"', self.html)
        self.assertIn('form.maxTransbordos === "3"', self.html)

    def test_m15_ids_unicos_btn_planificar_y_selector_fecha(self):
        self.assertEqual(self.html.count('id="btn-planificar"'), 1)
        self.assertIn('id="btn-buscar-rutas"', self.html)
        self.assertIn('$("btn-buscar-rutas")', self.html)
        self.assertEqual(self.html.count('id="selectorFecha"'), 1)
        self.assertIn('id="selectorFechaLinea"', self.html)

    def test_m16_errores_unificados_con_reintento_y_sin_http_crudo(self):
        self.assertIn("function mensajeErrorAmable(", self.html)
        self.assertIn("function vacioErrorHTML(", self.html)
        self.assertIn("function conectarReintento(", self.html)
        self.assertIn('data-accion="reintentar"', self.html)
        self.assertNotIn(
            '$("estado-detalle").textContent = String(err', self.html)

    def test_m9_llegada_dia_siguiente_se_pinta(self):
        # M9: el dominio ya marcaba llegada_dia_siguiente cuando la
        # llegada cae al día siguiente (p. ej. 22:35 → 00:30); la
        # vista pinta «+1 día» junto a la llegada en las filas de
        # opciones y en el detalle de ruta, y nunca cuando es el
        # mismo día (el campo manda, no la hora).
        self.assertIn("llegada_dia_siguiente", self.html)
        self.assertIn("+1 día", self.html)
        self.assertIn("dia-siguiente", self.html)
        self.assertIn("function horaLlegadaConDia(", self.html)
        self.assertIn(
            "horaLlegadaConDia(op.llegada, op.llegada_dia_siguiente)",
            self.html)
        self.assertIn(
            "horaLlegadaConDia(opcion.llegada, "
            "opcion.llegada_dia_siguiente)",
            self.html)

    def test_i17_contraste_wcag_aa(self):
        # I17: blanco sobre coral #ff4a2d daba 3,35:1 y el texto coral
        # sobre blanco otro tanto; --texto-tenue #8a90a6 daba 3,17:1.
        # El coral vivo queda solo como acento decorativo (bordes,
        # puntos, franja); el texto y los fondos con texto blanco usan
        # --coral-oscuro #d63a1f (4,68:1) y --texto-tenue es #5a627a.
        self.assertIn("--texto-tenue: #5a627a;", self.html)
        self.assertNotIn("#8a90a6", self.html)
        self.assertIn("--coral-oscuro: #d63a1f;", self.html)
        self.assertIn("background: var(--coral-oscuro); border-color:"
                      " var(--coral-oscuro); color: #fff;", self.html)
        self.assertIn(".contador {\n      background: var(--coral-oscuro);",
                      self.html)
        self.assertIn(".ficha-detalle .linea-destino .codigo { color:"
                      " var(--coral-oscuro); }", self.html)
        self.assertIn(".recorrido .hora-est { font-weight: 700; color:"
                      " var(--coral-oscuro);", self.html)
        self.assertIn(".salida .linea { font-size: 12.5px; font-weight:"
                      " 800; color: var(--coral-oscuro);", self.html)
        self.assertIn(".sentido-recorrido > h3 .destino { color:"
                      " var(--coral-oscuro); }", self.html)

    def test_m17_etiquetas_y_accesibilidad(self):
        self.assertIn("Centrar en las paradas", self.html)
        self.assertIn("Centrar en los autobuses", self.html)
        self.assertIn("function actualizarTextoBotonCentrar(", self.html)
        self.assertNotIn("<h2>Mapa TPA</h2>", self.html)
        self.assertNotIn("CTAZ: pendiente de datos", self.html)
        self.assertNotIn("🔒", self.html)
        self.assertIn("fa-lock", self.html)
        self.assertIn("sr-only", self.html)
        self.assertIn('<span class="sr-only">Acercar</span>', self.html)
        self.assertIn('<span class="sr-only">Quitar de favoritos</span>',
                      self.html)
        self.assertNotIn('role="application"', self.html)
        self.assertNotIn(
            'id="avanza-bus-list" role="list" aria-live="polite"', self.html)
        self.assertNotIn("u.focus()", self.html)
        self.assertNotIn("min-height:32px", self.html)
        self.assertNotIn("min-height: 24px", self.html)
        self.assertIn("botonBuscar.disabled = true;", self.html)
        self.assertIn("botonBuscar.disabled = false;", self.html)
        self.assertIn("min-height: 44px",
                      self._regla_css(".chip-linea-opcion"))
        self.assertIn("min-height: 44px",
                      self._regla_css(".favorito-fila .abrir"))
        self.assertIn("min-height: 44px",
                      self._regla_css('.demanda-bloque a[href^="tel:"]'))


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


class DetalleViajeHoraRealPlantillaTests(unittest.TestCase):
    """El detalle del viaje enseña la hora real registrada."""

    def setUp(self):
        self.client = app.test_client()
        self.html = _shell(self.client, "/")

    def _funcion(self, nombre, fin):
        inicio = self.html.index("function " + nombre)
        return self.html[inicio:self.html.index(fin, inicio)]

    def test_pintar_con_viaje_ensena_hora_real(self):
        # Integración 2026-12-13: el formato «Programada · Pasó/
        # Prevista» vive en el helper compartido
        # horasParadaDetalleHTML, que consume los campos del
        # backend T05 (hora_real_paso/diferencia_real_segundos y
        # hora_prevista_rt/hora_prevista).
        cuerpo = self._funcion(
            "pintarConViaje", "function pintarConRecorridoProgramado")
        self.assertIn("horasParadaDetalleHTML(p, p.programada", cuerpo)
        self.assertIn("p.hora_real", cuerpo)
        self.assertIn("Pasó a las", self.html)
        self.assertIn("· Prevista ", self.html)
        self.assertIn('"hora_real_paso"', self.html)
        self.assertIn('"diferencia_real_segundos"', self.html)
        self.assertIn('"hora_prevista_rt"', self.html)
        self.assertIn(
            "Las paradas ya pasadas enseñan la hora real registrada.",
            cuerpo)

    def test_render_bus_sin_vivo_ensena_hora_real(self):
        cuerpo = self._funcion("renderBusSinVivo", "function seguirBus")
        self.assertIn("horasParadaDetalleHTML(Object.assign({}, p", cuerpo)
        self.assertIn("Pasó a las", self.html)

    def test_css_hora_real_en_el_recorrido(self):
        self.assertIn(".recorrido .hora-est.hora-real", self.html)


class MapaCargandoYColapsoTests(unittest.TestCase):
    """2026-12-10: (1) Leaflet autoalojado: el mapa de la T05 se
    quedaba atascado en «Cargando…» en un móvil porque Leaflet
    1.9.4 se cargaba desde unpkg y ese CDN fallaba en su red.
    Ahora JS/CSS/imágenes viven en /static/leaflet/ y no queda
    ninguna referencia a unpkg en el HTML ni en la CSP.
    (2) Vista Lista en móvil: al bajar en la lista el mapa se
    encoge a una tira de 170 px para que «Autobuses en
    circulación» quepa; arriba del todo vuelve a su tamaño, y el
    botón «Ampliar mapa» lo recupera con un toque."""

    def setUp(self):
        self.client = app.test_client()
        self.html = _shell(self.client, "/")
        self.html_mapa = _shell(self.client, "/mapa/T05")

    def test_leaflet_autoalojado_sin_unpkg(self):
        for html in (self.html, self.html_mapa):
            self.assertIn("/static/leaflet/leaflet.js", html)
            self.assertIn("/static/leaflet/leaflet.css", html)
            self.assertNotIn("unpkg", html)
        r = self.client.get("/")
        self.assertNotIn("unpkg",
                         r.headers.get("Content-Security-Policy", ""))

    def test_ficheros_leaflet_locales_sirven_200(self):
        js = self.client.get("/static/leaflet/leaflet.js")
        self.assertEqual(js.status_code, 200)
        self.assertIn("1.9.4", js.get_data(as_text=True))
        css = self.client.get("/static/leaflet/leaflet.css")
        self.assertEqual(css.status_code, 200)
        self.assertIn(".leaflet-container", css.get_data(as_text=True))
        for img in ("marker-icon.png", "marker-icon-2x.png",
                    "marker-shadow.png", "layers.png", "layers-2x.png"):
            r = self.client.get("/static/leaflet/images/" + img)
            self.assertEqual(r.status_code, 200, img)
            self.assertTrue(r.data.startswith(b"\x89PNG"), img)

    def test_colapso_mapa_solo_lista_y_solo_movil(self):
        # Botón de recuperación en el shell.
        self.assertIn('id="btn-ampliar-mapa"', self.html)
        self.assertIn("Ampliar mapa", self.html)
        # La tira usa los mismos valores que mapa-pequeno, solo
        # bajo 900 px.
        self.assertIn(
            "main.mapa-encogido #mapa { flex: 0 0 170px; min-height: 170px; }",
            self.html)
        self.assertIn("main.mapa-encogido #btn-ampliar-mapa", self.html)
        # La clase solo se aplica en vista Lista y en móvil.
        self.assertIn(
            'estado.vista === "lista" && !!estado.mapaEncogido',
            self.html)
        self.assertIn('matchMedia("(max-width: 899px)")', self.html)
        # Umbrales: encoger al bajar más de 60 px, expandir al
        # volver arriba del todo.
        self.assertIn("cont.scrollTop > 60", self.html)
        self.assertIn("cont.scrollTop <= 0", self.html)
        # Parada/Detalle siguen con mapa-pequeno, sin tocar.
        self.assertIn(
            'estado.vista === "parada" || estado.vista === "detalle"',
            self.html)

    def test_colapso_llama_a_invalidate_size(self):
        import re
        m = re.search(r"function cambiarMapaEncogido\(encoger\) \{(.*?)\n  \}",
                      self.html, re.S)
        self.assertIsNotNone(m, "falta cambiarMapaEncogido")
        self.assertIn("mapa.invalidateSize()", m.group(1))
        m2 = re.search(r"function onScrollContenido\(\) \{(.*?)\n  \}",
                       self.html, re.S)
        self.assertIsNotNone(m2, "falta onScrollContenido")
        self.assertIn("cambiarMapaEncogido(true)", m2.group(1))
        self.assertIn("cambiarMapaEncogido(false)", m2.group(1))


if __name__ == "__main__":
    unittest.main()
