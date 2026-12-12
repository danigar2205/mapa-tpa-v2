"""Auditoría Mapa TPA v2 (2026-12-12): pasada frontend.

Aserciones sobre templates/index.html (como tests/test_fase5.py) de
que la interfaz consume los contratos backend ya implementados:
enlace de salida con concesión+fecha+expedición, estado del
servicio, vista de expedición, planificador, buzón, mapa, parada,
favoritos, enlaces e Inicio. Sin tocar Avanza.
"""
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
        self.assertIn('fetch("/api/v2/buzon/estado")', self.html)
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
                      "Ahora no hay autobuses en vivo",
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

    # D11: ficha de parada.
    def test_d11_parada_zoom_localidad_chips_favorito(self):
        self.assertIn("Math.max(mapa.getZoom(), 16)", self.html)
        self.assertIn("marcador-parada.seleccionada { width: 22px", self.html)
        self.assertIn("body.sin-barras #barra-herramientas { display: flex; }",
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
                      "Este detalle de ruta no se puede compartir",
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
        self.assertIn('aria-controls="chips-lineas"', self.html)
        self.assertIn('id="contador-lineas"', self.html)
        self.assertIn('id="chips-lineas" role="group" '
                      'aria-label="Filtros de línea" hidden', self.html)
        # Estado inicial plegado y reinicio al cambiar de concesión.
        self.assertIn("chipsLineasAbierto: false", self.html)
        self.assertIn("estado.chipsLineasAbierto = false;", self.html)
        # Panel acotado con desplazamiento interno (escritorio y móvil).
        self.assertIn("max-height: min(38vh, 320px)", self.html)
        self.assertIn("#chips-lineas { max-height: 42vh; }", self.html)
        self.assertIn("#chips-lineas[hidden] { display: none; }", self.html)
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
        # Columnas fijas y columna derecha de 118px: insignia y
        # cuenta atrás alineadas entre tarjetas (petición de Daniel).
        self.assertIn(
            "grid-template-columns: 50px 54px minmax(0, 1fr) 118px",
            self.html)
        self.assertIn(
            ".salida .salida-derecha .fuente { margin-left: 0; "
            "width: 112px; justify-content: center; }", self.html)
        self.assertIn('class="salida-derecha"', self.html)
        self.assertIn('class="en-min"', self.html)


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
        self.assertIn("html += demandaParadaHTML([], p);", self.html)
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
