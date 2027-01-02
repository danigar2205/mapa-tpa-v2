"""Autobuses urbanos de Zaragoza (2026-12-29, orden de Daniel).

Postes y tiempos de espera: API oficial de datos abiertos del
Ayuntamiento de Zaragoza y enlace público de tiempos que el
propio Ayuntamiento pone en cada poste. Nada de conexiones
privadas anteriores. El orden de paradas por sentido sale del
GTFS oficial de Avanza en el NAP (ver urbanos_orden.py): la
API municipal de línea es de 2013 y mezcla sentidos y líneas.
Sin GPS de autobuses ni horarios programados. Si una fuente
no responde, se dice «sin dato ahora», nunca se inventan
minutos. Caché prudente: postes 6 h, tiempos 30 s por poste.
"""
from __future__ import annotations

import math
import re
import threading
import time
import json
import unicodedata
from pathlib import Path
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

BASE = ("https://www.zaragoza.es/sede/servicio/"
        "urbanismo-infraestructuras/transporte-urbano")
ATRIBUCION = "Datos: Ayuntamiento de Zaragoza, datos abiertos."
CABECERAS = {"User-Agent": "araMobi/1.0 (proyecto independiente; "
                           "datos abiertos Ayuntamiento de Zaragoza)",
             "Accept": "application/json"}
TIMEOUT = (3, 6)
TIMEOUT_TIEMPOS = 4

_cache = {}
_candado = threading.Lock()
_candados_clave = {}
_fallos_cache = {}
# Tope de entradas: los tiempos por poste admiten ids arbitrarios
# (tuzsa-<12 caracteres>) y sin tope la caché crecía sin límite en
# la instancia gratuita. Al llegar, se vacía entera (como el resto
# de cachés del servidor) y se reconstruye bajo demanda.
_MAX_ENTRADAS_CACHE = 512
# Una sola búsqueda municipal a la vez: teclear no debe crear
# decenas de hilos esperando al Ayuntamiento y saturar Render.
_candado_busqueda_zgz = threading.Lock()

_DATOS = Path(__file__).resolve().parent.parent / "data"
_CATALOGOS = {}


def _catalogo(nombre, clave):
    if nombre not in _CATALOGOS:
        try:
            _CATALOGOS[nombre] = json.loads(
                (_DATOS / nombre).read_text(encoding="utf-8"))[clave]
        except Exception:
            _CATALOGOS[nombre] = []
    return _CATALOGOS[nombre]


def _ahora():
    return datetime.now(ZoneInfo("Europe/Madrid"))


def texto_bicis(n):
    """«1 bici» / «3 bicis»: el plural correcto en cada detalle."""
    return f"{n} bici" if n == 1 else f"{n} bicis"


def texto_anclajes(n):
    """«1 anclaje libre» / «3 anclajes libres»."""
    return (f"{n} anclaje libre" if n == 1
            else f"{n} anclajes libres")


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


def _cacheado(clave, ttl, construir, max_respaldo=None, esperar=True):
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
    if not esperar:
        # Cerca-de en frío: nunca construir en el hilo de la
        # petición. Si nadie descarga, se lanza en segundo plano
        # y se sirve respaldo/catálogo guardado al momento.
        if candado_clave.acquire(blocking=False):
            def _fondo():
                try:
                    _cacheado_con_candado(
                        clave, ttl, construir, max_respaldo,
                        candado_clave, False)
                except Exception:
                    pass
                finally:
                    candado_clave.release()
            threading.Thread(target=_fondo, daemon=True,
                             name="municipal-" + clave).start()
        with _candado:
            entrada = _cache.get(clave)
        if entrada and (max_respaldo is None or time.time() - entrada[0] < max_respaldo):
            return entrada[1]
        raise RuntimeError('fuente municipal cargando')
    return _cacheado_con_candado(clave, ttl, construir, max_respaldo, candado_clave, esperar)


def _cacheado_con_candado(clave, ttl, construir, max_respaldo, candado_clave, esperar):
    if esperar:
        candado_clave.acquire()
    try:
        with _candado:
            entrada = _cache.get(clave)
            if entrada and time.time() - entrada[0] < ttl:
                return entrada[1]
            fallo = _fallos_cache.get(clave)
            if fallo and time.time() - fallo < 20:
                if entrada and (max_respaldo is None or time.time() - entrada[0] < max_respaldo):
                    return entrada[1]
                raise RuntimeError('fuente municipal sin dato ahora')
        try:
            valor = construir()
        except Exception:
            with _candado:
                _fallos_cache[clave] = time.time()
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
    finally:
        if esperar:
            candado_clave.release()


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
    ("C1", "Plaza de las Canteras – Complejo Funerario", "Cortas"),
    ("C4", "Plaza de las Canteras – Puerto Venecia", "Cortas"),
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

# Color identificativo de cada línea del sistema de información
# implantado por Ayuntamiento/Avanza el 26-04-2019. Ci3/Ci4 y la
# 60 son posteriores: llevan el color con el que se señalizan hoy.
# C1/C4 son líneas cortas/lanzadera, no circulares; las circulares
# son Ci1-Ci4 (Daniel, 2026-12-30).
COLORES_LINEAS_URBANAS = {
    "21": "#978585", "22": "#048A93", "23": "#508A33", "25": "#EAA200",
    "28": "#C58403", "29": "#F4C100", "30": "#13B7D4", "31": "#D21B1C",
    "32": "#E6659F", "33": "#C5CD01", "34": "#7A1142", "35": "#435C9E",
    "36": "#0293D1", "38": "#8BA715", "39": "#6F58A0", "40": "#A61264",
    "41": "#CE9D47", "42": "#14B6C1", "43": "#F8AD12", "44": "#2CA737",
    "50": "#C12D78", "51": "#DD5250", "52": "#0F6255", "53": "#DC0F66",
    "54": "#D94318", "55": "#553580", "56": "#13A993", "57": "#0C422A",
    "58": "#008045", "59": "#A5C711", "60": "#472565", "C1": "#91960C",
    "C4": "#8B4896", "Ci1": "#ED6C10", "Ci2": "#6F2283", "Ci3": "#AF1380",
    "Ci4": "#2B4B88", "N1": "#9DC418", "N2": "#ED6669", "N3": "#009FE3",
    "N4": "#E6007E", "N5": "#EAA200", "N6": "#4BB57C", "N7": "#FFED00",
}


def color_linea_urbana(linea):
    return COLORES_LINEAS_URBANAS.get(_texto(linea), "#1463A5")


def _lineas_publicas(lineas):
    return [l for l in lineas if l in LINEAS_VALIDAS]


_LINEA_POR_MAYUSCULAS = {c.upper(): c for c, _d, _g in LINEAS_PUBLICAS}


def _linea_publica(codigo):
    """Código público normalizado o None.

    Pasobus escribe las circulares como CI1-CI4, en mayúsculas:
    sin normalizar, la Ci2 de María Zambrano se descartaba y la
    ficha la reponía como fila sintética «Sin estimación»
    (captura de Daniel, 2026-12-30 19:01)."""
    return _LINEA_POR_MAYUSCULAS.get(_texto(codigo).upper())


def _destino_de_linea_en_poste(linea, numero):
    """Destino del sentido que pasa por el poste, para filas
    sin estimación: nunca «Sin estimación» como destino."""
    from .urbanos_orden import ORDEN
    destinos = []
    for sentido in ORDEN.get(linea, []):
        if _texto(numero) in sentido["postes"] and \
                sentido["destino"] not in destinos:
            destinos.append(sentido["destino"])
    if len(destinos) == 1:
        return destinos[0]
    if destinos:
        return " / ".join(destinos)
    return DESTINO_LINEA.get(linea, "")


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
    return [{"id": c, "nombre": c, "destino": d, "grupo": g,
             "color": color_linea_urbana(c)}
            for c, d, g in LINEAS_PUBLICAS]


def payload_urbanos(esperar=True):
    """Líneas y postes para la sección urbana de la app."""
    try:
        lineas = _cargar_lineas()
        postes = _cacheado("postes", 6 * 3600, _cargar_postes, esperar=esperar)
        return {"disponible": True, "lineas": lineas,
                "postes": postes, "atribucion": ATRIBUCION,
                "nota": "Cuánto falta en cada poste según el "
                        "Ayuntamiento. Sin posición GPS de los "
                        "autobuses ni horarios programados."}
    except Exception:
        postes = _catalogo("postes_urbanos.json", "postes")
        if postes:
            return {"disponible": True, "lineas": _cargar_lineas(),
                    "postes": postes, "atribucion": ATRIBUCION,
                    "catalogo_guardado": True,
                    "nota": "Postes del catálogo guardado; los "
                            "minutos se piden en directo al tocar "
                            "cada poste."}
        return {"disponible": False, "lineas": [], "postes": [],
                "atribucion": ATRIBUCION,
                "mensaje": "Sin dato ahora: la API del "
                           "Ayuntamiento no responde."}


def precalentar_municipal():
    """Postes, tranvía y Bizi en serie al arrancar: cerca-de en
    frío no paga tres descargas municipales ni encola hilos."""
    payload_urbanos()
    payload_tranvia()
    payload_bizi()


ATRIBUCION_ORDEN = ("Datos: Ayuntamiento de Zaragoza, datos "
                    "abiertos. Orden de paradas: Avanza "
                    "Zaragoza, GTFS del NAP (Powered by "
                    "MITRAMS).")


def payload_linea(linea_id):
    """Recorrido y paradas de una línea urbana pública, por
    sentido y en orden de recorrido.

    El orden NO sale de la API municipal de línea: su
    lastUpdated es 2013 y mezcla sentidos, variantes y
    paradas de otra línea (la 35 traía el recorrido de la
    36; Daniel, 2026-12-30: solo la 53 salía bien). Sale
    del patrón principal de cada sentido del GTFS oficial
    de Avanza (ver urbanos_orden.py), con variantes de
    terminal en 23 y 44. Así Ci3/Ci4 también tienen
    recorrido aunque la API municipal devuelva error.
    Los minutos por poste y los desvíos vigentes siguen
    en vivo (Ayuntamiento/Avanza)."""
    from .urbanos_orden import ORDEN, PARADAS
    linea_id = _texto(linea_id)
    if linea_id not in LINEAS_VALIDAS or linea_id not in ORDEN:
        return {"disponible": False, "mensaje": "Línea no válida."}
    sentidos = []
    for sentido in ORDEN[linea_id]:
        paradas = []
        for numero in sentido["postes"]:
            nombre, lat, lon = PARADAS[numero]
            paradas.append({
                "id": f"tuzsa-{numero}", "numero": numero,
                "nombre": nombre, "lineas": [linea_id],
                "lat": lat, "lon": lon, "con_tiempos": True})
        sentidos.append({
            "origen": paradas[0]["nombre"],
            "destino": sentido["destino"],
            "destino_parada": paradas[-1]["nombre"],
            "direccion": sentido["direccion"],
            "paradas": paradas})
    paradas = [parada for sentido in sentidos
               for parada in sentido["paradas"]]
    # Cabecera desde los sentidos reales (Daniel, 21: el
    # destino de catálogo «Barrio Jesús – Oliver Miralbueno»
    # no casaba con los sentidos enseñados y confundía).
    destinos = []
    for sentido in sentidos:
        if sentido["destino"] not in destinos:
            destinos.append(sentido["destino"])
    cabecera = " ↔ ".join(destinos)
    return {"disponible": True, "linea": linea_id,
            "color": color_linea_urbana(linea_id),
            "grupo": next((g for c, _d, g in LINEAS_PUBLICAS
                           if c == linea_id), ""),
            "destino": cabecera, "cabecera": cabecera,
            "sentidos": sentidos, "paradas": paradas,
            "atribucion": ATRIBUCION_ORDEN,
            "nota": "Paradas en orden de recorrido. Si hay "
                    "desvíos por obras, el aviso de la línea "
                    "manda sobre este recorrido."}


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
    # Un reintento ante el 403/5xx intermitente del cortafuegos
    # de pasobus (visto 2026-12-29 en postes centrales: el mismo
    # poste alternaba 403 y tabla buena). No es saltarse ninguna
    # protección: es repetir una vez la petición pública que el
    # propio Ayuntamiento enlaza en cada poste.
    html = None
    ultimo_error = None
    for intento in range(2):
        try:
            r = requests.get(
                "https://zaragoza-pasobus.avanzagrupo.com/"
                "frm_esquemaparadatime.php",
                params={"poste": numero},
                headers={"User-Agent":
                         "Mozilla/5.0 (Android) araMobi/1.0"},
                timeout=TIMEOUT_TIEMPOS)
            codigo = getattr(r, "status_code", 200)
            if codigo in (403, 429) or codigo >= 500:
                raise requests.HTTPError(
                    f"pasobus HTTP {codigo}")
            r.raise_for_status()
            html = r.text
            break
        except Exception as e:
            ultimo_error = e
            if intento == 0:
                time.sleep(0.6)
    if html is None:
        raise ultimo_error
    por_destino = {}
    for fila in re.findall(r"<tr[^>]*>(.*?)</tr>", html,
                           re.S | re.I):
        celdas = [re.sub(r"<[^>]+>", "", c).strip()
                  for c in re.findall(r"<td[^>]*>(.*?)</td>",
                                      fila, re.S | re.I)]
        if len(celdas) < 3 or celdas[0].lower().startswith("l"):
            continue
        linea = _linea_publica(celdas[0])
        if linea is None:
            continue
        destino, tiempo = celdas[1].strip(), celdas[2]
        if destino.lower().rstrip(".") in (
                "", "sin estimacion", "sin estimación"):
            # Fila sin destino (43 en María Zambrano: Juslibol
            # 10 min y otra 43 vacía «Sin estimacion»): no es
            # un segundo destino, es el hueco de la fuente.
            destino = ""
        minutos = 0 if "parada" in tiempo.lower() else _minutos(tiempo)
        por_destino.setdefault((linea, destino), []).append(minutos)
    destinos = []
    for (linea, destino), tiempos in por_destino.items():
        # La fuente puede traer «sin estimación» antes de un
        # minuto real o filas desordenadas: el primero enseñado
        # es siempre el menor minuto que consta, nunca un hueco
        # con el siguiente escondido debajo (33 en poste 3036).
        reales = sorted(t for t in tiempos if t is not None)
        destinos.append({
            "linea": linea, "color": color_linea_urbana(linea),
            "destino": destino,
            "primero": reales[0] if reales else None,
            "minutos": reales[0] if reales else None,
            "segundo": reales[1] if len(reales) > 1 else None})
    if destinos:
        return destinos
    # Sin filas: solo es «sin estimación» si la página lo dice.
    # Una página vacía/de error sin esa frase es «sin dato», no
    # la afirmación de que no viene ningún autobús.
    if "Sin estimacion" in html or "Sin estimación" in html:
        return []
    raise ValueError("pasobus sin tabla de tiempos")


def lineas_de_poste(numero):
    """Todas las líneas públicas cuyo recorrido pasa por el poste.

    Sale del orden oficial por sentido, no de la línea desde la
    que se abrió la ficha ni solo de los destinos con minutos:
    en Av. de Navarra 71 paran 36, 42, 51 y 52 aunque se entre
    desde la 51 o una línea no tenga estimación en ese momento.
    """
    from .urbanos_orden import ORDEN
    numero = _texto(numero)
    lineas = [linea for linea, _destino, _grupo in LINEAS_PUBLICAS
              if linea in ORDEN and any(
                  numero in sentido["postes"]
                  for sentido in ORDEN[linea])]
    # Unión con el catálogo municipal ya cacheado: el patrón
    # principal GTFS no incluye algunas variantes/postes y el
    # catálogo municipal puede ir por detrás de un desvío. Unir
    # evita ocultar una línea real en cualquier poste multilínea;
    # no se fuerza una descarga nueva en la ficha de tiempos.
    entrada = _cache.get("postes")
    if entrada:
        for poste in entrada[1]:
            if _texto(poste.get("numero")) == numero:
                for linea in poste.get("lineas") or []:
                    if linea in LINEAS_VALIDAS and linea not in lineas:
                        lineas.append(linea)
                break
    orden = {linea: i for i, (linea, _d, _g)
             in enumerate(LINEAS_PUBLICAS)}
    return sorted(lineas, key=lambda linea: orden.get(linea, 999))


def nombre_de_poste(numero):
    from .urbanos_orden import PARADAS
    datos = PARADAS.get(_texto(numero))
    return datos[0] if datos else ""

def _orden_catalogo(linea):
    orden = {c: i for i, (c, _d, _g) in enumerate(LINEAS_PUBLICAS)}
    return orden.get(linea, 999)


def _lineas_catalogo_municipal(numero):
    """Líneas del catálogo municipal para un poste, cargándolo
    si hace falta (caché 6 h). En 46 postes el catálogo añade
    líneas que el patrón principal GTFS no trae; sin esto la
    primera ficha tras un reinicio podía ocultarlas."""
    try:
        postes = _cacheado("postes", 6 * 3600, _cargar_postes, esperar=False)
    except Exception:
        return []
    for poste in postes:
        if _texto(poste.get("numero")) == _texto(numero):
            return [l for l in poste.get("lineas") or []
                    if l in LINEAS_VALIDAS]
    return []


def payload_tiempos(poste_id, forzar=False):
    """Cuánto falta en un poste, rápido o «sin dato».

    El enlace oficial del poste (pasobus, ~1 s); si falla se
    dice «sin dato», nunca «sin estimación»."""
    poste_id = _texto(poste_id)
    if not re.fullmatch(r"(tuzsa|rural)-[A-Za-z0-9_-]{1,12}", poste_id):
        return {"disponible": False, "mensaje": "Poste no válido."}
    numero = poste_id.split("-", 1)[1]

    def construir():
        # Solo pasobus, el enlace oficial del poste. El detalle
        # municipal /poste-autobus/<id>.json devuelve 400 «Bad
        # envelope tag: html» siempre (probado 2026-12-29 con
        # tuzsa-719 y tuzsa-1071): intentarlo como respaldo solo
        # añadía ~1,3 s de espera a cada fallo antes de decir
        # «sin dato». Si el Ayuntamiento lo arregla, se repone.
        # Catálogo municipal en paralelo: completa las líneas
        # de variantes que el patrón principal no incluye sin
        # sumar su descarga a la de los minutos.
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as ex:
            f_tiempos = ex.submit(_tiempos_pasobus, numero)
            f_catalogo = ex.submit(_lineas_catalogo_municipal,
                                   numero)
            destinos = f_tiempos.result()
            del_catalogo = f_catalogo.result()
        lineas = lineas_de_poste(numero)
        for linea in del_catalogo:
            linea = _linea_publica(linea)
            if linea and linea not in lineas:
                lineas.append(linea)
        for destino in destinos:
            linea = _linea_publica(destino.get("linea"))
            if linea and linea not in lineas:
                lineas.append(linea)
        lineas = sorted(lineas, key=_orden_catalogo)
        # Normalizar y ordenar en servidor: primero real siempre
        # visible (también como «minutos»), sin estimación al
        # final y desempate por orden de catálogo, no alfabético.
        # Deduplicar por línea+destino y retirar el hueco sin
        # destino si la misma línea ya tiene destino real: la
        # 43 no puede salir dos veces, una con 10 min a Juslibol
        # y otra «Sin estimación» (Daniel, 2026-12-30 19:01).
        fusionados = {}
        for destino in destinos:
            linea = _linea_publica(destino.get("linea")) or destino.get("linea")
            nombre_destino = _texto(destino.get("destino"))
            if nombre_destino.lower().rstrip(".") in (
                    "sin estimacion", "sin estimación"):
                nombre_destino = ""
            clave = (linea, _normalizar_destino(nombre_destino))
            tiempos = [t for t in (destino.get("primero"),
                                   destino.get("segundo"))
                       if t is not None]
            actual = fusionados.setdefault(clave, {
                **destino, "linea": linea,
                "color": color_linea_urbana(linea),
                "destino": nombre_destino, "_tiempos": [],
                "_entradas": set()})
            entrada = (destino.get("primero"),
                       destino.get("segundo"))
            if entrada not in actual["_entradas"]:
                actual["_entradas"].add(entrada)
                actual["_tiempos"].extend(tiempos)
        lineas_con_destino = {linea for (linea, dest) in fusionados
                              if dest}
        normalizados = []
        for (linea, dest), destino in fusionados.items():
            if not dest and linea in lineas_con_destino and \
                    not destino["_tiempos"]:
                continue
            destino.pop("_entradas", None)
            reales = sorted(destino.pop("_tiempos"))
            primero = reales[0] if reales else None
            normalizados.append({
                **destino,
                "destino": destino["destino"] or
                _destino_de_linea_en_poste(linea, numero),
                "primero": primero, "minutos": primero,
                "segundo": reales[1] if len(reales) > 1 else None,
                "sin_estimacion": primero is None})
        # Toda línea que para aparece también en la lista: si la
        # fuente no da estimación (p. ej. N3 de día en 3036) va
        # al final como sin estimación, para que el recuento de
        # la cabecera cuadre con las filas enseñadas.
        con_destino = {d.get("linea") for d in normalizados}
        for linea in lineas:
            if linea not in con_destino:
                normalizados.append({
                    "linea": linea, "color": color_linea_urbana(linea),
                    "destino": _destino_de_linea_en_poste(
                        linea, numero),
                    "primero": None, "minutos": None,
                    "segundo": None, "sin_estimacion": True})
        destinos = sorted(normalizados, key=lambda d: (
            d.get("primero") is None,
            d.get("primero") if d.get("primero") is not None else 9999,
            _orden_catalogo(d.get("linea"))))
        return {"disponible": True, "poste": poste_id,
                "numero": numero,
                "nombre": nombre_de_poste(numero),
                "lineas": lineas,
                "destinos": destinos,
                "sin_estimacion": not any(
                    d.get("primero") is not None for d in destinos),
                "hora_dato": _ahora().strftime("%H:%M"),
                "atribucion": ATRIBUCION}
    if forzar:
        # Botón «Recargar minutos» (Daniel, Plaza Mayor 43):
        # no servir la copia de 30 s ni el fallo reciente.
        with _candado:
            _cache.pop(f"tiempos:{poste_id}", None)
            _fallos_cache.pop(f"tiempos:{poste_id}", None)
    try:
        return _cacheado(f"tiempos:{poste_id}", 30, construir,
                         max_respaldo=180)
    except Exception:
        return {"disponible": False, "poste": poste_id,
                "numero": numero,
                "nombre": nombre_de_poste(numero),
                "lineas": lineas_de_poste(numero),
                "destinos": [], "atribucion": ATRIBUCION,
                "mensaje": "Sin dato ahora: el Ayuntamiento no "
                           "da tiempos para este poste."}


def _normalizar_destino(texto):
    texto = unicodedata.normalize("NFKD", _texto(texto).lower())
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", texto).strip()


def payload_expedicion_urbana(linea_id, destino, poste, minutos):
    """Hora estimada por parada de una expedición urbana.

    Daniel, 2026-12-30: al tocar una expedición quiere el horario
    en cada parada. El GTFS público de Avanza (NAP) trae
    stop_times, pero su calendario de autobús terminó el
    2026-10-05: usarlo como horario oficial de hoy sería falso.
    Se usa solo su patrón de duración entre paradas, anclado a
    los minutos en directo del Ayuntamiento en el poste tocado.
    Sin minutos en directo no se inventa una hora de reloj: se
    devuelve el patrón relativo desde la salida.
    """
    from .urbanos_orden import ORDEN, PARADAS
    from .urbanos_horarios import DESPLAZAMIENTOS
    linea_id = _texto(linea_id)
    poste = _texto(poste).removeprefix("tuzsa-")
    if linea_id not in ORDEN:
        return {"disponible": False, "mensaje": "Línea no válida."}
    candidatos = []
    destino_norm = _normalizar_destino(destino)
    for indice, sentido in enumerate(ORDEN[linea_id]):
        if poste and poste not in sentido["postes"]:
            continue
        puntos = 0
        destino_sentido = _normalizar_destino(sentido["destino"])
        if destino_norm and destino_norm == destino_sentido:
            puntos += 100
        elif destino_norm and (destino_norm in destino_sentido or
                               destino_sentido in destino_norm):
            puntos += 60
        elif destino_norm:
            comunes = set(destino_norm.split()) & set(destino_sentido.split())
            puntos += 10 * len(comunes)
        candidatos.append((puntos, len(sentido["postes"]), indice, sentido))
    if not candidatos:
        return {"disponible": False,
                "mensaje": "Esa línea no pasa por ese poste."}
    _puntos, _n, indice, sentido = max(candidatos)
    desplazamientos = DESPLAZAMIENTOS[linea_id][indice]
    indice_poste = sentido["postes"].index(poste) if poste else 0
    try:
        minutos = int(minutos) if minutos not in (None, "") else None
    except (TypeError, ValueError):
        minutos = None
    if minutos is not None and not 0 <= minutos <= 240:
        minutos = None
    ahora = _ahora()
    ancla = (ahora + timedelta(minutes=minutos)
             if minutos is not None else None)
    paradas = []
    for i, numero in enumerate(sentido["postes"]):
        nombre, lat, lon = PARADAS[numero]
        relativo = desplazamientos[i] - desplazamientos[indice_poste]
        hora = (ancla + timedelta(seconds=relativo)
                if ancla is not None else None)
        paradas.append({
            "id": f"tuzsa-{numero}", "numero": numero,
            "nombre": nombre, "lat": lat, "lon": lon,
            "desplazamiento_segundos": desplazamientos[i],
            "minutos_desde_salida": round(desplazamientos[i] / 60),
            "hora_estimada": hora.strftime("%H:%M") if hora else None,
            "es_poste_tocado": i == indice_poste,
            "ya_pasada_estimada": bool(hora and hora < ahora and i < indice_poste),
        })
    return {
        "disponible": True, "linea": linea_id,
        "color": color_linea_urbana(linea_id),
        "destino": sentido["destino"],
        "origen": paradas[0]["nombre"],
        "poste_tocado": poste, "minutos_en_directo": minutos,
        "hora_dato": ahora.strftime("%H:%M"),
        "con_horas_estimadas": ancla is not None,
        "paradas": paradas,
        "nota": ("Horas estimadas por parada: minutos en directo "
                 "del Ayuntamiento en tu parada más tiempos de "
                 "recorrido del GTFS de Avanza (NAP). No es el "
                 "horario oficial vigente; puede variar con el "
                 "tráfico." if ancla is not None else
                 "Sin minutos en directo no se inventa una hora: "
                 "se enseña el tiempo de recorrido desde la "
                 "salida según el GTFS de Avanza (NAP)."),
        "atribucion": ATRIBUCION_ORDEN,
    }



# ---------- Tranvía L1 (Ayuntamiento) ----------
# Paradas + minutos de espera: la API municipal da «destinos»
# con linea/destino/minutos cuando hay servicio (documentación
# oficial, ejemplo id 2102: L1 AVENIDA ACADEMIA 4 y 10 min).
# Probado 2026-12-29 01:39 sin servicio: destinos ausente y solo
# mensajes. Caché 20 s para no enseñar minutos viejos: la fuente
# actualiza cada minuto (lastUpdated a en punto +1 s, probado en
# vivo 2026-12-29 21:08-21:11, servidor idéntico a la fuente en
# 10/10 muestras) y la app refresca cada 30 s.
def _cargar_tranvia():
    datos = _get("/parada-tranvia.json",
                 {"rows": 500, "start": 0, "srsname": "wgs84"},
                 timeout=TIMEOUT)
    paradas = []
    actualizado = None
    for item in _resultados(datos):
        if not isinstance(item, dict) or not item.get("id"):
            continue
        geom = item.get("geometry") or {}
        coords = geom.get("coordinates") or [None, None]
        tiempos = _tiempos_tranvia(item.get("destinos"))
        # Hora real del dato según la fuente, no la de servirlo:
        # con la copia de respaldo (hasta 300 s si la API cae)
        # regenerar la hora al responder disfrazaba minutos
        # viejos de actuales.
        try:
            marca = datetime.fromisoformat(
                _texto(item.get("lastUpdated")))
            if marca.tzinfo is None:
                marca = marca.replace(
                    tzinfo=ZoneInfo("Europe/Madrid"))
            if actualizado is None or marca > actualizado:
                actualizado = marca
        except ValueError:
            pass
        paradas.append({
            "id": _texto(item.get("id")),
            "nombre": _texto(item.get("title")).title(),
            "lat": coords[1] if len(coords) > 1 else None,
            "lon": coords[0] if coords else None,
            "lineas": ["L1"],
            # Misma lista con los dos nombres: «tiempos» (web) y
            # «destinos» (la forma de la fuente municipal y del
            # poste urbano). Daniel, captura 2026-12-29 18:49: la
            # app enseñaba «sin minutos» con dato de las 18:48 y
            # 48 de 50 paradas con tiempos en el servidor; el
            # minuto va ahora también como «minutos» y con su
            # «linea», para que ningún cliente se quede sin él
            # por el nombre del campo. Mismo dato real, sin
            # inventar nada.
            "tiempos": tiempos,
            "destinos": tiempos,
            "mensajes": [m.lstrip(". ").strip()
                         for m in item.get("mensajes") or []
                         if _texto(m)],
        })
    if not paradas:
        raise ValueError("sin paradas tranvía")
    return paradas, actualizado or _ahora()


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
        tiempos.append({
            "linea": "L1", "destino": destino,
            "primero": mins[0], "minutos": mins[0],
            "segundo": mins[1] if len(mins) > 1 else None})
    return tiempos


def payload_tranvia(esperar=True):
    try:
        paradas, actualizado = _cacheado(
            "tranvia", 20, _cargar_tranvia, max_respaldo=300, esperar=esperar)
        con_tiempos = any(p.get("tiempos") for p in paradas)
        edad = (_ahora() - actualizado).total_seconds()
        if edad > 120:
            nota = ("Sin dato nuevo del Ayuntamiento: se enseña "
                    "el último dato, de las "
                    + actualizado.strftime("%H:%M") + ".")
        elif con_tiempos:
            nota = "Minutos de espera del Ayuntamiento."
        else:
            nota = ("Sin minutos ahora mismo: el Ayuntamiento "
                    "no da estimación en este momento.")
        return {"disponible": True, "linea": "L1",
                "destino": "Avenida de la Academia – Mago de Oz",
                "paradas": paradas, "atribucion": ATRIBUCION,
                "hora_dato": actualizado.strftime("%H:%M"),
                "actualizado": actualizado.isoformat(),
                "con_tiempos": con_tiempos,
                "nota": nota}
    except Exception:
        paradas = [dict(p, tiempos=[], destinos=[], mensajes=[])
                   for p in _catalogo(
                       "paradas_tranvia.json", "paradas")]
        if paradas:
            return {"disponible": True, "linea": "L1",
                    "destino": "Avenida de la Academia – Mago de Oz",
                    "paradas": paradas, "atribucion": ATRIBUCION,
                    "catalogo_guardado": True, "hora_dato": None,
                    "actualizado": None, "con_tiempos": False,
                    "nota": "Paradas del catálogo guardado; sin "
                            "minutos ahora mismo."}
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


_CLIENTE_REDIS = None


def _redis():
    # Cliente único cacheado: crear uno por llamada abría
    # conexiones nuevas sin cerrar contra el Redis gratuito.
    global _CLIENTE_REDIS
    if _CLIENTE_REDIS is not None:
        return _CLIENTE_REDIS
    try:
        import redis as redis_lib
        from . import config as _config
        url = _config.REGISTRO_VIVO_REDIS_URL
        if not url:
            return None
        _CLIENTE_REDIS = redis_lib.from_url(
            url, socket_connect_timeout=2, socket_timeout=3,
            decode_responses=True)
        return _CLIENTE_REDIS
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


def payload_bizi(esperar=True):
    try:
        estaciones = _cacheado("bizi", 60, _cargar_bizi,
                               max_respaldo=600, esperar=esperar)
        return {"disponible": True, "estaciones": estaciones,
                "hora_dato": _ahora().strftime("%H:%M"),
                "atribucion": ATRIBUCION_BIZI}
    except Exception:
        estaciones = [dict(e, bicis=None, anclajes_libres=None,
                           operativa=None)
                      for e in _catalogo(
                          "estaciones_bizi.json", "estaciones")]
        if estaciones:
            return {"disponible": True, "estaciones": estaciones,
                    "catalogo_guardado": True,
                    "hora_dato": None,
                    "atribucion": ATRIBUCION_BIZI,
                    "mensaje": "Estaciones del catálogo guardado; "
                               "sin dato de bicis ahora."}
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


# ---------- Buscador integrado de Zaragoza ciudad ----------
# Daniel (2026-12-29): urbanos/tranvía/Bizi integrados, sin
# sección aparte. El buscador principal (/api/v2/paradas?q=) no
# los encontraba: «Coso», «Avenida Academia» o «Plaza España»
# devolvían solo pueblos o nada. Esta búsqueda casa la consulta
# contra postes urbanos, paradas de tranvía, estaciones Bizi y
# líneas urbanas/L1, con el dato real de cada modo (minutos de
# tranvía, bicis/anclajes Bizi; del urbano solo poste y líneas,
# los minutos se piden al tocar, como en el resto de la app).
_PALABRAS_VACIAS_ZGZ = {"de", "del", "la", "las", "el", "los",
                        "en", "y", "a", "zaragoza"}
_ABREVIATURAS_ZGZ = {"pza": "plaza", "av": "avenida",
                     "avda": "avenida", "pso": "paseo",
                     "p": "paseo", "ctra": "carretera",
                     "gta": "glorieta", "cmno": "camino"}


def _norm_zgz(texto):
    texto = unicodedata.normalize(
        "NFKD", str(texto or "").casefold())
    texto = "".join(c for c in texto
                    if not unicodedata.combining(c))
    palabras = re.split(r"[^a-z0-9]+", texto)
    return [_ABREVIATURAS_ZGZ.get(w, w) for w in palabras if w]


def _casa_zgz(tokens, *textos):
    utiles = [t for t in tokens
              if t not in _PALABRAS_VACIAS_ZGZ] or list(tokens)
    palabras = []
    for texto in textos:
        palabras.extend(_norm_zgz(texto))
    return all(any(p == t if t.isdigit() else p.startswith(t)
                   for p in palabras) for t in utiles)


def _relevancia_zgz(tokens, nombre):
    palabras = [w for w in _norm_zgz(nombre)
                if w not in _PALABRAS_VACIAS_ZGZ]
    utiles = [t for t in tokens
              if t not in _PALABRAS_VACIAS_ZGZ]
    if palabras == utiles:
        return 0
    if utiles and palabras[:len(utiles)] == utiles:
        return 1
    if all(t in palabras for t in utiles):
        return 2
    return 3


def buscar_zaragoza(tokens, limite=10):
    """Resultados de Zaragoza ciudad para el buscador principal.

    Devuelve (resultados, fuentes_sin_dato). Cada fuente va en
    su hilo con presupuesto corto: si el Ayuntamiento tarda, el
    buscador TPA/tren no se queda esperando y la fuente se anota
    en fuentes_sin_dato. Nunca inventa minutos ni bicis.
    """
    from concurrent.futures import ThreadPoolExecutor
    tokens = [_ABREVIATURAS_ZGZ.get(t, t) for t in tokens]
    clave_busqueda = (tuple(tokens), limite)
    if not _candado_busqueda_zgz.acquire(blocking=False):
        # Otra búsqueda municipal en curso: el buscador TPA/tren
        # responde ya y la ciudad se anota sin dato, sin encolar.
        return [], ["urbano", "tranvia", "bizi"]
    try:
        return _buscar_zaragoza_sin_candado(tokens, limite, clave_busqueda)
    finally:
        _candado_busqueda_zgz.release()


def _buscar_zaragoza_sin_candado(tokens, limite, clave_busqueda):
    from concurrent.futures import ThreadPoolExecutor
    # «Zaragoza» a secas es la Intermodal y las paradas TPA de la
    # ciudad, no los 968 postes urbanos: sin palabra útil no hay
    # resultados de ciudad que añadir.
    if not [t for t in tokens if t not in _PALABRAS_VACIAS_ZGZ]:
        return [], []
    consulta = " ".join(tokens)
    quiere_tranvia = any(t in ("tranvia", "l1") for t in tokens)
    quiere_bizi = "bizi" in tokens
    quiere_urbano = any(t in ("urbano", "urbanos", "bus")
                        for t in tokens)

    def de_urbanos():
        payload = payload_urbanos()
        if not payload.get("disponible"):
            raise ValueError("urbanos sin dato")
        salida = []
        for codigo, destino, _grupo in LINEAS_PUBLICAS:
            if consulta == codigo.casefold() or (
                    quiere_urbano and _casa_zgz(
                        [t for t in tokens if t not in
                         ("urbano", "urbanos", "bus")],
                        codigo, destino)):
                salida.append({
                    "modo": "urbano", "tipo": "linea",
                    "id": codigo, "nombre": f"Línea {codigo}",
                    "lineas": [codigo], "lat": None, "lon": None,
                    "detalle": destino, "_rel": 0})
        for poste in payload.get("postes") or []:
            if _casa_zgz(tokens, poste.get("nombre"),
                         " ".join(poste.get("lineas") or []),
                         "urbano zaragoza"):
                salida.append({
                    "modo": "urbano", "tipo": "parada",
                    "id": poste.get("id"),
                    "nombre": poste.get("nombre") or "",
                    "numero": poste.get("numero"),
                    "lineas": list(poste.get("lineas") or []),
                    "lat": poste.get("lat"),
                    "lon": poste.get("lon"),
                    "detalle": ("Poste " + str(poste["numero"])
                                if poste.get("numero") else ""),
                    "_rel": _relevancia_zgz(
                        tokens, poste.get("nombre"))})
        return salida

    def de_tranvia():
        payload = payload_tranvia()
        if not payload.get("disponible"):
            raise ValueError("tranvía sin dato")
        salida = []
        if quiere_tranvia and len(tokens) <= 2:
            salida.append({
                "modo": "tranvia", "tipo": "linea", "id": "L1",
                "nombre": "Tranvía L1", "lineas": ["L1"],
                "lat": None, "lon": None,
                "detalle": payload.get("destino") or "",
                "_rel": 0})
        for parada in payload.get("paradas") or []:
            if not _casa_zgz(tokens, parada.get("nombre"),
                             "tranvia l1 zaragoza"):
                continue
            partes = []
            for t in parada.get("tiempos") or []:
                parte = f"L1 en {t['primero']} min"
                if t.get("destino"):
                    parte += f" hacia {t['destino']}"
                if t.get("segundo") is not None:
                    parte += f" · luego {t['segundo']} min"
                partes.append(parte)
            salida.append({
                "modo": "tranvia", "tipo": "parada",
                "id": parada.get("id"),
                "nombre": parada.get("nombre") or "",
                "lineas": ["L1"], "lat": parada.get("lat"),
                "lon": parada.get("lon"),
                "detalle": " · ".join(partes)
                           or "Sin minutos ahora",
                "_rel": _relevancia_zgz(
                    tokens, parada.get("nombre"))})
        return salida

    def de_bizi():
        payload = payload_bizi()
        if not payload.get("disponible"):
            raise ValueError("bizi sin dato")
        salida = []
        for estacion in payload.get("estaciones") or []:
            if not _casa_zgz(tokens, estacion.get("nombre"),
                             "bizi zaragoza"):
                continue
            partes = []
            if estacion.get("operativa") is False:
                partes.append("Fuera de servicio ahora")
            if estacion.get("bicis") is not None:
                partes.append(texto_bicis(estacion["bicis"]))
            if estacion.get("anclajes_libres") is not None:
                partes.append(
                    texto_anclajes(estacion["anclajes_libres"]))
            salida.append({
                "modo": "bizi", "tipo": "estacion",
                "id": estacion.get("id"),
                "nombre": estacion.get("nombre") or "",
                "lineas": [], "lat": estacion.get("lat"),
                "lon": estacion.get("lon"),
                "detalle": " · ".join(partes)
                           or "Sin dato de bicis ahora",
                "bicis": estacion.get("bicis"),
                "anclajes_libres":
                    estacion.get("anclajes_libres"),
                "_rel": _relevancia_zgz(
                    tokens, estacion.get("nombre"))})
        return salida

    fuentes = [("urbano", de_urbanos), ("tranvia", de_tranvia),
               ("bizi", de_bizi)]
    ejecutor = ThreadPoolExecutor(max_workers=3)
    futuros = [(nombre, ejecutor.submit(funcion))
               for nombre, funcion in fuentes]
    ejecutor.shutdown(wait=False)
    resultados, sin_dato = [], []
    limite_espera = time.monotonic() + 3.0
    for nombre, futuro in futuros:
        try:
            resultados.extend(futuro.result(
                timeout=max(0.0,
                            limite_espera - time.monotonic())))
        except Exception:
            sin_dato.append(nombre)
    # Relevancia y mezcla de modos: con el mismo nombre en varios
    # modos (Plaza España urbano/tranvía/Bizi) salen todos, no
    # solo el primero; máximo 2 filas del mismo modo+nombre (los
    # dos sentidos del tranvía) para no tapar el resto.
    orden_modo = {"urbano": 0, "tranvia": 1, "bizi": 2}
    resultados.sort(key=lambda r: (
        r.pop("_rel", 3), orden_modo.get(r["modo"], 9),
        r["nombre"].casefold()))
    salida, conteo = [], {}
    for r in resultados:
        clave = (r["modo"], r["tipo"],
                  " ".join(_norm_zgz(r["nombre"])))
        if conteo.get(clave, 0) >= 2:
            continue
        conteo[clave] = conteo.get(clave, 0) + 1
        salida.append(r)
        if len(salida) >= limite:
            break
    return salida, sin_dato
