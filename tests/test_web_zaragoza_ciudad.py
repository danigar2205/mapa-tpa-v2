"""Web: Zaragoza ciudad/avisos/lugares/asistente integrados (2026-12-29).

La web no usaba los endpoints que ya servían a araMobi. Auditoría
como usuario nuevo en móvil (2026-12-29): el panel vive donde se
busca cada cosa (Inicio, Paradas, En vivo, Viajar), sin sección
rara en la navegación, sin tarifas ni posición compartida, con
estados honestos y datos reales.
"""
import pathlib
import unittest

HTML = (pathlib.Path(__file__).resolve().parent.parent
        / "templates" / "index.html").read_text(encoding="utf-8")


class WebZaragozaCiudadTests(unittest.TestCase):
    def test_bloque_en_inicio_con_sus_endpoints(self):
        self.assertIn("htmlZaragozaWeb()", HTML)
        for ruta in ("/api/v2/avisos", "/api/v2/urbanos",
                     "/api/v2/urbanos/linea/", "/api/v2/urbanos/poste/",
                     "/api/v2/tranvia", "/api/v2/bizi",
                     "/api/v2/lugares?q=", "/api/v2/cerca-de?",
                     "/api/v2/asistente"):
            self.assertIn(ruta, HTML)

    def test_minutos_no_quedan_viejos_en_cache(self):
        # TTL en zgzFetch y guarda de pestaña: una respuesta lenta de
        # Tranvía no puede pisar Bizi ni dejar esperas caducadas.
        self.assertIn("function zgzFetch(url, ttlSeg)", HTML)
        self.assertIn("Date.now() - guardado.t < ttl", HTML)
        self.assertIn("token !== zgzToken", HTML)

    def test_filtro_sin_acentos_y_filas_informativas(self):
        self.assertIn("function zgzNorm", HTML)
        self.assertIn("zgzNorm(p.nombre)", HTML)
        self.assertIn('var etiqueta = attrs ? "button" : "div";', HTML)
        self.assertIn("function zgzRecorte", HTML)

    def test_sin_tarifas_ni_posicion_compartida_en_el_bloque(self):
        bloque = HTML[HTML.index("function htmlZaragozaWeb"):
                      HTML.index("function renderInicioContenido")]
        self.assertNotIn("tarifa", bloque.lower())
        self.assertNotIn("compart", bloque.lower())
        self.assertIn("Ayuntamiento", bloque)

    def test_panel_integrado_en_cada_vista_sin_seccion_rara(self):
        # Paradas: urbanos/tranvía/Bizi/lugares donde se buscan paradas.
        paradas = HTML[HTML.index("function renderParadasContenido"):
                       HTML.index("function renderEnVivoContenido")]
        self.assertIn('"Paradas de Zaragoza ciudad y lugares"', paradas)
        self.assertIn('["urbanos", "tranvia", "bizi", "lugares"]', paradas)
        self.assertIn("iniciarZaragozaWeb();", paradas)
        # En vivo: avisos y ciudad ahora, con etiqueta honesta.
        en_vivo = HTML[HTML.index("function renderEnVivoContenido"):
                       HTML.index("function formatoPorcentajeDatos")]
        self.assertIn("En vivo y avisos", en_vivo)
        self.assertIn('["avisos", "urbanos", "tranvia", "bizi"]', en_vivo)
        # Viajar: asistente abierto, sin chip que descubrir.
        viajar = HTML[HTML.index("function renderPlanificadorContenido"):
                      HTML.index("function buscarLugaresPlanificador")]
        self.assertIn('["asistente"]', viajar)
        self.assertIn('iniciarZaragozaWeb("asistente")', viajar)
        # Navegación inferior como araMobi: Inicio·Paradas·En vivo·Viajar·Más.
        for etiqueta in ("Inicio", "Paradas", "En vivo", "Viajar", "Más"):
            self.assertIn(">" + etiqueta + "</button>", HTML)

    def test_inicio_buscador_antes_que_panel_y_sin_favoritos_vacios(self):
        inicio = HTML[HTML.index("function renderInicioContenido"):
                      HTML.index("function pintarConcesionesInicio")]
        self.assertLess(inicio.index("Busca una parada, una estación o un pueblo"),
                        inicio.index("htmlZaragozaWeb()"))
        self.assertLess(inicio.index('id="buses-ahora"'),
                        inicio.index("htmlZaragozaWeb()"))
        # Usuario nuevo: nada de sección «Tus paradas» vacía.
        self.assertNotIn("Aún no tienes paradas favoritas. Guárdalas", inicio)
        self.assertIn("Guarda tus paradas como favoritas desde su ficha", inicio)

    def test_etiquetas_descriptivas_y_estado_accesible(self):
        for etiqueta in ("Avisos de servicio", "Autobús urbano",
                         "Tranvía L1", "Lugar o dirección",
                         "Preguntar al asistente"):
            self.assertIn(etiqueta, HTML)
        self.assertIn('aria-pressed="false"', HTML)
        self.assertIn('b.setAttribute("aria-pressed"', HTML)
        # La instrucción inicial nombra las opciones presentes, no
        # una lista fija incompleta.
        self.assertNotIn("Toca Avisos, Urbanos, Tranvía o Bizi", HTML)
        self.assertIn("Elige qué quieres ver:", HTML)

    def test_estados_honestos_con_reintento_y_actualizar(self):
        # Avisos: el mensaje honesto del servidor manda; una lista
        # vacía con una fuente caída no se vende como «sin avisos».
        self.assertIn("d.mensaje", HTML)
        self.assertNotIn("Sin avisos vigentes en las fuentes comprobadas", HTML)
        # Errores con salida y minutos actualizables sin salir.
        self.assertIn("data-zgz-reintentar", HTML)
        self.assertIn("Actualizar ahora", HTML)
        self.assertIn("delete zgzCache[url]", HTML)
        # Mensaje del servidor cuando la fuente no da dato.
        self.assertIn("d.mensaje);", HTML)
        # Bizi sin dato pinta «?» y la no operativa se dice.
        self.assertIn("No operativa ahora", HTML)
        self.assertIn("v == null ? '?'", HTML)
        # Parada urbana sin minutos: fila informativa, no botón trampa.
        self.assertIn("p.con_tiempos === false", HTML)
        self.assertIn("Sin minutos en esta parada", HTML)

    def test_lugares_desde_buscador_y_en_viajar(self):
        # Buscador de paradas: salida a lugar con el mismo texto.
        self.assertIn("function abrirLugaresConTexto", HTML)
        self.assertIn("data-buscar-lugar", HTML)
        self.assertIn("Ver transporte cerca de", HTML)
        # Cerca-de: modos en palabras, vuelta a la lista y fuentes
        # que no se pudieron comprobar.
        self.assertIn("zgzEtiquetaModoCerca", HTML)
        self.assertIn("Parada urbana de Zaragoza", HTML)
        self.assertIn("data-zgz-otros-lugares", HTML)
        self.assertIn("fuentes_sin_dato", HTML)
        self.assertIn("d.parcial", HTML)
        # Viajar: origen/destino como lugar fijado por lat/lon.
        self.assertIn("function buscarLugaresPlanificador", HTML)
        self.assertIn("function fijarPuntoPlanificador", HTML)
        self.assertIn("es_punto_geo: true", HTML)

    def test_asistente_con_ejemplos_conversacion_y_boton_ocupado(self):
        self.assertIn("data-zgz-ejemplo", HTML)
        self.assertIn("¿A qué hora sale el próximo autobús a Fraga?", HTML)
        self.assertIn("mensajes.push({ role: \"user\"", HTML)
        self.assertIn("mensajes.push({ role: \"assistant\"", HTML)
        self.assertIn("boton.disabled = true", HTML)
        # Enter en el asistente (dentro del formulario de Viajar) no
        # debe disparar también la búsqueda de rutas.
        self.assertIn('if (e.key === "Enter") { e.preventDefault(); enviar(); }',
                      HTML)


if __name__ == "__main__":
    unittest.main()


class BiziCercanaYMapaTests(unittest.TestCase):
    """Bizi intuitivo (Daniel, 2026-12-29): estación más cercana
    según ubicación y mapa de disponibilidad, no solo lista."""

    def test_bizi_ubicacion_mapa_y_modos(self):
        self.assertIn("Encuentra tu Bizi", HTML)
        self.assertIn("Usar mi ubicación", HTML)
        self.assertIn("navigator.geolocation.getCurrentPosition", HTML)
        self.assertIn("Tu estación para coger bici", HTML)
        self.assertIn("Mapa de disponibilidad", HTML)
        self.assertIn("zgz-bizi-mapa", HTML)
        self.assertIn("Coger una bici", HTML)
        self.assertIn("Dejar la bici", HTML)
        self.assertIn("Cerca de ti", HTML)
        self.assertIn("bizi-pin", HTML)


class PlanificadorGeoTodosMediosTests(unittest.TestCase):
    """Capturas 2026-12-29: dirección como punto exacto, Zaragoza
    antes que pueblos homónimos y alternativas de todos los medios."""

    def test_selector_orden_y_punto_exacto(self):
        bloque = HTML[HTML.index("function autocompletarParada"):
                      HTML.index("function usarMiUbicacionComoOrigen")]
        self.assertLess(bloque.index("data-plan-lugares"),
                        bloque.index("data-plan-ciudad"))
        self.assertLess(bloque.index("data-plan-ciudad"),
                        bloque.index("data-plan-paradas"))
        self.assertIn("Usar este punto", bloque)
        self.assertIn("data-ciudad-i", bloque)
        self.assertNotIn("parada más cercana", bloque)
        self.assertNotIn("square", bloque)

    def test_mi_ubicacion_y_cuerpo_geo(self):
        bloque = HTML[HTML.index("function usarMiUbicacionComoOrigen"):
                      HTML.index("// desdeEnlace:")]
        self.assertIn('name: "Mi ubicación"', bloque)
        self.assertNotIn("radio_m=400", bloque)
        self.assertIn("max_a_pie_m: 800", HTML)
        self.assertIn("nombre: p.name", HTML)

    def test_alternativas_todos_los_medios(self):
        for texto in ("Otras formas de ir", "A pie", "Bizi",
                      "Bus urbano y tranvía",
                      "Paradas cercanas a cada extremo",
                      "alternativasPlanHTML()"):
            self.assertIn(texto, HTML)

    def test_alternativas_urbanas_se_declaran_antes_de_usarse(self):
        inicio = HTML.index("function alternativasPlanHTML")
        uso = HTML.index(
            "if (!rutasDirectas.length && !rutasUrbanas.length", inicio)
        directa = HTML.index("var rutasDirectas =", inicio)
        urbanas = HTML.index("var rutasUrbanas =", inicio)
        self.assertLess(directa, uso)
        self.assertLess(urbanas, uso)



class AtribucionRutasPeatonalesTests(unittest.TestCase):
    def test_interfaz_prepara_atribucion_openstreetmap_y_fossgis(self):
        # El backend solo adjunta estos campos cuando ha obtenido la
        # ruta peatonal por OSM; la tarjeta debe mostrar la atribución
        # y un enlace para corregir datos erróneos.
        self.assertIn("ruta.atribucion_peatonal", HTML)
        self.assertIn("ruta.atribucion_peatonal_url", HTML)
        self.assertIn("OpenStreetMap contributors", HTML)
        self.assertIn("Motor de rutas peatonales FOSSGIS", HTML)
        self.assertIn("Corregir el mapa", HTML)
        self.assertIn("noopener noreferrer", HTML)
