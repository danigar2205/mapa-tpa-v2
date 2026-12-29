"""Avisos de servicio (sección Avisos de araMobi): autobús + tren.

Dos fuentes, cada una con su estado honesto por separado:

- Autobús: feed GTFS-RT ServiceAlerts de GMV/DGA
  (``config.SERVICEALERTS_ENDPOINTS``), descargado bajo demanda con
  el cliente/caché/backoff de siempre (familia ``servicealerts``,
  TTL ~90 s, foto buena compartida como vehículos/llegadas). El
  registrador no lo sondea: solo se pide cuando alguien abre Avisos.
- Tren: alertas de Renfe ya filtradas a Aragón/C1/Regional por
  ``app.cercanias.alertas()`` (feed nacional alerts.pb; fuera de
  Aragón no sale nada). Atribución CC BY 4.0 obligatoria.

Nunca se inventa: un route_id/stop_id/trip_id que no casa con los
datasets se enseña crudo y rotulado «sin identificar»; si una
fuente no responde se dice que no se pudo comprobar, jamás «sin
avisos». Las alertas ya terminadas no se enseñan (como en Renfe);
las futuras sí, tras las vigentes.
"""
from __future__ import annotations

import time
from datetime import datetime

from .. import cercanias as cercanias
from .. import desvios_oficiales
from .. import config as config
from . import cliente as cliente
from . import identidad as identidad

FAMILIA = "servicealerts"
TTL_SEGUNDOS = 90
_ESPERA_FRIO_SEGUNDOS = 2.5
_TIMEOUT_SEGUNDOS = 5
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Accept": "*/*",
}

# Enums GTFS-RT Alert (cause/effect/severity_level) en palabras.
# El número crudo se conserva en causa/efecto/severidad; el texto
# es solo su traducción, None si el feed manda un valor no conocido.
CAUSAS = {
    1: "Causa desconocida",
    2: "Otra causa",
    3: "Problema técnico",
    4: "Huelga",
    5: "Manifestación",
    6: "Accidente",
    7: "Festivo",
    8: "Meteorología",
    9: "Mantenimiento",
    10: "Obras",
    11: "Actividad policial",
    12: "Emergencia médica",
}
EFECTOS = {
    1: "Sin servicio",
    2: "Servicio reducido",
    3: "Retrasos importantes",
    4: "Desvío",
    5: "Servicio adicional",
    6: "Servicio modificado",
    7: "Otro efecto",
    8: "Efecto desconocido",
    9: "Parada trasladada",
    10: "Sin efecto en el servicio",
    11: "Problema de accesibilidad",
}
SEVERIDADES = {
    1: "Informativo",
    2: "Informativo",
    3: "Aviso",
    4: "Grave",
}


def _texto_traduccion(campo):
    """Texto en español de un TranslatedString GTFS-RT, o None."""
    if campo is None:
        return None
    mejor = None
    for traduccion in campo.translation:
        if traduccion.language and traduccion.language.startswith("es"):
            return traduccion.text or None
        if mejor is None and traduccion.text:
            mejor = traduccion.text
    return mejor


def _iso(timestamp):
    if not timestamp:
        return None
    return datetime.fromtimestamp(
        int(timestamp), config.ZONA_HORARIA).isoformat()


def _hora(timestamp):
    if not timestamp:
        return None
    return datetime.fromtimestamp(
        int(timestamp), config.ZONA_HORARIA).strftime("%H:%M:%S")


def _sin_duplicadas(items, clave):
    vistas = set()
    resultado = []
    for item in items:
        valor = item.get(clave)
        if valor in vistas:
            continue
        vistas.add(valor)
        resultado.append(item)
    return resultado


def _ruta_payload(route_id):
    info = identidad.info_ruta(route_id)
    if info is None:
        return {
            "route_id": route_id,
            "concesion": None,
            "linea": None,
            "nombre": None,
            "identificada": False,
            "etiqueta": "Ruta %s (sin identificar)" % route_id,
        }
    nombre = info.get("long_name") or None
    return {
        "route_id": route_id,
        "concesion": info["concesion"],
        "linea": info["linea"],
        "nombre": nombre,
        "identificada": True,
        "etiqueta": ("%s · %s" % (info["linea"], nombre)
                     if nombre else info["linea"]),
    }


def _parada_payload(stop_id):
    info = identidad.info_parada(stop_id)
    if info is None:
        return {
            "stop_id": stop_id,
            "nombre": None,
            "concesiones": [],
            "identificada": False,
            "etiqueta": "Parada %s (sin identificar)" % stop_id,
        }
    return {
        "stop_id": stop_id,
        "nombre": info["nombre"],
        "concesiones": info["concesiones"],
        "identificada": True,
        "etiqueta": info["nombre"],
    }


def _viaje_payload(trip_id, route_id=None):
    info = identidad.info_viaje(trip_id)
    if info is None:
        return {
            "trip_id": trip_id,
            "route_id": route_id,
            "concesion": None,
            "linea": None,
            "destino": None,
            "identificada": False,
            "etiqueta": "Expedición %s (sin identificar)" % trip_id,
        }
    etiqueta = info["linea"]
    if info.get("destino"):
        etiqueta = "%s hacia %s" % (info["linea"], info["destino"])
    return {
        "trip_id": trip_id,
        "route_id": info["route_id"],
        "concesion": info["concesion"],
        "linea": info["linea"],
        "destino": info.get("destino"),
        "identificada": True,
        "etiqueta": etiqueta,
    }


def _resumen_concesion_linea(rutas, paradas, viajes):
    """Concesión/línea del aviso si es una sola; si afecta a
    varias, None y la lista completa en concesiones/lineas."""
    concesiones = []
    lineas = []
    for ruta in rutas:
        if ruta.get("concesion") \
                and ruta["concesion"] not in concesiones:
            concesiones.append(ruta["concesion"])
        if ruta.get("linea") and ruta["linea"] not in lineas:
            lineas.append(ruta["linea"])
    for viaje in viajes:
        if viaje.get("concesion") \
                and viaje["concesion"] not in concesiones:
            concesiones.append(viaje["concesion"])
        if viaje.get("linea") and viaje["linea"] not in lineas:
            lineas.append(viaje["linea"])
    for parada in paradas:
        for codigo in parada.get("concesiones") or []:
            if codigo not in concesiones:
                concesiones.append(codigo)
    return {
        "concesion": concesiones[0] if len(concesiones) == 1 else None,
        "concesiones": concesiones,
        "linea": lineas[0] if len(lineas) == 1 else None,
        "lineas": lineas,
    }


def _ordenar(avisos):
    """Vigentes primero; dentro, por inicio (sin inicio, primero)."""
    def clave(aviso):
        inicio = aviso.get("inicio")
        try:
            inicio_ts = datetime.fromisoformat(inicio).timestamp() \
                if inicio else 0
        except (TypeError, ValueError):
            inicio_ts = 0
        return (0 if aviso.get("vigente") else 1, inicio_ts,
                aviso.get("titulo") or "")
    return sorted(avisos, key=clave)


def parsear_feed_avisos(feed, ahora=None):
    """Avisos de autobús de un FeedMessage ya parseado.

    Devuelve la lista (vigentes primero, terminadas fuera). Cada
    aviso lleva rutas/paradas/viajes mapeados a concesión/línea/
    nombre cuando casan con los datasets, y crudos rotulados
    «sin identificar» cuando no.
    """
    ahora_ts = int(ahora if ahora is not None else time.time())
    avisos = []
    for entidad in feed.entity:
        if not entidad.HasField("alert"):
            continue
        alerta = entidad.alert
        periodos = []
        for periodo in alerta.active_period:
            periodos.append((
                int(periodo.start) if periodo.HasField("start") else None,
                int(periodo.end) if periodo.HasField("end") else None,
            ))
        if periodos and all(
                fin is not None and fin < ahora_ts
                for _ini, fin in periodos):
            continue  # ya terminada: no se enseña
        vigente = not periodos or any(
            (ini is None or ini <= ahora_ts)
            and (fin is None or fin >= ahora_ts)
            for ini, fin in periodos)
        inicios = [ini for ini, _fin in periodos if ini is not None]
        fines = [fin for _ini, fin in periodos if fin is not None]
        rutas = []
        paradas = []
        viajes = []
        agencias = []
        for informada in alerta.informed_entity:
            if informada.HasField("agency_id") and informada.agency_id:
                if informada.agency_id not in agencias:
                    agencias.append(informada.agency_id)
            if informada.HasField("route_id") and informada.route_id:
                rutas.append(_ruta_payload(str(informada.route_id)))
            if informada.HasField("stop_id") and informada.stop_id:
                paradas.append(_parada_payload(str(informada.stop_id)))
            if informada.HasField("trip") \
                    and informada.trip.HasField("trip_id") \
                    and informada.trip.trip_id:
                route_id = (str(informada.trip.route_id)
                            if informada.trip.HasField("route_id")
                            and informada.trip.route_id else None)
                viajes.append(_viaje_payload(
                    str(informada.trip.trip_id), route_id))
                if route_id:
                    rutas.append(_ruta_payload(route_id))
        rutas = _sin_duplicadas(rutas, "route_id")
        paradas = _sin_duplicadas(paradas, "stop_id")
        viajes = _sin_duplicadas(viajes, "trip_id")
        titulo = _texto_traduccion(
            alerta.header_text
            if alerta.HasField("header_text") else None)
        texto = _texto_traduccion(
            alerta.description_text
            if alerta.HasField("description_text") else None)
        causa = int(alerta.cause) if alerta.HasField("cause") else None
        efecto = (int(alerta.effect)
                  if alerta.HasField("effect") else None)
        severidad = (int(alerta.severity_level)
                     if alerta.HasField("severity_level") else None)
        aviso = {
            "id": str(entidad.id or ""),
            "fuente": "DGA/GMV",
            "modo": "autobus",
            "titulo": titulo,
            "texto": texto,
            "descripcion": texto,
            "causa": causa,
            "causa_texto": CAUSAS.get(causa),
            "efecto": efecto,
            "efecto_texto": EFECTOS.get(efecto),
            "severidad": severidad,
            "severidad_texto": SEVERIDADES.get(severidad),
            "url": _texto_traduccion(
                alerta.url if alerta.HasField("url") else None),
            "inicio": _iso(min(inicios)) if inicios else None,
            "fin": _iso(max(fines)) if fines else None,
            "periodos": [
                {"inicio": _iso(ini), "fin": _iso(fin)}
                for ini, fin in periodos
            ],
            "vigente": vigente,
            "rutas": rutas,
            "paradas": paradas,
            "viajes": viajes,
            "agencias": agencias,
            "atribucion": None,
        }
        aviso.update(_resumen_concesion_linea(rutas, paradas, viajes))
        avisos.append(aviso)
    return _ordenar(avisos)


def obtener_avisos_gmv(ahora=None):
    """(avisos, estado) del feed ServiceAlerts de GMV/DGA.

    Estado honesto: disponible solo si el feed respondió y parseó;
    si no, mensaje de «no se pudo comprobar», nunca «sin avisos».
    """
    ahora_ts = int(ahora if ahora is not None else time.time())
    estado = {
        "fuente": "DGA/GMV",
        "modo": "autobus",
        "disponible": False,
        "actualizado": None,
        "timestamp": None,
        "total": 0,
        "entidades_feed": 0,
        "mensaje": ("No se pudo consultar el feed de avisos de "
                    "autobuses (DGA/GMV); no se puede confirmar "
                    "si hay avisos."),
        "error": None,
    }
    urls = config.fuentes_gtfsrt().get(FAMILIA, [])
    if not urls:
        estado["error"] = "sin_url_configurada"
        return [], estado
    try:
        respuesta = cliente.obtener_respuesta_cacheada(
            urls[0], FAMILIA, TTL_SEGUNDOS, _HEADERS,
            _TIMEOUT_SEGUNDOS, permitir_obsoleta=True,
            espera_frio=_ESPERA_FRIO_SEGUNDOS)
    except Exception as exc:  # nunca tumbar Avisos por el feed
        estado["error"] = type(exc).__name__
        return [], estado
    if respuesta.status_code != 200 or not respuesta.content:
        estado["error"] = ("HTTP %s" % respuesta.status_code
                           if respuesta.status_code else "sin_respuesta")
        return [], estado
    try:
        feed = cliente.parsear_feed(respuesta.content)
        avisos = parsear_feed_avisos(feed, ahora=ahora_ts)
    except Exception as exc:
        estado["error"] = type(exc).__name__
        return [], estado
    timestamp = (int(feed.header.timestamp)
                 if feed.header.HasField("timestamp")
                 and feed.header.timestamp else None)
    if timestamp is None:
        # Sin hora de cabecera: la de la foto/descarga, declarada
        # como actualizado, no como dato del aviso.
        antiguedad = getattr(respuesta, "antiguedad_segundos", None)
        timestamp = ahora_ts - int(antiguedad or 0)
    estado.update({
        "disponible": True,
        "actualizado": _hora(timestamp),
        "timestamp": timestamp,
        "total": len(avisos),
        "entidades_feed": len(feed.entity),
        "mensaje": (None if avisos else
                    "Sin avisos de autobús en el feed de DGA/GMV "
                    "ahora mismo."),
        "error": None,
    })
    return avisos, estado


def _normalizar_aviso_renfe(alerta, ahora_ts):
    """Alerta de cercanias.alertas() con la misma forma que GMV."""
    inicio = alerta.get("inicio")
    fin = alerta.get("fin")

    def _ts(valor):
        try:
            return datetime.fromisoformat(valor).timestamp() \
                if valor else None
        except (TypeError, ValueError):
            return None

    inicio_ts, fin_ts = _ts(inicio), _ts(fin)
    vigente = (inicio_ts is None or inicio_ts <= ahora_ts) and \
        (fin_ts is None or fin_ts >= ahora_ts)
    linea = alerta.get("linea") or alerta.get("tipo_tren")
    rutas = []
    for route_id in alerta.get("rutas") or []:
        rutas.append({
            "route_id": route_id,
            "concesion": cercanias.CONCESION,
            "linea": linea,
            "nombre": None,
            "identificada": bool(linea),
            "etiqueta": (linea if linea else
                         "Ruta %s (sin identificar)" % route_id),
        })
    paradas = []
    for estacion_id in alerta.get("estaciones") or []:
        crudo = str(estacion_id).removeprefix("renfe:")
        est = cercanias.estacion(crudo)
        paradas.append({
            "stop_id": estacion_id,
            "nombre": est["nombre"] if est else None,
            "concesiones": [cercanias.CONCESION],
            "identificada": bool(est),
            "etiqueta": (est["nombre"] if est else
                         "Estación %s (sin identificar)" % crudo),
        })
    viajes = [{
        "trip_id": trip_id,
        "route_id": None,
        "concesion": cercanias.CONCESION,
        "linea": linea,
        "destino": None,
        "identificada": False,
        "etiqueta": "Tren %s" % trip_id,
    } for trip_id in alerta.get("viajes") or []]
    causa = alerta.get("causa")
    efecto = alerta.get("efecto")
    texto = alerta.get("texto") or alerta.get("descripcion")
    return {
        "id": alerta.get("id") or "",
        "fuente": "Renfe",
        "modo": "tren",
        "titulo": alerta.get("titulo"),
        "texto": texto,
        "descripcion": texto,
        "causa": causa,
        "causa_texto": CAUSAS.get(causa),
        "efecto": efecto,
        "efecto_texto": EFECTOS.get(efecto),
        "severidad": None,
        "severidad_texto": None,
        "url": alerta.get("url"),
        "inicio": inicio,
        "fin": fin,
        "periodos": ([{"inicio": inicio, "fin": fin}]
                     if inicio or fin else []),
        "vigente": vigente,
        "rutas": rutas,
        "paradas": paradas,
        "estaciones": list(alerta.get("estaciones") or []),
        "viajes": viajes,
        "agencias": [],
        "concesion": cercanias.CONCESION,
        "concesiones": [cercanias.CONCESION],
        "linea": linea,
        "lineas": [linea] if linea else [],
        "tipo_tren": alerta.get("tipo_tren"),
        "atribucion": cercanias.ATRIBUCION,
    }


def obtener_avisos_renfe(ahora=None):
    """(avisos, estado) de Renfe en Aragón, reutilizando
    cercanias.alertas() (ya filtrado a Aragón/C1/Regional)."""
    ahora_ts = int(ahora if ahora is not None else time.time())
    estado = {
        "fuente": "Renfe",
        "modo": "tren",
        "disponible": False,
        "actualizado": None,
        "timestamp": None,
        "total": 0,
        "entidades_feed": 0,
        "mensaje": ("No se pudo consultar el feed de alertas de "
                    "Renfe; no se puede confirmar si hay avisos "
                    "de tren en Aragón."),
        "error": None,
    }
    try:
        lista, estado_feed = cercanias.alertas()
    except Exception as exc:  # nunca tumbar Avisos por el feed
        estado["error"] = type(exc).__name__
        return [], estado
    avisos = _ordenar([
        _normalizar_aviso_renfe(alerta, ahora_ts) for alerta in lista
    ])
    disponible = bool(estado_feed.get("disponible"))
    estado.update({
        "disponible": disponible,
        "actualizado": estado_feed.get("actualizado"),
        "timestamp": estado_feed.get("timestamp"),
        "total": len(avisos),
        "entidades_feed": int(estado_feed.get("entidades") or 0),
        "error": estado_feed.get("error"),
    })
    if disponible:
        estado["mensaje"] = (
            None if avisos else
            "Sin avisos de trenes en Aragón en el feed de Renfe "
            "ahora mismo.")
    return avisos, estado


def payload_avisos(ahora=None):
    """Payload completo de GET /api/v2/avisos: GMV + Renfe,
    vigentes primero y estado honesto por fuente."""
    ahora_ts = int(ahora if ahora is not None else time.time())
    # Las dos fuentes en paralelo: en serie, la primera carga tras
    # un reinicio sumaba la espera en frío de GMV y la descarga de
    # Renfe (2,7 s en local, mucho más en Render) ocupando un hilo.
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="avisos") as pool:
        futuro_gmv = pool.submit(obtener_avisos_gmv, ahora=ahora_ts)
        futuro_renfe = pool.submit(
            obtener_avisos_renfe, ahora=ahora_ts)
        avisos_gmv, estado_gmv = futuro_gmv.result()
        avisos_renfe, estado_renfe = futuro_renfe.result()
    desvios = desvios_oficiales.avisos_desvios(ahora_ts)
    avisos = _ordenar(desvios + avisos_gmv + avisos_renfe)
    caidas = [estado["fuente"] for estado in (estado_gmv, estado_renfe)
              if not estado["disponible"]]
    if caidas:
        mensaje = (
            "No se pudo comprobar %s; puede haber avisos que no "
            "se ven aquí." % " ni ".join(caidas))
    elif not avisos:
        mensaje = ("Sin avisos ahora mismo en Aragón.")
    else:
        mensaje = None
    return {
        "avisos": avisos,
        "total": len(avisos),
        "fuentes": {
            "gmv": estado_gmv,
            "renfe": estado_renfe,
            "desvios": desvios_oficiales.estado_desvios(len(desvios)),
        },
        "mensaje": mensaje,
        "generado": _iso(ahora_ts),
        "atribucion": cercanias.ATRIBUCION,
        "atribucion_renfe": cercanias.ATRIBUCION,
    }
