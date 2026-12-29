"""Caché en memoria con TTL y stale-while-revalidate (2026-12-29).

En la instancia gratuita de Render la CPU es muy limitada y varias
respuestas (avisos, puntualidad) cuestan descargas, parseos o
lecturas de Redis en cada petición aunque el dato apenas cambia en
un minuto. Esta caché sirve:

- fresco (< ``ttl``): sin recalcular;
- obsoleto pero dentro de ``max_obsoleto``: se sirve al instante lo
  último bueno y se refresca en un hilo en segundo plano
  (single-flight por clave: un solo refresco aunque lleguen muchas
  peticiones a la vez);
- sin copia (o demasiado vieja): se calcula en la petición, también
  single-flight, para que una ráfaga en frío no lance N descargas
  idénticas compitiendo por la misma CPU.

Si el refresco en segundo plano falla, se conserva la copia buena
hasta ``max_obsoleto``; nunca se sustituye un dato bueno por un
error. Los valores deben tratarse como inmutables (payloads JSON o
bytes ya serializados): se devuelve el mismo objeto a todos.
"""
from __future__ import annotations

import threading
import time


class CacheSWR:
    def __init__(self, ttl_segundos, max_obsoleto_segundos,
                 max_entradas=128):
        self.ttl = float(ttl_segundos)
        self.max_obsoleto = float(max_obsoleto_segundos)
        self.max_entradas = int(max_entradas)
        self._bloqueo = threading.Lock()
        # clave -> (monotonic, valor)
        self._entradas = {}
        # clave -> Lock de cálculo en frío / refresco en curso
        self._en_curso = {}

    def obtener(self, clave, construir, cachear=None):
        """Valor para ``clave``, calculándolo con ``construir()``.

        ``cachear(valor)`` opcional: si devuelve False el valor se
        devuelve pero no se guarda (p. ej. un 503 transitorio no
        debe quedarse pegado en la caché).
        """
        ahora = time.monotonic()
        with self._bloqueo:
            entrada = self._entradas.get(clave)
            if entrada is not None:
                edad = ahora - entrada[0]
                if edad < self.ttl:
                    return entrada[1]
                if edad < self.max_obsoleto:
                    self._lanzar_refresco(clave, construir, cachear)
                    return entrada[1]
            candado = self._en_curso.setdefault(
                clave, threading.Lock())
        # En frío (o copia caducada del todo): un solo hilo calcula
        # y los demás esperan ese resultado en vez de repetirlo.
        with candado:
            ahora = time.monotonic()
            with self._bloqueo:
                entrada = self._entradas.get(clave)
                if entrada is not None \
                        and ahora - entrada[0] < self.max_obsoleto:
                    # Otro hilo ya lo dejó calculado (o refrescado)
                    # mientras esperábamos el candado.
                    if ahora - entrada[0] >= self.ttl:
                        self._lanzar_refresco(
                            clave, construir, cachear)
                    return entrada[1]
            valor = construir()
            if cachear is None or cachear(valor):
                self._guardar(clave, valor)
            return valor

    def obtener_esperando(self, clave, construir, espera_max_segundos,
                          respaldo, cachear=None):
        """Como obtener(), pero en frío no bloquea sin límite.

        Si hay copia (fresca u obsoleta dentro de max_obsoleto) se
        sirve como siempre. Sin copia, el cálculo va en segundo
        plano (single-flight) y se espera como mucho
        ``espera_max_segundos``: si llega, se sirve; si no, se
        devuelve ``respaldo`` SIN cachearlo (el cálculo sigue detrás
        y la siguiente petición ya encuentra la copia buena). Es
        para endpoints cuyo cálculo en frío puede tardar decenas de
        segundos en la CPU gratuita (avisos: dos feeds externos) y
        ocupaba el único hilo de gunicorn hasta que el worker moría
        por timeout (2026-12-29). El respaldo debe declarar
        honestamente que aún no se ha podido comprobar.
        """
        ahora = time.monotonic()
        with self._bloqueo:
            entrada = self._entradas.get(clave)
            if entrada is not None:
                edad = ahora - entrada[0]
                if edad < self.ttl:
                    return entrada[1]
                if edad < self.max_obsoleto:
                    self._lanzar_refresco(clave, construir, cachear)
                    return entrada[1]
            self._lanzar_refresco(clave, construir, cachear)
        limite = time.monotonic() + max(0.0, float(espera_max_segundos))
        while True:
            with self._bloqueo:
                entrada = self._entradas.get(clave)
                if entrada is not None:
                    return entrada[1]
            restante = limite - time.monotonic()
            if restante <= 0:
                return respaldo
            time.sleep(min(restante, 0.05))

    def _guardar(self, clave, valor):
        with self._bloqueo:
            if len(self._entradas) >= self.max_entradas \
                    and clave not in self._entradas:
                # Poda simple: fuera la entrada más vieja.
                vieja = min(self._entradas,
                            key=lambda k: self._entradas[k][0])
                self._entradas.pop(vieja, None)
            self._entradas[clave] = (time.monotonic(), valor)

    def _lanzar_refresco(self, clave, construir, cachear):
        """Refresco en segundo plano; llamar con ``_bloqueo`` tomado
        solo para reservar el candado, el trabajo va en otro hilo."""
        candado = self._en_curso.setdefault(clave, threading.Lock())
        if not candado.acquire(blocking=False):
            return  # ya hay un refresco/cálculo en curso

        def _refrescar():
            try:
                valor = construir()
                if cachear is None or cachear(valor):
                    self._guardar(clave, valor)
            except Exception:
                # Se conserva la copia buena hasta max_obsoleto.
                pass
            finally:
                candado.release()

        threading.Thread(
            target=_refrescar, daemon=True,
            name="cache-swr").start()

    def invalidar(self, clave=None):
        with self._bloqueo:
            if clave is None:
                self._entradas.clear()
            else:
                self._entradas.pop(clave, None)
