"""Caché y descarga acotada de teselas OSM para web y araMobi.

El mapa pide de golpe todas las teselas visibles. La versión anterior
guardaba las descargas en un diccionario FIFO y dejaba que cualquier
número de hilos de Flask esperase una conexión del pool de requests:
con Render lento, las teselas nuevas quedaban detrás de descargas ya
caducadas y el mapa salía con manchas grises durante decenas de
segundos.

Aquí el trabajo está acotado de verdad:

* LRU por número de teselas y por bytes (las populares de Zaragoza no
  salen expulsadas por una excursión puntual a otro zoom).
* Single-flight por tesela con espera máxima: quien llega tarde no se
  queda colgado indefinidamente detrás de otro hilo.
* Como mucho seis descargas simultáneas contra OSM; el resto espera
  un plazo corto y recibe un error claro para reintentar, en vez de
  ocupar hilos de gunicorn sin límite.
* Caché negativa breve: una tesela que falla no vuelve a golpear OSM
  en cada repintado del mapa.
* Un solo reintento, y solo ante error de conexión rápido. Un timeout
  de lectura no se repite: duplicarlo era lo que convertía 6 s de
  espera en 12 s o más.
* Límite duro total por descarga en hilo aparte: el timeout de
  requests no acota un cuelgue en DNS (visto en producción el
  2027-01-02, una tesela retenía su candado más de cinco minutos y
  todas las demás recibían 503). Al vencer, se abandona el hilo, se
  rota la sesión para no envenenar el pool y la tesela entra en
  caché negativa breve para reintentar después.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict

import requests
from requests.adapters import HTTPAdapter


class TeselaNoDisponible(Exception):
    """La tesela no se pudo servir ahora; reintentar tras el plazo."""

    def __init__(self, reintentar_en=15, ocupado=False):
        super().__init__("Tesela no disponible")
        self.reintentar_en = max(1, int(reintentar_en))
        self.ocupado = ocupado


def tesela_en_blanco(datos):
    """PNG con la paleta toda blanca (o casi): tesela vacía.

    Las teselas OSM son PNG con paleta (color type 3): si todos los
    colores de la paleta son blancos, la imagen es un rectángulo
    blanco aunque sea un PNG válido. No se sirve ni se cachea, o el
    blanco quedaba guardado en el móvil.
    """
    try:
        i = 8
        while i + 8 <= len(datos):
            longitud = int.from_bytes(datos[i:i + 4], "big")
            tipo = datos[i + 4:i + 8]
            if tipo == b"PLTE":
                paleta = datos[i + 8:i + 8 + longitud]
                if not paleta:
                    return True
                return all(
                    paleta[j] >= 248 and paleta[j + 1] >= 248
                    and paleta[j + 2] >= 248
                    for j in range(0, len(paleta) - 2, 3))
            if tipo in (b"IDAT", b"IEND"):
                return False
            i += 12 + longitud
    except Exception:
        return False
    return False


def _sesion_osm():
    sesion = requests.Session()
    # pool_block=True: si las ocho conexiones están ocupadas, la
    # novena espera con el timeout de conexión en vez de encolarse
    # sin límite dentro de urllib3.
    sesion.mount("https://", HTTPAdapter(
        pool_connections=1, pool_maxsize=8, max_retries=0,
        pool_block=True))
    return sesion


class CacheTeselas:
    def __init__(self, descargar=None, max_teselas=1800,
                 max_bytes=32 * 1024 * 1024, ttl_fallo=25.0,
                 max_simultaneas=6, espera_candado=5.0,
                 espera_descarga=2.0, limite_descarga=8.0,
                 max_abandonadas=12, reloj=time.monotonic):
        self._descargar = descargar or self._descargar_osm
        self._sesion = None if descargar is not None else _sesion_osm()
        self.max_teselas = max_teselas
        self.max_bytes = max_bytes
        self.ttl_fallo = ttl_fallo
        self.espera_candado = espera_candado
        self.espera_descarga = espera_descarga
        self.limite_descarga = limite_descarga
        self.max_abandonadas = max_abandonadas
        self._abandonadas = 0
        self._reloj = reloj
        self._cache = OrderedDict()
        self._bytes = 0
        self._fallos = {}
        self._candados = {}
        self._bloqueo = threading.Lock()
        self._semaforo = threading.BoundedSemaphore(max_simultaneas)

    # -- descarga ---------------------------------------------------
    def _descargar_osm(self, z, x, y):
        url = "https://tile.openstreetmap.org/%d/%d/%d.png" % (z, x, y)
        cabeceras = {
            "User-Agent": "MapaTPA/2.0 "
                          "(+https://mapa-tpa-v2.onrender.com)",
            "Referer": "https://mapa-tpa-v2.onrender.com/",
        }
        inicio = self._reloj()
        sesion = self._sesion
        for intento in range(2):
            try:
                respuesta = sesion.get(
                    url, timeout=(2, 5), headers=cabeceras)
            except requests.ConnectionError:
                # Reintento solo si conectar falló enseguida; si ya
                # hemos consumido el presupuesto, no se duplica.
                if intento == 0 and self._reloj() - inicio < 1.5:
                    continue
                raise
            if respuesta.status_code != 200:
                return None
            datos = respuesta.content
            if not datos or len(datos) > 1024 * 1024:
                return None
            if datos[:8] != b"\x89PNG\r\n\x1a\n":
                return None
            if tesela_en_blanco(datos):
                return None
            return datos
        return None

    def _descargar_con_limite(self, z, x, y):
        with self._bloqueo:
            if self._abandonadas >= self.max_abandonadas:
                raise TeselaNoDisponible(5, ocupado=True)
        caja = {}

        def _trabajo():
            try:
                caja["datos"] = self._descargar(z, x, y)
            except Exception:
                caja["datos"] = None
            finally:
                with self._bloqueo:
                    caja["terminada"] = True
                    if caja.get("contada"):
                        self._abandonadas -= 1

        hilo = threading.Thread(target=_trabajo, daemon=True,
                                name="tesela-descarga")
        hilo.start()
        hilo.join(timeout=self.limite_descarga)
        if hilo.is_alive():
            with self._bloqueo:
                if not caja.get("terminada"):
                    caja["contada"] = True
                    self._abandonadas += 1
                if self._sesion is not None:
                    # La sesión abandonada puede tener el pool
                    # ocupado por el cuelgue DNS: las siguientes
                    # descargas usan una sesión nueva.
                    self._sesion = _sesion_osm()
            return None
        return caja.get("datos")

    # -- caché ------------------------------------------------------
    def _leer_cache(self, clave):
        with self._bloqueo:
            datos = self._cache.get(clave)
            if datos is not None:
                self._cache.move_to_end(clave)
            return datos

    def _guardar(self, clave, datos):
        with self._bloqueo:
            anterior = self._cache.pop(clave, None)
            if anterior is not None:
                self._bytes -= len(anterior)
            self._cache[clave] = datos
            self._bytes += len(datos)
            self._fallos.pop(clave, None)
            while (len(self._cache) > self.max_teselas
                   or self._bytes > self.max_bytes):
                _, expulsada = self._cache.popitem(last=False)
                self._bytes -= len(expulsada)

    def _fallo_reciente(self, clave):
        ahora = self._reloj()
        with self._bloqueo:
            fallo = self._fallos.get(clave)
            if fallo is None:
                return None
            restante = self.ttl_fallo - (ahora - fallo)
            if restante <= 0:
                self._fallos.pop(clave, None)
                return None
            return restante

    def _marcar_fallo(self, clave):
        ahora = self._reloj()
        with self._bloqueo:
            self._fallos[clave] = ahora
            # Poda ocasional para que un paseo largo por el mapa no
            # deje miles de fallos caducados en memoria.
            if len(self._fallos) > 512:
                caducados = [k for k, t in self._fallos.items()
                             if ahora - t >= self.ttl_fallo]
                for k in caducados:
                    self._fallos.pop(k, None)

    def obtener(self, z, x, y):
        clave = (z, x, y)
        datos = self._leer_cache(clave)
        if datos is not None:
            return datos
        restante = self._fallo_reciente(clave)
        if restante is not None:
            raise TeselaNoDisponible(restante)

        with self._bloqueo:
            candado = self._candados.setdefault(clave, threading.Lock())
        if not candado.acquire(timeout=self.espera_candado):
            # Otro hilo lleva demasiado con esta tesela: mejor un
            # error rápido (la app pinta la tesela padre y reintenta)
            # que otro hilo de gunicorn colgado.
            raise TeselaNoDisponible(5, ocupado=True)
        try:
            datos = self._leer_cache(clave)
            if datos is not None:
                return datos
            restante = self._fallo_reciente(clave)
            if restante is not None:
                raise TeselaNoDisponible(restante)
            if not self._semaforo.acquire(timeout=self.espera_descarga):
                raise TeselaNoDisponible(3, ocupado=True)
            try:
                datos = self._descargar_con_limite(z, x, y)
            except TeselaNoDisponible:
                raise
            except Exception:
                datos = None
            finally:
                self._semaforo.release()
            if not datos:
                self._marcar_fallo(clave)
                raise TeselaNoDisponible(self.ttl_fallo)
            self._guardar(clave, datos)
            return datos
        finally:
            candado.release()

    def estadisticas(self):
        with self._bloqueo:
            return {
                "teselas": len(self._cache),
                "bytes": self._bytes,
                "fallos": len(self._fallos),
            }
