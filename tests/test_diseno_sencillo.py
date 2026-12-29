"""Diseño sencillo aprobado por Daniel (2026-12-19) y web instalable.

La entrada deja de ser el listado técnico de concesiones: inicio en
lenguaje de viajero, navegación inferior en móvil con secciones en
palabras normales, concesiones como filtro avanzado e iconos SVG de
línea sin emojis. La web queda instalable con manifest y un service
worker que no cachea datos en vivo.
"""
import json
import pathlib
import unittest

RAIZ = pathlib.Path(__file__).resolve().parent.parent
HTML = (RAIZ / "templates" / "index.html").read_text(encoding="utf-8")
ROUTER = (RAIZ / "static" / "js" / "router.js").read_text(encoding="utf-8")


class DisenoSencilloTests(unittest.TestCase):
    def test_inicio_en_lenguaje_de_viajero(self):
        self.assertIn("¿Dónde quieres ir?", HTML)
        self.assertIn("¿Desde dónde sales?", HTML)
        self.assertIn("Buscar rutas", HTML)
        self.assertIn("Tus paradas", HTML)
        self.assertIn("Autobuses ahora mismo", HTML)
        self.assertIn('id="buses-ahora"', HTML)
        self.assertIn("cargarBusesAhora", HTML)

    def test_concesiones_como_filtro_avanzado(self):
        self.assertIn("<b>¿Conoces tu línea?</b> Filtros avanzados por concesión", HTML)
        self.assertIn('id="lista-concesiones"', HTML)
        # La lista sigue existiendo y pintándose: nada se pierde.
        self.assertIn("pintarConcesionesInicio", HTML)

    def test_navegacion_inferior_movil(self):
        self.assertIn('id="nav-inferior"', HTML)
        for etiqueta in ("Inicio", "Paradas", "En vivo", "Viajar", "Más"):
            self.assertIn(">" + etiqueta + "</button>", HTML)
        for ruta in ('data-nav="/"', 'data-nav="/paradas"',
                     'data-nav="/en-vivo"', 'data-nav="/planificar"',
                     'data-nav="/mas"'):
            self.assertIn(ruta, HTML)
        # Iconos SVG de línea, sin emojis decorativos.
        for icono in ("#i-home", "#i-pin", "#i-bus", "#i-swap", "#i-chart"):
            self.assertIn(icono, HTML)
        for emoji in ("🚌", "🚍", "★", "☎"):
            self.assertNotIn(emoji, HTML)

    def test_rutas_nuevas_en_router(self):
        for nombre in ('"paradas"', '"en-vivo"', '"datos"', '"mas"'):
            self.assertIn(nombre, ROUTER)
        for funcion in ("renderParadasContenido", "renderEnVivoContenido",
                        "renderDatosContenido", "renderMasContenido",
                        "cargarPlanosWeb", "cargarCalendarioWeb",
                        "zgzParadaTranvia"):
            self.assertIn(funcion, HTML)
        # Más como araMobi y selector de parada de tranvía.
        for texto in ("Planos de la red", "Pregunta al asistente",
                      "Calendario de festivos", "data-zgz-tranvia",
                      "/api/v2/planos", "/api/v2/calendario"):
            self.assertIn(texto, HTML)

    def test_datos_sin_inventar(self):
        # La sección Datos lee el registro real de hoy.
        self.assertIn("/api/v2/registro/estado", HTML)
        self.assertIn("ningún dato inventado", HTML)


class WebInstalableTests(unittest.TestCase):
    def test_manifest(self):
        manifiesto = json.loads(
            (RAIZ / "static" / "manifest.webmanifest").read_text(encoding="utf-8"))
        self.assertEqual(manifiesto["short_name"], "Mapa TPA")
        self.assertEqual(manifiesto["display"], "standalone")
        self.assertEqual(manifiesto["start_url"], "/")
        self.assertTrue(manifiesto["icons"])
        self.assertIn('rel="manifest"', HTML)

    def test_service_worker_no_cachea_datos(self):
        sw = (RAIZ / "static" / "sw.js").read_text(encoding="utf-8")
        # Sin interceptar la red: todo directo, nada cacheado.
        self.assertNotIn('addEventListener("fetch"', sw)
        self.assertNotIn("cache.put", sw)
        self.assertNotIn("caches.open", sw)
        self.assertIn('navigator.serviceWorker.register("/sw.js")', HTML)


if __name__ == "__main__":
    unittest.main()


class SoloMovilTests(unittest.TestCase):
    def test_diseno_nuevo_solo_en_movil(self):
        # Corrección de Daniel (2026-12-19): en ordenador, la
        # interfaz anterior tal cual; el rediseño solo entra en móvil.
        self.assertIn("esMovilDiseno", HTML)
        self.assertIn('matchMedia("(max-width: 899px)")', HTML)
        self.assertIn("¿Adónde quieres ir?", HTML)  # héroe de escritorio
        self.assertIn("Planificar un trayecto", HTML)
        self.assertIn("<h3>Concesiones</h3>", HTML)
        # Sin aviso permanente de Zaragoza ciudad en el planificador.
        self.assertNotIn("dentro de Zaragoza ciudad no se puede viajar", HTML)


class FidelidadPrototipoTests(unittest.TestCase):
    """Daniel (2026-12-19): las pantallas móviles deben verse como
    el prototipo aprobado, no como un apaño de la interfaz anterior."""

    def test_cabecera_y_cuerpo_del_prototipo(self):
        for clase in ("cabecera-proto", "cuerpo-proto", "boton-proto",
                      "tarjeta-fav", "vivo-proto", "bus-proto",
                      "tarjeta-proto", "opciones-proto"):
            self.assertIn(clase, HTML)
        # Bloque oscuro redondeado y papel cálido del prototipo.
        self.assertIn("border-radius:0 0 28px 28px", HTML)
        self.assertIn("--papel:#fff8ef", HTML)
        self.assertIn("background:#ff4a2d", HTML)
        # Sin degradado ni franja en la cabecera móvil.
        self.assertIn("header::after { display:none; }", HTML)

    def test_pantallas_con_su_cabecera(self):
        # Etiquetas tras la auditoría web 2026-12-29: En vivo incluye
        # avisos y Zaragoza ciudad; Paradas y Viajar nombran lo que
        # contienen (ciudad/lugares y rutas/asistente).
        for texto in ("¿Qué parada buscas?", "En vivo y avisos",
                      "Cómo funciona el servicio", "¿Dónde quieres ir?",
                      "Viajar · rutas y asistente",
                      "Paradas, Zaragoza ciudad y lugares"):
            self.assertIn(texto, HTML)
        self.assertIn('data-vista', HTML)
        self.assertIn("tarjetaFavoritaProto", HTML)
        self.assertIn("cargarCuentasFavoritas", HTML)
        # Estrella SVG de línea, sin emojis.
        self.assertIn("#i-star", HTML)


class AuditoriaMovilTests(unittest.TestCase):
    """Fallos encontrados auditando el móvil como usuario (2026-12-19)."""

    def test_vistas_en_vivo_se_refrescan(self):
        self.assertIn("programarRefrescoVista", HTML)
        self.assertIn("timerVistaProto", HTML)

    def test_favoritas_todas_y_fuente_real(self):
        self.assertNotIn(".slice(0, 6).forEach", HTML)
        self.assertIn('" · en vivo"', HTML)

    def test_nav_raiz_no_apila_historial(self):
        self.assertIn("enRaiz", HTML)
        self.assertIn("/inicio", ROUTER)

    def test_sin_duplicados_planificador(self):
        self.assertIn("/^mejor opci/i", HTML)
        self.assertIn("transbordos_detalle", HTML)

    def test_shell_nace_con_vista(self):
        self.assertIn('data-vista="inicio"', HTML)


class MapaEnVivoCapturaTests(unittest.TestCase):
    """Captura de Daniel (2026-12-19 15:54): mapa T05 en móvil con
    «Sin conexión», botones vacíos, mapa beige sin calles y leyenda
    cortada con lenguaje de ordenador."""

    def test_no_afirma_sin_autobuses_si_no_pudo_comprobar(self):
        self.assertIn("No se ha podido comprobar", HTML)
        self.assertIn("Comprobando autobuses en vivo", HTML)
        self.assertIn("busesComprobados", HTML)
        self.assertIn("reintentar-buses", HTML)
        # Al fallar el refresco la lista se repinta con el mensaje
        # honesto y el margen supera el presupuesto del servidor.
        self.assertIn('if (estado.vista === "lista") renderContenido();', HTML)
        self.assertIn("}, 15000)", HTML)

    def test_iconos_del_mapa_sin_fuente_externa(self):
        for simbolo in ("#i-plus", "#i-minus", "#i-expand", "#i-target",
                        "#i-clock", "#i-zoom"):
            self.assertIn(simbolo, HTML)
        self.assertNotIn("fa-plus", HTML)
        self.assertNotIn("fa-minus", HTML)
        self.assertNotIn("fa-expand", HTML)

    def test_teselas_sin_carto_sin_clave(self):
        # Capturas de Daniel (2026-12-19 16:36): teselas blancas
        # con marca «API KEY REQUIRED» de CARTO, que sin clave
        # devuelve 200 con esa imagen y quedaba cacheada. CARTO
        # fuera del cliente y del servidor; fuente
        # tile.openstreetmap.org y ruta v3 para saltar la caché
        # anterior del móvil.
        self.assertNotIn("basemaps.cartocdn.com", HTML)
        self.assertNotIn("teselasReserva", HTML)
        app_py = (RAIZ / "app" / "__init__.py").read_text(encoding="utf-8")
        self.assertNotIn("basemaps.cartocdn.com", app_py)
        self.assertNotIn("tile.openstreetmap.fr", app_py)
        self.assertNotIn("Saragosse", HTML)
        self.assertIn("/teselas/v3/<int:z>/<int:x>/<int:y>.png", app_py)

    def test_teselas_desde_nuestro_servidor(self):
        # En el móvil de Daniel los servidores externos no cargaron:
        # las teselas salen de /teselas/ y el CSS externo no bloquea.
        self.assertIn('"/teselas/v3/{z}/{x}/{y}.png"', HTML)
        self.assertNotIn("tile.openstreetmap.org/{z}", HTML)
        self.assertIn('rel="preload" as="style"', HTML)
        app_py = (RAIZ / "app" / "__init__.py").read_text(encoding="utf-8")
        self.assertIn("/teselas/<int:z>/<int:x>/<int:y>.png", app_py)
        self.assertIn("tile.openstreetmap.org", app_py)

    def test_buses_con_endpoint_de_reserva(self):
        self.assertIn("/api/v2/vehiculos?concesion=", HTML)
        self.assertIn('cache: "no-store"', HTML)

    def test_leyenda_en_lenguaje_de_movil(self):
        # Mapa rehecho en móvil (2026-12-19 16:20): sin leyenda; la
        # hoja inferior dice el estado en una frase de viajero.
        self.assertIn("cabeceraHojaMapaHTML", HTML)
        self.assertIn('body[data-vista="lista"] .leyenda { display:none; }', HTML)


class MarcadorBusSinConexionTests(unittest.TestCase):
    """Captura de Daniel (2026-12-19 16:06): mapa con calles pero
    «Sin conexión» y ningún autobús, con el bus en el feed.

    Causa: crearMarcadorBus usaba ladoMarcador, definida solo
    dentro de dibujarParadas. Al llegar el primer autobús saltaba
    ReferenceError dentro del .then del refresco y el .catch lo
    convertía en error de conexión. Los endpoints respondían en
    0,3-0,5 s con 560 bytes: no era la red ni el servidor."""

    def test_lado_marcador_definido_en_crear_marcador_bus(self):
        inicio = HTML.index("function crearMarcadorBus")
        fin = HTML.index("function refrescarBuses", inicio)
        trozo = HTML[inicio:fin]
        self.assertIn("var ladoMarcador", trozo)
        self.assertLess(trozo.index("var ladoMarcador"),
                        trozo.index("iconSize: [ladoMarcador"))

    def test_error_de_pintado_no_es_sin_conexion(self):
        inicio = HTML.index("function refrescarBuses()")
        fin = HTML.index("function actualizarBuses", inicio)
        trozo = HTML[inicio:fin]
        # Manejador de error separado: lo que falle tras recibir la
        # respuesta no cae en el «sin conexión».
        self.assertIn("}, function (err) {", trozo)
        self.assertIn("try { actualizarBuses(lista || []); }", trozo)
        # Y si el marcador falla, el autobús sigue en la lista.
        self.assertIn("try { marcador = crearMarcadorBus(bus); }", HTML)


class EnVivoMapaPrototipoTests(unittest.TestCase):
    """Daniel (2026-12-19 16:11): la parada le gusta, pero En vivo y
    ver mapa parecían heredados de la versión antigua. En móvil
    esas pantallas siguen el prototipo; ordenador intacto."""

    def test_barras_del_mapa_fundidas_con_la_cabecera(self):
        self.assertIn('body[data-vista="lista"] #barra-estado {', HTML)
        self.assertIn('body[data-vista="lista"] #barra-herramientas {', HTML)
        self.assertIn("border-radius:0 0 28px 28px", HTML)
        # Selector de líneas como la tarjeta blanca del buscador.
        self.assertIn('body[data-vista="lista"] #selector-lineas {', HTML)
        self.assertIn('body[data-vista="lista"] #panel-lineas {', HTML)
        # Sin el código técnico de la concesión en móvil.
        self.assertIn('esVistaMovil() ? "" : esc(estado.concesion)', HTML)
        self.assertIn("Centrar en los autobuses", HTML)
        self.assertNotIn("Centrar en los buses", HTML)

    def test_lista_del_mapa_con_tarjetas_del_prototipo(self):
        self.assertIn("tarjetaBusProtoHTML", HTML)
        self.assertIn("movilLista", HTML)
        self.assertIn('cabeceraHojaMapaHTML("Autobuses ahora mismo", buses.length)', HTML)
        self.assertIn('"1 autobús en vivo"', HTML)
        # Estado en palabras con el criterio ±2 min, sin signos.
        self.assertIn("retrasoTextoSalida(b.retraso_segundos)", HTML)
        # La tarjeta técnica antigua queda solo en ordenador.
        self.assertIn('class="tarjeta-bus', HTML)

    def test_en_vivo_boton_coral_y_vacio_en_tarjeta(self):
        self.assertIn('class="boton-proto" type="button" data-accion="ir-mapa-vivo"', HTML)
        self.assertIn("Sin autobuses en vivo ahora mismo", HTML)
        self.assertIn("No se ha podido comprobar", HTML)

    def test_iconos_svg_sin_fontawesome_en_el_mapa(self):
        self.assertIn("#i-nav", HTML)
        self.assertNotIn("fa-location-arrow", HTML)


class DatosPrototipoTests(unittest.TestCase):
    """Daniel (2026-12-19 16:13): Datos debe ser como la pantalla 5
    del prototipo y mostrar lo mismo más o menos, con cifras
    reales: copias del estudio T05-01 del 17 y 18 de diciembre
    (158 pasos, en hora ±2 min). Nada de la cifra de ejemplo."""

    def test_presentacion_pantalla_5(self):
        for clase in ("stat-proto", "barra-puntualidad", "leyenda-datos",
                      "titulo-datos"):
            self.assertIn(clase, HTML)
        self.assertIn("Fraga – Zaragoza", HTML)
        self.assertIn("Puntualidad registrada", HTML)
        self.assertIn("Donde más tiempo se pierde", HTML)
        self.assertIn("Entre Pina de Ebro y Osera de Ebro", HTML)

    def test_cifras_reales_rotuladas(self):
        # Las cifras salen del endpoint de puntualidad, con su
        # periodo y su muestra; nada fijo de un día concreto (las
        # del 17 y 18 de diciembre quedaron caducadas en pantalla).
        self.assertIn("/api/v2/datos/puntualidad-autobus", HTML)
        self.assertIn("pintarPuntualidadDatos", HTML)
        self.assertIn("pasos registrados (", HTML)
        self.assertNotIn("datos en recogida", HTML)
        self.assertNotIn("158 pasos registrados", HTML)
        self.assertNotIn("29,7 %", HTML)
        # La cifra de ejemplo del prototipo no se finge como real.
        self.assertNotIn("86 %", HTML)
        self.assertNotIn("Últimos 7 días", HTML)


class MapaRehechoMovilTests(unittest.TestCase):
    """Daniel (2026-12-19 16:20): el menú del mapa parecía heredado
    con el estilo cambiado. Estructura nueva en móvil: mapa
    protagonista, marca y selector flotantes, controles circulares
    y hoja inferior; fuera barras y leyenda heredadas."""

    def test_estructura_nueva_sin_barras(self):
        self.assertIn('body[data-vista="lista"] #barra-estado { display:none; }', HTML)
        self.assertIn('body[data-vista="lista"] #mapa {', HTML)
        self.assertIn("position:relative; width:100%; height:100%", HTML)
        self.assertIn('body[data-vista="lista"] #contenido {', HTML)
        self.assertIn("border-radius:28px 28px 0 0", HTML)
        self.assertIn("hoja-asa", HTML)
        self.assertIn("hoja-estado", HTML)

    def test_controles_flotantes_sobrios(self):
        self.assertIn('body[data-vista="lista"] #btn-centrar {', HTML)
        self.assertIn("border-radius:50%", HTML)
        self.assertIn('boton.setAttribute("aria-label", textoCentrar)', HTML)
        self.assertIn('body[data-vista="lista"] #selector-lineas {', HTML)

    def test_estado_honesto_en_la_hoja(self):
        self.assertIn("No se ha podido comprobar dónde van los autobuses", HTML)
        self.assertIn("Comprobando autobuses en vivo", HTML)
        # Sin contador heredado en móvil.
        self.assertNotIn("' en vivo</span>'", HTML)


class MapaMovilVisibleTests(unittest.TestCase):
    """Captura de Daniel (2026-12-19 16:25): en /mapa/T05 no se veía
    el mapa y «Dejar de seguir» y el botón − tapaban la hoja."""

    def test_no_encuadrar_con_mapa_oculto(self):
        self.assertIn("zonaMapa.clientWidth < 50", HTML)
        self.assertIn("actualizarLayoutMapa();\n      if (renderizar !== false) renderContenido();\n      centrarEnBuses();", HTML)
        self.assertIn("function refrescarTamanoMapa()", HTML)
        self.assertIn("capaTeselas.redraw()", HTML)

    def test_controles_sin_solapar_la_hoja(self):
        self.assertIn("--hoja-mapa:min(38dvh, 340px)", HTML)
        self.assertIn("var(--hoja-mapa) + var(--alto-nav) + 12px", HTML)
        self.assertIn("var(--hoja-mapa) + var(--alto-nav) + 132px", HTML)
        self.assertNotIn("min(42dvh, 380px)", HTML)


class ParadaAutobusRehechosTests(unittest.TestCase):
    """Daniel (2026-12-19 16:30): parada y detalle de autobús se
    notaban heredados con el estilo cambiado. En móvil, DOM nuevo
    del prototipo (pantallas 2 y 3); ordenador con su DOM."""

    def test_parada_dom_proto_solo_movil(self):
        for clase in ("salida-proto", "chips-proto", "chip-proto",
                      "acciones-proto", "accion-proto", "fecha-proto",
                      "demanda-proto", "estado-proto",
                      "salidas-cabecera-proto", "volver-proto"):
            self.assertIn(clase, HTML)
        self.assertIn("Próximos autobuses", HTML)
        self.assertIn("En tiempo real", HTML)
        self.assertIn("Aún sin posición en vivo", HTML)
        self.assertIn("movilParada", HTML)
        self.assertIn("movilSalidas", HTML)
        # Ordenador conserva su estructura y encabezado.
        self.assertIn('class="salida boton"', HTML)
        self.assertIn("Salidas · ", HTML)
        self.assertIn('"chips-lineas-parada"', HTML)

    def test_autobus_dom_proto_solo_movil(self):
        for clase in ("datos-bus-proto", "dato-proto",
                      "recorrido-proto", "paradaRecorridoProtoHTML",
                      "acciones-bus-proto", "nota-ocupacion-proto",
                      "pill-hora"):
            self.assertIn(clase, HTML)
        self.assertIn("Seguir en el mapa", HTML)
        self.assertIn(">ESTIMADO</span>", HTML)
        self.assertIn(">SIN REGISTRO</span>", HTML)
        self.assertIn("puede decir que va vacío aunque lleve gente", HTML)
        self.assertIn("movilDetalle", HTML)
        # Ordenador conserva la ficha de siempre.
        self.assertIn('class="ficha-detalle"', HTML)
        self.assertIn("Detalle del autobús", HTML)

    def test_iconos_svg_sin_fontawesome_en_lo_nuevo(self):
        for icono in ("i-arrow-left", "i-bell", "i-gauge", "i-users"):
            self.assertIn(icono, HTML)
        # Mapa dentro de la tarjeta de la ficha, no tira pegada.
        self.assertIn(".mapa-ficha-proto #mapa", HTML)
        self.assertIn("height:232px", HTML)


class MapaIntegradoEnFichaTests(unittest.TestCase):
    """Capturas de Daniel (2026-12-19 16:36-16:37): la ficha del
    autobús le gusta, pero el mapa salía pegado debajo de las
    tarjetas, mal integrado. En móvil el mapa vive dentro de una
    tarjeta del prototipo («Dónde va ahora» en el autobús,
    «Dónde está esta parada» en la parada), con las acciones
    Seguir/Centrar dentro de la misma tarjeta, y fuera de ella
    no se pinta tira alguna."""

    def test_tarjeta_mapa_en_detalle_y_parada(self):
        self.assertIn("mapa-ficha-proto", HTML)
        self.assertIn("Dónde va ahora", HTML)
        self.assertIn("Dónde está esta parada", HTML)
        self.assertIn("hueco-mapa-ficha", HTML)
        self.assertIn("colocarMapaEnFicha", HTML)
        self.assertIn("devolverMapaASitio", HTML)

    def test_sin_tira_de_mapa_fuera_de_la_tarjeta(self):
        self.assertIn(
            'body[data-vista="detalle"] main.mapa-pequeno > #mapa '
            '{ display:none; }', HTML)
        self.assertIn(".mapa-ficha-proto #mapa", HTML)


class RevisionBugsVisual20261219Tests(unittest.TestCase):
    """Capturas Intermodal 16:50: tarjeta estrangulada y muro de líneas."""

    def test_tarjeta_salida_no_se_estrangula(self):
        self.assertIn(
            ".salida-proto-fila { display:grid; "
            "grid-template-columns:minmax(0,1fr) auto;", HTML)
        self.assertIn(".salida-proto .info { grid-column:1 / -1;", HTML)
        self.assertIn("font-size:clamp(20px,6vw,26px)", HTML)

    def test_lineas_parada_plegables_y_salidas_primero(self):
        self.assertIn('class="lineas-parada-proto"', HTML)
        self.assertIn("Pasan ' + numLineasParada", HTML)
        self.assertIn(
            'body[data-vista="parada"] .cuerpo-proto > #salidas-parada '
            "{ order:1; }", HTML)

    def test_salidas_limitadas_con_ver_mas(self):
        self.assertIn("indiceSalida > 30", HTML)
        self.assertIn("ver-mas-salidas", HTML)

    def test_demanda_solo_donde_toca_reservar(self):
        self.assertIn("nombresTramo.some", HTML)
        self.assertIn("tramo.paradas_cortas", HTML)


class SegundaPasada20261219Tests(unittest.TestCase):
    """Segunda búsqueda completa de bugs (19:00) + descargo."""

    def test_descargo_visible_y_discreto(self):
        self.assertIn("pieDescargoHTML", HTML)
        self.assertIn("proyecto independiente y no oficial", HTML)
        self.assertIn("No nos hacemos responsables", HTML)
        self.assertIn("anadirPieDescargo();", HTML)

    def test_guardas_asincronas_linea_y_bus(self):
        self.assertIn("rutaLineaPedida", HTML)
        self.assertIn("sigueEsteViaje", HTML)
        self.assertIn("claveCarga", HTML)
        self.assertIn("estado.busSeleccionado = null;", HTML)

    def test_sin_fontawesome_en_vistas(self):
        fuera = [l for l in HTML.splitlines()
                 if "fa-solid" in l and ".fa-solid" not in l]
        self.assertEqual(fuera, [])

    def test_teclado_buscador_y_hoja_arrastrable(self):
        self.assertIn("ArrowDown", HTML)
        self.assertIn("hojaArrastrable", HTML)
