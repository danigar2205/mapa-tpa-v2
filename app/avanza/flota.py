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
from . import barrido as barrido
from . import estado as avanza_estado
from . import gps as gps


def consultar_flota_avanza_urbana():
    """
    Escanea las paradas con un pool continuo. Cada resultado libera un hilo que
    inicia inmediatamente la siguiente consulta, sin barreras entre lotes.
    """
    inicio = time.monotonic()
    http = requests.Session()
    http.headers.update({
        "User-Agent": config.AVANZA_HTTP_USER_AGENT,
        "Accept": "*/*",
    })

    postes, lineas_descubiertas, sentidos_consultados, errores_catalogo = (
        barrido.obtener_postes_avanza_urbanos(http)
    )
    total_postes = len(postes)
    if total_postes == 0:
        raise ValueError("No se han encontrado postes operativos de Avanza.")

    # El catálogo se comparte en una clave separada y no se repite con cada flota.
    avanza_estado._guardar_avanza_estado_compartido(catalogo={
        "version": config.AVANZA_CATALOGO_VERSION,
        "actualizado_epoch": time.time(),
        "postes": postes,
        "lineas": lineas_descubiertas,
        "errores": errores_catalogo[:20],
    })

    estado_compartido = avanza_estado._leer_avanza_estado_compartido().get("state") or {}
    escaneo_mismo = bool(
        estado_compartido.get("escaneo_en_curso")
        and estado_compartido.get("scan_id")
    )
    if escaneo_mismo and estado_compartido.get("fase") == "consultando_gps":
        postes_gps_completados = set(
            str(poste) for poste in (estado_compartido.get("postes_gps_completados") or [])
        )
        buses_gps_parciales = [
            dict(bus) for bus in (estado_compartido.get("buses_gps_parciales") or [])
            if isinstance(bus, dict) and bus.get("coche")
        ]
        paradas_consultadas = list(
            estado_compartido.get("paradas_gps_consultadas") or []
        )
    else:
        postes_gps_completados = set()
        buses_gps_parciales = []
        paradas_consultadas = []

    buses_por_coche = {
        str(bus["coche"]): dict(bus) for bus in buses_gps_parciales
    }
    intentos_gps = len(postes_gps_completados)
    ultimo_error_gps = None
    consultas_primera_pasada = 0
    circuito_abierto = False
    reinicio_solicitado = False
    with state.AVANZA_URBANOS_LOCK:
        buses_previos = [
            dict(bus) for bus in (state.AVANZA_URBANOS_STATE.get("buses_parciales") or [])
            if isinstance(bus, dict) and bus.get("coche")
        ]

    paradas_por_id = {
        str(item["poste"]): dict(item)
        for item in paradas_consultadas
        if isinstance(item, dict) and item.get("poste") is not None
    }
    postes_por_numero = {str(item["poste"]): item for item in postes}
    total_operaciones = sentidos_consultados + total_postes
    avanza_estado._actualizar_estado_avanza(
        fase="consultando_gps",
        progreso=len(paradas_por_id),
        total_progreso=total_postes,
        progreso_general=sentidos_consultados + len(paradas_por_id),
        total_progreso_general=total_operaciones,
        sentidos_consultados=sentidos_consultados,
        total_sentidos=sentidos_consultados,
        paradas_gps_completadas=len(paradas_por_id),
        paradas_gps_intentadas=intentos_gps,
        paradas_gps_con_error=0,
        ultimo_error_gps=None,
        coches_unicos_detectados=len(buses_previos),
        buses_parciales=buses_previos,
        buses_gps_parciales=list(buses_por_coche.values()),
        postes_gps_completados=sorted(postes_gps_completados),
        paradas_gps_consultadas=list(paradas_por_id.values()),
        errores_gps_parciales=[],
        lineas_descubiertas=lineas_descubiertas,
        paradas_descubiertas=total_postes,
    )

    # Las paradas fallidas quedan pendientes y se vuelven a intentar al terminar
    # la primera pasada completa de la red.
    errores_por_poste = {}
    fallos_por_poste = {}
    errores = list(errores_catalogo)
    pendientes_iter = iter([
        item for item in postes
        if str(item["poste"]) not in postes_gps_completados
    ])
    ultimo_checkpoint_gps = time.monotonic()
    resultados_desde_checkpoint = 0

    def incorporar_respuesta_gps(resultado_parada, refresco=False):
        nonlocal intentos_gps, ultimo_error_gps
        poste_key = str(resultado_parada.get("poste"))
        if not refresco:
            intentos_gps += 1
            if resultado_parada.get("error"):
                ultimo_error_gps = str(resultado_parada.get("error"))[:220]
            respuesta_valida = gps._registrar_resultado_parada_avanza(
                resultado_parada,
                postes_gps_completados,
                paradas_por_id,
                fallos_por_poste,
                errores_por_poste,
            )
            if not respuesta_valida:
                return
        elif resultado_parada.get("error"):
            return

        coches_en_respuesta = {
            str(bus.get("coche") or bus.get("id") or "")
            for bus in resultado_parada.get("buses", [])
        }
        # Si una parada deja de anunciar un coche, elimina solo la posición
        # que provenía de esa parada; otra parada puede seguir localizándolo.
        for coche, anterior in list(buses_por_coche.items()):
            if (
                str(anterior.get("poste")) == poste_key
                and coche not in coches_en_respuesta
            ):
                buses_por_coche.pop(coche, None)
        gps._fusionar_buses_avanza(
            buses_por_coche, resultado_parada.get("buses", [])
        )

    def publicar_progreso_gps(forzar=False):
        nonlocal ultimo_checkpoint_gps, resultados_desde_checkpoint
        ahora = time.monotonic()
        if (
            not forzar
            and resultados_desde_checkpoint < 20
            and ahora - ultimo_checkpoint_gps < 2.0
        ):
            return

        buses_gps_ordenados = sorted(
            (dict(bus) for bus in buses_por_coche.values()),
            key=lambda bus: (
                str(bus.get("linea") or ""),
                int(bus["coche"]) if str(bus.get("coche", "")).isdigit() else 0,
            ),
        )
        buses_mostrados = {
            str(bus["coche"]): dict(bus)
            for bus in buses_previos if bus.get("coche")
        }
        buses_mostrados.update({
            str(bus["coche"]): dict(bus)
            for bus in buses_gps_ordenados if bus.get("coche")
        })
        buses_mostrados_ordenados = sorted(
            buses_mostrados.values(),
            key=lambda bus: (
                str(bus.get("linea") or ""),
                int(bus["coche"]) if str(bus.get("coche", "")).isdigit() else 0,
            ),
        )
        paradas_ordenadas = sorted(
            paradas_por_id.values(),
            key=lambda item: int(item["poste"]) if str(item["poste"]).isdigit() else str(item["poste"]),
        )
        progreso_valido = len(paradas_ordenadas)
        progreso_intentos = min(intentos_gps, total_postes)
        avanza_estado._actualizar_estado_avanza(
            fase="consultando_gps",
            progreso=progreso_intentos,
            total_progreso=total_postes,
            progreso_general=sentidos_consultados + progreso_intentos,
            total_progreso_general=total_operaciones,
            sentidos_consultados=sentidos_consultados,
            total_sentidos=sentidos_consultados,
            paradas_gps_completadas=progreso_valido,
            paradas_gps_intentadas=intentos_gps,
            paradas_gps_con_error=len(fallos_por_poste),
            ultimo_error_gps=ultimo_error_gps,
            heartbeat_epoch=time.time(),
            coches_unicos_detectados=len(buses_mostrados_ordenados),
            buses_parciales=buses_mostrados_ordenados,
            buses_gps_parciales=buses_gps_ordenados,
            postes_gps_completados=sorted(postes_gps_completados),
            paradas_gps_consultadas=paradas_ordenadas,
            errores_gps_parciales=list(errores_por_poste.values())[-100:],
            lineas_descubiertas=lineas_descubiertas,
            paradas_descubiertas=total_postes,
        )
        ultimo_checkpoint_gps = ahora
        resultados_desde_checkpoint = 0

    def siguiente_tarea():
        try:
            return next(pendientes_iter)
        except StopIteration:
            return None

    futuros = {}
    cancelar_peticiones_gps = threading.Event()
    with ThreadPoolExecutor(
        max_workers=config.AVANZA_CONCURRENCIA_GPS,
        thread_name_prefix="avanza-gps",
    ) as executor:
        def rellenar_hilos():
            while len(futuros) < config.AVANZA_CONCURRENCIA_GPS:
                parada_info = siguiente_tarea()
                if parada_info is None:
                    return
                futuro = executor.submit(
                    gps._consultar_poste_gps_avanza, parada_info, cancelar_peticiones_gps
                )
                futuros[futuro] = parada_info

        rellenar_hilos()
        while futuros:
            terminados, _ = wait(tuple(futuros), return_when=FIRST_COMPLETED)
            if barrido._avanza_reinicio_pendiente():
                reinicio_solicitado = True
                cancelar_peticiones_gps.set()
                for futura_pendiente in futuros:
                    futura_pendiente.cancel()
                break
            for futuro in terminados:
                parada_info = futuros.pop(futuro)
                poste_key = str(parada_info["poste"])
                try:
                    resultado_parada = futuro.result()
                except Exception as exc:
                    resultado_parada = {
                        "poste": parada_info["poste"],
                        "nombre": parada_info.get("nombre") or f"Parada {parada_info['poste']}",
                        "buses": [],
                        "error": f"poste {parada_info['poste']}: {str(exc)[:160]}",
                    }

                incorporar_respuesta_gps(resultado_parada, refresco=False)
                consultas_primera_pasada += 1

                resultados_desde_checkpoint += 1
                publicar_progreso_gps()

                # Si las primeras 24 consultas no consiguen ni una respuesta JSON
                # válida, el problema es de acceso/formato de la fuente, no de cobertura.
                # No seguimos enviando cientos de peticiones y reintentos idénticos.
                if consultas_primera_pasada >= 24 and not paradas_por_id:
                    circuito_abierto = True
                    cancelar_peticiones_gps.set()
                    for futura_pendiente in futuros:
                        futura_pendiente.cancel()
                    publicar_progreso_gps(forzar=True)
                    break
            if circuito_abierto or reinicio_solicitado:
                break
            rellenar_hilos()

    if reinicio_solicitado:
        raise barrido.AvanzaBarridoInterrumpido(
            "El barrido anterior ha cedido el turno para iniciar uno nuevo."
        )

    if circuito_abierto:
        muestra_error = ultimo_error_gps or "sin detalle de error"
        raise ValueError(
            "Avanza GPS no ha dado ninguna respuesta válida en las primeras "
            f"{consultas_primera_pasada} consultas. Se detiene el barrido para evitar "
            f"una espera indefinida. Último error: {muestra_error}"
        )

    # Reintenta las paradas que fallaron, después de completar la primera pasada.
    # Así una parada lenta o una respuesta transitoria no se pierde definitivamente.
    for ronda_reintento in range(1, config.AVANZA_GPS_REINTENTOS_FINALES + 1):
        if barrido._avanza_reinicio_pendiente():
            raise barrido.AvanzaBarridoInterrumpido(
                "El barrido anterior ha cedido el turno antes de reintentar paradas."
            )
        if not fallos_por_poste:
            break
        time.sleep(min(6.0, 1.5 * ronda_reintento))
        paradas_reintento = [
            postes_por_numero[poste]
            for poste in sorted(
                fallos_por_poste,
                key=lambda valor: int(valor) if str(valor).isdigit() else str(valor),
            )
            if (
                poste in postes_por_numero
                and gps._avanza_resultado_permite_reintento(fallos_por_poste.get(poste))
            )
        ]
        if not paradas_reintento:
            break

        futuros_reintento = {}
        with ThreadPoolExecutor(
            max_workers=config.AVANZA_CONCURRENCIA_GPS,
            thread_name_prefix=f"avanza-gps-reintento-{ronda_reintento}",
        ) as executor:
            for parada_info in paradas_reintento:
                futuro = executor.submit(gps._consultar_poste_gps_avanza, parada_info)
                futuros_reintento[futuro] = parada_info

            while futuros_reintento:
                terminados, _ = wait(
                    tuple(futuros_reintento),
                    return_when=FIRST_COMPLETED,
                )
                if barrido._avanza_reinicio_pendiente():
                    for futura_pendiente in futuros_reintento:
                        futura_pendiente.cancel()
                    raise barrido.AvanzaBarridoInterrumpido(
                        "El barrido anterior ha cedido el turno durante los reintentos."
                    )
                for futuro in terminados:
                    parada_info = futuros_reintento.pop(futuro)
                    try:
                        resultado_parada = futuro.result()
                    except Exception as exc:
                        resultado_parada = {
                            "poste": parada_info["poste"],
                            "nombre": parada_info.get("nombre") or f"Parada {parada_info['poste']}",
                            "buses": [],
                            "error": f"poste {parada_info['poste']}: {str(exc)[:160]}",
                        }
                    incorporar_respuesta_gps(resultado_parada, refresco=False)
                    resultados_desde_checkpoint += 1
                    publicar_progreso_gps()

        publicar_progreso_gps(forzar=True)

    errores_gps_finales = [
        errores_por_poste[poste]
        for poste in sorted(
            errores_por_poste,
            key=lambda valor: int(valor) if str(valor).isdigit() else str(valor),
        )
    ]
    errores = list(errores_catalogo) + errores_gps_finales

    if not paradas_por_id and errores:
        raise ValueError(
            "No se ha podido consultar ninguna parada de Avanza. " +
            " | ".join(errores[:5])
        )

    duracion = round(time.monotonic() - inicio, 1)
    if lineas_descubiertas == 0:
        aviso_cobertura = (
            "Cobertura limitada: no se ha podido descubrir el catálogo completo " +
            "de recorridos y se ha recurrido a los postes configurados o al poste 14. " +
            "Este resultado no representa toda la flota."
        )
    elif errores_catalogo or errores:
        paradas_sin_respuesta = max(0, total_postes - len(paradas_por_id))
        aviso_cobertura = (
            f"Cobertura parcial: {len(paradas_por_id)} de {total_postes} paradas respondieron; "
            f"{paradas_sin_respuesta} no devolvieron respuesta válida. "
            "Puede faltar algún vehículo hasta el siguiente barrido."
        )
    else:
        aviso_cobertura = (
            "Se han consultado los postes encontrados en todos los recorridos "
            "publicados por Avanza y se han agrupado los coches repetidos. "
            "La fuente puede omitir vehículos que no anuncie en ninguno de esos postes."
        )

    resultado = {
        "buses": sorted(
            buses_por_coche.values(),
            key=lambda bus: (
                str(bus["linea"]),
                int(bus["coche"]) if str(bus["coche"]).isdigit() else 0,
            ),
        ),
        "paradas_consultadas": sorted(
            paradas_por_id.values(),
            key=lambda item: int(item["poste"]) if str(item["poste"]).isdigit() else str(item["poste"]),
        ),
        "total_paradas": total_postes,
        "paradas_descubiertas": total_postes,
        "paradas_sin_respuesta": max(0, total_postes - len(paradas_por_id)),
        "_postes_red": postes,
        "lineas_descubiertas": lineas_descubiertas,
        "sentidos_consultados": sentidos_consultados,
        "actualizado": datetime.now(config.ZONA_HORARIA).isoformat(),
        "actualizado_epoch": time.time(),
        "duracion_segundos": duracion,
        "concurrencia_gps": config.AVANZA_CONCURRENCIA_GPS,
        "peticiones_gps_por_segundo": config.AVANZA_GPS_PETICIONES_POR_SEGUNDO,
        "reintentos_finales_gps": config.AVANZA_GPS_REINTENTOS_FINALES,
        "scan_version": config.AVANZA_SCAN_VERSION,
        "fuente": "GPS de Avanza Zaragoza · barrido de red",
        "aviso_cobertura": aviso_cobertura,
        "errores": errores[:20],
    }
    return resultado


def _seguir_actualizando_flota_avanza(resultado, timestamp_cache):
    """
    Refresca paradas activas y explora algunas nuevas en rotación. Reutiliza
    el mismo pool durante todo el ciclo para reducir arranques de hilos.
    """
    postes_red = list(resultado.get("_postes_red") or [])
    if not postes_red:
        return

    buses_por_coche = {
        str(bus["coche"]): dict(bus)
        for bus in resultado.get("buses", [])
        if isinstance(bus, dict) and bus.get("coche")
    }
    postes_por_numero = {str(item["poste"]): item for item in postes_red}
    cursor_activos = 0
    cursor_novedades = 0

    with ThreadPoolExecutor(
        max_workers=config.AVANZA_CONCURRENCIA_GPS,
        thread_name_prefix="avanza-gps-live",
    ) as executor:
        while time.time() - timestamp_cache < config.AVANZA_URBANOS_TTL:
            restante = config.AVANZA_URBANOS_TTL - (time.time() - timestamp_cache)
            if restante <= 0:
                break
            time.sleep(min(config.AVANZA_GPS_SEGUIMIENTO_INTERVALO, restante))
            estado_compartido = avanza_estado._leer_avanza_estado_compartido(incluir_catalogo=False).get("state") or {}
            if estado_compartido.get("nuevo_barrido_solicitado"):
                break
            if time.time() - timestamp_cache >= config.AVANZA_URBANOS_TTL:
                break

            postes_activos = sorted({
                str(bus.get("poste"))
                for bus in buses_por_coche.values()
                if bus.get("poste") is not None and str(bus.get("poste")).isdigit()
            }, key=int)
            cantidad_activos = min(config.AVANZA_GPS_SEGUIMIENTO_LOTE, len(postes_activos))
            lote_activo = [
                postes_por_numero[postes_activos[
                    (cursor_activos + indice) % len(postes_activos)
                ]]
                for indice in range(cantidad_activos)
            ] if cantidad_activos else []
            if postes_activos:
                cursor_activos = (cursor_activos + cantidad_activos) % len(postes_activos)

            ids_activos = {str(item["poste"]) for item in lote_activo}
            novedades = []
            intentos_novedades = 0
            limite_novedades = (
                config.AVANZA_CONCURRENCIA_GPS
                if not postes_activos
                else config.AVANZA_GPS_SEGUIMIENTO_NOVEDADES
            )
            while (
                len(novedades) < limite_novedades
                and intentos_novedades < len(postes_red)
            ):
                item = postes_red[cursor_novedades % len(postes_red)]
                cursor_novedades = (cursor_novedades + 1) % len(postes_red)
                intentos_novedades += 1
                if str(item["poste"]) not in ids_activos:
                    novedades.append(item)
                    ids_activos.add(str(item["poste"]))

            lote = lote_activo + novedades
            if not lote:
                break

            consultas_correctas = 0
            futuros = {
                executor.submit(gps._consultar_poste_gps_avanza, parada_info): parada_info
                for parada_info in lote
            }
            for futuro in as_completed(futuros):
                try:
                    consulta = futuro.result()
                except Exception:
                    continue
                if consulta.get("error"):
                    continue

                consultas_correctas += 1
                poste_consultado = str(consulta.get("poste"))
                coches_en_respuesta = {
                    str(bus.get("coche") or bus.get("id") or "")
                    for bus in consulta.get("buses", [])
                }
                for coche, anterior in list(buses_por_coche.items()):
                    if (
                        str(anterior.get("poste")) == poste_consultado
                        and coche not in coches_en_respuesta
                    ):
                        buses_por_coche.pop(coche, None)
                gps._fusionar_buses_avanza(
                    buses_por_coche, consulta.get("buses", [])
                )

            ahora_epoch = time.time()
            for coche, bus in list(buses_por_coche.items()):
                try:
                    edad_bus = ahora_epoch - float(bus.get("capturado_epoch") or 0)
                except (TypeError, ValueError):
                    edad_bus = config.AVANZA_GPS_BUS_ANTIGUEDAD_MAX + 1
                if edad_bus > config.AVANZA_GPS_BUS_ANTIGUEDAD_MAX:
                    buses_por_coche.pop(coche, None)

            if not consultas_correctas:
                with state.AVANZA_URBANOS_LOCK:
                    state.AVANZA_URBANOS_STATE.update({
                        "seguimiento_en_curso": True,
                        "heartbeat_epoch": ahora_epoch,
                    })
                    estado_latido = dict(state.AVANZA_URBANOS_STATE)
                avanza_estado._guardar_avanza_estado_compartido(estado=estado_latido)
                continue

            buses_actualizados = sorted(
                buses_por_coche.values(),
                key=lambda bus: (
                    str(bus.get("linea") or ""),
                    int(bus["coche"]) if str(bus.get("coche", "")).isdigit() else 0,
                ),
            )
            actualizado = datetime.fromtimestamp(
                ahora_epoch, config.ZONA_HORARIA
            ).isoformat()

            resultado_cache = dict(resultado)
            resultado_cache["buses"] = buses_actualizados
            resultado_cache["actualizado"] = actualizado
            resultado_cache["actualizado_epoch"] = ahora_epoch

            with state.AVANZA_URBANOS_LOCK:
                state.AVANZA_URBANOS_CACHE.update({
                    "timestamp": timestamp_cache,
                    "data": resultado_cache,
                })
                state.AVANZA_URBANOS_STATE.update({
                    "coches_unicos_detectados": len(buses_actualizados),
                    "seguimiento_en_curso": True,
                    "actualizado": actualizado,
                    "actualizado_epoch": ahora_epoch,
                    "heartbeat_epoch": ahora_epoch,
                })
                estado_actualizado = dict(state.AVANZA_URBANOS_STATE)

            avanza_estado._guardar_avanza_estado_compartido(
                estado=estado_actualizado,
                cache={"timestamp": timestamp_cache, "data": resultado_cache},
                actualizar_cache=True,
            )


def _trabajador_seguimiento_avanza(resultado, timestamp_cache, descriptor_bloqueo):
    """Reanuda el refresco GPS si el proceso que lo llevaba se ha reiniciado."""
    try:
        ahora = time.time()
        with state.AVANZA_URBANOS_LOCK:
            state.AVANZA_URBANOS_STATE.update({
                "escaneo_en_curso": False,
                "fase": "completado",
                "seguimiento_en_curso": True,
                "heartbeat_epoch": ahora,
                "actualizado": resultado.get("actualizado"),
                "actualizado_epoch": resultado.get("actualizado_epoch"),
            })
            estado_inicial = dict(state.AVANZA_URBANOS_STATE)
        avanza_estado._guardar_avanza_estado_compartido(estado=estado_inicial)
        _seguir_actualizando_flota_avanza(resultado, timestamp_cache)
    except Exception as exc:
        print(f"[AVANZA URBANOS] Error al reanudar el seguimiento GPS: {exc}")
    finally:
        with state.AVANZA_URBANOS_LOCK:
            state.AVANZA_URBANOS_STATE.update({
                "seguimiento_en_curso": False,
                "heartbeat_epoch": time.time(),
            })
            estado_final = dict(state.AVANZA_URBANOS_STATE)
        avanza_estado._guardar_avanza_estado_compartido(estado=estado_final)
        avanza_estado._liberar_bloqueo_avanza_compartido(descriptor_bloqueo)
        try:
            state.AVANZA_URBAN_SCAN_LOCK.release()
        except RuntimeError:
            pass
