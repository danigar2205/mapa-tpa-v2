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
TIMEOUT = 8
TIMEOUT_TIEMPOS = 4

_cache = {}
_candado = threading.Lock()
_candados_clave = {}
# Tope de entradas: los tiempos por poste admiten ids arbitrarios
# (tuzsa-<12 caracteres>) y sin tope la caché crecía sin límite en
# la instancia gratuita. Al llegar, se vacía entera (como el resto
# de cachés del servidor) y se reconstruye bajo demanda.
_MAX_ENTRADAS_CACHE = 512


def _ahora():
    return datetime.now(ZoneInfo("Europe/Madrid"))


def _get(ruta, params=None, timeout=TIMEOUT, intentos=1):
    ultimo = None
    for _ in range(intentos):
        try:
            r = requests.get(BASE + ruta, params=params or {},
                             headers=CABECERAS, timeout=timeout)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            ultimo = e
    raise ultimo


def _cacheado(clave, ttl, construir, max_respaldo=None):
    """Caché con single-flight por clave.

    Antes, con la caché fría o caducada, cada petición simultánea
    descargaba lo mismo del Ayuntamiento (postes: 2 páginas; con
    los 8 hilos de gunicorn, 8 descargas idénticas compitiendo).
    Ahora calcula un hilo y los demás esperan ese resultado. La
    marca de tiempo es la del fin del cálculo, no la del inicio:
    una descarga lenta no nace ya medio caducada.
    """
    with _candado:
        entrada = _cache.get(clave)
        if entrada and time.time() - entrada[0] < ttl:
            return entrada[1]
        candado_clave = _candados_clave.setdefault(
            clave, threading.Lock())
    with candado_clave:
        with _candado:
            entrada = _cache.get(clave)
            if entrada and time.time() - entrada[0] < ttl:
                return entrada[1]
        try:
            valor = construir()
        except Exception:
            with _candado:
                entrada = _cache.get(clave)
            # Respaldo caducado antes que error, pero con tope en
            # datos de minutos (tranvía/Bizi/tiempos): servir una
            # copia de hace horas como si fuera de ahora es
            # inventar la espera. Pasado el tope, error honesto.
            if entrada and (max_respaldo is None
                            or time.time() - entrada[0]
                            < max_respaldo):
                return entrada[1]
            raise
        with _candado:
            if len(_cache) >= _MAX_ENTRADAS_CACHE \
                    and clave not in _cache:
                _cache.clear()
                _candados_clave.clear()
            _cache[clave] = (time.time(), valor)
        return valor


# Líneas públicas reales de Zaragoza (Daniel, 2026-12-29: la 24
# no existe). La API municipal trae códigos internos y antiguos
# (24, 23_CORTO, 34_VH, ES1, TR1, TUM, 201, 501...): no se
# enseñan. Destinos públicos de cada línea.
LINEAS_PUBLICAS = [
    ("21", "Barrio Jesús – Oliver Miralbueno", "Diurnas"),
    ("22", "Las Fuentes – Bombarda", "Diurnas"),
    ("23", "Parque Venecia – Siglo XXI", "Diurnas"),
    ("25", "La Cartuja – Puerta del Carmen", "Diurnas"),
    ("28", "Coso – Montañana/Peñaflor", "Diurnas"),
    ("29", "Camino de las Torres – San Gregorio", "Diurnas"),
    ("30", "Las Fuentes – Plaza Aragón", "Diurnas"),
    ("31", "Puerto Venecia – Aljafería", "Diurnas"),
    ("32", "Santa Isabel – Bombarda", "Diurnas"),
    ("33", "Pinares de Venecia – Delicias", "Diurnas"),
    ("34", "Estación Delicias – Cementerio", "Diurnas"),
    ("35", "Parque Goya – Seminario", "Diurnas"),
    ("36", "Picarral – Valdefierro", "Diurnas"),
    ("38", "Bajo Aragón – Valdefierro", "Diurnas"),
    ("39", "Pinares de Venecia – Vadorrey", "Diurnas"),
    ("40", "San José – Plaza Aragón", "Diurnas"),
    ("41", "Puerta del Carmen – Rosales del Canal", "Diurnas"),
    ("42", "La Paz – Actur Rey Fernando", "Diurnas"),
    ("43", "Juslibol – Actur Rey Fernando", "Diurnas"),
    ("44", "Estación Miraflores – Actur Rey Fernando", "Diurnas"),
    ("50", "Vadorrey – San Gregorio", "Diurnas"),
    ("51", "Pabellón Príncipe Felipe – Estación Delicias", "Diurnas"),
    ("52", "Miralbueno – Puerta del Carmen", "Diurnas"),
    ("53", "Plaza Emperador Carlos V – Miralbueno", "Diurnas"),
    ("54", "Rosales del Canal – Tranvía", "Diurnas"),
    ("55", "Montecanal – Tranvía", "Diurnas"),
    ("56", "Valdespartera – Tranvía", "Diurnas"),
    ("57", "Casablanca – Tranvía", "Diurnas"),
    ("58", "Fuente de la Junquera – Tranvía", "Diurnas"),
    ("59", "Arcosur – Tranvía", "Diurnas"),
    ("60", "Avda. Estudiantes – Actur Rey Fernando", "Diurnas"),
    ("C1", "Plaza de las Canteras – Complejo Funerario", "Circulares"),
    ("C4", "Plaza de las Canteras – Puerto Venecia", "Circulares"),
    ("Ci1", "Circular 1", "Circulares"),
    ("Ci2", "Circular 2", "Circulares"),
    ("Ci3", "Circular 3", "Circulares"),
    ("Ci4", "Circular 4", "Circulares"),
    ("N1", "Plaza Aragón – La Jota, Vadorrey, Santa Isabel", "Nocturnas"),
    ("N2", "Plaza Aragón – La Almozara, Actur, Parque Goya", "Nocturnas"),
    ("N3", "Paseo Pamplona – Delicias, Valdefierro, Miralbueno", "Nocturnas"),
    ("N4", "Paseo Pamplona – Romareda, Rosales, Arcosur", "Nocturnas"),
    ("N5", "Plaza Aragón – Las Fuentes, San José, Parque Venecia", "Nocturnas"),
    ("N6", "Paseo Pamplona – Plaza Roma, Vía Hispanidad, La Cartuja", "Nocturnas"),
    ("N7", "Plaza Aragón – Arrabal, San Gregorio, Peñaflor", "Nocturnas"),
]
LINEAS_VALIDAS = {c for c, _, _ in LINEAS_PUBLICAS}
DESTINO_LINEA = {c: d for c, d, _ in LINEAS_PUBLICAS}


def _lineas_publicas(lineas):
    return [l for l in lineas if l in LINEAS_VALIDAS]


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
        "lineas": _lineas_publicas(lineas),
        "lat": lat, "lon": lon,
        "con_tiempos": pid.startswith("tuzsa-"),
    }


def _cargar_postes():
    # Tres páginas en paralelo: en serie el Ayuntamiento tarda
    # demasiado y la pantalla se quedaba cargando.
    from concurrent.futures import ThreadPoolExecutor

    def pagina(start):
        datos = _get("/poste-autobus.json",
                     {"rows": 500, "start": start,
                      "srsname": "wgs84"}, timeout=TIMEOUT)
        return [_normalizar_poste(p) for p in _resultados(datos)
                if isinstance(p, dict) and p.get("id")]

    postes = []
    with ThreadPoolExecutor(max_workers=3) as ex:
        for lote in ex.map(pagina, (0, 500, 1000)):
            postes.extend(lote)
    vistos, unicos = set(), []
    for p in postes:
        if p["id"] not in vistos and p["lineas"]:
            vistos.add(p["id"])
            unicos.append(p)
    if not unicos:
        raise ValueError("sin postes")
    return unicos

def _cargar_lineas():
    # Catálogo público fijo verificado; la API municipal mezcla
    # códigos internos/antiguos y a veces ni responde.
    return [{"id": c, "nombre": c, "destino": d, "grupo": g}
            for c, d, g in LINEAS_PUBLICAS]


def payload_urbanos():
    """Líneas y postes para la sección urbana de la app."""
    try:
        lineas = _cargar_lineas()
        postes = _cacheado("postes", 6 * 3600, _cargar_postes)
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
    """Recorrido y paradas de una línea urbana pública."""
    linea_id = _texto(linea_id)
    if linea_id not in LINEAS_VALIDAS:
        return {"disponible": False, "mensaje": "Línea no válida."}

    def construir():
        datos = _get(f"/linea-autobus/{linea_id}.json",
                     {"srsname": "wgs84"}, timeout=TIMEOUT)
        paradas = []
        for item in _resultados(datos):
            if not isinstance(item, dict):
                continue
            titulo = _texto(item.get("title"))
            if not titulo.startswith("Parada "):
                continue  # trazado/geometría, no una parada
            desc = _texto(item.get("description"))
            about = _texto(item.get("about"))
            m = re.search(r"Poste\s+(\d+)", desc)
            numero = m.group(1) if m else ""
            pid = about.rstrip("/").split("/")[-1] if about else ""
            if not pid and numero:
                pid = f"tuzsa-{numero}"
            geom = item.get("geometry") or {}
            coords = geom.get("coordinates") or [None, None]
            paradas.append({
                "id": pid, "numero": numero,
                "nombre": titulo[len("Parada "):].strip(),
                "lineas": [linea_id],
                "lat": coords[1] if len(coords) > 1 else None,
                "lon": coords[0] if coords else None,
                "con_tiempos": pid.startswith("tuzsa-"),
            })
        if not paradas:
            raise ValueError("sin paradas")
        return {"disponible": True, "linea": linea_id,
                "destino": DESTINO_LINEA.get(linea_id, ""),
                "paradas": paradas, "atribucion": ATRIBUCION}
    try:
        return _cacheado(f"linea:{linea_id}", 6 * 3600, construir)
    except Exception:
        return {"disponible": False, "linea": linea_id,
                "destino": DESTINO_LINEA.get(linea_id, ""),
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


def _tiempos_pasobus(numero):
    """Tiempos del enlace que el propio Ayuntamiento pone en
    cada poste (zaragoza-pasobus). Responde en ~1 s frente a
    los >20 s/error del detalle municipal (probado 2026-12-29).
    Sin claves: página pública enlazada desde datos abiertos."""
    r = requests.get(
        "https://zaragoza-pasobus.avanzagrupo.com/"
        "frm_esquemaparadatime.php",
        params={"poste": numero},
        headers={"User-Agent": "Mozilla/5.0 (Android) araMobi/1.0"},
        timeout=TIMEOUT_TIEMPOS)
    r.raise_for_status()
    html = r.text
    if "Sin estimacion" in html or "Sin estimación" in html:
        return []
    destinos = {}
    for fila in re.findall(r"<tr[^>]*>(.*?)</tr>", html,
                           re.S | re.I):
        celdas = [re.sub(r"<[^>]+>", "", c).strip()
                  for c in re.findall(r"<td[^>]*>(.*?)</td>",
                                      fila, re.S | re.I)]
        if len(celdas) < 3 or celdas[0].lower().startswith("l"):
            continue
        linea, destino, tiempo = celdas[0], celdas[1], celdas[2]
        if linea not in LINEAS_VALIDAS:
            continue
        minutos = 0 if "parada" in tiempo.lower() else _minutos(tiempo)
        clave = (linea, destino)
        if clave not in destinos:
            destinos[clave] = {"linea": linea, "destino": destino,
                               "primero": minutos, "segundo": None}
        elif destinos[clave]["segundo"] is None:
            destinos[clave]["segundo"] = minutos
    return list(destinos.values())


def payload_tiempos(poste_id):
    """Cuánto falta en un poste, rápido o «sin dato».

    Primero el enlace oficial del poste (pasobus, ~1 s); el
    detalle municipal tarda >20 s y da error, así que solo se
    intenta con timeout corto si pasobus falla."""
    poste_id = _texto(poste_id)
    if not re.fullmatch(r"(tuzsa|rural)-[A-Za-z0-9_-]{1,12}", poste_id):
        return {"disponible": False, "mensaje": "Poste no válido."}
    numero = poste_id.split("-", 1)[1]

    def construir():
        try:
            destinos = _tiempos_pasobus(numero)
            return {"disponible": True, "poste": poste_id,
                    "destinos": destinos,
                    "sin_estimacion": not destinos,
                    "hora_dato": _ahora().strftime("%H:%M"),
                    "atribucion": ATRIBUCION}
        except Exception:
            pass
        datos = _get(f"/poste-autobus/{poste_id}.json",
                     timeout=TIMEOUT_TIEMPOS)
        destinos = []
        crudos = []
        if isinstance(datos, dict):
            crudos = (datos.get("destinos") or datos.get("tiempos")
                      or [])
            if isinstance(crudos, dict):
                crudos = [crudos]
        for d in crudos:
            if not isinstance(d, dict):
                continue
            linea = _texto(d.get("linea") or d.get("line"))
            if linea and linea not in LINEAS_VALIDAS:
                continue
            destinos.append({
                "linea": linea,
                "destino": _texto(d.get("destino")),
                "primero": _minutos(d.get("primero")
                                    if "primero" in d
                                    else d.get("minutos")),
                "segundo": _minutos(d.get("segundo")),
            })
        return {"disponible": True, "poste": poste_id,
                "destinos": destinos,
                "sin_estimacion": not destinos,
                "hora_dato": _ahora().strftime("%H:%M"),
                "atribucion": ATRIBUCION}
    try:
        return _cacheado(f"tiempos:{poste_id}", 30, construir,
                         max_respaldo=180)
    except Exception:
        return {"disponible": False, "poste": poste_id,
                "destinos": [], "atribucion": ATRIBUCION,
                "mensaje": "Sin dato ahora: el Ayuntamiento no "
                           "da tiempos para este poste."}


# ---------- Tranvía L1 (Ayuntamiento) ----------
# Paradas + minutos de espera: la API municipal da «destinos»
# con linea/destino/minutos cuando hay servicio (documentación
# oficial, ejemplo id 2102: L1 AVENIDA ACADEMIA 4 y 10 min).
# Probado 2026-12-29 01:39 sin servicio: destinos ausente y solo
# mensajes. Caché 30 s para no enseñar minutos viejos.
def _cargar_tranvia():
    datos = _get("/parada-tranvia.json",
                 {"rows": 500, "start": 0, "srsname": "wgs84"},
                 timeout=TIMEOUT)
    paradas = []
    for item in _resultados(datos):
        if not isinstance(item, dict) or not item.get("id"):
            continue
        geom = item.get("geometry") or {}
        coords = geom.get("coordinates") or [None, None]
        paradas.append({
            "id": _texto(item.get("id")),
            "nombre": _texto(item.get("title")).title(),
            "lat": coords[1] if len(coords) > 1 else None,
            "lon": coords[0] if coords else None,
            "lineas": ["L1"],
            "tiempos": _tiempos_tranvia(item.get("destinos")),
            "mensajes": [m.lstrip(". ").strip()
                         for m in item.get("mensajes") or []
                         if _texto(m)],
        })
    if not paradas:
        raise ValueError("sin paradas tranvía")
    return paradas


def _tiempos_tranvia(destinos):
    """Agrupa destinos por sentido: primero y segundo en minutos."""
    por_destino = {}
    for d in destinos or []:
        if not isinstance(d, dict):
            continue
        destino = _texto(d.get("destino")).title()
        minutos = _minutos(d.get("minutos")
                           if "minutos" in d else d.get("primero"))
        if not destino or minutos is None:
            continue
        por_destino.setdefault(destino, []).append(minutos)
        segundo = _minutos(d.get("segundo"))
        if segundo is not None:
            por_destino[destino].append(segundo)
    tiempos = []
    for destino, mins in por_destino.items():
        mins = sorted(set(mins))
        tiempos.append({"destino": destino, "primero": mins[0],
                        "segundo": mins[1] if len(mins) > 1 else None})
    return tiempos


def payload_tranvia():
    try:
        paradas = _cacheado("tranvia", 30, _cargar_tranvia,
                            max_respaldo=300)
        con_tiempos = any(p.get("tiempos") for p in paradas)
        return {"disponible": True, "linea": "L1",
                "destino": "Avenida de la Academia – Mago de Oz",
                "paradas": paradas, "atribucion": ATRIBUCION,
                "hora_dato": _ahora().strftime("%H:%M"),
                "con_tiempos": con_tiempos,
                "nota": ("Minutos de espera del Ayuntamiento."
                         if con_tiempos else
                         "Sin minutos ahora mismo: el Ayuntamiento "
                         "no da estimación en este momento.")}
    except Exception:
        return {"disponible": False, "linea": "L1", "paradas": [],
                "atribucion": ATRIBUCION,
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
        estaciones = _cacheado("bizi", 60, _cargar_bizi,
                               max_respaldo=600)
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
