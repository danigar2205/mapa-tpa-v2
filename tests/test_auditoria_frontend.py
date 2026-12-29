"""Auditoría Mapa TPA v2 (2026-12-12): pasada frontend.

Aserciones sobre templates/index.html (como tests/test_fase5.py) de
que la interfaz consume los contratos backend ya implementados:
enlace de salida con concesión+fecha+expedición, estado del
servicio, vista de expedición, planificador, buzón, mapa, parada,
favoritos, enlaces e Inicio.
"""
import re
import unittest

from app import app


def _shell(client, ruta="/"):
    return client.get(ruta).get_data(as_text=True)


class AuditoriaFrontendTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        self.html = _shell(self.client)

    # A1: salidas enlazan con su concesión, fecha y expedición.
    def test_a1_salida_usa_enlace_linea_y_query(self):
        self.assertIn("s.enlace_linea", self.html)
        self.assertIn("data-enlace-salida", self.html)
        self.assertIn('MapaTPARouter.navegar(enlaceSalida)', self.html)
        self.assertIn('queryLinea.get("fecha")', self.html)
        self.assertIn('queryLinea.get("expedicion")', self.html)
        self.assertIn("estado.lineaExpedicion = expedicionParam", self.html)
        self.assertIn("function urlLinea(", self.html)
        self.assertIn("&expedicion=", self.html)

    # A2/A3 + B8: estado del servicio y vista de expedición.
    def test_a2_estado_servicio_y_proxima_salida(self):
        for campo in ("estado_servicio", "proxima_salida",
                      "motivo_sin_salidas", "dias_circulacion",
                      "terminado_hoy", "proxima_fecha_servicio"):
            self.assertIn(campo, self.html)
        self.assertIn("El servicio de hoy ya ha terminado", self.html)
        self.assertIn("Salidas · ", self.html)
        self.assertIn("fechaLarga(fecha)", self.html)

    def test_b8_vista_expedicion_clara(self):
        for texto in ("expedicion_mostrada", "En curso · salió a las",
                      "Próxima expedición · sale a las",
                      "Única expedición del día",
                      "Expediciones del día en este sentido",
                      "data-expedicion", "Esta expedición circula:",
                      "No para en esta expedición",
                      "Sin hora publicada", "motivo_sin_hora",
                      "hora_paso", "ya_paso",
                      "a_demanda_en_expedicion",
                      "Las paradas no son las mismas en los dos sentidos"):
            self.assertIn(texto, self.html)
        # Nunca un guion mudo como hora.
        self.assertNotIn('esc(p.hora_proxima || "—")', self.html)
        self.assertNotIn('"<span class=\\"hora\\">—</span>"', self.html)

    def test_b8_fecha_invalida_y_vigencia_caducada(self):
        self.assertIn("function fechaValidaISO(", self.html)
        self.assertIn("Escribe una fecha completa", self.html)
        self.assertIn("vigencia_caducada", self.html)
        self.assertIn("caducaron el", self.html)
        self.assertIn("La línea ", self.html)
        self.assertIn("no existe en la ", self.html)

    def test_sin_jerga_visible(self):
        self.assertIn("function sinJerga(", self.html)
        # GTFS solo aparece en el filtro que lo elimina y en un
        # comentario interno, nunca en un texto visible.
        visibles = [l for l in self.html.splitlines()
                    if "GTFS" in l and "replace" not in l
                    and not l.strip().startswith("//")]
        self.assertEqual(visibles, [])

    # C7/C14: planificador.
    def test_c_planificador_mejor_alternativas_transbordos(self):
        for texto in ("es_mejor", "motivo_mejor", "MEJOR OPCIÓN",
                      "mejor_opcion_indice", "criterio_mejor_opcion",
                      "lineas_alternativas", "también ",
                      "transbordos_detalle", "Transbordo corto",
                      "espera_total_min", "tiene_transbordo_corto",
                      "paradas_detalle", "sin hora publicada",
                      "espera_previa_min", "aviso_transbordo_previo",
                      "fecha_salida", "marcarPlanObsoleto",
                      "Resultados de la búsqueda anterior",
                      "scrollIntoView", "cont.scrollTop = 0"):
            self.assertIn(texto, self.html)
        # Sin selector de hora (decisión de Daniel).
        self.assertNotIn('id="campo-hora"', self.html)
        self.assertNotIn('type="time" id=', self.html)

    # D9: buzón.
    def test_d9_buzon_sin_proveedor_sin_formulario(self):
        self.assertIn('fetchConTimeout("/api/v2/buzon/estado"', self.html)
        self.assertIn("El buzón no está disponible ahora mismo", self.html)
        self.assertNotIn("proveedor de correo configurado", self.html)
        # El aviso va antes de pintar el formulario.
        self.assertLess(self.html.index("El buzón no está disponible ahora mismo"),
                        self.html.index('id="form-buzon"'))

    # D10: mapa.
    def test_d10_mapa_gestos_zoom_chips_leyenda(self):
        for texto in ("scrollWheelZoom: true", "touchZoom: true",
                      "dragging: true",
                      "minZoom: 7", "maxBounds",
                      "Todas las líneas", "destino-chip",
                      "new Set([r.short_name])",
                      "todos los puntos son iguales",
                      "dibujarRecorridosMapa", "estado.formasMapa",
                      "btnCentrar.hidden", "markerZoomAnimation: false"):
            self.assertIn(texto, self.html)
        # Zoom normal (Daniel, 2026-12-12): ni rueda con Ctrl ni
        # arrastre táctil desactivado.
        self.assertNotIn("scrollWheelZoom: false", self.html)
        self.assertNotIn("evento.ctrlKey", self.html)
        self.assertNotIn("mapa.dragging.disable()", self.html)
        # Puntos de parada neutros e iguales (decisión de Daniel).
        self.assertIn("border: 3px solid #475569", self.html)

    def test_marcador_parada_gana_la_mas_cercana_al_toque(self):
        # Mapa de trenes a zoom bajo: las zonas táctiles de 44 px de
        # las estaciones de Zaragoza se solapan y Leaflet entrega el
        # toque al marcador de encima, no al punto pulsado (Daniel,
        # 2026-12-29). Debe abrirse la estación más cercana al toque.
        self.assertIn("function paradaTocada(evento, paradaPulsada)",
                      self.html)
        self.assertIn("seleccionarParada(paradaTocada(evento, p))",
                      self.html)
        self.assertIn("mapa.latLngToContainerPoint(evento.latlng)",
                      self.html)

    # D11: ficha de parada.
    def test_d11_parada_zoom_localidad_chips_favorito(self):
        self.assertIn("Math.max(mapa.getZoom(), 16)", self.html)
        self.assertIn("marcador-parada.seleccionada { width: 22px", self.html)
        self.assertIn("body.sin-barras #barra-herramientas {",
                      self.html)
        self.assertIn("concLinea", self.html)
        self.assertIn("Marcar favorito no recarga las salidas", self.html)

    # D12: favoritos.
    def test_d12_favoritos_deshacer_y_fecha(self):
        for texto in ("quitarFavoritoConDeshacer", "toast-deshacer",
                      "Deshacer", "etiquetaFecha(px.fecha)",
                      "d.proxima_salida"):
            self.assertIn(texto, self.html)

    # D13: enlaces y títulos.
    def test_d13_enlaces_y_titulos(self):
        for texto in ("Esta dirección no existe", "Ir a Inicio",
                      "Esta concesión no existe", "concesionNoExiste",
                      "está en preparación",
                      "No se ha podido recuperar este trayecto.",
                      "function tituloVista(", "document.title",
                      "estado.catalogoReal"):
            self.assertIn(texto, self.html)
        # Sin el fallback viejo de 5 concesiones sin T04.
        self.assertNotIn('["T01", "T05", "T12", "T13", "T14"]', self.html)
        self.assertIn("CONCESIONES_REVISADAS.map", self.html)
        # Atrás desde parada conserva la búsqueda de Inicio.
        self.assertIn("se conserva la búsqueda hecha", self.html)

    # D15/D16: demanda e Inicio.
    def test_d15_d16_demanda_e_inicio(self):
        self.assertIn("hay que reservar", self.html)
        self.assertIn("Revisa la ortografía", self.html)
        self.assertIn("nombre del pueblo", self.html)
        self.assertIn("Quitar filtro y ver todo", self.html)
        self.assertIn("En preparación · aún sin horarios oficiales revisados",
                      self.html)
        self.assertNotIn(".concesion.bloqueada { opacity:", self.html)
        self.assertIn("@media (max-width: 899px)", self.html)
        self.assertIn(".hero-inicio { padding: 14px", self.html)
        # «Directo» no promete que no para: se dice sin transbordo y
        # el detalle muestra las paradas.
        self.assertIn("Sin transbordo", self.html)


class SelectorLineasPlegableTests(unittest.TestCase):
    """Captura de Daniel (2026-12-12): en la T01 los chips de línea
    envuelven ocupando toda la pantalla y no se ve el mapa. El
    selector viene plegado por defecto, con fila compacta y panel
    de altura acotada; al elegir una línea se aísla y se pliega."""

    def setUp(self):
        self.client = app.test_client()
        self.html = _shell(self.client, "/mapa/T01")

    def test_panel_plegado_por_defecto_y_mapa_primero(self):
        # Shell: panel oculto y botón sin expandir, fila compacta con
        # la selección y contador «Líneas (N)».
        self.assertIn('id="selector-lineas"', self.html)
        self.assertIn('id="linea-seleccionada">Todas las líneas<', self.html)
        self.assertIn('id="btn-lineas"', self.html)
        self.assertIn('aria-expanded="false"', self.html)
        self.assertIn('aria-controls="panel-lineas"', self.html)
        self.assertIn('id="contador-lineas"', self.html)
        self.assertIn('id="panel-lineas" hidden', self.html)
        self.assertIn('id="chips-lineas" role="group" '
                      'aria-label="Filtros de línea"', self.html)
        self.assertIn('id="filtro-lineas"', self.html)
        # Estado inicial plegado y reinicio al cambiar de concesión.
        self.assertIn("chipsLineasAbierto: false", self.html)
        self.assertIn("estado.chipsLineasAbierto = false;", self.html)
        # Panel acotado con desplazamiento interno (escritorio y móvil).
        self.assertIn("max-height: min(38vh, 320px)", self.html)
        self.assertIn("#chips-lineas { max-height: 42vh; }", self.html)
        self.assertIn("#panel-lineas {", self.html)
        self.assertIn("position: absolute;", self.html)
        # En vistas sin barras se oculta el selector entero.
        self.assertIn("body.sin-barras #barra-herramientas #selector-lineas",
                      self.html)

    def test_elegir_linea_aisla_y_pliega(self):
        # Desplegar/plegar con el botón y aria-expanded al día.
        self.assertIn('$("btn-lineas").addEventListener("click"', self.html)
        self.assertIn("estado.chipsLineasAbierto = !estado.chipsLineasAbierto;",
                      self.html)
        self.assertIn('btn.setAttribute("aria-expanded"', self.html)
        self.assertIn("panel.hidden = !estado.chipsLineasAbierto", self.html)
        # Elegir chip aísla (como antes) y pliega el panel; «Todas»
        # restaura y también pliega. Chips con destino y demanda.
        self.assertIn("new Set([r.short_name])", self.html)
        self.assertGreaterEqual(
            self.html.count("estado.chipsLineasAbierto = false;"), 3)
        self.assertIn("destino-chip", self.html)
        self.assertIn("etiqueta-demanda", self.html)
        # La fila compacta refleja la línea aislada o «Todas».
        self.assertIn("function actualizarSelectorLineas()", self.html)
        self.assertIn('"Todas las líneas"', self.html)
        self.assertIn('contador.textContent = rutas.length', self.html)

    def test_zoom_rueda_botones_y_gestos(self):
        # Rueda sin Ctrl, pellizcar y arrastrar con un dedo: mapa
        # normal de Leaflet, sin interceptores de gestos.
        self.assertIn("scrollWheelZoom: true", self.html)
        self.assertIn("touchZoom: true", self.html)
        self.assertIn("dragging: true", self.html)
        self.assertNotIn("scrollWheelZoom.disable", self.html)
        self.assertNotIn("mapa.dragging.disable()", self.html)
        # Botones +/− llaman al único mapa activo (concesión y
        # parada/detalle comparten instancia; línea no lleva mapa).
        self.assertIn('$("btn-zoom-mas").addEventListener("click", '
                      'function () { if (mapa) mapa.zoomIn(); });', self.html)
        self.assertIn('$("btn-zoom-menos").addEventListener("click", '
                      'function () { if (mapa) mapa.zoomOut(); });', self.html)
        self.assertEqual(self.html.count('L.map("mapa"'), 1)
        # Los botones van en la barra, antes del selector de líneas
        # (el panel plegable no puede taparlos) y la barra va sobre
        # el mapa en el orden de pintado.
        self.assertLess(self.html.index('id="btn-zoom-mas"'),
                        self.html.index('id="selector-lineas"'))
        self.assertLess(self.html.index('id="btn-zoom-menos"'),
                        self.html.index('id="selector-lineas"'))
        self.assertIn("#barra-herramientas {\n      flex: 0 0 auto; "
                      "display: flex; align-items: center; gap: 8px;\n"
                      "      position: relative; z-index: 2;", self.html)
        # En parada/detalle (sin-barras) el zoom sigue visible: no
        # está en la lista de botones ocultos.
        ocultos = [l for l in self.html.splitlines()
                   if "body.sin-barras #barra-herramientas #" in l]
        self.assertFalse(any("btn-zoom" in l for l in ocultos))


class TarjetaSalidaSinSolapeTests(unittest.TestCase):
    """Captura de Daniel 2026-12-12 22:54: la insignia «Horario
    oficial» tapaba la pastilla «a demanda · hay que reservar»
    (08:54 T01-65 → Sabiñánigo). La pastilla va ahora en su propia
    línea bajo el destino, sin desbordar la columna flexible."""

    def setUp(self):
        self.client = app.test_client()
        self.html = _shell(self.client)

    def test_destino_en_columna_y_pastilla_propia_linea(self):
        self.assertIn(
            ".salida .destino { display: flex; flex-direction: column; "
            "align-items: flex-start; gap: 3px;", self.html)
        self.assertIn(
            ".salida .destino .etiqueta-demanda { margin-left: 0; "
            "max-width: 100%; white-space: normal; }", self.html)
        self.assertIn(".salida .destino-nombre {", self.html)
        # Estructura: nombre y pastilla son hijos separados del destino.
        self.assertIn(
            '\'<span class="destino"><span class="destino-nombre">→ \'',
            self.html)
        self.assertIn(
            '\'<span class="etiqueta-demanda">a demanda · hay que '
            'reservar</span>\'', self.html)

    def test_plantilla_fija_insignia_y_cuenta_atras(self):
        # Columnas fijas y columna derecha de 150px: insignia y
        # cuenta atrás alineadas entre tarjetas (petición de Daniel).
        self.assertIn(
            "grid-template-columns: 50px 54px minmax(0, 1fr) 150px",
            self.html)
        self.assertIn(
            ".salida .salida-derecha .fuente { margin-left: 0; "
            "width: 112px; justify-content: center; }", self.html)
        self.assertIn('class="salida-derecha"', self.html)
        self.assertIn('class="en-min"', self.html)

    def test_salida_tiempo_real_cuenta_atras_principal_y_desviacion_en_palabras(self):
        # Captura de Daniel (2026-12-16): «−6 min» sobre «en 3 min»
        # no se entendía. La cuenta atrás manda (grande, antes que
        # la desviación) y la desviación va en palabras, sin signo.
        self.assertIn("function retrasoTextoSalida(retrasoSegundos)", self.html)
        self.assertIn('"lleva " + formatoMinutos(min) + " de retraso"', self.html)
        self.assertIn('"va " + formatoMinutos(min) + " adelantado"', self.html)
        self.assertIn('return "va en hora";', self.html)
        # Criterio de Daniel (2026-12-19): en hora hasta ±2 min,
        # también en el menú de paradas al tocar el autobús.
        self.assertIn("Math.abs(retrasoSegundos) <= 120", self.html)
        self.assertIn("Math.abs(dif) <= 2", self.html)
        self.assertNotIn("retrasoCorto(s.retraso_segundos", self.html)
        # En la tarjeta de ordenador la cuenta atrás va antes que
        # la desviación; en móvil la tarjeta proto la pone grande
        # a la derecha (salida-proto, 2026-12-19).
        inicio_tarjeta = self.html.index('class="salida boton" type="button" data-linea-salida')
        self.assertLess(
            self.html.index('\'<span class="en-min">\'', inicio_tarjeta),
            self.html.index("retrasoTextoSalida(s.retraso_segundos)",
                            inicio_tarjeta))
        self.assertIn('class="salida-proto', self.html)
        self.assertIn(
            ".salida .en-min { font-size: 18px; font-weight: 800;",
            self.html)


if __name__ == "__main__":
    unittest.main()


class AuditoriaQuinceConcesionesTests(unittest.TestCase):
    """Caza de errores tras publicar T06-T11/T15 (2026-12-12 noche).

    Regresiones de superficie: leyenda de zoom, shell de mapa,
    demanda parcial/exclusiva visible, teléfono sin salidas ese día,
    bloque de demanda del planificador y título de expedición.
    """

    def setUp(self):
        self.client = app.test_client()
        self.html = _shell(self.client)

    def test_leyenda_zoom_normal_sin_ctrl(self):
        # El zoom ya es rueda/botones/pellizcar: la leyenda no puede
        # seguir diciendo que hace falta Ctrl (mapa de concesión).
        self.assertNotIn("Rueda con Ctrl", self.html)
        self.assertIn("Rueda, botones +/− o pellizcar para acercar el mapa",
                      self.html)

    def test_shell_mapa_no_promete_t05_en_vivo(self):
        # Primera pintura de /mapa/T06, /mapa/T15 o /parada/T15/...
        for ruta in ("/mapa/T06", "/mapa/T15", "/parada/T15/x"):
            html = _shell(self.client, ruta)
            self.assertNotIn("Conectando con el mapa en vivo de la T05",
                             html, ruta)
            self.assertIn("Cargando paradas y líneas…", html, ruta)
        self.assertNotIn('aria-label="Mapa en vivo"', self.html)

    def test_demanda_parcial_visible_en_chips_y_buscador(self):
        self.assertIn("function etiquetaDemandaLineaHTML(", self.html)
        self.assertIn("paradas a demanda · hay que reservar", self.html)
        self.assertIn("etiquetaDemandaLineaHTML(rutaAislada, true)", self.html)
        self.assertIn("etiquetaDemandaLineaHTML(r, true)", self.html)
        # Buscador: línea parcial y parada solo a la demanda.
        self.assertIn("(l.paradas_a_demanda || []).length", self.html)
        self.assertIn("a_demanda_exclusiva: !!p.a_demanda_exclusiva",
                      self.html)
        self.assertIn("solo a la demanda · hay que reservar", self.html)
        # Chip de línea en parada exclusiva (Miraflores/Concud/Alera).
        self.assertIn("if (p && p.a_demanda_exclusiva) return true;",
                      self.html)

    def test_parada_sin_salidas_ensena_telefono_reserva(self):
        # Alera un lunes / Salcedillo: sin salidas, con teléfono y
        # nota (48 h en la T15) desde rutas y demanda_por_linea.
        self.assertIn("function demandaParadaHTML(salidas, parada)",
                      self.html)
        self.assertIn("var demandaHTML = demandaParadaHTML(salidas, p);",
                      self.html)
        self.assertIn("sin-salidas|", self.html)
        self.assertIn("parada.demanda_por_linea", self.html)
        # El detalle se fusiona aunque no haya grupo de concesiones.
        self.assertIn("var esGrupo = d.paradas_fisicas", self.html)
        self.assertNotIn("if (!d.paradas_fisicas || "
                         "d.paradas_fisicas.length < 2) return;", self.html)

    def test_linea_no_anuncia_reserva_si_no_para(self):
        # Monterde (T10-01) / Olba (T09-01 12:00): ni tramo ni
        # pastilla de demanda en una expedición que no para ahí, y
        # el título lleva el destino de la expedición mostrada.
        self.assertIn('pp.motivo_sin_hora !== "no_para_en_esta_expedicion"',
                      self.html)
        self.assertIn('p.motivo_sin_hora !== "no_para_en_esta_expedicion"',
                      self.html)
        self.assertIn("var destinoTitulo = (mostrada && mostrada.destino",
                      self.html)

    def test_planificador_demanda_solo_paradas_demanda(self):
        # Teruel→Zaragoza por Concud: el bloque lista solo Concud,
        # no las 37 paradas, y la pastilla no manda reservar a quien
        # viaja entre los extremos.
        self.assertIn(".filter(function (pd) { return pd.a_demanda; })",
                      self.html)
        self.assertNotIn("nombresDemanda = (tramo.paradas || [])",
                         self.html)
        self.assertIn("function textoDemandaPlan(", self.html)
        self.assertIn("paradas a demanda en el recorrido", self.html)
        self.assertIn("Solo hay que reservar para subir o bajar en "
                      "esas paradas.", self.html)

    def test_inicio_quince_sin_disponible_repetido(self):
        self.assertNotIn('c.disponible ? "Disponible"', self.html)
        self.assertIn('(enVivo ? "En vivo" : "")', self.html)
        self.assertIn("operador-concesion", self.html)
        # La bloqueada sigue etiquetada con candado si la hubiera.
        self.assertIn("En preparación · aún sin horarios oficiales "
                      "revisados", self.html)

    def test_mapa_linea_aislada_lleva_a_horarios(self):
        self.assertIn("function botonLineaAisladaHTML()", self.html)
        self.assertIn("Ver horarios de la ", self.html)
        self.assertIn("conectarBotonLineaAislada(cont);", self.html)

    def test_buzon_gracias_sirve_para_queja(self):
        self.assertIn("Mensaje enviado. Gracias por tu mensaje.",
                      self.html)
        self.assertNotIn("Gracias por tu sugerencia", self.html)


class AuditoriaFrontend20261213Tests(unittest.TestCase):
    """Caza de fallos frontend 2026-12-13: errores, localidad,
    favoritos, T05 programada/real, móvil y accesibilidad."""

    def setUp(self):
        self.client = app.test_client()
        self.html = _shell(self.client)

    def test_errores_no_se_disfrazan_de_sin_servicio(self):
        # Timeout en las cargas de usuario y error amable ante abortos.
        self.assertIn("function fetchConTimeout(", self.html)
        self.assertIn("abort|timed", self.html)
        # Parada: un 500 no es «sin servicio en esta fecha».
        self.assertIn("if (!res.ok) {", self.html)
        self.assertIn("Un error del servidor no es", self.html)
        # Línea: solo un 404 dice que no existe; un 500 reintenta.
        self.assertIn('res.status === 404', self.html)
        self.assertIn("No se pudo cargar la línea", self.html)
        # Catálogo: un 500 no marca catalogoReal ni deja «Cargando…».
        self.assertIn("No se pudo cargar el catálogo completo", self.html)
        self.assertIn('data-accion="reintentar-concesiones"', self.html)
        # Sin fetch crudo: todo pasa por el helper con timeout.
        crudos = [l for l in self.html.splitlines()
                  if re.search(r"\bfetch\(['\"]", l)]
        self.assertEqual(crudos, [])
        # Jerga «feed» fuera de los textos visibles.
        self.assertNotIn("Sin conexión con el feed", self.html)
        self.assertNotIn("ya no está en el feed", self.html)

    def test_buscador_truncado_agrupado_y_localidad(self):
        # La API capa a 50: pedir 100 era mentir; si llegan 50/10 se avisa.
        self.assertIn("&limite=50", self.html)
        self.assertNotIn("&limite=100", self.html)
        self.assertIn("Se muestran las 50 primeras paradas", self.html)
        self.assertIn("Se muestran las 10 primeras líneas", self.html)
        self.assertIn("localidades más en estos resultados", self.html)
        self.assertIn("en estos resultados", self.html)
        # Pueblos mezclados agrupados por localidad.
        self.assertIn("subtitulo-localidad", self.html)
        self.assertIn("localidadesVisibles.length > 1", self.html)
        # Botón claro de localidad en el buscador, solo con varias.
        self.assertIn("Todas las paradas de ", self.html)
        self.assertIn("data-todas-localidad", self.html)
        self.assertIn("localidades[loc] >= 2", self.html)

    def test_vista_localidad_compartible_y_atras(self):
        for texto in ("function renderLocalidadContenido(",
                      "function navegarLocalidad(",
                      "function urlLocalidad(",
                      '"/localidad/" + encodeURIComponent(nombre)',
                      "data-parada-localidad",
                      "puedeHaberMas",
                      "La lista puede estar incompleta",
                      "solo a la demanda · hay que reservar"):
            self.assertIn(texto, self.html)
        # En frío y con Atrás se resuelve en onNavegar.
        self.assertIn(r"/^\/localidad\/(.+)\/?$/", self.html)
        self.assertIn('vista === "localidad"', self.html)
        # Ficha de parada: botón solo si el pueblo tiene varias.
        self.assertIn('pintarBotonLocalidad($("boton-localidad-parada")',
                      self.html)
        self.assertIn("res.paradas.length < 2", self.html)
        # Planificador: elegir desde la lista completa.
        self.assertIn("data-todas-localidad-plan", self.html)
        self.assertIn("Elige una parada de ", self.html)
        self.assertIn("estado.planForm[elegir] = punto", self.html)

    def test_favoritos_telefono_y_zona_por_concesion(self):
        self.assertIn("function zonaProximaFavorita(stopId, concesion)",
                      self.html)
        self.assertIn("data-telefono-fav", self.html)
        self.assertIn("telefonoHref(telefono)", self.html)
        self.assertIn("px.telefono_reserva", self.html)
        self.assertIn("s.telefono_reserva", self.html)
        # Deshacer: foco al botón y caducidad sin repintar la vista.
        self.assertIn("toast.remove()", self.html)
        self.assertIn("btnDeshacer.focus", self.html)
        # Iconos con nombre en la etiqueta accesible.
        self.assertIn('de favoritos"', self.html)

    def test_t05_programada_real_prevista(self):
        for texto in ("function horasParadaDetalleHTML(",
                      "Programada ", "Pasó a las ", "Prevista ",
                      "previsión en tiempo real",
                      "sin registro de paso",
                      "hora_real_paso", "prevision_rt",
                      "retraso_segundos",
                      'fecha === fechaMadridISO()',
                      "dif-tarde", "dif-temprano", "(en hora)"):
            self.assertIn(texto, self.html)

    def test_movil_contraste_y_teclado(self):
        # Salida a 360 px: insignia/cuenta atrás a segunda fila.
        self.assertIn("@media (max-width: 520px)", self.html)
        self.assertIn(
            ".salida { grid-template-columns: 50px 54px minmax(0, 1fr); }",
            self.html)
        self.assertIn("#contenido { overflow-x: clip; }", self.html)
        # Inputs a 16 px en móvil: sin zoom automático de iOS.
        self.assertIn('.selector-fecha input[type="date"] { font-size: 16px; }',
                      self.html)
        # Contraste AA: coral puro no vale como texto sobre blanco.
        self.assertIn(".concesion .codigo { font-size: 17px; font-weight: 700; "
                      "color: var(--coral-oscuro);", self.html)
        self.assertIn("outline: 3px solid var(--coral-oscuro)", self.html)
        self.assertIn(".chip-linea.apagado { opacity: .72;", self.html)
        # Sin aria-live en toda la vista ni en la barra de estado:
        # los repintados periódicos se anunciarían enteros.
        self.assertNotIn('id="barra-estado" role="status"', self.html)
        self.assertNotIn('id="contenido" aria-live', self.html)
        # Sin FontAwesome: solo quedaban estrellas y hay sprite propio.
        self.assertNotIn("font-awesome", self.html)
        self.assertNotIn("fa-star", self.html)
        # Primarios móviles en coral oscuro AA (4,68:1), no coral puro.
        self.assertIn(".boton-proto, .hero-inicio .btn.primario, "
                      ".btn.primario,", self.html)
        # Foco preservado en repintados periódicos.
        self.assertIn("function claveFocoContenido(", self.html)
        self.assertIn("function enfocarCabecera(", self.html)
        # Scroll: Atrás restaura, avanzar empieza arriba.
        self.assertIn("scrollPorRuta", self.html)
        self.assertIn("programarScrollPendiente", self.html)
        # Fecha de parada compartible en la URL.
        self.assertIn('window.location.pathname + "?fecha="', self.html)

    def test_inicio_concesiones_antes_que_como_funciona(self):
        # Diseño sencillo (2026-12-19): favoritos y autobuses en vivo
        # primero; las concesiones quedan como filtro avanzado.
        inicio = self.html[self.html.index("function renderInicioContenido"):]
        self.assertLess(inicio.index("resumenFavoritos +"),
                        inicio.index('id="buses-ahora"'))
        self.assertLess(inicio.index('id="buses-ahora"'),
                        inicio.index('id="lista-concesiones"'))
        self.assertLess(inicio.index('id="lista-concesiones"'),
                        inicio.index("<h3>Paradas y estaciones cercanas</h3>"))
        self.assertLess(inicio.index("<h3>Paradas y estaciones cercanas</h3>"),
                        inicio.index('<div class="como-funciona">'))


    def test_visual_transbordo_nunca_object_object(self):
        self.assertIn("function nombreParadaValor(", self.html)
        self.assertIn("nombreParadaValor(td.parada_salida || td.parada)",
                      self.html)
        self.assertNotIn("esc(td.parada)", self.html)
        self.assertIn("llegas a las ", self.html)
        self.assertIn("sales a las ", self.html)

    def test_visual_chips_expedicion_origen_destino(self):
        self.assertIn("nombreCortoParada(", self.html)
        self.assertIn("nombreParadaValor(exp.origen)", self.html)

    def test_visual_hidden_gana_a_btn(self):
        self.assertIn("[hidden] { display: none !important; }", self.html)
        self.assertNotIn("Ahora no hay autobuses en vivo en esta concesión",
                         self.html)

    def test_visual_mapa_selector_y_colores(self):
        self.assertIn("wheelPxPerZoomLevel: 140", self.html)
        self.assertIn("zoomSnap: 0.5", self.html)
        self.assertIn("mapa.invalidateSize()", self.html)
        self.assertIn('id="filtro-lineas"', self.html)
        self.assertIn('esc(estado.concesion) + " · "', self.html)
        self.assertIn("PALETA_LINEAS", self.html)
        self.assertIn("colorLinea(linea, concLinea)", self.html)

    def test_visual_sin_servicio_y_demanda_una_vez(self):
        self.assertIn("botonProximoLinea", self.html)
        self.assertIn("Cuando circule, hay que reservar", self.html)
        self.assertIn("sinServicio ? [] : (sentido.tramos_a_demanda",
                      self.html)
        self.assertIn('id="cargando-chips-parada"', self.html)
        self.assertIn("actualizarVisibilidadParadas", self.html)

    def test_paradas_reaparecen_al_salir_de_vista_parada(self):
        # Daniel 2026-12-13: parada -> línea -> detalle del autobús
        # dejaba el mapa con un solo punto; solo volvían al retroceder
        # hasta la ruta de mapa. La restauración vive en el punto
        # común de navegación para toda vista que no sea la parada.
        on_navegar = self.html[self.html.index("function onNavegar("):]
        on_navegar = on_navegar[:on_navegar.index('if (vista === "inicio")')]
        self.assertIn('if (vista !== "parada")', on_navegar)
        self.assertIn("estado.paradaSeleccionada = null;", on_navegar)
        self.assertIn("actualizarVisibilidadParadas();", on_navegar)
        # Y al abrir el detalle del autobús sin pasar por el router.
        detalle = self.html[self.html.index("function mostrarDetalleBus("):]
        detalle = detalle[:detalle.index("function mostrarBusPorTrip(")]
        self.assertIn("actualizarVisibilidadParadas();", detalle)
        # Una carga de parada/línea/bus que resuelve tras volver
        # atrás no resucita la vista abandonada ni reoculta paradas.
        self.assertIn("rutaParadaPedida) return;", self.html)
        self.assertIn("rutaLineaPedida) return;", self.html)
        self.assertIn("sigueEsteViaje()) return;", self.html)

    def test_proximo_servicio_no_crea_entrada_de_historial(self):
        # Daniel 2026-12-13: mapa T05 -> parada sin servicio hoy ->
        # «Ver próximo servicio» (jueves 17) -> Atrás caía otra vez
        # en la misma parada con solo su marcador en el mapa, y
        # hacían falta varios Atrás para ver todas las paradas.
        # Cambiar la fecha dentro de la parada (botón de próximo
        # servicio y selector) usa replaceState: la URL sigue
        # compartible con ?fecha= y Atrás vuelve a la vista
        # anterior, donde onNavegar restaura todos los marcadores.
        self.assertNotIn(
            'window.history.pushState({ vista: "parada" }', self.html)
        self.assertEqual(
            self.html.count(
                "window.history.replaceState(window.history.state"),
            2)
        btn = self.html[self.html.index("stop-next-service-button"):]
        btn = btn[btn.index('addEventListener("click"'):]
        btn = btn[:btn.index("renderParadaContenido();")]
        self.assertIn("replaceState", btn)
        self.assertNotIn("pushState", btn)

    def test_visual_planificador_buzon_inicio(self):
        self.assertIn("YA SALIÓ", self.html)
        self.assertIn("data-saltar-fecha", self.html)
        # El botón de próxima fecha usa el campo estructurado del
        # servidor, no solo la fecha escrita en la sugerencia.
        self.assertIn("proxima_fecha_disponible: datos.proxima_fecha_disponible",
                      self.html)
        self.assertIn("motivo.proxima_fecha_disponible", self.html)
        self.assertIn("function textoConFechas(", self.html)
        self.assertIn("max-width: 760px", self.html)
        self.assertIn("max-width: 720px", self.html)
        self.assertIn("el correo solo se usa", self.html)
        self.assertIn("Paradas (' +", self.html)
        self.assertIn('class="actualizando"', self.html)
        self.assertIn("compartir-trayecto", self.html)
        self.assertIn("formDesdeParametrosTrayecto", self.html)


class IntegracionFinal20261213Tests(unittest.TestCase):
    """Integración final de la caza 2026-12-13: cabos entre frentes."""

    def setUp(self):
        self.client = app.test_client()
        self.html = _shell(self.client)

    def test_localidad_exacta_api_y_vista(self):
        d = self.client.get(
            "/api/v2/paradas",
            query_string={"localidad": "Sariñena"}).get_json()
        self.assertEqual(d["total"], len(d["paradas"]))
        self.assertFalse(d["hay_mas"])
        self.assertFalse(d["truncado"])
        ayuntamiento = next(
            p for p in d["paradas"]
            if p["name"] == "Sariñena. Ayuntamiento")
        self.assertEqual(sorted(ayuntamiento["concesiones"]),
                         ["T03", "T04"])
        self.assertIn("a_demanda", ayuntamiento)
        self.assertTrue(all(p["localidad"] == "Sariñena"
                            for p in d["paradas"]))
        # La vista usa el filtro exacto, no buscar por nombre.
        self.assertIn('"/api/v2/paradas?localidad="', self.html)
        # Ruta en el router y shell sin mapa (no nace como Inicio).
        router = self.client.get(
            "/static/js/router.js").get_data(as_text=True)
        self.assertIn('"localidad"', router)
        shell = _shell(self.client, "/localidad/Zuera")
        self.assertIn('<body class="sin-mapa">', shell)
        self.assertIn('<section id="contenido"></section>', shell)

    def test_favoritos_y_ficha_grupo(self):
        # Favoritos y ficha de parada piden salidas del grupo físico.
        self.assertIn('&grupo=1"', self.html)
        self.assertIn('esGrupo ? "&grupo=1"', self.html)

    def test_vigencia_linea_y_para_en_expedicion(self):
        self.assertIn("datos.servicio_hasta", self.html)
        self.assertIn("datos.vigencia_concesion", self.html)
        self.assertIn("Esta línea circula hasta ", self.html)
        self.assertIn('"para_en_expedicion"', self.html)
        d = self.client.get(
            "/api/v2/lineas/T10/T10-01/recorrido").get_json()
        self.assertEqual(d["servicio_hasta"], "2026-12-22")
        self.assertEqual(
            d["vigencia_concesion"]["hasta"], "2027-01-02")
