"""Web: Zaragoza ciudad/avisos/lugares/asistente en Inicio (2026-12-29).

La web no usaba los endpoints que ya servían a araMobi; el bloque
debe seguir integrado en Inicio, sin tarifas ni posición compartida.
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


if __name__ == "__main__":
    unittest.main()
