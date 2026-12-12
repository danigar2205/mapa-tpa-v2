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
        for texto in ("scrollWheelZoom: false", "evento.ctrlKey",
                      "minZoom: 7", "maxBounds",
                      "mapa.dragging.disable()",
                      "Todas las líneas", "destino-chip",
                      "new Set([r.short_name])",
                      "todos los puntos son iguales",
                      "Ahora no hay autobuses en vivo",
                      "dibujarRecorridosMapa", "estado.formasMapa",
                      "btnCentrar.hidden", "markerZoomAnimation: false"):
            self.assertIn(texto, self.html)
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


if __name__ == "__main__":
    unittest.main()
