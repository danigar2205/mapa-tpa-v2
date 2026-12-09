"""Modulo generado a partir de app.py (v1 + mapa en vivo).

La logica es la de la v1; solo cambia la organizacion en modulos.
"""
from __future__ import annotations

import base64
import fcntl
import gzip
import hashlib
import hmac
import html
import json
import math
import os
import re
import smtplib
import ssl
import threading
import time
import unicodedata
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed, wait, FIRST_COMPLETED
from datetime import datetime, timedelta
from email.message import EmailMessage
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import requests
from flask import Blueprint, current_app, jsonify, request, session as flask_session

try:
    import redis
except ImportError:  # pragma: no cover - Redis es opcional en local
    redis = None

from .. import config as config
from .. import state as state
from . import estado as avanza_estado


class AvanzaHTMLParser(HTMLParser):
    """Extrae selects y el nonce sin depender de expresiones HTML frágiles."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.selects = []
        self.select_actual = None
        self.option_actual = None
        self.nonce = None

    def handle_starttag(self, tag, attrs):
        atributos = {clave.lower(): (valor or "") for clave, valor in attrs}
        if tag.lower() == "input" and atributos.get("id") == "avz_bus_ajax_nonce":
            self.nonce = atributos.get("value") or self.nonce
        elif tag.lower() == "select":
            self.select_actual = {
                "id": atributos.get("id", ""),
                "name": atributos.get("name", ""),
                "aria-label": atributos.get("aria-label", ""),
                "options": [],
            }
            self.selects.append(self.select_actual)
        elif tag.lower() == "option" and self.select_actual is not None:
            self.option_actual = {
                "value": atributos.get("value", "").strip(),
                "texto": [],
            }

    def handle_data(self, data):
        if self.option_actual is not None:
            self.option_actual["texto"].append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "option" and self.option_actual is not None:
            self.option_actual["texto"] = re.sub(
                r"\s+", " ", "".join(self.option_actual["texto"])
            ).strip()
            if self.select_actual is not None:
                self.select_actual["options"].append(self.option_actual)
            self.option_actual = None
        elif tag.lower() == "select":
            self.select_actual = None

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)


def parsear_html_avanza(texto):
    parser = AvanzaHTMLParser()
    parser.feed(str(texto or ""))
    parser.close()
    return parser


def _opciones_de_lineas_avanza(html_pagina):
    parser = parsear_html_avanza(html_pagina)
    candidatos = [
        select for select in parser.selects
        if "linea" in (
            str(select.get("id", "")) + " " +
            str(select.get("name", "")) + " " +
            str(select.get("aria-label", ""))
        ).lower()
    ]
    if not candidatos:
        candidatos = [
            select for select in parser.selects
            if len(select.get("options", [])) >= 10
        ]
    if not candidatos:
        return []

    opciones = []
    vistos = set()
    for select in candidatos:
        for opcion in select.get("options", []):
            valor = str(opcion.get("value") or "").strip()
            clave = valor.lower()
            if (
                not valor
                or clave in vistos
                or valor in {"0", "-1"}
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,12}", valor)
            ):
                continue
            vistos.add(clave)
            opciones.append({
                "valor": valor,
                "nombre": opcion.get("texto") or valor,
            })
    return opciones


def _extraer_postes_de_recorrido(fragmento_html):
    parser = parsear_html_avanza("<select>" + str(fragmento_html or "") + "</select>")
    postes = {}
    for select in parser.selects:
        for opcion in select.get("options", []):
            valor = str(opcion.get("value") or "").strip()
            if not valor.isdigit():
                continue
            poste = int(valor)
            if poste <= 0:
                continue
            nombre = re.sub(r"^\d+\s*[-–]\s*", "", opcion.get("texto") or "").strip()
            if poste not in postes or (nombre and not postes[poste]):
                postes[poste] = nombre
    return postes


def _sesion_descubrimiento_avanza():
    """Sesión HTTP persistente e independiente para cada trabajador de recorridos."""
    sesion = getattr(state.AVANZA_DESCUBRIMIENTO_LOCAL, "sesion", None)
    if sesion is None:
        sesion = requests.Session()
        sesion.headers.update({
            "User-Agent": "Mozilla/5.0 (compatible; MapaTPA/1.0)",
            "Accept": "*/*",
        })
        state.AVANZA_DESCUBRIMIENTO_LOCAL.sesion = sesion
    return sesion


def _consultar_sentido_recorrido_avanza(linea, sentido, nonce):
    """Consulta en paralelo un recorrido Avanza y devuelve sus postes o el error."""
    sesion = _sesion_descubrimiento_avanza()
    datos_peticion = {
        "action": "get_stops_list",
        "selectLinea": linea["valor"],
        "selectSentido": str(sentido),
        "nonce": nonce,
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; MapaTPA/1.0)",
        "Accept": "*/*",
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "X-Requested-With": "XMLHttpRequest",
        "Referer": config.AVANZA_LINEAS_URL,
        "Origin": "https://zaragoza.avanzagrupo.com",
    }
    try:
        respuesta = sesion.post(
            config.AVANZA_AJAX_URL,
            data=datos_peticion,
            headers=headers,
            timeout=(5, 12),
        )
        if respuesta.status_code == 403:
            nuevo_nonce, _ = obtener_nonce_y_lineas_avanza(sesion)
            datos_peticion["nonce"] = nuevo_nonce
            respuesta = sesion.post(
                config.AVANZA_AJAX_URL,
                data=datos_peticion,
                headers=headers,
                timeout=(5, 12),
            )
        if respuesta.status_code != 200:
            return {
                "linea": linea["valor"],
                "sentido": sentido,
                "postes": {},
                "error": f"línea {linea['valor']} sentido {sentido}: HTTP {respuesta.status_code}",
            }
        return {
            "linea": linea["valor"],
            "sentido": sentido,
            "postes": _extraer_postes_de_recorrido(respuesta.text),
            "error": None,
        }
    except (requests.RequestException, ValueError, TypeError) as exc:
        return {
            "linea": linea["valor"],
            "sentido": sentido,
            "postes": {},
            "error": f"línea {linea['valor']} sentido {sentido}: {str(exc)[:120]}",
        }


def obtener_nonce_y_lineas_avanza(http):
    """Carga el nonce WordPress y el selector de líneas actual de Avanza."""
    respuesta = http.get(
        config.AVANZA_LINEAS_URL,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; MapaTPA/1.0)",
            "Accept": "text/html,application/xhtml+xml",
        },
        timeout=(5, 15),
    )
    respuesta.raise_for_status()
    parser = parsear_html_avanza(respuesta.text)
    nonce = parser.nonce
    if not nonce:
        raise ValueError("Avanza no ha publicado el nonce de su página de líneas.")
    lineas = _opciones_de_lineas_avanza(respuesta.text)
    if not lineas:
        raise ValueError("No se ha podido leer el selector de líneas de Avanza.")
    return nonce, lineas


class AvanzaBarridoInterrumpido(Exception):
    """El barrido actual se detuvo para ceder el turno a una recarga limpia."""


def _avanza_reinicio_pendiente():
    """Consulta la señal compartida de reinicio, también entre workers de Render."""
    try:
        contenido = avanza_estado._leer_avanza_estado_compartido(incluir_catalogo=False)
        estado = contenido.get("state") or {}
        if isinstance(estado, dict) and estado.get("nuevo_barrido_solicitado"):
            return True
    except Exception as exc:
        print(f"[AVANZA URBANOS] No se pudo comprobar el reinicio pendiente: {exc}")

    with state.AVANZA_URBANOS_LOCK:
        return bool(state.AVANZA_URBANOS_STATE.get("nuevo_barrido_solicitado"))


def descubrir_postes_avanza(http):
    """
    Descubre los postes de los recorridos Avanza y reanuda desde el último
    sentido completado cuando un proceso anterior se haya interrumpido.
    """
    ahora = time.monotonic()
    with state.AVANZA_URBANOS_LOCK:
        cacheada = state.AVANZA_CATALOGO_POSTES_CACHE
        if (
            cacheada["postes"]
            and avanza_estado._catalogo_avanza_es_compatible(cacheada)
            and ahora - cacheada["timestamp"] < config.AVANZA_CATALOGO_POSTES_TTL
        ):
            return (
                list(cacheada["postes"]),
                cacheada["lineas"],
                cacheada["sentidos"],
                list(cacheada["errores"]),
            )

    contenido_compartido = avanza_estado._leer_avanza_estado_compartido()
    estado_previo = contenido_compartido.get("state") or {}
    catalogo_compartido = contenido_compartido.get("catalogo") or {}
    actualizado_catalogo = catalogo_compartido.get("actualizado_epoch")
    try:
        edad_catalogo = max(0.0, time.time() - float(actualizado_catalogo))
    except (TypeError, ValueError):
        edad_catalogo = float("inf")

    postes_compartidos = catalogo_compartido.get("postes")
    if (
        isinstance(postes_compartidos, list)
        and postes_compartidos
        and avanza_estado._catalogo_avanza_es_compatible(catalogo_compartido)
        and edad_catalogo < config.AVANZA_CATALOGO_POSTES_TTL
    ):
        lineas_cacheadas = int(catalogo_compartido.get("lineas") or 0)
        sentidos_cacheados = int(catalogo_compartido.get("sentidos") or 0)
        errores_cacheados = list(catalogo_compartido.get("errores") or [])
        with state.AVANZA_URBANOS_LOCK:
            state.AVANZA_CATALOGO_POSTES_CACHE.update({
                "version": config.AVANZA_CATALOGO_VERSION,
                "timestamp": time.monotonic() - edad_catalogo,
                "postes": list(postes_compartidos),
                "lineas": lineas_cacheadas,
                "sentidos": sentidos_cacheados,
                "errores": errores_cacheados,
            })
        return (
            list(postes_compartidos),
            lineas_cacheadas,
            sentidos_cacheados,
            errores_cacheados,
        )

    nonce, lineas = obtener_nonce_y_lineas_avanza(http)
    tareas = [
        (linea, sentido)
        for linea in lineas
        for sentido in (-1, -2)
    ]
    total_sentidos = len(tareas)

    reanudar_descubrimiento = (
        bool(estado_previo.get("escaneo_en_curso"))
        and estado_previo.get("fase") == "descubriendo_paradas"
        and bool(estado_previo.get("scan_id"))
    )
    recorridos_completados = set(
        estado_previo.get("recorridos_completados") or []
    ) if reanudar_descubrimiento else set()
    postes_por_id = {
        str(poste): str(nombre or "")
        for poste, nombre in (
            (estado_previo.get("postes_catalogo_parcial") or {}).items()
            if reanudar_descubrimiento else []
        )
    }
    errores = list(
        estado_previo.get("errores_recorridos_parcial") or []
    ) if reanudar_descubrimiento else []

    lineas_terminadas = {
        clave.rsplit("|", 1)[0] for clave in recorridos_completados
    }
    sentidos_terminados = min(len(recorridos_completados), total_sentidos)
    tareas_pendientes = [
        (linea, sentido)
        for linea, sentido in tareas
        if f"{linea['valor']}|{sentido}" not in recorridos_completados
    ]

    avanza_estado._actualizar_estado_avanza(
        fase="descubriendo_paradas",
        progreso=sentidos_terminados,
        total_progreso=total_sentidos,
        progreso_general=sentidos_terminados,
        total_progreso_general=total_sentidos,
        sentidos_consultados=sentidos_terminados,
        total_sentidos=total_sentidos,
        paradas_gps_completadas=0,
        lineas_descubiertas=len(lineas_terminadas),
        paradas_descubiertas=len(postes_por_id),
        recorridos_completados=sorted(recorridos_completados),
        postes_catalogo_parcial=postes_por_id,
        errores_recorridos_parcial=errores,
    )

    ultimo_checkpoint_recorridos = time.monotonic()
    recorridos_desde_checkpoint = 0

    def publicar_checkpoint_recorridos(forzar=False):
        nonlocal ultimo_checkpoint_recorridos, recorridos_desde_checkpoint
        ahora = time.monotonic()
        if (
            not forzar
            and recorridos_desde_checkpoint < 5
            and ahora - ultimo_checkpoint_recorridos < 2.0
        ):
            return
        avanza_estado._actualizar_estado_avanza(
            fase="descubriendo_paradas",
            progreso=sentidos_terminados,
            total_progreso=total_sentidos,
            progreso_general=sentidos_terminados,
            total_progreso_general=total_sentidos,
            sentidos_consultados=sentidos_terminados,
            total_sentidos=total_sentidos,
            paradas_gps_completadas=0,
            lineas_descubiertas=len(lineas_terminadas),
            paradas_descubiertas=len(postes_por_id),
            recorridos_completados=sorted(recorridos_completados),
            postes_catalogo_parcial=postes_por_id,
            errores_recorridos_parcial=errores[-100:],
        )
        ultimo_checkpoint_recorridos = ahora
        recorridos_desde_checkpoint = 0

    with ThreadPoolExecutor(
        max_workers=config.AVANZA_CONCURRENCIA_RECORRIDOS,
        thread_name_prefix="avanza-recorridos",
    ) as executor:
        futuros = {
            executor.submit(
                _consultar_sentido_recorrido_avanza,
                linea,
                sentido,
                nonce,
            ): (linea, sentido)
            for linea, sentido in tareas_pendientes
        }

        for futuro in as_completed(futuros):
            if _avanza_reinicio_pendiente():
                for pendiente in futuros:
                    if not pendiente.done():
                        pendiente.cancel()
                raise AvanzaBarridoInterrumpido(
                    "Se ha interrumpido el descubrimiento para iniciar un barrido limpio."
                )
            try:
                resultado = futuro.result()
            except Exception as exc:
                linea, sentido = futuros[futuro]
                resultado = {
                    "linea": linea["valor"],
                    "sentido": sentido,
                    "postes": {},
                    "error": f"línea {linea['valor']} sentido {sentido}: {str(exc)[:120]}",
                }

            clave_recorrido = f"{resultado.get('linea')}|{resultado.get('sentido')}"
            recorridos_completados.add(clave_recorrido)
            sentidos_terminados = min(len(recorridos_completados), total_sentidos)
            lineas_terminadas.add(str(resultado.get("linea")))

            if resultado.get("error"):
                errores.append(resultado["error"])
            else:
                for poste, nombre in resultado.get("postes", {}).items():
                    poste = str(poste)
                    if poste not in postes_por_id or (nombre and not postes_por_id[poste]):
                        postes_por_id[poste] = nombre

            recorridos_desde_checkpoint += 1
            publicar_checkpoint_recorridos()

        publicar_checkpoint_recorridos(forzar=True)

    if not postes_por_id:
        raise ValueError(
            "Avanza no ha devuelto ningún poste en los recorridos. " +
            (" ".join(errores[:3]) if errores else "La estructura de respuesta ha cambiado.")
        )

    lista_postes = [
        {"poste": int(poste), "nombre": nombre or f"Parada {poste}"}
        for poste, nombre in sorted(
            postes_por_id.items(),
            key=lambda par: int(par[0]) if str(par[0]).isdigit() else str(par[0]),
        )
    ]
    with state.AVANZA_URBANOS_LOCK:
        state.AVANZA_CATALOGO_POSTES_CACHE.update({
            "version": config.AVANZA_CATALOGO_VERSION,
            "timestamp": time.monotonic(),
            "postes": lista_postes,
            "lineas": len(lineas),
            "sentidos": sentidos_terminados,
            "errores": errores[:20],
        })
    avanza_estado._guardar_avanza_estado_compartido(catalogo={
        "version": config.AVANZA_CATALOGO_VERSION,
        "actualizado_epoch": time.time(),
        "postes": lista_postes,
        "lineas": len(lineas),
        "sentidos": sentidos_terminados,
        "errores": errores[:20],
    })
    return lista_postes, len(lineas), sentidos_terminados, errores


def obtener_postes_avanza_urbanos(http):
    """
    Permite una lista manual opcional en AVANZA_URBAN_POSTES; por defecto,
    descubre automáticamente todos los postes desde los recorridos operativos.
    """
    raw = os.environ.get("AVANZA_URBAN_POSTES", "").strip()
    if raw:
        postes = []
        for fragmento in raw.split(","):
            try:
                poste = int(fragmento.strip())
            except (TypeError, ValueError):
                continue
            if poste > 0 and poste not in {item["poste"] for item in postes}:
                postes.append({"poste": poste, "nombre": f"Parada {poste}"})
        if postes:
            return postes, 0, 0, []
    try:
        return descubrir_postes_avanza(http)
    except Exception as exc:
        # Conserva el piloto conocido si Avanza cambia el formulario o el nonce.
        # Se muestra como cobertura limitada, nunca como flota completa.
        print(f"[AVANZA URBANOS] No se pudo descubrir la red completa: {exc}")
        return (
            [{"poste": 14, "nombre": "Parada 14 · cobertura limitada"}],
            0,
            0,
            [f"No se pudo descubrir el catálogo completo; se usa solo el poste 14: {str(exc)[:160]}"],
        )


def limpiar_texto_html_avanza(valor):
    """Convierte celdas HTML del popup de Avanza a texto plano."""
    texto = re.sub(r"<[^>]*>", " ", str(valor or ""))
    return re.sub(r"\s+", " ", html.unescape(texto)).strip()


class AvanzaLlegadasHTMLParser(HTMLParser):
    """Extrae línea, destino, coche y ETA de la tabla HTML incluida en tablatiempos."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.profundidad_li = 0
        self.bloque = None
        self.strong_activo = False
        self.strong_anidado = 0
        self.ancla = None
        self.llegadas = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        atributos = {clave.lower(): (valor or "") for clave, valor in attrs}

        if self.strong_activo:
            self.strong_anidado += 1
        elif tag == "strong" and self.profundidad_li == 1 and self.bloque is not None:
            self.strong_activo = True
            self.strong_anidado = 0
            self.bloque["cabecera"] = []

        if tag == "li":
            self.profundidad_li += 1
            if self.profundidad_li == 1:
                self.bloque = {"cabecera": [], "filas": []}
        elif tag == "a" and self.profundidad_li >= 2 and self.bloque is not None:
            self.ancla = {"href": atributos.get("href", ""), "texto": []}

    def handle_data(self, data):
        if self.ancla is not None:
            self.ancla["texto"].append(data)
        if (
            self.strong_activo
            and self.strong_anidado == 0
            and self.bloque is not None
        ):
            texto = str(data).strip()
            if texto:
                self.bloque["cabecera"].append(texto)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "a" and self.ancla is not None:
            if self.bloque is not None:
                self.bloque["filas"].append(self.ancla)
            self.ancla = None

        if self.strong_activo:
            if tag == "strong" and self.strong_anidado == 0:
                self.strong_activo = False
            else:
                self.strong_anidado = max(0, self.strong_anidado - 1)

        if tag == "li":
            if self.profundidad_li == 1 and self.bloque is not None:
                self._cerrar_bloque()
                self.bloque = None
            self.profundidad_li = max(0, self.profundidad_li - 1)

    def _cerrar_bloque(self):
        cabecera = " ".join(self.bloque.get("cabecera") or [])
        partes = re.sub(r"\s+", " ", cabecera).strip().split()
        if not partes:
            return
        linea = partes[0]
        destino = " ".join(partes[1:]).strip()
        if not linea:
            return

        for fila in self.bloque.get("filas") or []:
            texto = re.sub(r"\s+", " ", " ".join(fila.get("texto") or [])).strip()
            coincidencia_texto = re.match(r"^(\d+)", texto)
            coincidencia_eta = re.search(r"\[\s*(-?\d+)\s*min", texto, flags=re.I)
            coincidencia_href = re.search(
                r"/fParadas/\d+/(\d+)(?:[/?#].*)?$",
                str(fila.get("href") or "").strip(),
            )
            coche_texto = coincidencia_texto.group(1) if coincidencia_texto else None
            coche_href = coincidencia_href.group(1) if coincidencia_href else None
            if coche_texto and coche_href and coche_texto != coche_href:
                continue
            coche = coche_href or coche_texto
            if not coche:
                continue
            eta = int(coincidencia_eta.group(1)) if coincidencia_eta else None
            if eta is not None and not 0 <= eta <= 240:
                eta = None
            self.llegadas.append({
                "coche": coche,
                "linea": linea,
                "destino": destino or "Destino no indicado",
                "eta_minutos": eta,
            })


def extraer_llegadas_tablatiempos_avanza(fragmento_html):
    """Lee las llegadas declaradas por Avanza, independientemente del marcador GPS."""
    parser = AvanzaLlegadasHTMLParser()
    parser.feed(str(fragmento_html or ""))
    parser.close()
    # Un mismo coche puede repetirse en el HTML de un poste. Conservar la ETA
    # más cercana y la primera identidad de línea/destino coherente.
    unicas = {}
    for llegada in parser.llegadas:
        coche = str(llegada.get("coche") or "").strip()
        if not coche:
            continue
        anterior = unicas.get(coche)
        eta = llegada.get("eta_minutos")
        eta_anterior = anterior.get("eta_minutos") if anterior else None
        if anterior is None or (
            eta is not None and (eta_anterior is None or eta < eta_anterior)
        ):
            unicas[coche] = llegada
    return list(unicas.values())


def normalizar_linea_avanza(valor):
    """Normaliza códigos numéricos con ceros iniciales y conserva códigos alfanuméricos."""
    linea = str(valor or "").strip()
    if linea.isdigit():
        return str(int(linea))
    return linea.upper() or "?"
