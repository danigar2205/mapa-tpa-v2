"""Teselas sin manchas grises ni hilos colgados (2027-01-02).

Daniel probó araMobi en un Galaxy M12: lag y tramos del mapa que no
cargaban, quedando una mancha gris. En producción una tesela sin
caché tardó más de 25 s en responder (la raíz tardaba 0,7 s): las
descargas se encolaban sin límite en el pool de requests y las
teselas visibles esperaban detrás de las ya caducadas.
"""
import threading
import time
from pathlib import Path

import pytest

from app.teselas import CacheTeselas, TeselaNoDisponible, tesela_en_blanco

RAIZ = Path(__file__).resolve().parent.parent
HTML = (RAIZ / "templates" / "index.html").read_text(encoding="utf-8")
APP_PY = (RAIZ / "app" / "__init__.py").read_text(encoding="utf-8")
_MAPA_KT_PATH = (Path.home() / "workspace" / "aramobi" / "app" /
                 "src" / "main" / "java" / "es" / "aramobi" / "app" /
                 "MapaView.kt")
MAPA_KT = (_MAPA_KT_PATH.read_text(encoding="utf-8")
           if _MAPA_KT_PATH.exists() else "")

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 100


def test_lru_por_bytes_expulsa_la_menos_usada():
    cache = CacheTeselas(descargar=lambda z, x, y: PNG,
                         max_teselas=100, max_bytes=len(PNG) * 2)
    cache.obtener(13, 1, 1)
    cache.obtener(13, 2, 2)
    cache.obtener(13, 1, 1)          # la 1 pasa a ser la reciente
    cache.obtener(13, 3, 3)          # debe salir la 2, no la 1
    assert cache.estadisticas()["teselas"] == 2
    llamadas = []
    cache._descargar = lambda z, x, y: llamadas.append((x, y)) or PNG
    cache.obtener(13, 1, 1)
    assert llamadas == []            # seguía en caché
    cache.obtener(13, 2, 2)
    assert llamadas == [(2, 2)]      # expulsada: se descarga otra vez


def test_fallo_no_golpea_osm_en_cada_repintado():
    llamadas = []

    def descargar(z, x, y):
        llamadas.append((z, x, y))
        return None

    cache = CacheTeselas(descargar=descargar, ttl_fallo=25)
    for _ in range(5):
        with pytest.raises(TeselaNoDisponible):
            cache.obtener(13, 10, 10)
    assert llamadas == [(13, 10, 10)]


def test_single_flight_una_descarga_para_todos():
    llamadas = []
    empezada = threading.Event()
    soltar = threading.Event()

    def descargar(z, x, y):
        llamadas.append((z, x, y))
        empezada.set()
        soltar.wait(5)
        return PNG

    cache = CacheTeselas(descargar=descargar)
    resultados = []
    hilos = [threading.Thread(
        target=lambda: resultados.append(cache.obtener(13, 5, 5)))
        for _ in range(6)]
    for h in hilos:
        h.start()
    assert empezada.wait(5)
    time.sleep(0.2)
    soltar.set()
    for h in hilos:
        h.join(5)
    assert llamadas == [(13, 5, 5)]
    assert resultados == [PNG] * 6


def test_descargas_simultaneas_acotadas_y_error_rapido():
    soltar = threading.Event()

    def descargar(z, x, y):
        soltar.wait(5)
        return PNG

    cache = CacheTeselas(descargar=descargar, max_simultaneas=2,
                         espera_descarga=0.2)
    hilos = [threading.Thread(target=cache.obtener, args=(13, i, i),
                              daemon=True)
             for i in range(2)]
    for h in hilos:
        h.start()
    time.sleep(0.2)
    inicio = time.monotonic()
    with pytest.raises(TeselaNoDisponible) as e:
        cache.obtener(13, 99, 99)
    assert e.value.ocupado
    assert time.monotonic() - inicio < 2
    soltar.set()
    for h in hilos:
        h.join(5)


def test_png_en_blanco_sigue_sin_servirse():
    # PLTE con un solo color blanco.
    blanco = (b"\x89PNG\r\n\x1a\n"
              b"\x00\x00\x00\x03PLTE\xff\xff\xff\x00\x00\x00\x00"
              b"\x00\x00\x00\x00IEND\x00\x00\x00\x00")
    assert tesela_en_blanco(blanco)
    assert not tesela_en_blanco(PNG)


def test_web_no_satura_el_proxy_de_teselas():
    assert "keepBuffer: 4" not in HTML
    assert HTML.count("keepBuffer: 1") == 2
    assert "updateWhenIdle: true" in HTML
    assert "updateWhenZooming: false" in HTML


def test_ruta_teselas_con_etag_y_retry_after():
    assert "CacheTeselas" in APP_PY
    assert 'respuesta.headers["ETag"]' in APP_PY
    assert 'respuesta.headers["Retry-After"]' in APP_PY
    assert "stale-while-revalidate=86400" in APP_PY


def test_app_usa_v4_y_cola_con_prioridad():
    if not MAPA_KT:
        pytest.skip("fuente de araMobi no presente en este entorno")
    # v3 + caché en disco sin caducidad podía conservar teselas
    # grises/blancas para siempre; v4 y directorio nuevo las saltan.
    assert "/teselas/v4/${t.z}/${t.x}/${t.y}.png" in MAPA_KT
    assert 'File(context.cacheDir, "teselas-v4")' in MAPA_KT
    assert "PriorityBlockingQueue" in MAPA_KT
    assert "RGB_565" in MAPA_KT


def test_descarga_colgada_en_dns_no_retiene_el_candado():
    # Producción 2027-01-02: el timeout de requests no acota DNS y
    # una tesela retenía su candado más de cinco minutos; el resto
    # recibía 503. Con límite duro, falla en el plazo y la siguiente
    # tesela puede descargar.
    soltar = threading.Event()

    def descargar(z, x, y):
        if x == 1:
            soltar.wait(10)
            return PNG
        return PNG

    cache = CacheTeselas(descargar=descargar, limite_descarga=0.3,
                         ttl_fallo=0.1)
    inicio = time.monotonic()
    with pytest.raises(TeselaNoDisponible):
        cache.obtener(13, 1, 1)
    assert time.monotonic() - inicio < 2
    assert cache.obtener(13, 2, 2) == PNG
    soltar.set()
