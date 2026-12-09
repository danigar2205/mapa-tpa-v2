"""Rutas de paradas de la API v2: busqueda, detalle y salidas unificadas.

Blueprint propio con el mismo prefijo /api/v2 (se registra junto al resto
en create_app). Reutiliza los helpers de api.v2 (mapa fusionado, horarios
programados como funcion pura).
"""
from __future__ import annotations

import math
import unicodedata
from datetime import datetime

from flask import Blueprint, jsonify, request

from .. import config as config
from .. import state as state
from ..data import datasets as datasets
from ..dominio import demanda as demanda
from ..dominio import horarios as horarios
from ..gtfsrt import llegadas as llegadas
from .v2 import _construir_mapa, _error, obtener_horarios_parada

bp_paradas = Blueprint("api_v2_paradas", __name__, url_prefix="/api/v2")


def _normalizar_texto(valor):
    """Texto sin tildes y en minusculas, para buscar sin depender de tildes."""
    texto = unicodedata.normalize("NFKD", str(valor or "").casefold())
    return "".join(c for c in texto if not unicodedata.combining(c))




def _distancia_m(lat1, lon1, lat2, lon2):
    """Distancia haversine en metros (linea recta, sin calles)."""
    radio = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = (math.sin(dp / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2)
    return 2 * radio * math.asin(math.sqrt(a))




def _ids_fusionados(dataset, stop_id):
    """Todos los stop_id del marcador (fusionado) de una parada."""
    ids = {str(stop_id)}
    for paradas in dataset["map"].get("stops", {}).values():
        for parada in paradas:
            grupo = {
                str(v) for v in (parada.get("stop_ids") or [
                    parada.get("id") or parada.get("stop_id") or ""]) if v
            }
            if str(stop_id) in grupo:
                ids |= grupo
    return ids




def _parada_en_mapa(dataset, codigo, stop_id):
    """Parada fusionada (con lineas y stop_ids) o None si no existe."""
    rutas, paradas = _construir_mapa(dataset, codigo)
    for parada in paradas:
        ids = {str(parada.get("id") or parada.get("stop_id") or "")}
        ids |= {str(v) for v in (parada.get("stop_ids") or []) if v}
        if str(stop_id) in ids:
            return parada, rutas
    return None, rutas




def _clave_fisica(nombre, lat, lon):
    """Clave de parada fisica: mismo nombre y coordenadas redondeadas.

    Dos concesiones pueden registrar la misma marquesina con
    coordenadas que difieren unos metros (p. ej. Alagón: 7 m); sin
    redondear, el buscador la ensenaba duplicada. 4 decimales son
    ~11 m. Sin nombre o sin coordenadas no hay clave fisica.
    """
    if not nombre:
        return None
    try:
        return (str(nombre), round(float(lat), 4), round(float(lon), 4))
    except (TypeError, ValueError):
        return None


def _grupo_fisico_parada(nombre, lat, lon, codigos=None):
    """Miembros de la misma parada fisica en cada concesion revisada.

    Devuelve [{concesion, stop_id, stop_ids, lineas,
    a_demanda_exclusiva, lat, lon}] con el mismo nombre y la misma
    clave fisica. Nunca inventa paradas: solo agrupa las que ya
    existen con el mismo nombre en la misma ubicacion aproximada.
    """
    clave = _clave_fisica(nombre, lat, lon)
    if clave is None:
        return []
    codigos = codigos or sorted(datasets.CONCESIONES_REVISADAS)
    grupo = []
    for codigo in codigos:
        dataset = state.obtener_dataset_gtfs(codigo)
        _, paradas = _construir_mapa(dataset, codigo)
        for parada in paradas:
            if _clave_fisica(parada.get("name"), parada.get("lat"),
                             parada.get("lon")) != clave:
                continue
            grupo.append({
                "concesion": codigo,
                "stop_id": str(parada.get("id") or parada.get("stop_id") or ""),
                "stop_ids": list(parada.get("stop_ids") or [
                    parada.get("id") or parada.get("stop_id") or ""]),
                "lineas": list(parada.get("lineas", [])),
                "a_demanda_exclusiva": bool(
                    parada.get("a_demanda_exclusiva")),
                "lat": parada.get("lat"),
                "lon": parada.get("lon"),
            })
    return grupo


@bp_paradas.route("/paradas", methods=["GET"])
def buscar_paradas():
    """Busqueda de paradas por texto y/o cercania (nuevo en v2).

    ?q= texto (nombre, localidad o linea), ?cerca=lat,lon con ?radio_m=
    (por defecto 2000 m), ?concesion= para limitar, ?limite= (max. 50).
    """
    texto = (request.args.get("q") or "").strip()
    cerca = (request.args.get("cerca") or "").strip()
    try:
        radio = float(request.args.get("radio_m", "2000"))
    except ValueError:
        return _error("radio_m no válido", 400)
    try:
        limite = int(request.args.get("limite", "20"))
    except ValueError:
        return _error("limite no válido", 400)
    limite = max(1, min(50, limite))
    concesion_param = (request.args.get("concesion") or "").upper()
    punto = None
    if cerca:
        try:
            lat_txt, lon_txt = cerca.split(",", 1)
            punto = (float(lat_txt), float(lon_txt))
        except ValueError:
            return _error("cerca debe ser lat,lon", 400)
    if not texto and punto is None:
        return _error("Indica q= o cerca=lat,lon", 400)
    codigos = ([concesion_param] if concesion_param
               else sorted(datasets.CONCESIONES_REVISADAS))
    for codigo in codigos:
        if codigo not in datasets.CATALOGO_CONCESIONES:
            return _error("Concesión no reconocida", 404)
    texto_norm = _normalizar_texto(texto)
    resultados = []
    for codigo in codigos:
        dataset = state.obtener_dataset_gtfs(codigo)
        _, paradas = _construir_mapa(dataset, codigo)
        for parada in paradas:
            nombre = str(parada.get("name", ""))
            localidad = horarios.extraer_localidad_parada_gtfs(nombre)
            if texto_norm:
                hay = texto_norm in _normalizar_texto(nombre)
                hay = hay or texto_norm in _normalizar_texto(localidad)
                hay = hay or any(
                    texto_norm in _normalizar_texto(linea)
                    for linea in parada.get("lineas", []))
                if not hay:
                    continue
            item = {
                "stop_id": str(parada.get("id") or parada.get("stop_id") or ""),
                "stop_ids": list(parada.get("stop_ids") or [
                    parada.get("id") or parada.get("stop_id") or ""]),
                "name": nombre,
                "localidad": localidad,
                "lat": parada.get("lat"),
                "lon": parada.get("lon"),
                "concesion": codigo,
                "lineas": list(parada.get("lineas", [])),
                "a_demanda_exclusiva": bool(
                    parada.get("a_demanda_exclusiva")),
            }
            if punto is not None:
                try:
                    dist = _distancia_m(punto[0], punto[1],
                                        float(item["lat"]), float(item["lon"]))
                except (TypeError, ValueError):
                    continue
                if dist > radio:
                    continue
                item["distancia_m"] = round(dist)
            resultados.append(item)
    # Misma parada fisica en varias concesiones: una sola fila, con
    # las lineas y los ids de todas (p. ej. Alagón Marquesina en T13
    # y T14, con coordenadas que difieren 7 m). El limite se aplica
    # a las filas ya fusionadas, no a los duplicados.
    grupos = {}
    orden_grupos = []
    for item in resultados:
        clave = _clave_fisica(item.get("name"), item.get("lat"),
                              item.get("lon"))
        if clave is None:
            orden_grupos.append(item)
            item["concesiones"] = [item["concesion"]]
            continue
        grupo = grupos.get(clave)
        if grupo is None:
            grupo = dict(item)
            grupo["stop_ids"] = list(item.get("stop_ids", []))
            grupo["lineas"] = list(item.get("lineas", []))
            grupo["concesiones"] = [item["concesion"]]
            grupos[clave] = grupo
            orden_grupos.append(grupo)
            continue
        for sid in item.get("stop_ids", []):
            if sid and sid not in grupo["stop_ids"]:
                grupo["stop_ids"].append(sid)
        for linea in item.get("lineas", []):
            if linea not in grupo["lineas"]:
                grupo["lineas"].append(linea)
        if item["concesion"] not in grupo["concesiones"]:
            grupo["concesiones"].append(item["concesion"])
        grupo["a_demanda_exclusiva"] = (
            grupo["a_demanda_exclusiva"] or item["a_demanda_exclusiva"])
        if item.get("distancia_m") is not None:
            anterior = grupo.get("distancia_m")
            grupo["distancia_m"] = (
                item["distancia_m"] if anterior is None
                else min(anterior, item["distancia_m"]))
    resultados = orden_grupos
    if punto is not None:
        resultados.sort(key=lambda i: i.get("distancia_m", 0))
    elif texto_norm:
        # Con texto se ordena por relevancia: primero las paradas cuya
        # localidad es exactamente lo buscado (al buscar «Zaragoza»,
        # las de Zaragoza ciudad antes que las calles de pueblos que se
        # llaman Zaragoza), luego las cuyo nombre empieza por la
        # búsqueda, luego el resto. Alfabético dentro de cada grupo.
        def _relevancia(item):
            localidad_norm = _normalizar_texto(item.get("localidad") or "")
            nombre_norm = _normalizar_texto(item.get("name") or "")
            if localidad_norm and localidad_norm == texto_norm:
                grupo = 0
            elif nombre_norm.startswith(texto_norm):
                grupo = 1
            else:
                grupo = 2
            return (grupo, item.get("localidad") or "",
                    item.get("name") or "")
        resultados.sort(key=_relevancia)
    else:
        resultados.sort(key=lambda i: (i["localidad"] or "", i["name"]))
    return jsonify({"paradas": resultados[:limite]})




@bp_paradas.route("/paradas/<stop_id>", methods=["GET"])
def get_parada(stop_id):
    """Detalle de una parada sin descargar la concesion entera (nuevo)."""
    concesion_param = (request.args.get("concesion") or "").upper()
    codigos = ([concesion_param] if concesion_param
               else sorted(datasets.CONCESIONES_REVISADAS))
    for codigo in codigos:
        if codigo not in datasets.CATALOGO_CONCESIONES:
            return _error("Concesión no reconocida", 404)
    halladas = []
    for codigo in codigos:
        dataset = state.obtener_dataset_gtfs(codigo)
        parada, rutas = _parada_en_mapa(dataset, codigo, stop_id)
        if parada is not None:
            halladas.append((codigo, dataset, parada, rutas))
    if not halladas:
        return _error("Parada no encontrada", 404)
    if len(halladas) > 1 and not concesion_param:
        return _error(
            "La parada existe en varias concesiones: indica ?concesion=",
            400,
            concesiones=[c for c, _, _, _ in halladas])
    codigo, dataset, parada, rutas = halladas[0]
    nombre = str(parada.get("name", ""))
    # Misma parada fisica en otras concesiones (mismo nombre y misma
    # ubicacion aproximada): se devuelven sus lineas y sus ids para
    # que la vista de parada ensene las salidas de todas.
    grupo = _grupo_fisico_parada(nombre, parada.get("lat"),
                                 parada.get("lon"))
    lineas_grupo = list(parada.get("lineas", []))
    linea_concesion = {linea: codigo for linea in lineas_grupo}
    paradas_fisicas = [{
        "concesion": codigo,
        "stop_id": str(parada.get("id") or parada.get("stop_id") or ""),
        "stop_ids": list(parada.get("stop_ids") or [
            parada.get("id") or parada.get("stop_id") or ""]),
    }]
    stop_ids_grupo = list(paradas_fisicas[0]["stop_ids"])
    a_demanda_grupo = bool(parada.get("a_demanda_exclusiva"))
    rutas_por_concesion = {codigo: {r["short_name"]: r for r in rutas}}
    for miembro in grupo:
        if miembro["concesion"] == codigo:
            continue
        paradas_fisicas.append({
            "concesion": miembro["concesion"],
            "stop_id": miembro["stop_id"],
            "stop_ids": list(miembro["stop_ids"]),
        })
        for sid in miembro["stop_ids"]:
            if sid and sid not in stop_ids_grupo:
                stop_ids_grupo.append(sid)
        for linea in miembro["lineas"]:
            if linea not in lineas_grupo:
                lineas_grupo.append(linea)
            linea_concesion.setdefault(linea, miembro["concesion"])
        a_demanda_grupo = a_demanda_grupo or miembro["a_demanda_exclusiva"]
        if miembro["concesion"] not in rutas_por_concesion:
            datos_miembro = state.obtener_dataset_gtfs(miembro["concesion"])
            rutas_miembro, _ = _construir_mapa(datos_miembro,
                                               miembro["concesion"])
            rutas_por_concesion[miembro["concesion"]] = {
                r["short_name"]: r for r in rutas_miembro}
    rutas_por_nombre = rutas_por_concesion[codigo]
    demanda_por_linea = []
    for linea in lineas_grupo:
        info = rutas_por_concesion.get(
            linea_concesion.get(linea, codigo), {}).get(linea) or {}
        ids_linea = []
        for miembro in paradas_fisicas:
            if miembro["concesion"] == linea_concesion.get(linea, codigo):
                ids_linea = miembro["stop_ids"]
        demanda_por_linea.append({
            "linea": linea,
            "a_demanda": bool(demanda.parada_a_la_demanda(
                info, ids_linea[0] if ids_linea else "")),
            "telefono": info.get("telefono_reserva", "") or "",
            "nota": info.get("nota_reserva", "") or "",
        })
    return jsonify({
        "stop_id": str(parada.get("id") or parada.get("stop_id") or ""),
        "stop_ids": stop_ids_grupo,
        "name": nombre,
        "localidad": horarios.extraer_localidad_parada_gtfs(nombre),
        "lat": parada.get("lat"),
        "lon": parada.get("lon"),
        "concesion": codigo,
        "concesiones": [m["concesion"] for m in paradas_fisicas],
        "paradas_fisicas": paradas_fisicas,
        "lineas": lineas_grupo,
        "linea_concesion": linea_concesion,
        "a_demanda_exclusiva": a_demanda_grupo,
        "demanda_por_linea": demanda_por_linea,
    })




def _mezclar_tiempo_real(salidas, concesion, stop_id, stop_ids_texto):
    """Mezcla las llegadas en tiempo real en la lista de salidas.

    Actualiza por trip_id las salidas programadas y anade las que
    solo trae el feed en vivo. Devuelve
    (tiempo_real_disponible, actualizado). Solo se llama para hoy y
    para concesiones con tiempo real (hoy solo T05).
    """
    dataset = state.obtener_dataset_gtfs(concesion)
    ids = _ids_fusionados(dataset, stop_id)
    ids_param = {v.strip() for v in
                 (stop_ids_texto or "").split(",") if v.strip()}
    ids |= ids_param
    rt = llegadas.obtener_llegadas_en_tiempo_real(stop_id, concesion, ids)
    rutas_por_nombre = {}
    for info in dataset["map"].get("routes", {}).values():
        rutas_por_nombre[str(info.get("short_name", "")).upper()] = info
    por_trip = {s["trip_id"]: s for s in salidas if s.get("trip_id")}
    for llegada in rt.get("llegadas", []):
        trip = llegada.get("trip_id")
        if trip and trip in por_trip:
            base = por_trip[trip]
            base["hora"] = llegada.get("hora") or base["hora"]
            base["minutos"] = llegada.get("minutos")
            base["timestamp"] = llegada.get("timestamp") or base["timestamp"]
            base["retraso_segundos"] = llegada.get("retraso_segundos")
            base["destino"] = llegada.get("destino") or base["destino"]
            base["sentido"] = llegada.get("sentido") or base["sentido"]
            base["vehicle_id"] = llegada.get("vehicle_id")
            base["fuente"] = "Tiempo real"
        else:
            info_ruta = rutas_por_nombre.get(
                str(llegada.get("linea", "")).upper(), {})
            salidas.append({
                "linea": llegada.get("linea"),
                "concesion": concesion,
                "destino": llegada.get("destino"),
                "sentido": llegada.get("sentido"),
                "headsign": llegada.get("headsign"),
                "hora": llegada.get("hora"),
                "minutos": llegada.get("minutos"),
                "timestamp": llegada.get("timestamp"),
                "retraso_segundos": llegada.get("retraso_segundos"),
                "fuente": "Tiempo real",
                "trip_id": trip,
                "direccion": llegada.get("direccion", ""),
                "direction_id": llegada.get("direction_id"),
                "vehicle_id": llegada.get("vehicle_id"),
                "a_demanda": bool(demanda.parada_a_la_demanda(
                    info_ruta, stop_id)),
                "telefono_reserva": info_ruta.get("telefono_reserva", "") or "",
                "nota_reserva": info_ruta.get("nota_reserva", "") or "",
                "tramo_a_demanda": [],
            })
    return (bool(rt.get("tiempo_real_disponible")),
            rt.get("actualizado"))


@bp_paradas.route("/paradas/<stop_id>/salidas", methods=["GET"])
def get_salidas_parada(stop_id):
    """Salidas unificadas: fusiona RT + programado en el backend (nuevo).

    Deduplica por trip_id y manda el tiempo real en hora/minutos/retraso.
    Solo el dia actual mezcla RT; otros dias son solo programados.
    Con ?grupo=1 la parada es la misma parada fisica en varias
    concesiones (p. ej. Alagón en T13 y T14) y se devuelven las
    salidas de todas, ordenadas por hora y con su concesion.
    """
    concesion = (request.args.get("concesion") or "T05").upper()
    fecha_param = request.args.get("fecha")
    stop_ids_param = request.args.get("stop_ids", "")
    grupo = (request.args.get("grupo") or "").strip() in (
        "1", "true", "si", "sí")
    miembros = [{"concesion": concesion, "stop_id": stop_id,
                 "stop_ids": stop_ids_param}]
    if grupo:
        dataset_base = state.obtener_dataset_gtfs(concesion)
        parada_base, _ = _parada_en_mapa(dataset_base, concesion, stop_id)
        if parada_base is not None:
            hallados = _grupo_fisico_parada(
                parada_base.get("name"), parada_base.get("lat"),
                parada_base.get("lon"))
            if len(hallados) > 1:
                miembros = [{
                    "concesion": m["concesion"],
                    "stop_id": m["stop_id"],
                    "stop_ids": ",".join(m["stop_ids"]),
                } for m in hallados]
    salidas = []
    fecha = None
    vigencia = None
    proxima = None
    mensajes = []
    for miembro in miembros:
        estado_h, payload_h = obtener_horarios_parada(
            miembro["stop_id"], miembro["concesion"],
            fecha_param, miembro["stop_ids"])
        if estado_h != 200:
            if miembro is miembros[0]:
                return jsonify(payload_h), estado_h
            continue
        fecha = payload_h["fecha"]
        vigencia = payload_h.get("vigencia_gtfs_hasta")
        proxima = proxima or payload_h.get("proxima_fecha_disponible")
        mensajes.append(payload_h.get("mensaje"))
        for salida in payload_h["horarios"]:
            salida["concesion"] = miembro["concesion"]
            salidas.append(salida)
    if fecha is None:
        return jsonify({"error": "Parada no encontrada",
                        "salidas": []}), 404
    vistos = set()
    unicas = []
    for salida in salidas:
        trip = salida.get("trip_id")
        if trip and trip in vistos:
            continue
        if trip:
            vistos.add(trip)
        unicas.append(salida)
    salidas = unicas
    salidas.sort(key=lambda s: s.get("timestamp") or 0)
    hoy = datetime.now(config.ZONA_HORARIA).date().isoformat()
    rt_disponible = False
    actualizado = None
    if fecha == hoy:
        for miembro in miembros:
            if miembro["concesion"] not in datasets.CONCESIONES_CON_TIEMPO_REAL:
                continue
            disponible, act = _mezclar_tiempo_real(
                salidas, miembro["concesion"], miembro["stop_id"],
                miembro["stop_ids"])
            rt_disponible = rt_disponible or disponible
            actualizado = actualizado or act
        salidas.sort(key=lambda s: s.get("timestamp") or 0)
    respuesta = jsonify({
        "fecha": fecha,
        "stop_id": str(stop_id),
        "tiempo_real_disponible": rt_disponible,
        "actualizado": actualizado,
        "vigencia_gtfs_hasta": vigencia,
        "proxima_fecha_disponible": proxima,
        "mensaje": None if salidas else (mensajes[0] if mensajes else None),
        "salidas": salidas,
        "concesiones": [m["concesion"] for m in miembros],
    })
    respuesta.headers["Cache-Control"] = "no-store"
    return respuesta


