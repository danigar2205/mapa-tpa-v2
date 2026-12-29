"""Autobuses urbanos de Zaragoza desde la API oficial de datos
abiertos del Ayuntamiento de Zaragoza (2026-12-29, orden de Daniel).

Solo esa fuente: líneas, postes, recorridos y tiempos de espera
por poste. Nada de conexiones privadas anteriores. Sin GPS de
autobuses ni horarios programados: la fuente no los da. Si la API
municipal no responde, se dice «sin dato ahora», nunca se inventan
minutos. Caché prudente para no martillear la API municipal:
líneas/postes 6 h, recorrido 6 h, tiempos 30 s por poste.
Atribución: Ayuntamiento de Zaragoza, datos abiertos.
"""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

BASE = ("https://www.zaragoza.es/sede/servicio/"
        "urbanismo-infraestructuras/transporte-urbano")
ATRIBUCION = "Datos: Ayuntamiento de Zaragoza, datos abiertos."
CABECERAS = {"User-Agent": "araMobi/1.0 (proyecto independiente; "
                           "datos abiertos Ayuntamiento de Zaragoza)",
             "Accept": "application/json"}
TIMEOUT = 20

_cache = {}
_candado = threading.Lock()


def _ahora():
    return datetime.now(ZoneInfo("Europe/Madrid"))


def _get(ruta, params=None):
    ultimo = None
    for _ in range(2):
        try:
            r = requests.get(BASE + ruta, params=params or {},
                             headers=CABECERAS, timeout=TIMEOUT)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            ultimo = e
    raise ultimo


def _cacheado(clave, ttl, construir):
    ahora = time.time()
    with _candado:
        entrada = _cache.get(clave)
        if entrada and ahora - entrada[0] < ttl:
            return entrada[1]
    valor = construir()
    with _candado:
        _cache[clave] = (ahora, valor)
    return valor


def _resultados(datos):
    if isinstance(datos, dict):
        for clave in ("result", "results", "data", "items"):
            if isinstance(datos.get(clave), list):
                return datos[clave]
        return [datos]
    return datos if isinstance(datos, list) else []


def _texto(valor):
    return str(valor).strip() if valor is not None else ""


def _lineas_de_poste(p):
    lineas = p.get("lineas") or p.get("lines") or []
    if isinstance(lineas, str):
        lineas = re.split(r"[,\s]+", lineas)
    salida = []
    for lin in lineas:
        if isinstance(lin, dict):
            nombre = _texto(lin.get("title") or lin.get("nombre")
                            or lin.get("id"))
        else:
            nombre = _texto(lin)
        if nombre and nombre not in salida:
            salida.append(nombre)
    return salida


def _normalizar_poste(p):
    pid = _texto(p.get("id"))
    numero = pid.split("-")[-1] if "-" in pid else pid
    geom = p.get("geometry") or {}
    coords = geom.get("coordinates") if isinstance(geom, dict) else None
    lat = lon = None
    if isinstance(coords, (list, tuple)) and len(coords) >= 2:
        lon, lat = coords[0], coords[1]
    titulo = _texto(p.get("title") or p.get("nombre")
                    or p.get("name"))
    lineas = _lineas_de_poste(p)
    m = re.search(r"\(([^)]+)\)\s*(.*?)\s*L[ií]neas?:\s*(.+)$",
                  titulo)
    if m:
        numero = m.group(1).strip() or numero
        titulo = m.group(2).strip()
        if not lineas:
            lineas = [x.strip() for x in
                      re.split(r"[,\s]+", m.group(3)) if x.strip()]
    return {
        "id": pid,
        "numero": numero,
        "nombre": titulo,
        "lineas": lineas,
        "lat": lat, "lon": lon,
        "con_tiempos": pid.startswith("tuzsa-"),
    }


def _cargar_postes():
    postes = []
    for start in (0, 500, 1000):
        datos = _get("/poste-autobus.json",
                     {"rows": 500, "start": start,
                      "srsname": "wgs84"})
        lote = [_normalizar_poste(p) for p in _resultados(datos)
                if isinstance(p, dict) and p.get("id")]
        postes.extend(lote)
        if len(lote) < 500:
            break
    vistos, unicos = set(), []
    for p in postes:
        if p["id"] not in vistos:
            vistos.add(p["id"])
            unicos.append(p)
    return unicos


def _cargar_lineas():
    datos = _get("/linea-autobus.json",
                 {"rows": 500, "srsname": "wgs84"})
    lineas = []
    for lin in _resultados(datos):
        if isinstance(lin, str):
            nombre = lin.rstrip("/").split("/")[-1]
            if nombre:
                lineas.append({"id": nombre, "nombre": nombre})
            continue
        if not isinstance(lin, dict):
            continue
        nombre = _texto(lin.get("title") or lin.get("nombre")
                        or lin.get("id"))
        if nombre:
            lineas.append({"id": _texto(lin.get("id")) or nombre,
                           "nombre": nombre})
    if not lineas:
        # Respaldo: derivar de los postes, sin inventar recorridos.
        nombres = sorted({l for p in _cargar_postes()
                          for l in p["lineas"]},
                         key=lambda x: (len(x), x))
        lineas = [{"id": n, "nombre": n} for n in nombres]
    return lineas


def payload_urbanos():
    """Líneas y postes para la sección urbana de la app."""
    try:
        try:
            lineas = _cacheado("lineas", 6 * 3600, _cargar_lineas)
        except Exception:
            lineas = []
        postes = _cacheado("postes", 6 * 3600, _cargar_postes)
        if not lineas:
            nombres = sorted({l for p in postes for l in p["lineas"]},
                             key=lambda x: (len(x), x))
            lineas = [{"id": n, "nombre": n} for n in nombres]
        return {"disponible": True, "lineas": lineas,
                "postes": postes, "atribucion": ATRIBUCION,
                "nota": "Cuánto falta en cada poste según el "
                        "Ayuntamiento. Sin posición GPS de los "
                        "autobuses ni horarios programados."}
    except Exception:
        return {"disponible": False, "lineas": [], "postes": [],
                "atribucion": ATRIBUCION,
                "mensaje": "Sin dato ahora: la API del "
                           "Ayuntamiento no responde."}


def payload_linea(linea_id):
    """Recorrido y paradas de una línea urbana."""
    linea_id = _texto(linea_id)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,12}", linea_id):
        return {"disponible": False, "mensaje": "Línea no válida."}

    def construir():
        datos = _get(f"/linea-autobus/{linea_id}.json",
                     {"srsname": "wgs84"})
        paradas = []
        for p in _resultados(datos):
            if isinstance(p, dict):
                np = _normalizar_poste(p)
                if np["nombre"] or np["id"]:
                    paradas.append(np)
        # La respuesta puede traer la línea con sus postes dentro.
        if isinstance(datos, dict):
            for clave in ("postes", "paradas", "stops"):
                for p in datos.get(clave) or []:
                    if isinstance(p, dict):
                        paradas.append(_normalizar_poste(p))
        return {"disponible": True, "linea": linea_id,
                "paradas": paradas, "atribucion": ATRIBUCION}
    try:
        return _cacheado(f"linea:{linea_id}", 6 * 3600, construir)
    except Exception:
        return {"disponible": False, "linea": linea_id,
                "paradas": [], "atribucion": ATRIBUCION,
                "mensaje": "Sin dato ahora: la API del "
                           "Ayuntamiento no responde."}


def _minutos(valor):
    """Minutos tal como los da la fuente; None si no consta."""
    if valor is None:
        return None
    texto = _texto(valor).lower()
    if not texto or texto in ("-", "sin estimación", "sin estimacion"):
        return None
    m = re.search(r"\d+", texto)
    return int(m.group()) if m else None


def payload_tiempos(poste_id):
    """Cuánto falta en un poste, con hora del dato."""
    poste_id = _texto(poste_id)
    if not re.fullmatch(r"(tuzsa|rural)-[A-Za-z0-9_-]{1,12}", poste_id):
        return {"disponible": False, "mensaje": "Poste no válido."}

    def construir():
        datos = _get(f"/poste-autobus/{poste_id}.json")
        destinos = []
        crudos = []
        if isinstance(datos, dict):
            crudos = (datos.get("destinos") or datos.get("tiempos")
                      or datos.get("result") or [])
            if isinstance(crudos, dict):
                crudos = [crudos]
        for d in crudos:
            if not isinstance(d, dict):
                continue
            destinos.append({
                "linea": _texto(d.get("linea") or d.get("line")
                                or d.get("title")),
                "destino": _texto(d.get("destino")
                                  or d.get("destination")),
                "primero": _minutos(d.get("primero")
                                    if "primero" in d
                                    else d.get("minutos")),
                "segundo": _minutos(d.get("segundo")),
            })
        return {"disponible": True, "poste": poste_id,
                "nombre": _texto(datos.get("title"))
                if isinstance(datos, dict) else "",
                "destinos": destinos,
                "hora_dato": _ahora().strftime("%H:%M"),
                "atribucion": ATRIBUCION}
    try:
        return _cacheado(f"tiempos:{poste_id}", 30, construir)
    except Exception:
        return {"disponible": False, "poste": poste_id,
                "destinos": [], "atribucion": ATRIBUCION,
                "mensaje": "Sin dato ahora: la API del "
                           "Ayuntamiento no responde."}


# ---------- Bizi: GBFS oficial + estadísticas propias ----------
# Fuente en tiempo real: feed GBFS oficial del sistema público
# (zaragoza.publicbikesystem.net), el mismo que cita
# BiciDashboard/datosbizi.com como fuente primaria. Sus
# estadísticas históricas no se copian: no constan condiciones
# claras de reutilización, así que la app enlaza a datosbizi.com
# y guarda histórico propio en Redis desde el 2026-12-29.
GBFS = "https://zaragoza.publicbikesystem.net/customer/gbfs/v2"
ATRIBUCION_BIZI = "Datos: Ayuntamiento de Zaragoza, datos abiertos (Bizi)."


def _cargar_bizi():
    """Estaciones Bizi desde la API oficial del Ayuntamiento."""
    estaciones = []
    for start in (0, 500):
        datos = _get("/../estacion-bicicleta.json",
                     {"rows": 500, "start": start,
                      "srsname": "wgs84"})
        lote = _resultados(datos)
        for e in lote:
            if not isinstance(e, dict):
                continue
            geom = e.get("geometry") or {}
            coords = geom.get("coordinates") or [None, None]
            estaciones.append({
                "id": _texto(e.get("id")),
                "nombre": _texto(e.get("title")),
                "lat": coords[1] if len(coords) > 1 else None,
                "lon": coords[0] if coords else None,
                "capacidad": None,
                "bicis": e.get("bicisDisponibles"),
                "anclajes_libres": e.get("anclajesDisponibles"),
                "operativa": _texto(e.get("estado")) == "IN_SERVICE",
                "actualizado": _texto(e.get("lastUpdated")),
            })
        if len(lote) < 500:
            break
    estaciones.sort(key=lambda x: x["nombre"])
    _registrar_bizi(estaciones)
    return estaciones


def _redis():
    try:
        import redis as redis_lib
        from . import config as _config
        url = _config.REGISTRO_VIVO_REDIS_URL
        if not url:
            return None
        return redis_lib.from_url(url, socket_timeout=3,
                                  decode_responses=True)
    except Exception:
        return None


def _registrar_bizi(estaciones):
    """Histórico propio desde hoy: media por estación y hora."""
    cliente = _redis()
    if cliente is None:
        return
    try:
        ahora = _ahora()
        marca = ahora.strftime("%Y-%m-%dT%H")
        ultimo = cliente.get("mapa-tpa:bizi-ultimo-registro")
        if ultimo == marca:
            return
        tubo = cliente.pipeline()
        tubo.set("mapa-tpa:bizi-ultimo-registro", marca)
        tubo.setnx("mapa-tpa:bizi-historico-desde",
                   ahora.strftime("%Y-%m-%d"))
        for e in estaciones:
            if e["bicis"] is None:
                continue
            campo = f"{e['id']}|{ahora.hour}"
            tubo.hincrbyfloat("mapa-tpa:bizi-suma", campo,
                              float(e["bicis"]))
            tubo.hincrby("mapa-tpa:bizi-muestras", campo, 1)
        tubo.execute()
    except Exception:
        pass


def payload_bizi():
    try:
        estaciones = _cacheado("bizi", 60, _cargar_bizi)
        return {"disponible": True, "estaciones": estaciones,
                "hora_dato": _ahora().strftime("%H:%M"),
                "atribucion": ATRIBUCION_BIZI}
    except Exception:
        return {"disponible": False, "estaciones": [],
                "atribucion": ATRIBUCION_BIZI,
                "mensaje": "Sin dato ahora: el feed oficial de "
                           "Bizi no responde."}


def payload_bizi_estadisticas(estacion_id=""):
    """Estadísticas con el histórico propio guardado desde hoy.

    Sin histórico oficial reutilizable constatado: se rotula
    desde cuándo hay datos propios y se enlaza a datosbizi.com
    para el histórico largo."""
    cliente = _redis()
    desde = None
    horas = []
    if cliente is not None:
        try:
            desde = cliente.get("mapa-tpa:bizi-historico-desde")
            suma = cliente.hgetall("mapa-tpa:bizi-suma") or {}
            muestras = cliente.hgetall("mapa-tpa:bizi-muestras") or {}
            por_hora = {}
            for campo, total in suma.items():
                sid, _, hora = campo.partition("|")
                if estacion_id and sid != str(estacion_id):
                    continue
                n = int(muestras.get(campo) or 0)
                if n:
                    por_hora.setdefault(int(hora), []).append(
                        float(total) / n)
            horas = [{"hora": h,
                      "bicis_media": round(sum(v) / len(v), 1),
                      "estaciones": len(v)}
                     for h, v in sorted(por_hora.items())]
        except Exception:
            pass
    return {
        "desde": desde,
        "estacion": estacion_id or None,
        "por_hora": horas,
        "nota": ("Histórico propio de araMobi desde "
                 + (desde or "hoy")
                 + ", sin pasado inventado. Histórico largo: "
                   "datosbizi.com (BiciDashboard)."),
        "enlace_historico": "https://datosbizi.com",
        "atribucion": ATRIBUCION_BIZI,
    }
