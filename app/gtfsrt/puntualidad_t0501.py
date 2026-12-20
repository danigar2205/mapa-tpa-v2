"""Puntualidad histórica del autobús T05-01 para Datos (araMobi).

Antes las cifras de Datos iban escritas a mano en la app (17 y 18
de diciembre, 158 pasos) y quedaban viejas en cuanto pasaba un
día. Este módulo las calcula en el servidor y se actualizan
solas:

- Semilla histórica versionada en
  ``app/data/puntualidad_t0501_semilla.json``: los pasos ya
  registrados el 17, 18 y 19 de diciembre de 2026, casados con
  su hora programada igual que el estudio semanal
  (``estadistica_t0501.py``). El 16 de diciembre es el día
  previo aparte: viaja en la semilla rotulado y NO se suma al
  total.
- Cada guardado del registro en vivo (``registro.guardar_registro``,
  que el hilo registrador llama en cada tick con pasos nuevos)
  acumula aquí los pasos T05-01 del día, casados con el horario
  programado de esa fecha. La acumulación también se hace ANTES
  de que el registro pode el día anterior al cambiar de fecha,
  así el rollup diario es silencioso y ningún día se pierde por
  la poda: como mucho, la cifra visible tarda lo que tarda el
  siguiente guardado del registro (segundos con servicio), muy
  por debajo de las 24 h pedidas.
- El histórico acumulado (desde el primer día posterior a la
  semilla) se persiste en el mismo Redis del registro, clave
  propia con TTL de 400 días renovado en cada guardado, y en un
  fichero local espejo de runtime. Al reiniciar el servicio se
  recarga de Redis/fichero y se fusiona por unión con la
  semilla y con los pasos de hoy: un reinicio no pierde días.
  Si Redis fallara al cargar, se reintenta en la siguiente
  acumulación en vez de dar el histórico por vacío.
- Retención: 400 días. Pasado ese plazo las observaciones
  viejas (también las de la semilla) salen del cálculo y el
  periodo rotulado en la respuesta es siempre el real.

Criterio de Daniel: en hora = pasar hasta 2 minutos antes o
después de la hora programada. Observado (TripUpdates o
vehículo parado) y estimado por GPS se cuentan por separado y
la respuesta dice cuántos hay de cada clase: nunca se presenta
una estimación GPS como hora observada.

«Llegada a Zaragoza» cuenta solo la última parada
(Intermodal) en sentido Fraga → Zaragoza. Las salidas desde la
Intermodal en sentido contrario no son llegadas y no entran
(mezclarlas diluía la mediana: 11 «llegadas» el 17-18 con
media +2,0 min frente a 5 llegadas reales con mediana
+4,9 min). «Segmento Pina → Osera» es el tiempo extra en ese
tramo camino a Zaragoza: diferencia de desviación entre Osera
y Pina dentro de la misma expedición, solo expediciones con
ambos pasos registrados.

No toca la web visual, ni Avanza, ni el registro de pasos ni
la recogida de ocupación del estudio T05-01: solo lee los
pasos que el registro ya guardó.
"""
from __future__ import annotations

import json
import os
import statistics
import tempfile
import threading
import time
from datetime import date, datetime, time as hora_dia, timedelta
from pathlib import Path

from .. import config as config
from .. import state as state
from ..dominio import horarios as horarios
from . import registro as registro

LINEA = "T05-01"
CONCESION = "T05"
CRITERIO_EN_HORA_SEGUNDOS = 120
# Un paso a más de 3 h de su hora programada no es de esta
# expedición (variante de otro día casada por error): fuera.
DESVIACION_MAXIMA_SEGUNDOS = 3 * 3600
RETENCION_DIAS = 400
CLAVE_REDIS = "mapa-tpa:puntualidad-autobus-t0501:v1"
TTL_REDIS_SEGUNDOS = RETENCION_DIAS * 24 * 3600
# Escritura del histórico como mucho cada minuto (la fusión en
# memoria es inmediata); al cambiar de día se fuerza para que el
# día que se poda quede persistido antes de desaparecer.
INTERVALO_GUARDADO_SEGUNDOS = 60

_RUTA_DATOS = Path(__file__).resolve().parents[1] / "data"
RUTA_SEMILLA = _RUTA_DATOS / "puntualidad_t0501_semilla.json"
# Fichero de runtime (espejo del histórico), no versionado.
RUTA_HISTORICO = _RUTA_DATOS / "puntualidad_t0501_historico.json"

_BLOQUEO = threading.RLock()
# Histórico acumulado tras la semilla: clave -> observación.
_historico: dict = {}
_historico_cargado = False
_ultimo_intento_carga = 0.0
_ultimo_guardado = 0.0
_redis_ok: bool | None = None
_historico_guardado_en: str | None = None
_semilla_cache: dict | None = None
# Expediciones programadas por fecha: fecha_iso -> (id(dataset),
# activas, todas_por_trip_id). El dataset T05 es estático por
# despliegue; si se recargara, el id cambia y se recalcula.
_cache_expediciones: dict = {}

FUENTES_OBSERVADAS = ("tu", "vp", "observado")
_MESES = (
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre",
    "diciembre",
)


def _clave(obs: dict) -> str:
    return "%s|%s|%s" % (obs["fecha"], obs["trip_id"],
                         obs["stop_id"])


def _clase_paso(obs: dict) -> int:
    """Precedencia al fusionar, la misma del registro en vivo:
    observado directo > cruce GPS > TripUpdates > presencia."""
    fuente = obs.get("fuente")
    if fuente in ("vp", "observado"):
        return 4
    if fuente == "gps" and obs.get("metodo") == "cruce":
        return 3
    if fuente == "tu":
        return 2
    if fuente == "gps":
        return 1
    return 0


def _mejor(actual: dict | None, candidata: dict) -> dict:
    if actual is None:
        return candidata
    if _clase_paso(candidata) != _clase_paso(actual):
        return candidata if (
            _clase_paso(candidata) > _clase_paso(actual)) else actual
    return candidata if (
        candidata["epoch_paso"] < actual["epoch_paso"]) else actual


def _normalizar_observacion(valor) -> dict | None:
    if not isinstance(valor, dict):
        return None
    try:
        obs = {
            "fecha": str(valor["fecha"]),
            "trip_id": str(valor["trip_id"]),
            "direction_id": (
                int(valor["direction_id"])
                if valor.get("direction_id") is not None else None),
            "sentido": str(valor.get("sentido") or ""),
            "hora_salida": str(valor.get("hora_salida") or ""),
            "secuencia": (
                int(valor["secuencia"])
                if valor.get("secuencia") is not None else None),
            "stop_id": str(valor["stop_id"]),
            "parada": str(valor.get("parada") or ""),
            "epoch_programada": int(valor["epoch_programada"]),
            "epoch_paso": int(valor["epoch_paso"]),
            "fuente": str(valor.get("fuente") or "observado"),
            "es_destino_final": bool(valor.get("es_destino_final")),
        }
        # La fecha debe ser una fecha real y la desviación, la
        # de los epochs guardados (no una cifra suelta).
        date.fromisoformat(obs["fecha"])
    except (KeyError, TypeError, ValueError):
        return None
    if obs["fuente"] not in FUENTES_OBSERVADAS + ("gps", "prevision"):
        return None
    obs["desviacion_segundos"] = (
        obs["epoch_paso"] - obs["epoch_programada"])
    if abs(obs["desviacion_segundos"]) > DESVIACION_MAXIMA_SEGUNDOS:
        return None
    metodo = str(valor.get("metodo") or "")
    if metodo in ("cruce", "presencia"):
        obs["metodo"] = metodo
    return obs


def _cargar_semilla() -> dict:
    """Semilla 17-19 y día previo 16, leída una vez por proceso."""
    global _semilla_cache
    with _BLOQUEO:
        if _semilla_cache is not None:
            return _semilla_cache
        semilla = {"observaciones": [], "dia_previo": []}
        try:
            datos = json.loads(
                Path(RUTA_SEMILLA).read_text(encoding="utf-8"))
            semilla["observaciones"] = [
                obs for obs in (
                    _normalizar_observacion(o)
                    for o in datos.get("observaciones") or [])
                if obs is not None]
            previo = datos.get("dia_previo_no_incluido") or {}
            semilla["dia_previo"] = [
                obs for obs in (
                    _normalizar_observacion(o)
                    for o in previo.get("observaciones") or [])
                if obs is not None]
        except Exception:
            # Sin semilla legible se sigue con el histórico
            # acumulado: mejor una cifra rotulada con su periodo
            # real que un 500 en Datos.
            pass
        _semilla_cache = semilla
        return semilla


# --------------------------------------------------- horario del día

def _segundos_horario(texto) -> int | None:
    partes = str(texto or "").strip().split(":")
    if len(partes) not in (2, 3):
        return None
    try:
        horas = int(partes[0])
        minutos = int(partes[1])
        segundos = int(partes[2]) if len(partes) == 3 else 0
    except ValueError:
        return None
    if horas < 0 or minutos not in range(60) \
            or segundos not in range(60):
        return None
    return horas * 3600 + minutos * 60 + segundos


def expediciones_programadas(fecha: date):
    """(activas, todas_por_trip_id) de la T05-01 en una fecha.

    Misma construcción que la copia diaria del estudio: route
    por short_name, orden del lookup, hora programada de
    stop_times y servicio activo por calendario GTFS.
    """
    dataset = state.obtener_dataset_gtfs(CONCESION)
    clave = fecha.isoformat()
    with _BLOQUEO:
        cacheado = _cache_expediciones.get(clave)
        if cacheado is not None and cacheado[0] is dataset:
            return cacheado[1], cacheado[2]
    horario = dataset.get("schedule", {})
    lookup = dataset.get("lookup", {})
    route_id = None
    for rid, info in (horario.get("routes") or {}).items():
        if str(info.get("short_name")) == LINEA:
            route_id = str(rid)
            break
    activas: list = []
    todas: dict = {}
    if route_id is not None:
        nombres = lookup.get("stops", {})
        secuencias = lookup.get("trips", {})
        filas_por_viaje: dict = {}
        for fila in horario.get("stop_times", []):
            if str(fila.get("route_id")) == route_id:
                filas_por_viaje.setdefault(
                    str(fila["trip_id"]), []).append(fila)
        medianoche = datetime.combine(
            fecha, hora_dia.min, tzinfo=config.ZONA_HORARIA)
        for trip_id, filas in filas_por_viaje.items():
            por_stop = {str(f["stop_id"]): f for f in filas}
            orden = []
            for secuencia_txt, stop_id in (
                    secuencias.get(trip_id, {}) or {}).items():
                try:
                    secuencia = int(secuencia_txt)
                except (TypeError, ValueError):
                    continue
                fila = por_stop.get(str(stop_id))
                if fila is None:
                    continue
                programada = (
                    fila.get("departure_time")
                    or fila.get("arrival_time") or "")
                segundos = _segundos_horario(programada)
                orden.append({
                    "secuencia": secuencia,
                    "stop_id": str(stop_id),
                    "nombre": nombres.get(
                        str(stop_id), str(stop_id)),
                    "programada": str(programada)[:5],
                    "epoch_programada": (
                        int((medianoche + timedelta(
                            seconds=segundos)).timestamp())
                        if segundos is not None else None),
                })
            orden.sort(key=lambda p: p["secuencia"])
            if not orden:
                continue
            primera = filas[0]
            try:
                direccion = int(primera.get("direction_id"))
            except (TypeError, ValueError):
                direccion = None
            sentido = (
                "Fraga → Zaragoza" if direccion == 0
                else "Zaragoza → Fraga" if direccion == 1
                else "Sentido no disponible")
            activa = horarios.servicio_activo_gtfs(
                str(primera.get("service_id") or ""), fecha, horario)
            expedicion = {
                "trip_id": trip_id,
                "direction_id": direccion,
                "sentido": sentido,
                "hora_salida": orden[0]["programada"],
                "hora_llegada": orden[-1]["programada"],
                "programada_en_fecha": activa,
                "paradas": orden,
            }
            todas[trip_id] = expedicion
            if activa:
                activas.append(expedicion)
        activas.sort(key=lambda e: (
            e["hora_salida"], e["direction_id"] or 0))
    with _BLOQUEO:
        if len(_cache_expediciones) >= 64:
            _cache_expediciones.clear()
        _cache_expediciones[clave] = (dataset, activas, todas)
    return activas, todas


def observaciones_desde_pasos(fecha: date, pasos: dict) -> list:
    """Pasos del registro casados con el horario de la fecha.

    Igual que el estudio semanal: si los pasos quedaron con el
    trip_id de otra variante del mismo servicio (mismo sentido,
    hora de salida y paradas, no programada ese día), se casan
    con la expedición programada. Sin paso registrado no hay
    observación: nunca se inventa una hora.
    """
    activas, todas = expediciones_programadas(fecha)
    usados: set = set()
    observaciones: list = []
    for expedicion in activas:
        trip_id = expedicion["trip_id"]
        stop_ids = [p["stop_id"] for p in expedicion["paradas"]]
        candidatos = []
        if trip_id in pasos:
            candidatos.append(trip_id)
        variantes = []
        for otro_id, meta in todas.items():
            if otro_id == trip_id or otro_id not in pasos:
                continue
            if meta.get("programada_en_fecha"):
                continue
            if meta.get("direction_id") == expedicion.get(
                    "direction_id") \
                    and meta.get("hora_salida") == expedicion.get(
                        "hora_salida") \
                    and [p["stop_id"] for p in meta["paradas"]] \
                    == stop_ids:
                variantes.append(otro_id)
        variantes = [v for v in variantes if v not in usados]
        variantes.sort(key=lambda tid: -len(pasos.get(tid, {})))
        candidatos.extend(variantes)
        usados.update(candidatos)
        secuencia_final = max(
            p["secuencia"] for p in expedicion["paradas"])
        for parada in expedicion["paradas"]:
            if parada["epoch_programada"] is None:
                continue
            elegida = None
            for candidato in candidatos:
                paso = registro._normalizar_paso(
                    (pasos.get(candidato) or {}).get(
                        parada["stop_id"]))
                if paso is None:
                    continue
                obs = {
                    "fecha": fecha.isoformat(),
                    "trip_id": trip_id,
                    "direction_id": expedicion["direction_id"],
                    "sentido": expedicion["sentido"],
                    "hora_salida": expedicion["hora_salida"],
                    "secuencia": parada["secuencia"],
                    "stop_id": parada["stop_id"],
                    "parada": parada["nombre"],
                    "epoch_programada": parada["epoch_programada"],
                    "epoch_paso": paso["epoch"],
                    "fuente": paso["fuente"],
                    "es_destino_final": (
                        parada["secuencia"] == secuencia_final),
                }
                if paso.get("metodo"):
                    obs["metodo"] = paso["metodo"]
                obs = _normalizar_observacion(obs)
                if obs is not None:
                    elegida = _mejor(elegida, obs)
            if elegida is not None:
                observaciones.append(elegida)
    return observaciones


# ------------------------------------------------------ persistencia

def _fusionar_en_historico(observaciones) -> bool:
    """Unión en el histórico en memoria. True si cambió algo."""
    cambio = False
    limite = (
        datetime.now(config.ZONA_HORARIA).date()
        - timedelta(days=RETENCION_DIAS)).isoformat()
    with _BLOQUEO:
        for obs in observaciones:
            if obs["fecha"] < limite:
                continue
            clave = _clave(obs)
            mejor = _mejor(_historico.get(clave), obs)
            if mejor is not _historico.get(clave):
                _historico[clave] = mejor
                cambio = True
        for clave in [c for c, o in _historico.items()
                      if o["fecha"] < limite]:
            del _historico[clave]
            cambio = True
    return cambio


def _cargar_historico(forzar: bool = False) -> None:
    """Recarga el histórico de Redis y del fichero espejo.

    Fusión por unión de ambas copias. Si ninguna se pudo leer
    (Redis caído al arrancar), no se marca cargado y la próxima
    acumulación reintenta, como mucho una vez por minuto.
    """
    global _historico_cargado, _ultimo_intento_carga, _redis_ok
    ahora = time.time()
    with _BLOQUEO:
        if _historico_cargado and not forzar:
            return
        if not forzar and ahora - _ultimo_intento_carga < 60:
            return
        _ultimo_intento_carga = ahora
    leido = False
    cliente = registro._obtener_cliente_redis()
    if cliente is not None:
        try:
            crudo = cliente.get(CLAVE_REDIS)
            _redis_ok = True
            leido = True
            if crudo:
                datos = json.loads(crudo)
                _fusionar_en_historico([
                    obs for obs in (
                        _normalizar_observacion(o)
                        for o in datos.get("observaciones") or [])
                    if obs is not None])
        except Exception:
            _redis_ok = False
    try:
        datos = json.loads(
            Path(RUTA_HISTORICO).read_text(encoding="utf-8"))
        leido = True
        _fusionar_en_historico([
            obs for obs in (
                _normalizar_observacion(o)
                for o in datos.get("observaciones") or [])
            if obs is not None])
    except FileNotFoundError:
        # Sin fichero todavía no es un fallo: puede ser el
        # primer arranque y Redis manda.
        if cliente is None:
            leido = True
    except Exception:
        pass
    if leido:
        with _BLOQUEO:
            _historico_cargado = True


def _guardar_historico(forzar: bool = False) -> bool:
    """Persiste el histórico en Redis y en el fichero espejo."""
    global _ultimo_guardado, _redis_ok, _historico_guardado_en
    ahora = time.time()
    with _BLOQUEO:
        if not forzar and ahora - _ultimo_guardado \
                < INTERVALO_GUARDADO_SEGUNDOS:
            return False
        _ultimo_guardado = ahora
        observaciones = sorted(
            _historico.values(),
            key=lambda o: (o["fecha"], o["hora_salida"],
                           o["secuencia"] or 0))
    datos = {
        "schema_version": 1,
        "linea": LINEA,
        "actualizado": datetime.now(
            config.ZONA_HORARIA).isoformat(),
        "observaciones": observaciones,
    }
    texto = json.dumps(datos, ensure_ascii=False)
    ok = False
    cliente = registro._obtener_cliente_redis()
    if cliente is not None:
        try:
            cliente.set(CLAVE_REDIS, texto, ex=TTL_REDIS_SEGUNDOS)
            _redis_ok = True
            ok = True
        except Exception:
            _redis_ok = False
    try:
        ruta = Path(RUTA_HISTORICO)
        ruta.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            dir=str(ruta.parent), prefix=ruta.name + ".",
            suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fichero:
                fichero.write(texto)
                fichero.flush()
                os.fsync(fichero.fileno())
            os.replace(tmp, ruta)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        ok = True
    except OSError:
        pass
    if ok:
        _historico_guardado_en = datos["actualizado"]
    return ok


def acumular_desde_registro() -> int:
    """Acumula los pasos T05-01 que el registro tiene ahora.

    Lee la foto del store tal cual (sea de hoy o de ayer antes
    de la poda de medianoche) sin tocar el registro: ni lo
    guarda ni lo poda. Devuelve cuántas observaciones se han
    casado. Nunca lanza: si algo falla, el registro y el
    estudio siguen como estaban.
    """
    try:
        _cargar_historico()
        with registro._BLOQUEO:
            fecha_txt = str(registro._store.get("fecha") or "")
            pasos = {
                str(trip_id): dict(por_parada)
                for trip_id, por_parada in (
                    registro._store.get("pasos") or {}).items()
                if isinstance(por_parada, dict)}
        if not fecha_txt or not pasos:
            return 0
        fecha = date.fromisoformat(fecha_txt)
        observaciones = observaciones_desde_pasos(fecha, pasos)
        if not observaciones:
            return 0
        cambio = _fusionar_en_historico(observaciones)
        hoy = datetime.now(config.ZONA_HORARIA).date()
        # Al cambiar de día se fuerza la escritura: ese día está
        # a punto de podarse del registro y debe quedar
        # persistido en el histórico antes.
        if cambio or fecha != hoy:
            _guardar_historico(forzar=fecha != hoy)
        return len(observaciones)
    except Exception:
        return 0


# --------------------------------------------------------- estadística

def _porcentaje(parte: int, total: int):
    return round(100.0 * parte / total, 1) if total else None


def _minutos(segundos):
    return round(segundos / 60.0, 2) if segundos is not None else None


def _estadistica(observaciones: list) -> dict:
    muestra = len(observaciones)
    desviaciones = [o["desviacion_segundos"] for o in observaciones]
    adelantado = sum(
        1 for d in desviaciones if d < -CRITERIO_EN_HORA_SEGUNDOS)
    en_hora = sum(
        1 for d in desviaciones
        if abs(d) <= CRITERIO_EN_HORA_SEGUNDOS)
    tarde = sum(
        1 for d in desviaciones if d > CRITERIO_EN_HORA_SEGUNDOS)
    observados = sum(
        1 for o in observaciones if o["fuente"] in FUENTES_OBSERVADAS)
    gps = sum(1 for o in observaciones if o["fuente"] == "gps")
    prevision = sum(
        1 for o in observaciones if o["fuente"] == "prevision")
    por_fuente: dict = {}
    for o in observaciones:
        por_fuente[o["fuente"]] = por_fuente.get(o["fuente"], 0) + 1
    media = statistics.fmean(desviaciones) if desviaciones else None
    mediana = (
        statistics.median(desviaciones) if desviaciones else None)
    return {
        "muestra_pasos": muestra,
        "muestra_expediciones": len({
            (o["fecha"], o["trip_id"]) for o in observaciones}),
        "adelantado": adelantado,
        "en_hora": en_hora,
        "tarde": tarde,
        "adelantado_porcentaje": _porcentaje(adelantado, muestra),
        "en_hora_porcentaje": _porcentaje(en_hora, muestra),
        "tarde_porcentaje": _porcentaje(tarde, muestra),
        "observados": observados,
        "estimados_gps": gps,
        "estimados_prevision": prevision,
        "muestra_por_fuente": por_fuente,
        "desviacion_media_segundos": (
            round(media) if media is not None else None),
        "desviacion_mediana_segundos": (
            round(mediana) if mediana is not None else None),
        "desviacion_media_minutos": _minutos(media),
        "desviacion_mediana_minutos": _minutos(mediana),
    }


def _llegada_zaragoza(observaciones: list) -> dict:
    """Llegadas reales a la Intermodal (solo Fraga → Zaragoza)."""
    llegadas = [
        o for o in observaciones
        if o.get("direction_id") == 0 and o.get("es_destino_final")]
    desviaciones = [o["desviacion_segundos"] for o in llegadas]
    media = statistics.fmean(desviaciones) if desviaciones else None
    mediana = (
        statistics.median(desviaciones) if desviaciones else None)
    return {
        "definicion": (
            "Última parada (Zaragoza. Estación Intermodal) solo "
            "en sentido Fraga → Zaragoza; las salidas desde la "
            "Intermodal no cuentan como llegada."),
        "muestra_llegadas": len(llegadas),
        "media_segundos": round(media) if media is not None else None,
        "mediana_segundos": (
            round(mediana) if mediana is not None else None),
        "media_minutos": _minutos(media),
        "mediana_minutos": _minutos(mediana),
    }


def _segmento_pina_osera(observaciones: list) -> dict:
    """Tiempo extra Pina → Osera camino a Zaragoza, por expedición."""
    por_expedicion: dict = {}
    for o in observaciones:
        if o.get("direction_id") != 0:
            continue
        por_expedicion.setdefault(
            (o["fecha"], o["trip_id"]), {})[o["parada"]] = o
    diferencias = []
    for paradas in por_expedicion.values():
        pina = next(
            (o for nombre, o in paradas.items()
             if nombre.startswith("Pina de Ebro")), None)
        osera = next(
            (o for nombre, o in paradas.items()
             if nombre.startswith("Osera de Ebro")), None)
        if pina is not None and osera is not None:
            diferencias.append(
                osera["desviacion_segundos"]
                - pina["desviacion_segundos"])
    media = statistics.fmean(diferencias) if diferencias else None
    mediana = (
        statistics.median(diferencias) if diferencias else None)
    return {
        "definicion": (
            "Tiempo extra entre Pina de Ebro y Osera de Ebro "
            "camino a Zaragoza: diferencia de desviación entre "
            "ambas paradas en la misma expedición, solo "
            "expediciones con los dos pasos registrados."),
        "muestra_expediciones": len(diferencias),
        "media_segundos": round(media) if media is not None else None,
        "mediana_segundos": (
            round(mediana) if mediana is not None else None),
        "media_minutos": _minutos(media),
        "mediana_minutos": _minutos(mediana),
    }


def _texto_periodo(desde: date | None, hasta: date | None) -> str:
    if desde is None or hasta is None:
        return "sin muestra todavía"
    if desde == hasta:
        return "%d de %s de %d" % (
            desde.day, _MESES[desde.month - 1], desde.year)
    if desde.year == hasta.year and desde.month == hasta.month:
        return "%d–%d de %s de %d" % (
            desde.day, hasta.day, _MESES[desde.month - 1],
            desde.year)
    if desde.year == hasta.year:
        return "%d de %s – %d de %s de %d" % (
            desde.day, _MESES[desde.month - 1], hasta.day,
            _MESES[hasta.month - 1], hasta.year)
    return "%d de %s de %d – %d de %s de %d" % (
        desde.day, _MESES[desde.month - 1], desde.year,
        hasta.day, _MESES[hasta.month - 1], hasta.year)


def _observaciones_totales(hoy: date) -> list:
    """Semilla + histórico acumulado, dentro de la retención."""
    limite = (hoy - timedelta(days=RETENCION_DIAS)).isoformat()
    fusionadas: dict = {}
    for obs in _cargar_semilla()["observaciones"]:
        if obs["fecha"] >= limite:
            fusionadas[_clave(obs)] = _mejor(
                fusionadas.get(_clave(obs)), obs)
    with _BLOQUEO:
        historico = list(_historico.values())
    for obs in historico:
        if obs["fecha"] >= limite:
            fusionadas[_clave(obs)] = _mejor(
                fusionadas.get(_clave(obs)), obs)
    return sorted(
        fusionadas.values(),
        key=lambda o: (o["fecha"], o["hora_salida"],
                       o["secuencia"] or 0))


def puntualidad_t0501(ahora: datetime | None = None) -> dict:
    """Cifras de Datos para la T05-01, con hoy ya incluido."""
    if ahora is None:
        ahora = datetime.now(config.ZONA_HORARIA)
    # Hoy entra en el cálculo en la misma petición: se acumula
    # lo que el registro tenga ahora mismo.
    acumular_desde_registro()
    hoy = ahora.date()
    observaciones = _observaciones_totales(hoy)
    total = _estadistica(observaciones)
    fechas = sorted({o["fecha"] for o in observaciones})
    desde = date.fromisoformat(fechas[0]) if fechas else None
    hasta = date.fromisoformat(fechas[-1]) if fechas else None
    por_dia = []
    for fecha_txt in fechas:
        del_dia = [o for o in observaciones
                   if o["fecha"] == fecha_txt]
        entrada = {"fecha": fecha_txt}
        entrada.update(_estadistica(del_dia))
        entrada["llegada_zaragoza"] = _llegada_zaragoza(del_dia)
        entrada["segmento_pina_osera"] = _segmento_pina_osera(del_dia)
        por_dia.append(entrada)
    hoy_obs = [o for o in observaciones
               if o["fecha"] == hoy.isoformat()]
    semilla = _cargar_semilla()
    limite = (hoy - timedelta(days=RETENCION_DIAS)).isoformat()
    semilla_obs = [o for o in semilla["observaciones"]
                   if o["fecha"] >= limite]
    previo_obs = semilla["dia_previo"]
    resultado = {
        "modo": "autobus",
        "linea": LINEA,
        "concesion": CONCESION,
        "nombre": "Autobús T05-01 Fraga – Zaragoza",
        "criterio_en_hora_minutos": 2,
        "actualizado": ahora.isoformat(),
        "actualizacion": {
            "tipo": "automatica_continua_con_rollup_diario",
            "descripcion": (
                "Los pasos nuevos se acumulan en cada guardado "
                "del registro en vivo y el día se consolida "
                "antes de la poda de medianoche, sin mensajes: "
                "la cifra visible se refresca mucho antes de "
                "24 h y hoy ya va incluido."),
            "retencion_dias": RETENCION_DIAS,
            "persistencia": {
                "redis_configurado": (
                    registro._obtener_cliente_redis() is not None),
                "redis_ok": _redis_ok,
                "historico_guardado_en": _historico_guardado_en,
            },
        },
        "periodo": {
            "desde": fechas[0] if fechas else None,
            "hasta": fechas[-1] if fechas else None,
            "texto": _texto_periodo(desde, hasta),
            "dias_con_datos": len(fechas),
            "incluye_hoy": hoy.isoformat() in fechas,
            "semilla": {
                "desde": (
                    min(o["fecha"] for o in semilla_obs)
                    if semilla_obs else None),
                "hasta": (
                    max(o["fecha"] for o in semilla_obs)
                    if semilla_obs else None),
                "muestra_pasos": len(semilla_obs),
            },
        },
        "fuente": (
            "Pasos registrados por el servidor desde el feed de "
            "GMV frente a la hora programada: observados "
            "(TripUpdates o vehículo parado) y estimados por "
            "cruce GPS, contados por separado. Semilla del "
            "17–19 de diciembre de 2026 desde las copias "
            "diarias del registro."),
    }
    resultado.update(total)
    # Alias cortos para clientes que ya leen pct_*.
    resultado["pct_adelantado"] = total["adelantado_porcentaje"]
    resultado["pct_en_hora"] = total["en_hora_porcentaje"]
    resultado["pct_tarde"] = total["tarde_porcentaje"]
    resultado["llegada_zaragoza"] = _llegada_zaragoza(observaciones)
    resultado["segmento_pina_osera"] = _segmento_pina_osera(
        observaciones)
    resultado["hoy"] = {
        "fecha": hoy.isoformat(),
        **_estadistica(hoy_obs),
        "llegada_zaragoza": _llegada_zaragoza(hoy_obs),
        "segmento_pina_osera": _segmento_pina_osera(hoy_obs),
    }
    resultado["por_dia"] = por_dia
    if previo_obs:
        resultado["dia_previo_no_incluido"] = {
            "fecha": previo_obs[0]["fecha"],
            "nota": (
                "Día previo aparte: no se suma al total ni al "
                "periodo."),
            **_estadistica(previo_obs),
            "llegada_zaragoza": _llegada_zaragoza(previo_obs),
            "segmento_pina_osera": _segmento_pina_osera(previo_obs),
        }
    return resultado
