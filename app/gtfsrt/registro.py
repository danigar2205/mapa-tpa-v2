"""Hilo registrador del registro en vivo (Mapa TPA v2).

El feed GTFS-RT de Aragón (TripUpdates y VehiclePositions) solo dice
dónde está cada autobús ahora y cuáles son sus próximas paradas: cuando
el autobús ya ha pasado por una parada, el feed deja de publicarla y
la hora real de paso se pierde. Este módulo sondea los feeds como
mucho cada 60 s (modelo de la v1: nada de sondeo continuo cada
5 s, que en vivo colgó las descargas GMV en Render; con backoff
creciente si el feed falla) y registra la primera observación de
cada paso
(trip_id, stop_id) en ``app/data/registro_vivo.json``, para que el
detalle del viaje pueda enseñar la hora real de paso por cada parada
en vez de «Sin datos».

Reglas:

- Solo el día actual (``config.ZONA_HORARIA``); al cambiar de día el
  contenido anterior se poda.
- Si un (trip_id, stop_id) ya tiene un paso registrado, se conserva
  el PRIMERO: la primera observación de un evento pasado es la más
  cercana a la hora real.
- De TripUpdates solo se registran eventos (arrival o departure, con
  departure primero) cuya hora absoluta ya haya pasado. SKIPPED y
  NO_DATA se ignoran. Si el evento solo trae delay, la hora que la
  ficha enseña (programada + delay) se guarda como fuente
  «prevision», estimada y de menor precedencia que cualquier paso
  GPS u observado: así no desaparece al terminar el servicio ni se
  pinta nunca como hora real (visto el 2026-12-20 en la T05-01,
  Villafranca y Nuez enseñadas en la app y sin registro).
- De VehiclePositions aportan horas observadas los vehículos con
  ``current_status == STOPPED_AT``: la parada de
  ``current_stop_sequence`` con el timestamp del vehículo.
- Solo durante la recogida pedida por Daniel (2026-12-16 a
  2026-12-23) se guardan también las observaciones de ocupación
  (``occupancy_status`` y, si viene, ``occupancy_percentage``) de
  las expediciones T05-01, para la estadística semanal. Fuera de
  esas fechas no se acumula ocupación.
- Paso estimado por GPS (aceptado por Daniel el 2026-12-13): con
  dos posiciones consecutivas del mismo vehículo/expedición, si el
  segmento entre ambas cruza claramente la ubicación de una parada
  de esa expedición, se registra el paso con la hora estimada de
  cruce, rotulado con fuente «gps» (en la web «pasó sobre las
  HH:MM · estimado por GPS»). Si no hay segmento válido (primera
  posición vista, hueco del feed demasiado grande o autobús casi
  parado maniobrando) pero la posición ya está en la parada, se
  registra esa presencia con su timestamp, también rotulada
  «gps»: visto en vivo el 2026-12-17 en la Intermodal, donde el
  feed se cortó 20:45-20:50 durante la llegada y el cruce solo se
  registró maniobrando a las 20:52, tarde; y en la expedición de
  las 13:00, donde la llegada se perdió entera. Sin cruce ni
  presencia en la parada no se registra nada: nunca se inventan
  pasos sin posiciones que lo respalden. Un paso
  observado (TripUpdates o STOPPED_AT) siempre gana a uno estimado
  por GPS del mismo par viaje/parada.
- En la parada de origen, la mera presencia no es la salida: un
  cruce GPS o un STOPPED_AT más de 2 minutos antes de la salida
  programada se ignora (el autobús puede estar aparcado,
  maniobrando o llegando de otro servicio; visto en vivo el
  2026-12-16 con una falsa salida de la Intermodal 7,2 min antes).
  Se espera a una señal dentro de ese margen o posterior; un
  evento de salida de TripUpdates sigue valiendo como señal real.
  La regla no toca paradas intermedias ni la llegada anticipada a
  destino. Al cargar, los pasos GPS/STOPPED_AT antiguos que la
  incumplan se purgan para no contaminar el registro del día.
- Arranque como la v1 (que funciona incluso reiniciada): al
  arrancar el proceso no se descarga nada del feed, sin tick
  inicial, sin calentamiento y sin auto-ping inmediato. La primera
  descarga ocurre solo cuando un usuario pide vehículos/llegadas/
  recorrido; el registrador empieza después, con calma (tras la
  primera descarga buena de un usuario o pasados unos minutos).
- El fichero es de runtime y NO se versiona (ver ``.gitignore``).
- Persistencia: el almacén principal es Redis (instancia
  gratuita de Render, clave ``mapa-tpa:registro-vivo``), que
  sobrevive a los reinicios del servicio web; el fichero local es
  espejo y fallback cuando no hay REDIS_URL o Redis falla. Sin
  Redis, el comportamiento es el de antes (solo fichero). El Redis
  gratuito no tiene persistencia propia: si se reinicia la propia
  instancia Redis, los pasos se pierden, pero el fichero y la
  memoria del proceso los conservan y el siguiente guardado los
  vuelve a subir a Redis.
- ``procesar_tick`` nunca lanza excepciones: si un feed falla, ese
  tick registra 0 pasos y el hilo sigue.

Otro agente (``app/gtfsrt/vehiculos.py``) leerá los pasos con
:func:`hora_real_paso`; la interfaz de este módulo no debe cambiar.
"""
from __future__ import annotations

import gzip
import json
import math
import os
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

from .. import config as config
from .. import state as state
from ..data import datasets as datasets
from . import cliente as cliente
from . import identidad as identidad

try:
    import redis
except ImportError:  # pragma: no cover - Redis es opcional en local
    redis = None

# Raíz del repo, resuelta desde este fichero (app/gtfsrt/registro.py).
RUTA_REGISTRO = Path(__file__).resolve().parents[2] / "app" / "data" / "registro_vivo.json"

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Accept": "*/*",
}

# Store en memoria: {"fecha": "YYYY-MM-DD", "pasos": {...},
# "ocupaciones": {trip_id: [{epoch, estado, porcentaje?}]}}.
# La clave ocupaciones solo se llena en la semana T05-01 indicada.
_BLOQUEO = threading.RLock()
# Serializa leer-fusionar-escribir de cargar/guardar en este proceso:
# sin él, un tick y una exportación simultáneos podían pisarse con
# fotos distintas (auditoría de fiabilidad 2026-12-17).
_BLOQUEO_PERSISTENCIA = threading.RLock()
# Un solo tick a la vez: dos ticks concurrentes compiten por las
# últimas posiciones GPS y pueden invertir segmentos.
_BLOQUEO_TICK = threading.Lock()
_store: dict = {"fecha": "", "pasos": {}, "ocupaciones": {}}

LINEA_OCUPACION_REGISTRO = "T05-01"
FECHAS_OCUPACION_T0501 = frozenset({
    "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-19",
    "2026-12-20", "2026-12-21", "2026-12-22", "2026-12-23",
})
MAX_OBSERVACIONES_OCUPACION_POR_EXPEDICION = 1000
_sucio = False

# Cliente Redis (perezoso; ver _obtener_cliente_redis) y si la última
# operación con Redis fue bien.
_cliente_redis_cache = None
_redis_ok = False
_redis_ultimo_error = None
_redis_comprobado_epoch = None
# Cortacircuitos: tras un fallo de Redis no se reintenta en cada
# guardado (cada intento costaba timeouts en serie dentro del
# tick); el fichero local sigue guardando y a los 60 s se prueba
# otra vez. Sin esto, Redis caído ralentizaba el registrador.
_redis_no_reintentar_hasta = 0.0

# Hilo registrador (idempotente; ver iniciar_registrador).
_bloqueo_hilo = threading.Lock()
_hilo: threading.Thread | None = None
_parada = threading.Event()

# Estado del último tick (para /api/v2/registro/estado): cuándo sondeó
# por última vez y cuántos pasos nuevos registró. Sirve para comprobar
# en vivo si el hilo está vivo y si el feed le está dando pasos.
_ultimo_tick_epoch: int | None = None
_ultimo_tick_nuevos: int = 0

# Observabilidad del hilo (2026-12-13 16:20 en vivo: activo true,
# ultimo_tick null y ningún error: el primer tick nunca completaba
# y no había forma de saber si el hilo había arrancado, en qué
# estaba o si había muerto con una excepción tragada).
_hilo_arrancado_epoch: int | None = None
_ultimo_latido_epoch: int | None = None
_tick_en_curso_desde_epoch: int | None = None
_ticks_completados: int = 0
_ultimo_error_hilo: dict | None = None

# Límite duro de un tick: las descargas ya tienen timeout duro
# total en cliente.py, pero el tick entero tampoco puede quedarse
# esperando para siempre a un sondeo colgado (lock, extractor,
# guardado): pasado este límite el tick se marca igualmente y el
# error queda en estado. Dos feeds en serie con timeout duro de
# 12 s cada uno caben de sobra.
LIMITE_TICK_SEGUNDOS = 40

# Modelo de la v1, que funciona en el mismo Render: nada de sondeo
# continuo cada 5 s. En vivo 2026-12-13 tras ff4e56f las descargas
# GMV se colgaban 34-52 s y los ticks no completaban, mientras la
# v1 descargaba en 1,6 s pidiendo solo bajo demanda: hipótesis
# principal, GMV limitando/colgando la IP de salida de la v2 por
# martilleo continuo. El registrador sondea como mucho cada 60 s
# (suficiente para pasos por parada sin inventar horas; si un paso
# se pierde entre sondeos, no se inventa) y con backoff creciente
# si el tick falla o se cuelga, para dejar de martillear y
# permitir que GMV desbloquee.
INTERVALO_MINIMO_TICK_SEGUNDOS = 60
BACKOFF_TICK_SEGUNDOS = (60, 120, 300, 600)
_ultimo_tick_feed_ok: bool | None = None
_fallos_consecutivos_tick: int = 0
_backoff_tick_hasta_epoch: int | None = None

# Sondeo adaptativo (Daniel, 2026-12-13: pillar más paradas sin
# que se cuelgue ni bloquee la web). Solo se acorta a 15 s cuando
# el último tick descargó bien, rápido y con vehículos en el feed;
# sin servicio se queda en 60 s. Cortocircuito: cualquier tick
# fallido o lento (>10 s) desactiva el modo adaptativo 30 min y
# vuelve a 60 s+ con el backoff de siempre. Las peticiones de
# usuario nunca esperan al registrador: leen la foto compartida.
INTERVALO_ACTIVO_TICK_SEGUNDOS = 15
DURACION_MAXIMA_TICK_ACTIVO_SEGUNDOS = 10
BLOQUEO_ADAPTATIVO_SEGUNDOS = 1800
_ultimo_tick_entidades: int = 0
_ultimo_tick_duracion_segundos: float | None = None
_adaptativo_bloqueado_hasta_epoch: int | None = None

# Arranque como la v1: el proceso recién arrancado no descarga
# nada del feed. La v1 al reiniciar no hace nada hasta que alguien
# pide los autobuses y funciona; la v2 lanzaba registrador +
# calentamiento + auto-ping a la vez y esa tormenta de arranque
# dejaba la primera descarga GMV colgada en frío (2026-12-13).
# El registrador empieza con calma: 30 s después de la primera
# descarga buena pedida por un usuario, o a los 3 min de arrancar
# el proceso si nadie ha pedido nada (el toque de mantenimiento
# cada 13 min también lo despierta pasado ese plazo).
ESPERA_ARRANQUE_REGISTRADOR_SEGUNDOS = 180
ESPERA_TRAS_PRIMERA_DESCARGA_USUARIO_SEGUNDOS = 30
_proceso_arrancado_epoch: float = time.time()
_primera_descarga_usuario_ok_epoch: float | None = None
_arranque_programado = False
_bloqueo_arranque = threading.Lock()

# Paso estimado por GPS: cruce claro del segmento entre dos
# posiciones consecutivas del mismo vehículo/expedición sobre la
# ubicación de una parada de esa expedición. Umbrales conservadores:
# sin cruce claro no se registra.
DISTANCIA_MAX_CRUCE_GPS_METROS = 150.0
# Presencia en origen (cruce GPS o STOPPED_AT) más de 2 min antes
# de la salida programada no es una salida: se ignora.
MARGEN_SALIDA_ORIGEN_SEGUNDOS = 120
DT_MAX_CRUCE_GPS_SEGUNDOS = 600
SEGMENTO_MIN_CRUCE_GPS_METROS = 30.0
VELOCIDAD_MAX_CRUCE_GPS_MPS = 45.0
# Última posición vista por (trip_id, vehículo): {lat, lon, epoch}.
_ultimas_posiciones_gps: dict = {}
_bloqueo_posiciones_gps = threading.Lock()
# Índice stop_id -> (lat, lon) por concesión, construido una vez.
_indice_coordenadas_paradas: dict = {}


def _hoy_iso() -> str:
    return datetime.now(config.ZONA_HORARIA).date().isoformat()


def _tiene_campo(mensaje, nombre: str) -> bool:
    """HasField tolerante: algunos campos escalares no admiten consulta."""
    comprobar = getattr(mensaje, "HasField", None)
    if not callable(comprobar):
        return False
    try:
        return bool(comprobar(nombre))
    except (TypeError, ValueError):
        return False


def _asegurar_hoy_bloqueado() -> None:
    """Vacía el store si su fecha no es hoy. Llamar con _BLOQUEO tomado."""
    global _sucio
    hoy = _hoy_iso()
    if _store.get("fecha") != hoy:
        _store["fecha"] = hoy
        _store["pasos"] = {}
        _store["ocupaciones"] = {}
        _sucio = False


# Fuentes de un paso registrado: «tu» TripUpdates y «vp»
# VehiclePositions STOPPED_AT son observadas; «gps» es la hora
# estimada de cruce por la parada; «observado» es el formato
# legado (solo epoch, sin fuente guardada).
FUENTES_PASO_OBSERVADO = ("tu", "vp", "observado")
# Fuentes estimadas: cruce/presencia por GPS y previsión del feed
# (programada + delay de TripUpdates). Nunca «hora real».
FUENTES_PASO_ESTIMADO = ("gps", "prevision")


def _clase_paso(paso) -> int:
    """Precedencia de un paso: observado directo > cruce GPS >
    TripUpdates con hora absoluta > presencia GPS > previsión."""
    if paso["fuente"] in ("vp", "observado"):
        return 4
    if paso["fuente"] == "gps" and paso.get("metodo") == "cruce":
        return 3
    if paso["fuente"] == "tu":
        return 2
    if paso["fuente"] == "gps":
        return 1
    return 0


def _normalizar_paso(valor) -> dict | None:
    """Paso limpio {epoch, fuente} desde el formato guardado.

    Acepta el formato legado (epoch entero, paso observado) y el
    actual ({epoch, fuente}). None si no es válido."""
    if isinstance(valor, dict):
        try:
            epoch = int(valor.get("epoch"))
        except (TypeError, ValueError):
            return None
        fuente = str(valor.get("fuente") or "observado")
        if fuente not in FUENTES_PASO_OBSERVADO + FUENTES_PASO_ESTIMADO:
            # Fuente desconocida (formato de otra versión): se
            # descarta el paso antes que leerlo como observado.
            return None
        paso = {"epoch": epoch, "fuente": fuente}
        # Metadatos de calidad del paso GPS: método (cruce
        # interpolado o presencia en la parada) y dt del segmento
        # entre posiciones. Aditivos: la fuente sigue siendo
        # «gps» y la web no cambia, pero el informe puede
        # estratificar (la presencia tras un hueco es una cota
        # tardía, el cruce una estimación centrada).
        metodo = str(valor.get("metodo") or "")
        if metodo in ("cruce", "presencia"):
            paso["metodo"] = metodo
        try:
            dt = int(valor.get("dt"))
        except (TypeError, ValueError):
            dt = None
        if dt is not None and dt >= 0:
            paso["dt"] = dt
        return paso
    try:
        return {"epoch": int(valor), "fuente": "observado"}
    except (TypeError, ValueError):
        return None


# Cache (id(dataset), trip_id) -> (dataset, (stop_id, segundos) | None)
# con la parada de origen y su salida programada en segundos GTFS.
_cache_origen_viaje: dict = {}


def _segundos_horario(valor) -> int | None:
    """Segundos desde medianoche de una hora GTFS (admite >24:00)."""
    try:
        horas, minutos, segundos = (
            int(parte) for parte in str(valor).split(":"))
    except (TypeError, ValueError):
        return None
    if horas < 0 or minutos not in range(60) or segundos not in range(60):
        return None
    return horas * 3600 + minutos * 60 + segundos


def _info_origen_viaje(dataset, trip_id):
    """(stop_id, segundos programados) del origen, o None.

    El origen es la secuencia mínima del lookup; la hora sale de
    los stop_times de esa parada (la más temprana si la misma
    parada es también término de una circular). Sin lookup o sin
    hora no se aplica ninguna guarda: no se inventa el origen."""
    trip_id = str(trip_id or "")
    clave = (id(dataset), trip_id)
    cacheado = _cache_origen_viaje.get(clave)
    if cacheado is not None and cacheado[0] is dataset:
        return cacheado[1]
    info = None
    secuencias = (
        dataset.get("lookup", {}).get("trips", {}).get(trip_id, {}))
    if isinstance(secuencias, dict) and secuencias:
        try:
            secuencia_origen = min(int(s) for s in secuencias)
            stop_origen = str(secuencias.get(
                str(secuencia_origen),
                secuencias.get(secuencia_origen, "")) or "")
        except (TypeError, ValueError):
            stop_origen = ""
        if stop_origen:
            segundos = [
                valor for valor in (
                    _segundos_horario(
                        registro.get("departure_time")
                        or registro.get("arrival_time"))
                    for registro in dataset.get("schedule", {}).get(
                        "stop_times", [])
                    if str(registro.get("trip_id") or "") == trip_id
                    and str(registro.get("stop_id") or "") == stop_origen)
                if valor is not None]
            if segundos:
                info = (stop_origen, min(segundos))
    if len(_cache_origen_viaje) >= 1024:
        _cache_origen_viaje.clear()
    _cache_origen_viaje[clave] = (dataset, info)
    return info


def _paso_origen_demasiado_temprano(dataset, trip_id, stop_id,
                                    epoch) -> bool:
    """True si el paso es presencia en origen muy antes de salir.

    Solo para la parada de origen y solo si el epoch cae más de
    MARGEN_SALIDA_ORIGEN_SEGUNDOS antes de la salida programada
    (candidata más cercana al epoch, para servicios que cruzan la
    medianoche)."""
    info = _info_origen_viaje(dataset, trip_id)
    if info is None or str(stop_id or "") != info[0]:
        return False
    from datetime import timedelta

    fecha = datetime.fromtimestamp(
        int(epoch), config.ZONA_HORARIA).date()
    candidatos = []
    for desplazamiento in (-1, 0, 1):
        base = datetime.combine(
            fecha + timedelta(days=desplazamiento),
            datetime.min.time(), tzinfo=config.ZONA_HORARIA)
        candidatos.append(int(base.timestamp()) + info[1])
    programada = min(candidatos, key=lambda c: abs(c - int(epoch)))
    return int(epoch) < programada - MARGEN_SALIDA_ORIGEN_SEGUNDOS


def _dataset_de_viaje(trip_id):
    """Dataset de la concesión cuyo lookup conoce el viaje, o None."""
    for codigo in datasets.CATALOGO_CONCESIONES:
        dataset = state.obtener_dataset_gtfs(codigo)
        if str(trip_id) in dataset.get("lookup", {}).get("trips", {}):
            return dataset
    return None


def _validar_pasos(datos) -> dict | None:
    """Pasos limpios {trip_id: {stop_id: {epoch, fuente}}} de un
    dict cargado
    (fichero o Redis), o None si la fecha no es hoy o no es válido."""
    if not isinstance(datos, dict):
        return None
    if datos.get("fecha") != _hoy_iso():
        return None
    pasos = datos.get("pasos")
    if not isinstance(pasos, dict):
        return None
    limpios: dict[str, dict[str, dict]] = {}
    for trip_id, por_parada in pasos.items():
        if not isinstance(por_parada, dict):
            continue
        entradas = {}
        for stop_id, valor in por_parada.items():
            paso = _normalizar_paso(valor)
            if paso is not None:
                entradas[str(stop_id)] = paso
        if entradas:
            limpios[str(trip_id)] = entradas
    # Purga de falsos pasos de origen guardados antes de la guarda:
    # presencia GPS/STOPPED_AT muy antes de la salida programada no
    # fue una salida. TripUpdates (señal real) y el formato legado
    # no se tocan.
    for trip_id in list(limpios):
        dataset = _dataset_de_viaje(trip_id)
        if dataset is None:
            continue
        for stop_id, paso in list(limpios[trip_id].items()):
            if paso["fuente"] in ("gps", "vp", "prevision") and \
                    _paso_origen_demasiado_temprano(
                        dataset, trip_id, stop_id, paso["epoch"]):
                del limpios[trip_id][stop_id]
        if not limpios[trip_id]:
            del limpios[trip_id]
    return limpios


def _normalizar_ocupacion(valor) -> dict | None:
    """Observación limpia {epoch, estado?, porcentaje?} o None.

    ``estado`` es el OccupancyStatus GTFS-RT (0-8) y ``porcentaje``
    el occupancy_percentage (0-100) solo si el feed lo publica.
    """
    if not isinstance(valor, dict):
        return None
    try:
        epoch = int(valor.get("epoch"))
    except (TypeError, ValueError):
        return None
    if epoch <= 0:
        return None
    limpia: dict = {"epoch": epoch}
    if valor.get("estado") is not None:
        try:
            estado = int(valor["estado"])
        except (TypeError, ValueError):
            estado = None
        if estado is not None and 0 <= estado <= 8:
            limpia["estado"] = estado
    if valor.get("porcentaje") is not None:
        try:
            porcentaje = float(valor["porcentaje"])
        except (TypeError, ValueError):
            porcentaje = None
        if porcentaje is not None and math.isfinite(porcentaje) \
                and 0 <= porcentaje <= 100:
            limpia["porcentaje"] = (
                int(porcentaje) if porcentaje.is_integer() else porcentaje)
    if "estado" not in limpia and "porcentaje" not in limpia:
        return None
    return limpia


def _validar_ocupaciones(datos) -> dict:
    """Ocupaciones limpias de un store cargado; {} si no trae.

    Los datos antiguos sin la clave siguen siendo válidos: la
    ocupación es una clave añadida, no un cambio de formato.
    """
    if not isinstance(datos, dict):
        return {}
    ocupaciones = datos.get("ocupaciones")
    if not isinstance(ocupaciones, dict):
        return {}
    limpias: dict[str, list[dict]] = {}
    for trip_id, observaciones in ocupaciones.items():
        if not isinstance(observaciones, list):
            continue
        vistas = set()
        entradas = []
        for valor in observaciones:
            ocupacion = _normalizar_ocupacion(valor)
            if ocupacion is None:
                continue
            clave = (
                ocupacion["epoch"],
                ocupacion.get("estado"),
                ocupacion.get("porcentaje"),
            )
            if clave in vistas:
                continue
            vistas.add(clave)
            entradas.append(ocupacion)
            if len(entradas) >= MAX_OBSERVACIONES_OCUPACION_POR_EXPEDICION:
                break
        if entradas:
            entradas.sort(key=lambda o: o["epoch"])
            limpias[str(trip_id)] = entradas
    return limpias


def _validar_store(datos):
    """(pasos, ocupaciones) de hoy o None si el store no vale."""
    pasos = _validar_pasos(datos)
    if pasos is None:
        return None
    return pasos, _validar_ocupaciones(datos)


def _mejor_paso(actual, candidato):
    """El paso que debe quedar entre dos del mismo par viaje/parada.

    Misma precedencia que registrar_paso: observado (tu/vp/legado)
    gana a estimado por GPS; dentro de la misma clase queda el
    primero (epoch menor, la observación más cercana a la real)."""
    if actual is None:
        return candidato
    if candidato is None:
        return actual
    if _clase_paso(candidato) != _clase_paso(actual):
        return candidato if _clase_paso(candidato) > _clase_paso(actual) else actual
    return candidato if candidato["epoch"] < actual["epoch"] else actual


def _fusionar_stores(*stores):
    """Unión de stores (pasos, ocupaciones) ya validados.

    El registro puede divergir entre memoria, Redis y fichero si
    dos escritores se pisan (visto en vivo el 2026-12-17: al
    reiniciar, el total bajó de 104 a 103 pasos y desapareció
    Osera de la expedición de las 07:30, porque cargar elegía
    Redis y descartaba la copia en memoria/fichero, que tenía
    pasos y horas distintas). Fusionar por unión hace que ninguna
    copia pise a otra: ningún paso se pierde por recargar."""
    pasos: dict[str, dict[str, dict]] = {}
    ocupaciones: dict[str, list[dict]] = {}
    vistas: dict[str, set] = {}
    for store in stores:
        if store is None:
            continue
        pasos_store, ocupaciones_store = store
        for trip_id, por_parada in pasos_store.items():
            destino = pasos.setdefault(trip_id, {})
            for stop_id, paso in por_parada.items():
                destino[stop_id] = _mejor_paso(destino.get(stop_id), paso)
        for trip_id, observaciones in ocupaciones_store.items():
            destino = ocupaciones.setdefault(trip_id, [])
            claves = vistas.setdefault(trip_id, set())
            for ocupacion in observaciones:
                clave = (
                    ocupacion["epoch"],
                    ocupacion.get("estado"),
                    ocupacion.get("porcentaje"),
                )
                if clave not in claves:
                    claves.add(clave)
                    destino.append(ocupacion)
    for trip_id in ocupaciones:
        ocupaciones[trip_id] = sorted(
            ocupaciones[trip_id], key=lambda o: o["epoch"]
        )[:MAX_OBSERVACIONES_OCUPACION_POR_EXPEDICION]
    return pasos, ocupaciones


def _ruta_recuperacion() -> Path:
    """Fichero opcional de recuperación junto al registro local.

    Si existe un registro_recuperacion.json con fecha de hoy (una
    copia exportada del propio registro, p. ej. la de las 20:51
    del 2026-12-17), cargar lo fusiona por unión para restaurar
    pasos perdidos en un reinicio sin inventar ninguna hora. Con
    fecha de otro día se ignora, así que caduca solo."""
    return Path(RUTA_REGISTRO).with_name("registro_recuperacion.json")


def _obtener_cliente_redis():
    """Cliente Redis del registro, o None si no hay URL o no hay
    librería. No conecta hasta el primer comando (from_url es
    perezoso), así que es barato llamarlo en cada operación."""
    global _cliente_redis_cache
    if _cliente_redis_cache is not None:
        return _cliente_redis_cache
    url = getattr(config, "REGISTRO_VIVO_REDIS_URL", "") or ""
    if not url or redis is None:
        return None
    try:
        _cliente_redis_cache = redis.Redis.from_url(
            url,
            decode_responses=True,
            socket_connect_timeout=1,
            socket_timeout=1,
            health_check_interval=30,
        )
    except Exception:
        return None
    return _cliente_redis_cache


def _reiniciar_cliente_redis() -> None:
    """Olvida el cliente Redis cacheado (para tests)."""
    global _cliente_redis_cache, _redis_ok, _redis_ultimo_error
    global _redis_comprobado_epoch, _redis_no_reintentar_hasta
    _cliente_redis_cache = None
    _redis_ok = False
    _redis_ultimo_error = None
    _redis_comprobado_epoch = None
    _redis_no_reintentar_hasta = 0.0


def _redis_fallo(exc) -> None:
    global _redis_ok, _redis_ultimo_error, _redis_comprobado_epoch
    global _redis_no_reintentar_hasta
    _redis_ok = False
    _redis_ultimo_error = f"{type(exc).__name__}: {exc}"[:200]
    _redis_comprobado_epoch = int(time.time())
    _redis_no_reintentar_hasta = time.monotonic() + 60


def _redis_bien() -> None:
    global _redis_ok, _redis_ultimo_error, _redis_comprobado_epoch
    global _redis_no_reintentar_hasta
    _redis_ok = True
    _redis_ultimo_error = None
    _redis_comprobado_epoch = int(time.time())
    _redis_no_reintentar_hasta = 0.0


def _redis_en_pausa() -> bool:
    return time.monotonic() < _redis_no_reintentar_hasta


def _segundos_hasta_fin_dia() -> int:
    """Segundos hasta la medianoche local + 1 h de gracia: el TTL de
    la clave de Redis. Al cambiar de día el contenido se poda igual
    por fecha, así que el TTL es solo limpieza."""
    from datetime import timedelta

    ahora = datetime.now(config.ZONA_HORARIA)
    medianoche = (ahora + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return max(60, int((medianoche - ahora).total_seconds()) + 3600)


def _leer_redis():
    """(pasos, ocupaciones) de hoy en Redis, o None si no hay nada
    válido (sin Redis, clave ausente, fecha de otro día o error).
    Nunca lanza."""
    cliente = _obtener_cliente_redis()
    if cliente is None or _redis_en_pausa():
        return None
    try:
        crudo = cliente.get(config.REGISTRO_VIVO_REDIS_KEY)
    except Exception as exc:
        _redis_fallo(exc)
        print(f"[REGISTRO VIVO ERROR] no se pudo leer Redis: {exc}")
        return None
    # GET correcto aunque la clave no exista (día nuevo, TTL
    # caducado): Redis responde. Antes redis_ok quedaba False
    # todo el día si aún no había pasos que guardar y el estado
    # decía «Redis caído» con Redis sano (2027-01-01).
    _redis_bien()
    if crudo is None:
        return None
    try:
        datos = json.loads(crudo)
    except (ValueError, TypeError, UnicodeError):
        return None
    return _validar_store(datos)


def _escribir_redis(datos) -> bool:
    """Escribe todo el store en Redis (clave única, TTL hasta fin de
    día). Devuelve True si se escribió, False si no hay Redis o
    falló (sin lanzar)."""
    cliente = _obtener_cliente_redis()
    if cliente is None or _redis_en_pausa():
        return False
    try:
        cliente.set(
            config.REGISTRO_VIVO_REDIS_KEY,
            json.dumps(datos, ensure_ascii=False),
            ex=_segundos_hasta_fin_dia(),
        )
    except Exception as exc:
        _redis_fallo(exc)
        print(f"[REGISTRO VIVO ERROR] no se pudo guardar en Redis: {exc}")
        return False
    _redis_bien()
    return True


def _guardar_fichero(datos) -> bool:
    """Escribe datos en el fichero local de forma atómica
    (tmp + os.replace). Devuelve True si se escribió, False si
    falló (sin lanzar). No toca _sucio."""
    ruta = Path(RUTA_REGISTRO)
    try:
        ruta.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            dir=str(ruta.parent), prefix=ruta.name + ".", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fichero:
                json.dump(datos, fichero, ensure_ascii=False)
                fichero.flush()
                os.fsync(fichero.fileno())
            os.replace(tmp, ruta)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError as exc:
        print(f"[REGISTRO VIVO ERROR] no se pudo guardar {ruta}: {exc}")
        return False
    return True


def _leer_store_fichero(ruta):
    """(pasos, ocupaciones) de hoy de un fichero JSON, o None."""
    try:
        datos = json.loads(Path(ruta).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    return _validar_store(datos)


def cargar_registro() -> None:
    """Carga el registro en el store en memoria.

    Fusiona por unión Redis, el fichero local y el fichero de
    recuperación si lo hay: ninguna copia descarta a otra (antes
    se elegía Redis y se perdía lo que solo tuviera el fichero;
    visto en vivo el 2026-12-17 al reiniciar tras un despliegue).
    La unión se reescribe en fichero y Redis para que todas las
    copias converjan y un falso paso de origen purgado no
    reaparezca en la siguiente carga ni en la copia diaria.

    Tolera fichero inexistente o JSON corrupto (empieza vacío, sin
    lanzar). Si la fecha guardada no es hoy, se descarta el contenido.
    """
    # Antes de descartar un posible día anterior en memoria, sus
    # pasos T05-01 quedan acumulados en el histórico de
    # puntualidad (rollup diario silencioso, sin mensajes).
    _acumular_puntualidad_t0501()
    with _BLOQUEO_PERSISTENCIA:
        _cargar_registro_bloqueado()
    _acumular_puntualidad_t0501()


def _cargar_registro_bloqueado() -> None:
    global _sucio
    hoy = _hoy_iso()
    store_redis = _leer_redis()
    store_fichero = _leer_store_fichero(RUTA_REGISTRO)
    store_recuperacion = _leer_store_fichero(_ruta_recuperacion())
    # No se fusiona la memoria: cargar es recarga desde las copias
    # persistentes (arranque o cambio de día); lo solo-en-memoria
    # sin guardar ya lo fusiona guardar_registro antes de escribir.
    fusionado = _fusionar_stores(
        store_redis, store_fichero, store_recuperacion)
    with _BLOQUEO:
        _store["fecha"] = hoy
        _store["pasos"], _store["ocupaciones"] = fusionado
        _sucio = False
    if store_redis is not None or store_fichero is not None \
            or store_recuperacion is not None:
        if fusionado != store_redis or fusionado != store_fichero:
            datos_limpios = {
                "fecha": hoy,
                "pasos": fusionado[0],
                "ocupaciones": fusionado[1],
            }
            _guardar_fichero(datos_limpios)
            _escribir_redis(datos_limpios)


def guardar_registro() -> bool:
    """Escribe el store en el fichero local y en Redis (si hay).

    Antes de escribir fusiona lo que ya hubiera en Redis/fichero
    con la memoria: si otro escritor guardó pasos que este proceso
    no tiene, la unión se conserva en vez de pisarla con la copia
    local (causa de la pérdida del 2026-12-17). Devuelve True si
    al menos uno de los dos guardó. Si algún destino configurado
    falla, el store queda marcado como modificado para reintentar
    en el próximo tick en vez de darlo por guardado.
    """
    # Puntualidad T05-01 de Datos: acumular antes de que
    # _asegurar_hoy pode un posible día anterior y otra vez
    # después, con la unión ya fusionada de hoy. Así el
    # histórico se actualiza solo en cada guardado (rollup
    # diario silencioso) sin tocar pasos ni ocupación.
    _acumular_puntualidad_t0501()
    with _BLOQUEO_PERSISTENCIA:
        resultado = _guardar_registro_bloqueado()
    _acumular_puntualidad_t0501()
    return resultado


_temporizador_guardado = None
_bloqueo_temporizador_guardado = threading.Lock()


def guardar_registro_pronto(retraso_segundos=2.0) -> None:
    """Programa un ``guardar_registro`` en segundo plano coalescido.

    Para rutas de usuario (recorrido, detalle de viaje) que anotan
    una previsión en memoria: guardar en la propia petición era
    leer Redis + escribir Redis + fsync del fichero + acumular
    puntualidad, todo serializado por _BLOQUEO_PERSISTENCIA; con
    Redis lento la petición esperaba segundos y encolaba a las
    demás. El paso ya está en memoria (se sirve al instante) y el
    guardado llega en ~2 s; el tick del registrador sigue
    guardando síncrono en su hilo y la copia diaria
    (exportar_pasos_registrados) también, así que el estudio
    T05-01 no pierde pasos por esto salvo muerte del proceso en
    esa ventana de 2 s de una previsión re-derivable del feed."""
    global _temporizador_guardado
    with _bloqueo_temporizador_guardado:
        if _temporizador_guardado is not None:
            return
        temporizador = threading.Timer(
            max(0.0, float(retraso_segundos)),
            _guardar_registro_programado)
        temporizador.daemon = True
        _temporizador_guardado = temporizador
    temporizador.start()


def _guardar_registro_programado() -> None:
    global _temporizador_guardado
    with _bloqueo_temporizador_guardado:
        _temporizador_guardado = None
    try:
        guardar_registro()
    except Exception as exc:
        _registrar_error_hilo(exc)


def _acumular_puntualidad_t0501() -> None:
    """Acumula los pasos T05-01 en el histórico de puntualidad.

    Import perezoso para no crear un ciclo (el módulo de
    puntualidad lee este registro) y sin lanzar nunca: un fallo
    ahí no debe romper el registro ni el estudio semanal.
    """
    try:
        from . import puntualidad_t0501 as puntualidad_mod
        puntualidad_mod.acumular_desde_registro()
    except Exception:
        pass


def _guardar_registro_bloqueado() -> bool:
    global _sucio
    store_redis = _leer_redis()
    store_fichero = _leer_store_fichero(RUTA_REGISTRO)
    with _BLOQUEO:
        _asegurar_hoy_bloqueado()
        memoria = (
            _store.get("pasos", {}),
            _store.get("ocupaciones", {}),
        )
        fusionado = _fusionar_stores(memoria, store_redis, store_fichero)
        _store["pasos"], _store["ocupaciones"] = fusionado
        # Foto profunda: lo que se escribe no debe mutar mientras
        # otro hilo registra pasos nuevos.
        datos = json.loads(json.dumps({
            "fecha": _store["fecha"],
            "pasos": fusionado[0],
            "ocupaciones": fusionado[1],
        }, ensure_ascii=False))
        _sucio = False
    ok_fichero = _guardar_fichero(datos)
    hay_redis = _obtener_cliente_redis() is not None
    ok_redis = _escribir_redis(datos)
    if not ok_fichero or (hay_redis and not ok_redis):
        with _BLOQUEO:
            _sucio = True
    return ok_fichero or ok_redis


def paso_registrado(trip_id, stop_id) -> dict | None:
    """Paso registrado hoy para (trip_id, stop_id), o None.

    Devuelve {epoch, fuente, estimado, estimado_gps}: ``estimado``
    True si la hora es estimada (GPS o previsión del feed), para
    rotularla «estimado» y nunca como hora real observada."""
    with _BLOQUEO:
        if _store.get("fecha") != _hoy_iso():
            return None
        paso = _normalizar_paso(
            _store.get("pasos", {}).get(str(trip_id), {})
            .get(str(stop_id)))
    if paso is None:
        return None
    resultado = {
        "epoch": paso["epoch"],
        "fuente": paso["fuente"],
        "estimado": paso["fuente"] in FUENTES_PASO_ESTIMADO,
        "estimado_gps": paso["fuente"] == "gps",
    }
    if paso.get("metodo"):
        resultado["metodo"] = paso["metodo"]
    if paso.get("dt") is not None:
        resultado["dt"] = paso["dt"]
    return resultado


def hora_real_paso(trip_id, stop_id) -> int | None:
    """Epoch registrado para hoy de (trip_id, stop_id), o None.

    Lee del store en memoria; si el fichero cambió en disco no hace
    falta re-leerlo en caliente. La fuente (observada o estimada
    por GPS) se consulta con :func:`paso_registrado`.
    """
    paso = paso_registrado(trip_id, stop_id)
    return paso["epoch"] if paso is not None else None


def exportar_pasos_registrados() -> dict:
    """Copia completa de los pasos registrados hoy.

    El registro solo retiene el día actual: al cambiar de fecha, el
    store se poda y la clave de Redis caduca tras la medianoche con
    una hora de gracia. Esta exportación permite hacer una copia
    diaria antes de perderlos. Si el proceso lleva vivo desde ayer
    o arrancó sin pasos en memoria, se recarga antes desde Redis o
    el fichero espejo para no exportar un día vacío por error.
    Incluye las ocupaciones T05-01 de la semana de recogida.
    """
    hoy = _hoy_iso()
    # Siempre fusionar antes de exportar: si otro proceso escribió
    # pasos en Redis/fichero que esta memoria no tiene, la copia
    # diaria no debe exportar un subconjunto (auditoría 2026-12-17).
    # guardar_registro fusiona memoria+Redis+fichero y deja la
    # unión en memoria; si el proceso viene de ayer, cargar.
    with _BLOQUEO:
        es_hoy = _store.get("fecha") == hoy
    if es_hoy:
        guardar_registro()
    else:
        cargar_registro()

    pasos: dict[str, dict[str, dict]] = {}
    ocupaciones: dict[str, list[dict]] = {}
    with _BLOQUEO:
        fecha = _store.get("fecha", "")
        if fecha == hoy:
            for trip_id in sorted(_store.get("pasos", {})):
                por_parada = _store["pasos"].get(trip_id, {})
                if not isinstance(por_parada, dict):
                    continue
                entradas = {}
                for stop_id in sorted(por_parada):
                    paso = _normalizar_paso(por_parada[stop_id])
                    if paso is not None:
                        entradas[str(stop_id)] = paso
                if entradas:
                    pasos[str(trip_id)] = entradas
            ocupaciones = _validar_ocupaciones({
                "ocupaciones": _store.get("ocupaciones", {}),
            })
    return {
        "fecha": fecha,
        "generado_en": datetime.now(config.ZONA_HORARIA).isoformat(),
        "total_expediciones": len(pasos),
        "total_pasos": sum(len(v) for v in pasos.values()),
        "pasos": pasos,
        "total_expediciones_con_ocupacion": len(ocupaciones),
        "total_observaciones_ocupacion": sum(
            len(v) for v in ocupaciones.values()),
        "ocupaciones": ocupaciones,
    }


def registrar_paso(trip_id, stop_id, epoch, fuente="tu",
                   metodo=None, dt=None) -> bool:
    """Registra un paso de (trip_id, stop_id) con su fuente.

    Precedencia: un paso observado («tu»/«vp») gana siempre a uno
    estimado por GPS («gps») del mismo par, llegue antes o después;
    entre pasos de la misma clase queda el PRIMERO (la primera
    observación es la más cercana a la hora real). Devuelve True
    si el store cambió (paso nuevo o estimación sustituida por un
    paso observado).
    """
    global _sucio
    try:
        epoch = int(epoch)
    except (TypeError, ValueError):
        return False
    trip_id = str(trip_id or "")
    stop_id = str(stop_id or "")
    if not trip_id or not stop_id:
        return False
    fuente = str(fuente or "tu")
    if fuente not in FUENTES_PASO_OBSERVADO + FUENTES_PASO_ESTIMADO:
        return False
    nuevo = {"epoch": epoch, "fuente": fuente}
    if str(metodo or "") in ("cruce", "presencia"):
        nuevo["metodo"] = str(metodo)
    try:
        dt_int = int(dt)
    except (TypeError, ValueError):
        dt_int = None
    if dt_int is not None and dt_int >= 0:
        nuevo["dt"] = dt_int
    with _BLOQUEO:
        _asegurar_hoy_bloqueado()
        por_viaje = _store["pasos"].setdefault(trip_id, {})
        existente = _normalizar_paso(por_viaje.get(stop_id))
        if existente is not None:
            # Misma precedencia que la fusión (_mejor_paso):
            # STOPPED_AT > cruce GPS > TripUpdates > presencia.
            # Dentro de la misma clase queda el primero registrado
            # (la primera observación es la más cercana a la real),
            # así que solo sustituye una clase estrictamente mejor.
            if _clase_paso(nuevo) > _clase_paso(existente):
                por_viaje[stop_id] = nuevo
                _sucio = True
                return True
            return False
        por_viaje[stop_id] = nuevo
        _sucio = True
        return True


def registrar_ocupacion(trip_id, epoch, estado=None,
                        porcentaje=None) -> bool:
    """Guarda una observación de ocupación T05-01 de la semana.

    Solo entre el 2026-12-16 y el 2026-12-23. Deduplica la misma
    observación repetida por la caché del feed y pone un tope por
    expedición. Devuelve True si el store cambió.
    """
    global _sucio
    trip_id = str(trip_id or "")
    if not trip_id:
        return False
    ocupacion = _normalizar_ocupacion({
        "epoch": epoch,
        "estado": estado,
        "porcentaje": porcentaje,
    })
    if ocupacion is None:
        return False
    with _BLOQUEO:
        _asegurar_hoy_bloqueado()
        if _store.get("fecha") not in FECHAS_OCUPACION_T0501:
            return False
        observaciones = _store.setdefault("ocupaciones", {}).setdefault(
            trip_id, [])
        clave = (
            ocupacion["epoch"],
            ocupacion.get("estado"),
            ocupacion.get("porcentaje"),
        )
        for existente in observaciones:
            if (
                existente.get("epoch"),
                existente.get("estado"),
                existente.get("porcentaje"),
            ) == clave:
                return False
        if len(observaciones) >= MAX_OBSERVACIONES_OCUPACION_POR_EXPEDICION:
            return False
        observaciones.append(ocupacion)
        observaciones.sort(key=lambda o: o["epoch"])
        _sucio = True
        return True


def _epoch_de_hoy(epoch, ahora_epoch) -> bool:
    """Epoch dentro del mismo día (Madrid) que ahora y no futuro.

    Un paso/ocupación de ayer que siga en el feed tras medianoche,
    o con timestamp futuro, bloquearía el paso real de hoy al
    ganar por precedencia/primer registro (auditoría 2026-12-17).
    """
    try:
        epoch = int(epoch)
        ahora_epoch = int(ahora_epoch)
    except (TypeError, ValueError):
        return False
    if epoch <= 0 or epoch > ahora_epoch + 120:
        return False
    return (
        datetime.fromtimestamp(epoch, config.ZONA_HORARIA).date()
        == datetime.fromtimestamp(ahora_epoch, config.ZONA_HORARIA).date())


def _resolver_stop_id(dataset, trip_id: str, stop_sequence) -> str | None:
    """stop_id del lookup trips[trip_id][str(seq)], o None."""
    if stop_sequence is None:
        return None
    try:
        seq = str(int(stop_sequence))
    except (TypeError, ValueError):
        return None
    stop_id = (
        dataset.get("lookup", {}).get("trips", {}).get(str(trip_id), {}).get(seq, "")
    )
    return str(stop_id) or None


def _descomprimir(contenido: bytes) -> bytes:
    if contenido and contenido.startswith(b"\x1f\x8b"):
        try:
            return gzip.decompress(contenido)
        except (OSError, EOFError):
            return contenido
    return contenido


def _identidad_filtrada(descriptor, concesion, paradas_feed=None):
    """Identidad de la entidad si es de la concesión pedida (o de
    cualquiera si concesion es None) y tiene expedición interna:
    el registro guarda pasos por trip_id interno, que es el que
    conocen recorrido y salidas. Sin expedición interna no hay
    paso que registrar sin inventar viaje."""
    identidad_viaje = identidad.identificar_descriptor(
        descriptor, paradas_feed)
    if identidad_viaje is None:
        return None
    if concesion and identidad_viaje["concesion"] != str(
            concesion).upper():
        return None
    if not identidad_viaje.get("trip_id_interno"):
        return None
    return identidad_viaje


def extraer_pasos_tripupdates(contenido, concesion, ahora_epoch) -> list:
    """Pasos ya pasados de un FeedMessage TripUpdates.

    Por cada trip_update no cancelado y con route_id válido en el
    dataset: los stop_time_update con evento arrival o departure
    (departure primero) cuya hora absoluta sea <= ahora_epoch.
    Ignora SKIPPED y NO_DATA. Si falta stop_id pero hay
    stop_sequence, se resuelve con el lookup del dataset.
    """
    try:
        from google.transit import gtfs_realtime_pb2
    except Exception:
        return []
    try:
        feed = cliente.parsear_feed(_descomprimir(contenido))
    except Exception:
        return []
    pasos = []
    identidades = []
    ejemplos_sin = []
    try:
        for entidad in feed.entity:
            if not entidad.HasField("trip_update"):
                continue
            tu = entidad.trip_update
            if not tu.HasField("trip"):
                continue
            viaje = tu.trip
            identidad_todas = identidad.identificar_descriptor(
                viaje, identidad.paradas_feed_tripupdate(tu))
            identidades.append(identidad_todas)
            if identidad_todas is None:
                ejemplos_sin.append({
                    "route_id": str(viaje.route_id or ""),
                    "trip_id": str(viaje.trip_id or "")})
            identidad_viaje = _identidad_filtrada(
                viaje, concesion,
                identidad.paradas_feed_tripupdate(tu))
            if identidad_viaje is None:
                continue
            trip_id = identidad_viaje["trip_id_interno"]
            dataset = state.obtener_dataset_gtfs(
                identidad_viaje["concesion"])
            if (
                viaje.HasField("schedule_relationship")
                and viaje.schedule_relationship
                == gtfs_realtime_pb2.TripDescriptor.CANCELED
            ):
                continue
            for stu in tu.stop_time_update:
                if (
                    stu.HasField("schedule_relationship")
                    and stu.schedule_relationship
                    in (
                        gtfs_realtime_pb2.TripUpdate.StopTimeUpdate.SKIPPED,
                        gtfs_realtime_pb2.TripUpdate.StopTimeUpdate.NO_DATA,
                    )
                ):
                    continue
                # Departure primero (como en llegadas.py): la hora de
                # salida es la referencia del paso por la parada.
                # Sin hora absoluta pero con delay, la previsión que
                # enseña la ficha (arrival primero, como en
                # vehiculos.py) se guarda estimada, no se pierde.
                evento_time = None
                evento_delay = None
                tipo_delay = None
                for nombre_evento in ("departure", "arrival"):
                    if not stu.HasField(nombre_evento):
                        continue
                    candidato = getattr(stu, nombre_evento)
                    if candidato.HasField("time"):
                        evento_time = int(candidato.time)
                        break
                if evento_time is None:
                    for nombre_evento in ("arrival", "departure"):
                        if not stu.HasField(nombre_evento):
                            continue
                        candidato = getattr(stu, nombre_evento)
                        if candidato.HasField("delay"):
                            evento_delay = int(candidato.delay)
                            tipo_delay = nombre_evento
                            break
                    if evento_delay is None:
                        continue
                elif evento_time > ahora_epoch \
                        or not _epoch_de_hoy(evento_time, ahora_epoch):
                    continue
                stop_id = (
                    str(stu.stop_id)
                    if stu.HasField("stop_id") and stu.stop_id
                    else None
                )
                paradas_viaje = {
                    sid for _seq, sid in _paradas_ordenadas_viaje(
                        dataset, trip_id)}
                if stop_id and paradas_viaje \
                        and stop_id not in paradas_viaje:
                    # stop_id ajeno a la expedición: no crear un
                    # paso fantasma; probar por secuencia.
                    stop_id = None
                if not stop_id and stu.HasField("stop_sequence"):
                    stop_id = _resolver_stop_id(
                        dataset, trip_id, stu.stop_sequence
                    )
                if not stop_id:
                    continue
                if evento_time is not None:
                    pasos.append((trip_id, stop_id, evento_time, "tu"))
                    continue
                # Previsión ya pasada: programada + delay, la misma
                # hora que la ficha enseña como estimada.
                epoch_previsto, _retraso = \
                    cliente.resolver_evento_horario_gtfs(
                        dataset.get("schedule", {}), trip_id, stop_id,
                        tipo_evento=tipo_delay,
                        delay_evento=evento_delay,
                        fecha_servicio=cliente
                        .obtener_fecha_servicio_trip_descriptor(viaje),
                        ahora=ahora_epoch)
                if epoch_previsto is None \
                        or epoch_previsto > ahora_epoch \
                        or not _epoch_de_hoy(
                            epoch_previsto, ahora_epoch):
                    continue
                if _paso_origen_demasiado_temprano(
                        dataset, trip_id, stop_id, epoch_previsto):
                    continue
                pasos.append(
                    (trip_id, stop_id, int(epoch_previsto), "prevision"))
        identidad.registrar_presencia("tripupdates", identidades)
        identidad.registrar_sin_identificar(
            "tripupdates", ejemplos_sin)
    except Exception:
        return []
    return pasos


def extraer_pasos_vehiclepositions(contenido, concesion, ahora_epoch) -> list:
    """Pasos de un FeedMessage VehiclePositions.

    Solo los vehículos con current_status == STOPPED_AT: el stop de
    current_stop_sequence con el timestamp del vehículo (si no hay
    timestamp, ahora_epoch). GMV no publica current_stop_sequence
    pero sí stop_id: si falta la secuencia se usa ese stop_id,
    siempre que pertenezca a la expedición. IN_TRANSIT_TO e
    INCOMING_AT no aportan horas. Si el stop no se puede resolver
    con el lookup, se ignora ese vehículo.
    """
    try:
        from google.transit import gtfs_realtime_pb2
    except Exception:
        return []
    try:
        feed = cliente.parsear_feed(_descomprimir(contenido))
    except Exception:
        return []
    pasos = []
    identidades = []
    ejemplos_sin = []
    try:
        for entidad in feed.entity:
            if not entidad.HasField("vehicle"):
                continue
            v = entidad.vehicle
            if not v.HasField("trip"):
                continue
            identidad_todas = identidad.identificar_descriptor(v.trip)
            identidades.append(identidad_todas)
            if identidad_todas is None:
                ejemplos_sin.append({
                    "route_id": str(v.trip.route_id or ""),
                    "trip_id": str(v.trip.trip_id or "")})
            identidad_viaje = _identidad_filtrada(v.trip, concesion)
            if identidad_viaje is None:
                continue
            trip_id = identidad_viaje["trip_id_interno"]
            dataset = state.obtener_dataset_gtfs(
                identidad_viaje["concesion"])
            if v.current_status != gtfs_realtime_pb2.VehiclePosition.STOPPED_AT:
                continue
            stop_id = None
            if _tiene_campo(v, "current_stop_sequence"):
                stop_id = _resolver_stop_id(
                    dataset, trip_id, v.current_stop_sequence
                )
            if not stop_id and v.HasField("stop_id") and v.stop_id:
                # GMV publica stop_id sin current_stop_sequence. Solo
                # vale si esa parada es de esta expedición: un stop_id
                # ajeno no debe crear un paso inventado.
                candidato = str(v.stop_id)
                paradas_viaje = {
                    sid for _seq, sid in _paradas_ordenadas_viaje(
                        dataset, trip_id)}
                if candidato in paradas_viaje:
                    stop_id = candidato
            if not stop_id:
                continue
            if not _tiene_campo(v, "timestamp"):
                # Sin timestamp no hay hora observada: usar «ahora»
                # inventaría la hora del paso.
                continue
            epoch = int(v.timestamp)
            if not _epoch_de_hoy(epoch, ahora_epoch):
                continue
            # STOPPED_AT en origen mucho antes de la salida es el
            # autobús esperando/maniobrando, no la salida.
            if _paso_origen_demasiado_temprano(
                    dataset, trip_id, stop_id, epoch):
                continue
            pasos.append((trip_id, stop_id, epoch))
        identidad.registrar_presencia(
            "vehiclepositions", identidades)
        identidad.registrar_sin_identificar(
            "vehiclepositions", ejemplos_sin)
    except Exception:
        return []
    return pasos


def extraer_ocupaciones_vehiclepositions(contenido, ahora_epoch) -> list:
    """Ocupaciones T05-01 de un FeedMessage VehiclePositions.

    Devuelve [(trip_id_interno, epoch, estado, porcentaje)] solo
    para vehículos identificados como línea T05-01 que publiquen
    occupancy_status y/o occupancy_percentage. GMV publica el
    estado (muestra real 2026-12-16: estado 1 en la T05-01); el
    porcentaje solo se guarda si viene en el feed.
    """
    try:
        feed = cliente.parsear_feed(_descomprimir(contenido))
    except Exception:
        return []
    ocupaciones = []
    try:
        for entidad in feed.entity:
            if not entidad.HasField("vehicle"):
                continue
            v = entidad.vehicle
            if not v.HasField("trip"):
                continue
            identidad_viaje = _identidad_filtrada(v.trip, None)
            if identidad_viaje is None:
                continue
            if identidad_viaje.get("linea") != LINEA_OCUPACION_REGISTRO:
                continue
            estado = cliente.leer_campo_protobuf_opcional(
                v, "occupancy_status")
            porcentaje = cliente.leer_campo_protobuf_opcional(
                v, "occupancy_percentage")
            if estado is None and porcentaje is None:
                continue
            if not _tiene_campo(v, "timestamp"):
                continue
            epoch = int(v.timestamp)
            if not _epoch_de_hoy(epoch, ahora_epoch):
                continue
            ocupacion = _normalizar_ocupacion({
                "epoch": epoch,
                "estado": estado,
                "porcentaje": porcentaje,
            })
            if ocupacion is None:
                continue
            ocupaciones.append((
                identidad_viaje["trip_id_interno"],
                ocupacion["epoch"],
                ocupacion.get("estado"),
                ocupacion.get("porcentaje"),
            ))
    except Exception:
        return []
    return ocupaciones


def _coordenadas_paradas(concesion) -> dict:
    """Índice stop_id -> (lat, lon) de la concesión (cacheado)."""
    codigo = str(concesion or "").upper()
    indice = _indice_coordenadas_paradas.get(codigo)
    if indice is not None:
        return indice
    indice = {}
    try:
        dataset = state.obtener_dataset_gtfs(codigo)
        for paradas_linea in dataset.get("map", {}).get(
                "stops", {}).values():
            for parada in paradas_linea or []:
                try:
                    lat = float(parada.get("lat"))
                    lon = float(parada.get("lon"))
                except (TypeError, ValueError):
                    continue
                if not (math.isfinite(lat) and math.isfinite(lon)):
                    continue
                ids = parada.get("stop_ids") or [
                    parada.get("id") or parada.get("stop_id") or ""]
                for stop_id in ids:
                    if stop_id:
                        indice.setdefault(str(stop_id), (lat, lon))
    except Exception:
        indice = {}
    _indice_coordenadas_paradas[codigo] = indice
    return indice


def _paradas_ordenadas_viaje(dataset, trip_id) -> list:
    """[(secuencia, stop_id)] de la expedición en orden de recorrido."""
    por_secuencia = (
        dataset.get("lookup", {}).get("trips", {}).get(str(trip_id), {}))
    ordenadas = []
    for secuencia, stop_id in por_secuencia.items():
        try:
            ordenadas.append((int(secuencia), str(stop_id)))
        except (TypeError, ValueError):
            continue
    ordenadas.sort()
    return ordenadas


def _cruce_gps(pos_a, pos_b, lat_parada, lon_parada):
    """Fracción del segmento A->B en el punto más cercano a la
    parada, o None si no hay cruce claro.

    Cruce claro: la parada queda a <= DISTANCIA_MAX_CRUCE_GPS_METROS
    del segmento y su proyección cae dentro del segmento (entre las
    dos posiciones, no antes ni después). También es cruce claro
    que una de las dos posiciones esté ella misma a esa distancia
    de la parada aunque la proyección caiga justo fuera del
    segmento: visto en vivo el 2026-12-16 en Condado, con una
    posición a 8 m de la parada rechazada por proyección > 1 y la
    siguiente a punto de rechazarse por proyección < 0. Sin eso no
    se registra: no se inventan pasos sin posiciones que lo
    respalden."""
    lat0 = math.radians((pos_a[0] + pos_b[0]) / 2.0)
    metros_por_grado_lon = 111320.0 * math.cos(lat0)
    metros_por_grado_lat = 110540.0

    def _xy(lat, lon):
        return ((lon - pos_a[1]) * metros_por_grado_lon,
                (lat - pos_a[0]) * metros_por_grado_lat)

    bx, by = _xy(pos_b[0], pos_b[1])
    sx, sy = _xy(lat_parada, lon_parada)
    longitud2 = bx * bx + by * by
    if longitud2 <= 0:
        return None
    fraccion = (sx * bx + sy * by) / longitud2
    if fraccion < 0.0:
        # La posición A ya está en la parada (o justo pasada):
        # el paso es esa posición, no una extrapolación.
        if math.hypot(sx, sy) <= DISTANCIA_MAX_CRUCE_GPS_METROS:
            return 0.0
        return None
    if fraccion > 1.0:
        if math.hypot(sx - bx, sy - by) \
                <= DISTANCIA_MAX_CRUCE_GPS_METROS:
            return 1.0
        return None
    cercano_x = fraccion * bx
    cercano_y = fraccion * by
    distancia = math.hypot(sx - cercano_x, sy - cercano_y)
    if distancia > DISTANCIA_MAX_CRUCE_GPS_METROS:
        return None
    return fraccion


def _proyeccion_segmento(pos_a, pos_b, lat_parada, lon_parada):
    """(fracción 0-1, distancia en metros) de la parada sobre A->B."""
    lat0 = math.radians((pos_a[0] + pos_b[0]) / 2.0)
    metros_lon = 111320.0 * math.cos(lat0)
    bx = (pos_b[1] - pos_a[1]) * metros_lon
    by = (pos_b[0] - pos_a[0]) * 110540.0
    sx = (lon_parada - pos_a[1]) * metros_lon
    sy = (lat_parada - pos_a[0]) * 110540.0
    longitud2 = bx * bx + by * by
    if longitud2 <= 0:
        return None
    fraccion = max(0.0, min(1.0, (sx * bx + sy * by) / longitud2))
    distancia = math.hypot(sx - fraccion * bx, sy - fraccion * by)
    return fraccion, distancia


def _pasos_presencia_gps(dataset, trip_id, coordenadas, lat, lon,
                         epoch, secuencia_actual, dt=None) -> list:
    """Pasos por presencia: la posición ya está en la parada.

    Cuando no hay segmento válido que evaluar (primera posición
    vista, hueco del feed > DT_MAX_CRUCE_GPS_SEGUNDOS o autobús
    casi parado), una posición a <= DISTANCIA_MAX_CRUCE_GPS_METROS
    de una parada de la expedición es evidencia real de paso: se
    registra con el timestamp de esa posición, rotulado «gps»
    (primera vez visto en la parada; si el feed venía cortado, la
    llegada real pudo ser algo antes, nunca después). Respeta la
    guarda de secuencia del feed y la de presencia temprana en
    origen. Devuelve [(trip_id, stop_id, epoch, "presencia", dt)].
    """
    pasos = []
    lat0 = math.radians(lat)
    metros_por_grado_lon = 111320.0 * math.cos(lat0)
    for secuencia, stop_id in _paradas_ordenadas_viaje(
            dataset, trip_id):
        if (secuencia_actual is not None
                and secuencia > secuencia_actual):
            continue
        coords = coordenadas.get(stop_id)
        if coords is None:
            continue
        distancia = math.hypot(
            (lon - coords[1]) * metros_por_grado_lon,
            (lat - coords[0]) * 110540.0)
        if distancia > DISTANCIA_MAX_CRUCE_GPS_METROS:
            continue
        if _paso_origen_demasiado_temprano(
                dataset, trip_id, stop_id, epoch):
            continue
        pasos.append((trip_id, stop_id, int(epoch), "presencia", dt))
    return pasos


def extraer_pasos_gps(contenido, concesion, ahora_epoch) -> list:
    """Pasos estimados por GPS de un FeedMessage VehiclePositions.

    Con memoria entre sondeos: para cada vehículo/expedición se
    guarda su última posición (lat, lon, timestamp del vehículo) y,
    al llegar una posición nueva, se mira si el segmento entre
    ambas cruza claramente alguna parada de esa expedición (ver
    _cruce_gps). La hora registrada es la estimada de cruce,
    interpolada entre los dos timestamps; la fuente «gps» la
    distingue del paso observado. Sin segmento válido (primera
    posición, hueco demasiado grande o segmento demasiado corto)
    vale la presencia en la parada (ver _pasos_presencia_gps); con
    velocidad implausible no se registra nada. Devuelve
    [(trip_id, stop_id, epoch, metodo, dt)] con metodo «cruce» o
    «presencia» y dt = segundos entre las dos posiciones (None en
    la primera posición vista).
    """
    try:
        from google.transit import gtfs_realtime_pb2
    except Exception:
        return []
    try:
        feed = cliente.parsear_feed(_descomprimir(contenido))
    except Exception:
        return []
    pasos = []
    identidades = []
    ejemplos_sin = []
    try:
        for entidad in feed.entity:
            if not entidad.HasField("vehicle"):
                continue
            v = entidad.vehicle
            if not v.HasField("trip") or not v.HasField("position"):
                continue
            identidad_todas = identidad.identificar_descriptor(v.trip)
            identidades.append(identidad_todas)
            if identidad_todas is None:
                ejemplos_sin.append({
                    "route_id": str(v.trip.route_id or ""),
                    "trip_id": str(v.trip.trip_id or "")})
            identidad_viaje = _identidad_filtrada(v.trip, concesion)
            if identidad_viaje is None:
                continue
            trip_id = identidad_viaje["trip_id_interno"]
            dataset = state.obtener_dataset_gtfs(
                identidad_viaje["concesion"])
            coordenadas = _coordenadas_paradas(
                identidad_viaje["concesion"])
            # Sin timestamp del vehículo no hay hora de cruce que
            # estimar sin inventar: se ignora la posición.
            if not _tiene_campo(v, "timestamp"):
                continue
            try:
                lat = float(v.position.latitude)
                lon = float(v.position.longitude)
                epoch = int(v.timestamp)
            except (TypeError, ValueError):
                continue
            if not (math.isfinite(lat) and math.isfinite(lon)
                    and -90 <= lat <= 90 and -180 <= lon <= 180):
                continue
            if not _epoch_de_hoy(epoch, ahora_epoch):
                # Reloj del vehículo adelantado: un paso «del
                # futuro» bloquearía el real. Se ignora la
                # posición entera, sin tocar la anterior.
                continue
            vehiculo = ""
            if v.HasField("vehicle"):
                vehiculo = str(v.vehicle.id or v.vehicle.label or "")
            clave = (trip_id, vehiculo or str(entidad.id or ""))
            secuencia_actual = None
            if _tiene_campo(v, "current_stop_sequence"):
                try:
                    secuencia_actual = int(v.current_stop_sequence)
                except (TypeError, ValueError):
                    secuencia_actual = None
            if secuencia_actual is None and str(
                    getattr(v, "stop_id", "") or ""):
                for secuencia, stop_id in _paradas_ordenadas_viaje(
                        dataset, trip_id):
                    if stop_id == str(v.stop_id):
                        secuencia_actual = secuencia
                        break
            with _bloqueo_posiciones_gps:
                anterior = _ultimas_posiciones_gps.get(clave)
                # Poda de posiciones viejas (expediciones terminadas).
                if len(_ultimas_posiciones_gps) > 200:
                    limite = int(ahora_epoch) - 3600
                    for clave_vieja in [
                            c for c, pos in
                            _ultimas_posiciones_gps.items()
                            if pos[2] < limite]:
                        _ultimas_posiciones_gps.pop(clave_vieja, None)
                if anterior is not None and epoch <= anterior[2]:
                    # Misma posición repetida (caché) o más vieja:
                    # sin segmento nuevo no hay cruce que estimar.
                    continue
                _ultimas_posiciones_gps[clave] = (
                    lat, lon, epoch, secuencia_actual)
            if anterior is None:
                # Primera posición vista: sin segmento, pero si ya
                # está en una parada de la expedición, es un paso.
                pasos.extend(_pasos_presencia_gps(
                    dataset, trip_id, coordenadas, lat, lon, epoch,
                    secuencia_actual))
                continue
            dt = epoch - anterior[2]
            if dt <= 0:
                continue
            if dt > DT_MAX_CRUCE_GPS_SEGUNDOS:
                # Hueco del feed: el segmento no vale para estimar
                # el cruce, pero si al reaparecer ya está en la
                # parada, esa presencia es la primera evidencia.
                pasos.extend(_pasos_presencia_gps(
                    dataset, trip_id, coordenadas, lat, lon, epoch,
                    secuencia_actual, dt=dt))
                continue
            lat0 = math.radians((anterior[0] + lat) / 2.0)
            distancia = math.hypot(
                (lon - anterior[1]) * 111320.0 * math.cos(lat0),
                (lat - anterior[0]) * 110540.0)
            if distancia < SEGMENTO_MIN_CRUCE_GPS_METROS:
                # Casi parado (maniobrando en la terminal, detenido
                # en la parada): la presencia manda.
                pasos.extend(_pasos_presencia_gps(
                    dataset, trip_id, coordenadas, lat, lon, epoch,
                    secuencia_actual, dt=dt))
                continue
            if distancia / dt > VELOCIDAD_MAX_CRUCE_GPS_MPS:
                continue
            cruces = []
            for secuencia, stop_id in _paradas_ordenadas_viaje(
                    dataset, trip_id):
                # Si el feed dice cuál es la próxima parada, una
                # parada posterior a esa no puede haberse cruzado
                # ya: sería un falso positivo geométrico.
                if (secuencia_actual is not None
                        and secuencia > secuencia_actual):
                    continue
                coords = coordenadas.get(stop_id)
                if coords is None:
                    continue
                fraccion = _cruce_gps(
                    anterior, (lat, lon), coords[0], coords[1])
                if fraccion is None:
                    # La secuencia del feed confirma que la parada
                    # ya quedó atrás entre las dos posiciones
                    # (antes era la próxima y ahora la próxima es
                    # posterior): el paso ocurrió en ese intervalo
                    # aunque el punto guardado de la parada quede
                    # a más de 150 m de la recta entre posiciones
                    # (curva, coordenada desplazada). Hora estimada
                    # por proyección, rotulada GPS; sin esa
                    # confirmación no se registra nada.
                    secuencia_anterior = (
                        anterior[3] if len(anterior) > 3 else None)
                    if (secuencia_actual is None
                            or secuencia_anterior is None
                            or not (secuencia_anterior <= secuencia
                                    < secuencia_actual)):
                        continue
                    proyeccion = _proyeccion_segmento(
                        anterior, (lat, lon), coords[0], coords[1])
                    if proyeccion is None or proyeccion[1] > 400.0:
                        continue
                    fraccion = proyeccion[0]
                epoch_cruce = int(round(anterior[2] + fraccion * dt))
                # Cruzar/estar en el origen mucho antes de la
                # salida programada no es salir (aparcado,
                # maniobras o llegada de otro servicio).
                if _paso_origen_demasiado_temprano(
                        dataset, trip_id, stop_id, epoch_cruce):
                    continue
                cruces.append((fraccion, stop_id, epoch_cruce))
            cruces.sort()
            pasos.extend(
                (trip_id, stop_id, epoch_cruce, "cruce", dt)
                for _fraccion, stop_id, epoch_cruce in cruces)
        identidad.registrar_presencia(
            "vehiclepositions", identidades)
        identidad.registrar_sin_identificar(
            "vehiclepositions", ejemplos_sin)
    except Exception:
        return []
    return pasos


def _registrar_error_hilo(exc) -> None:
    """Último error del hilo/tick, observable en estado. Nunca lanza."""
    global _ultimo_error_hilo
    try:
        _ultimo_error_hilo = {
            "epoch": int(time.time()),
            "tipo": type(exc).__name__[:60],
            "mensaje": str(exc)[:200],
        }
        print(f"[REGISTRO VIVO ERROR hilo]: {exc}")
    except Exception:
        pass


def _registrar_resultado_tick(feed_ok: bool) -> None:
    """Anota si el tick consiguió descargar algo del feed.

    Si no, sube el contador de fallos y fija hasta cuándo dura el
    backoff del registrador (1, 2, 5, 10 min); si sí, lo limpia.
    """
    global _ultimo_tick_feed_ok, _fallos_consecutivos_tick
    global _backoff_tick_hasta_epoch
    _ultimo_tick_feed_ok = bool(feed_ok)
    if feed_ok:
        _fallos_consecutivos_tick = 0
        _backoff_tick_hasta_epoch = None
    else:
        _fallos_consecutivos_tick += 1
        espera = BACKOFF_TICK_SEGUNDOS[
            min(_fallos_consecutivos_tick - 1,
                len(BACKOFF_TICK_SEGUNDOS) - 1)]
        _backoff_tick_hasta_epoch = int(time.time()) + espera


def _modo_activo() -> bool:
    """True si toca sondeo corto: último tick ok, rápido, con
    vehículos en el feed y sin cortocircuito vigente."""
    if _fallos_consecutivos_tick or not _ultimo_tick_feed_ok:
        return False
    if _ultimo_tick_entidades <= 0:
        return False
    if (_ultimo_tick_duracion_segundos is None
            or _ultimo_tick_duracion_segundos
            > DURACION_MAXIMA_TICK_ACTIVO_SEGUNDOS):
        return False
    if (_adaptativo_bloqueado_hasta_epoch is not None
            and time.time() < _adaptativo_bloqueado_hasta_epoch):
        return False
    return True


def _espera_tras_tick(intervalo_segundos: float) -> float:
    """Espera hasta el siguiente tick: 15 s en modo activo (con
    vehículos y feed sano), 60 s en reposo, y backoff creciente
    si el feed está fallando/colgándose."""
    if _fallos_consecutivos_tick:
        base = max(float(INTERVALO_MINIMO_TICK_SEGUNDOS),
                   float(intervalo_segundos or 0))
        espera = BACKOFF_TICK_SEGUNDOS[
            min(_fallos_consecutivos_tick - 1,
                len(BACKOFF_TICK_SEGUNDOS) - 1)]
        return max(base, float(espera))
    if _modo_activo():
        return float(INTERVALO_ACTIVO_TICK_SEGUNDOS)
    return max(float(INTERVALO_MINIMO_TICK_SEGUNDOS),
               float(intervalo_segundos or 0))


def _contar_entidades(contenido) -> int:
    """Entidades del FeedMessage (vehículos/viajes en servicio).
    0 si no se puede parsear; nunca lanza."""
    try:
        from google.transit import gtfs_realtime_pb2

        feed = cliente.parsear_feed(_descomprimir(contenido))
        return len(feed.entity)
    except Exception:
        return 0


def procesar_tick(ahora=None) -> int:
    """Un ciclo de sondeo: descarga ambos feeds por concesión con
    tiempo real, extrae los pasos ya pasados, los registra, poda las
    fechas distintas a hoy y guarda (fichero + Redis) SOLO si hubo
    cambios.

    Devuelve el número de pasos nuevos. Nunca lanza excepciones.
    """
    if not _BLOQUEO_TICK.acquire(blocking=False):
        return 0
    try:
        return _procesar_tick_bloqueado(ahora)
    finally:
        _BLOQUEO_TICK.release()


def _procesar_tick_bloqueado(ahora=None) -> int:
    try:
        ahora_epoch = int(ahora if ahora is not None else time.time())
    except (TypeError, ValueError):
        ahora_epoch = int(time.time())
    nuevos = 0
    global _tick_en_curso_desde_epoch, _ultimo_latido_epoch
    global _ultimo_tick_entidades, _ultimo_tick_duracion_segundos
    global _adaptativo_bloqueado_hasta_epoch
    _inicio_tick = time.monotonic()
    _tick_en_curso_desde_epoch = int(time.time())
    _ultimo_latido_epoch = _tick_en_curso_desde_epoch
    try:
        with _BLOQUEO:
            _asegurar_hoy_bloqueado()
        # Descargas en serie, una sola a la vez en todo el
        # proceso (lock global en cliente.py), como la v1 que
        # funciona en el mismo Render. Nada de sondeos paralelos
        # contra GMV: el martilleo continuo es la hipótesis del
        # cuelgue en vivo del 2026-12-13.
        # El feed es único para las 15 concesiones: una descarga
        # por familia y tick, igual que cuando solo traía la T05.
        # Nada de sondeo extra por concesión. VehiclePositions
        # primero (mapa y registro dependen de ese enlace).
        tareas = []
        fuentes = config.fuentes_gtfsrt()
        for familia, extractor in (
            ("vehiclepositions", extraer_pasos_vehiclepositions),
            ("tripupdates", extraer_pasos_tripupdates),
        ):
            for url in cliente.urls_sin_duplicadas(
                    fuentes.get(familia, [])):
                tareas.append((None, familia, extractor, url))

        def _sondear(tarea):
            concesion, familia, extractor, url = tarea
            try:
                res = cliente.obtener_respuesta_cacheada(
                    url, familia, 10, _HEADERS, 8
                )
                if res.status_code != 200 or not res.content:
                    return 0, False, 0
                if familia == "vehiclepositions":
                    # Observado (STOPPED_AT) primero y estimado por
                    # GPS después: la precedencia de registrar_paso
                    # deja el observado aunque el GPS llegue luego.
                    nuevos_sondeo = sum(
                        1 for trip_id, stop_id, epoch in extractor(
                            res.content, concesion, ahora_epoch)
                        if registrar_paso(trip_id, stop_id, epoch,
                                          fuente="vp"))
                    nuevos_sondeo += sum(
                        1 for trip_id, stop_id, epoch, metodo, dt in
                        extraer_pasos_gps(
                            res.content, concesion, ahora_epoch)
                        if registrar_paso(trip_id, stop_id, epoch,
                                          fuente="gps", metodo=metodo,
                                          dt=dt))
                    # Ocupación T05-01 solo en la semana de
                    # recogida: registrar_ocupacion pone la fecha
                    # y marca el store para guardarlo aunque no
                    # haya pasos nuevos en este tick.
                    for trip_id, epoch, estado, porcentaje in \
                            extraer_ocupaciones_vehiclepositions(
                                res.content, ahora_epoch):
                        registrar_ocupacion(
                            trip_id, epoch, estado, porcentaje)
                else:
                    nuevos_sondeo = sum(
                        1 for trip_id, stop_id, epoch, fuente in extractor(
                            res.content, concesion, ahora_epoch)
                        if registrar_paso(trip_id, stop_id, epoch,
                                          fuente=fuente))
                return nuevos_sondeo, True, \
                    _contar_entidades(res.content)
            except Exception as exc:
                print(f"[REGISTRO VIVO ERROR {familia} {url}]: {exc}")
                return 0, False, 0

        # Un solo trabajador: los sondeos van en serie (una
        # descarga a la vez) pero la espera del tick sigue acotada
        # por LIMITE_TICK_SEGUNDOS aunque un sondeo se cuelgue más
        # allá del timeout duro de cliente.py (lock, extractor).
        from concurrent.futures import ThreadPoolExecutor, wait
        pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="registro-feed")
        try:
            futuros = [pool.submit(_sondear, t) for t in tareas]
            hechos, pendientes = wait(
                futuros, timeout=LIMITE_TICK_SEGUNDOS)
            resultados = [f.result() for f in hechos
                          if not f.cancelled()
                          and f.exception() is None]
            if pendientes:
                _registrar_error_hilo(TimeoutError(
                    f"tick sin completar en "
                    f"{LIMITE_TICK_SEGUNDOS} s "
                    f"({len(pendientes)} sondeos colgados)"))
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        nuevos = sum(n for n, _ok, _e in resultados)
        # Feed ok si al menos una descarga respondió: si ninguna,
        # el bucle aplica backoff creciente y cliente.py también.
        feed_ok = any(ok for _n, ok, _e in resultados) \
            if resultados else True
        _registrar_resultado_tick(feed_ok)
        # Modo activo solo con vehículos en el feed y tick rápido;
        # fallo o lentitud abren el cortocircuito 30 min.
        _ultimo_tick_entidades = max(
            (e for _n, _ok, e in resultados), default=0)
        _ultimo_tick_duracion_segundos = \
            time.monotonic() - _inicio_tick
        if (not feed_ok or pendientes
                or _ultimo_tick_duracion_segundos
                > DURACION_MAXIMA_TICK_ACTIVO_SEGUNDOS):
            _adaptativo_bloqueado_hasta_epoch = (
                int(time.time()) + BLOQUEO_ADAPTATIVO_SEGUNDOS)
        with _BLOQUEO:
            hay_cambios = _sucio
        if hay_cambios:
            guardar_registro()
    except Exception as exc:
        _registrar_error_hilo(exc)
        _registrar_resultado_tick(False)
        _adaptativo_bloqueado_hasta_epoch = (
            int(time.time()) + BLOQUEO_ADAPTATIVO_SEGUNDOS)
        _marcar_tick(ahora_epoch, 0)
        return 0
    finally:
        _tick_en_curso_desde_epoch = None
    _marcar_tick(ahora_epoch, nuevos)
    return nuevos


# Tick de emergencia lanzado desde asegurar_tick (ver esa función):
# como máximo uno en curso, para no multiplicar descargas si llegan
# muchas peticiones mientras el tick tarda.
_bloqueo_tick_emergencia = threading.Lock()
_tick_emergencia_en_curso = False
_tick_emergencia_desde_epoch: int | None = None


def _tick_emergencia(ahora: int) -> None:
    global _tick_emergencia_en_curso, _tick_emergencia_desde_epoch
    try:
        procesar_tick(ahora=ahora)
    except Exception as exc:  # procesar_tick no debería lanzar
        _registrar_error_hilo(exc)
    finally:
        with _bloqueo_tick_emergencia:
            _tick_emergencia_en_curso = False
            _tick_emergencia_desde_epoch = None


def asegurar_tick(
        intervalo_min_segundos=INTERVALO_MINIMO_TICK_SEGUNDOS) -> None:
    """Tick de emergencia para el servidor: si el hilo registrador
    está parado (en Render el hilo que arranca en ``wsgi.py`` no
    sobrevive al arranque del worker: el estado en vivo mostraba
    ``activo: false`` con el último tick congelado) o el último tick
    tiene más de ``intervalo_min_segundos``, revive el hilo en este
    proceso y lanza un sondeo en segundo plano. Nunca lanza y nunca
    bloquea: se llama desde ``before_request`` en ``wsgi.py`` (solo
    producción), así que el registro sigue funcionando con el
    tráfico normal de la app aunque el hilo no arranque.

    El sondeo va en un hilo aparte, NO en la propia petición: un
    tick descarga hasta 5 URLs de feed en serie con timeout de 8 s
    cada una, y en frío (tick siempre viejo) la primera petición a
    la API se quedaba esperando eso dentro de ``before_request``.
    Con el timeout de worker por defecto de gunicorn (30 s) el
    worker moría a mitad de petición y el cliente recibía un 500:
    visto en vivo el 2026-12-12, la primera petición a
    /api/v2/estado tras dormirse el servicio tardó 30,7 s y
    devolvió HTTP 500."""
    global _tick_emergencia_en_curso, _tick_emergencia_desde_epoch
    try:
        ahora = int(time.time())
        # Arranque como la v1: en los primeros minutos del proceso
        # no se arranca el registrador ni se sondea nada; la
        # primera descarga del feed es la que pida un usuario.
        # Pasada la espera (o tras la primera descarga buena de un
        # usuario) el registrador empieza con calma.
        if (_hilo is None or not _hilo.is_alive()) \
                and not puede_arrancar_registrador(ahora):
            return
        # Revivir el hilo SIEMPRE que esté muerto, aunque el último
        # tick sea reciente: visto en vivo el 2026-12-11, el estado
        # marcaba «activo: false» con un tick de hacía 14 s porque
        # esta función salía por la recencia sin mirar el hilo, y
        # hasta la siguiente petición pasados 20 s nadie lo revivía.
        if _hilo is None or not _hilo.is_alive():
            iniciar_registrador()
            # El hilo recién creado ya hace su tick inmediato: no
            # lanzar además uno de emergencia en paralelo.
            return
        elif _hilo.is_alive():
            # El hilo registrador ya sondea cada 60 s: lanzar además
            # un tick de emergencia desde cada petición compite por
            # el lock global de descarga y acumula hilos colgados
            # en el worker sync único (en vivo 2026-12-13: descargas
            # GMV de 50-170 s con la v1 descargando en 1,6 s). El
            # tick de emergencia solo tiene sentido si el hilo murió
            # y no se pudo revivir.
            return
        if (
            _ultimo_tick_epoch is not None
            and ahora - _ultimo_tick_epoch < intervalo_min_segundos
        ):
            return
        # En backoff tras fallos/cuelgues del feed no se lanza
        # tick de emergencia: sería volver a martillear GMV.
        if (_backoff_tick_hasta_epoch is not None
                and ahora < _backoff_tick_hasta_epoch):
            return
        with _bloqueo_tick_emergencia:
            if _tick_emergencia_en_curso:
                # Un tick de emergencia colgado no puede bloquear
                # todos los siguientes para siempre: pasado el
                # límite del tick se permite relanzar (las
                # descargas tienen timeout duro y lock por feed).
                desde = _tick_emergencia_desde_epoch or 0
                if ahora - desde < LIMITE_TICK_SEGUNDOS + 10:
                    return
                _registrar_error_hilo(TimeoutError(
                    "tick de emergencia colgado, se relanza"))
            _tick_emergencia_en_curso = True
            _tick_emergencia_desde_epoch = ahora
        threading.Thread(
            target=_tick_emergencia,
            args=(ahora,),
            name="registro-vivo-tick",
            daemon=True,
        ).start()
    except Exception as exc:
        _registrar_error_hilo(exc)


def _marcar_tick(ahora_epoch: int, nuevos: int) -> None:
    global _ultimo_tick_epoch, _ultimo_tick_nuevos, _ticks_completados
    global _ultimo_latido_epoch
    _ultimo_tick_epoch = ahora_epoch
    _ultimo_tick_nuevos = nuevos
    _ticks_completados += 1
    _ultimo_latido_epoch = int(time.time())


def _iso(epoch):
    return (
        datetime.fromtimestamp(epoch, config.ZONA_HORARIA).isoformat()
        if epoch else None
    )


def estado_registrador() -> dict:
    """Estado del registrador para /api/v2/registro/estado."""
    global _ultimo_tick_epoch, _ultimo_tick_nuevos
    with _BLOQUEO:
        total = sum(len(v) for v in _store.get("pasos", {}).values())
        total_ocupaciones = sum(
            len(v) for v in _store.get("ocupaciones", {}).values())
        fecha = _store.get("fecha", "")
    return {
        "activo": _hilo is not None and _hilo.is_alive(),
        "fecha": fecha,
        "ultimo_tick": _iso(_ultimo_tick_epoch),
        "ultimo_tick_nuevos": _ultimo_tick_nuevos,
        "pasos_registrados": total,
        "observaciones_ocupacion_registradas": total_ocupaciones,
        # Observabilidad del arranque/bucle: distinguir «hilo no
        # arrancó» de «tick colgado» de «hilo muerto con error»
        # sin mirar logs (2026-12-13 16:20 en vivo no se podía).
        "hilo_arrancado": _iso(_hilo_arrancado_epoch),
        "ultimo_latido": _iso(_ultimo_latido_epoch),
        "tick_en_curso_desde": _iso(_tick_en_curso_desde_epoch),
        "ticks_completados": _ticks_completados,
        # Modelo v1: tick como mucho cada 60 s y backoff creciente
        # si el feed falla/se cuelga, observable sin mirar logs.
        "intervalo_minimo_segundos": INTERVALO_MINIMO_TICK_SEGUNDOS,
        # Arranque como la v1: cuánto falta para que el registrador
        # empiece a sondear (0 si ya puede) y si ya hubo una
        # descarga buena pedida por un usuario.
        "arranque_registrador_en_segundos": round(
            _segundos_para_arrancar_registrador(), 1),
        "primera_descarga_usuario_ok": (
            _primera_descarga_usuario_ok_epoch is not None),
        "sondeo_activo": _modo_activo(),
        "intervalo_activo_segundos": INTERVALO_ACTIVO_TICK_SEGUNDOS,
        "ultimo_tick_entidades": _ultimo_tick_entidades,
        "ultimo_tick_duracion_segundos": (
            round(_ultimo_tick_duracion_segundos, 2)
            if _ultimo_tick_duracion_segundos is not None else None),
        "adaptativo_bloqueado_restante_segundos": (
            max(0, _adaptativo_bloqueado_hasta_epoch
                - int(time.time()))
            if _adaptativo_bloqueado_hasta_epoch else 0),
        "ultimo_tick_feed_ok": _ultimo_tick_feed_ok,
        "fallos_consecutivos": _fallos_consecutivos_tick,
        "backoff_restante_segundos": (
            max(0, _backoff_tick_hasta_epoch - int(time.time()))
            if _backoff_tick_hasta_epoch else 0),
        "ultimo_error_hilo": (
            {
                "tipo": _ultimo_error_hilo.get("tipo"),
                "mensaje": _ultimo_error_hilo.get("mensaje"),
                "hace_segundos": max(
                    0, int(time.time()
                           - _ultimo_error_hilo.get("epoch", 0))),
            }
            if _ultimo_error_hilo else None
        ),
        # Redis: configurado (hay URL) y si la última operación fue
        # bien. Sin Redis el registro vive solo en el fichero local.
        "redis_configurado": _obtener_cliente_redis() is not None,
        "redis_ok": _redis_ok,
        "redis_ultimo_error": _redis_ultimo_error,
        "redis_comprobado_epoch": _redis_comprobado_epoch,
    }


def _debe_mantener_despierto(ahora=None) -> str | None:
    """URL pública a la que auto-pingarse, o None si no toca.

    El servicio gratuito de Render se duerme tras ~15 min sin
    peticiones entrantes, y dormido no sondea el feed: los pasos de
    ese rato se pierden para siempre (el feed solo publica las
    paradas que quedan por delante). Comprobado en vivo el
    2026-12-11 a las 19:20: la primera petición tardó más de 30 s
    (arranque en frío) y el registro llevaba 0 pasos todo el día.
    Para evitarlo, el propio hilo se hace una petición HTTP a la
    URL pública cada ~10 min, solo en horario de servicio
    (06:00–23:30 hora local), si MAPA_TPA_PUBLIC_URL está definida.
    De madrugada se deja dormir: no hay autobuses que registrar y
    así no se queman horas gratuitas. La primera petición de la
    mañana (un usuario, o el ping que sea) lo despierta.
    """
    base = (os.environ.get("MAPA_TPA_PUBLIC_URL") or "").strip().rstrip("/")
    if not base.startswith(("https://", "http://")):
        return None
    momento = ahora or datetime.now(config.ZONA_HORARIA)
    minutos = momento.hour * 60 + momento.minute
    if not (6 * 60 <= minutos < 23 * 60 + 30):
        return None
    return base + "/api/v2/registro/estado"


def _auto_ping() -> None:
    """Petición entrante a uno mismo para no dormirse. Nunca lanza."""
    url = _debe_mantener_despierto()
    if not url:
        return
    try:
        import urllib.request

        peticion = urllib.request.Request(
            url, headers={"User-Agent": "mapa-tpa-registro-vivo"}
        )
        with urllib.request.urlopen(peticion, timeout=10) as respuesta:
            respuesta.read(1024)
    except Exception as exc:
        print(f"[REGISTRO VIVO ERROR auto-ping]: {exc}")


def _bucle_registrador(intervalo_segundos: float) -> None:
    global _ultimo_latido_epoch
    # Sin auto-ping inmediato al arrancar (arranque como la v1):
    # el primero toca a los ~10 min de bucle.
    ultimo_ping = time.monotonic()
    while not _parada.is_set():
        # Latido antes del tick: si el tick se cuelga, estado
        # enseña latido viejo + tick_en_curso_desde en vez de
        # parecer que el hilo nunca arrancó.
        _ultimo_latido_epoch = int(time.time())
        try:
            procesar_tick()
        except Exception as exc:  # pragma: no cover - doble red
            _registrar_error_hilo(exc)
        # Auto-ping cada ~10 min (< 15 min de inactividad de Render).
        if time.monotonic() - ultimo_ping >= 600:
            ultimo_ping = time.monotonic()
            _auto_ping()
        # Nunca menos de 60 s entre ticks, y backoff creciente
        # (1, 2, 5, 10 min) si el feed falla o se cuelga: dejar
        # de martillear GMV para que pueda desbloquear.
        _parada.wait(timeout=_espera_tras_tick(intervalo_segundos))


def puede_arrancar_registrador(ahora=None) -> bool:
    """True si ya toca que el registrador empiece a sondear.

    Arranque como la v1: recién arrancado el proceso no se descarga
    nada del feed. Toca cuando pasaron
    ESPERA_ARRANQUE_REGISTRADOR_SEGUNDOS desde el arranque, o
    ESPERA_TRAS_PRIMERA_DESCARGA_USUARIO_SEGUNDOS desde la primera
    descarga buena pedida por un usuario (la que demuestra que el
    feed responde en este proceso)."""
    momento = float(ahora if ahora is not None else time.time())
    if momento - _proceso_arrancado_epoch \
            >= ESPERA_ARRANQUE_REGISTRADOR_SEGUNDOS:
        return True
    if _primera_descarga_usuario_ok_epoch is not None and (
            momento - _primera_descarga_usuario_ok_epoch
            >= ESPERA_TRAS_PRIMERA_DESCARGA_USUARIO_SEGUNDOS):
        return True
    return False


def _segundos_para_arrancar_registrador(ahora=None) -> float:
    momento = float(ahora if ahora is not None else time.time())
    esperas = [ESPERA_ARRANQUE_REGISTRADOR_SEGUNDOS
               - (momento - _proceso_arrancado_epoch)]
    if _primera_descarga_usuario_ok_epoch is not None:
        esperas.append(
            ESPERA_TRAS_PRIMERA_DESCARGA_USUARIO_SEGUNDOS
            - (momento - _primera_descarga_usuario_ok_epoch))
    return max(0.0, min(esperas))


def programar_arranque_registrador(retraso_segundos=None) -> None:
    """Programa el arranque del registrador con calma.

    Hilo temporizador que duerme y luego llama a
    iniciar_registrador; mientras duerme no descarga nada ni
    compite con las primeras peticiones (arranque como la v1).
    Idempotente: solo se programa una vez por proceso. Con
    MAPA_TPA_REGISTRO_VIVO=0 no se programa (tests)."""
    global _arranque_programado
    if os.environ.get("MAPA_TPA_REGISTRO_VIVO") == "0":
        return
    with _bloqueo_arranque:
        if _arranque_programado:
            return
        _arranque_programado = True
    retraso = (ESPERA_ARRANQUE_REGISTRADOR_SEGUNDOS
               if retraso_segundos is None
               else max(0.0, float(retraso_segundos)))

    def _arrancar_tras_espera():
        if retraso > 0:
            time.sleep(retraso)
        # Si la primera descarga de un usuario adelantó el
        # arranque, el hilo ya puede estar vivo: iniciar es
        # idempotente.
        try:
            iniciar_registrador()
        except Exception as exc:
            _registrar_error_hilo(exc)

    threading.Thread(
        target=_arrancar_tras_espera,
        name="registro-vivo-arranque",
        daemon=True,
    ).start()


def notificar_descarga_usuario_ok() -> None:
    """Primera descarga buena pedida por un usuario en este proceso.

    Adelanta el arranque del registrador: empieza con calma
    ESPERA_TRAS_PRIMERA_DESCARGA_USUARIO_SEGUNDOS después, cuando
    el feed ya ha demostrado responder sin la tormenta de
    arranque. Las siguientes descargas no hacen nada."""
    global _primera_descarga_usuario_ok_epoch, _arranque_programado
    if os.environ.get("MAPA_TPA_REGISTRO_VIVO") == "0":
        return
    with _bloqueo_arranque:
        if _primera_descarga_usuario_ok_epoch is not None:
            return
        _primera_descarga_usuario_ok_epoch = time.time()
        _arranque_programado = True
    if _hilo is not None and _hilo.is_alive():
        return

    def _arrancar_tras_descarga():
        time.sleep(ESPERA_TRAS_PRIMERA_DESCARGA_USUARIO_SEGUNDOS)
        try:
            iniciar_registrador()
        except Exception as exc:
            _registrar_error_hilo(exc)

    threading.Thread(
        target=_arrancar_tras_descarga,
        name="registro-vivo-arranque",
        daemon=True,
    ).start()


def iniciar_registrador(
        intervalo_segundos=INTERVALO_MINIMO_TICK_SEGUNDOS
) -> threading.Thread | None:
    """Arranca el hilo demonio del registrador, si no está ya arrancado.

    Idempotente: una segunda llamada devuelve el hilo vivo sin crear
    otro. El hilo hace un tick inmediato y repite como mucho cada
    60 s (modelo de la v1: nada de sondeo continuo cada 5 s, que
    en vivo colgó las descargas GMV 34-52 s en Render mientras la
    v1 descargaba en 1,6 s bajo demanda). Si el feed falla o se
    cuelga, backoff creciente de 1, 2, 5 y 10 min. Un paso que se
    pierda entre sondeos no se inventa.
    """
    intervalo_segundos = max(
        float(INTERVALO_MINIMO_TICK_SEGUNDOS),
        float(intervalo_segundos or 0))
    global _hilo, _hilo_arrancado_epoch, _ultimo_latido_epoch
    with _bloqueo_hilo:
        if _hilo is not None and _hilo.is_alive():
            return _hilo
        _parada.clear()
        hilo = threading.Thread(
            target=_bucle_registrador,
            args=(intervalo_segundos,),
            name="registro-vivo",
            daemon=True,
        )
        try:
            hilo.start()
        except Exception as exc:
            # Que el fallo de arranque quede en estado, no tragado.
            _registrar_error_hilo(exc)
            return None
        _hilo = hilo
        _hilo_arrancado_epoch = int(time.time())
        _ultimo_latido_epoch = _hilo_arrancado_epoch
        return _hilo


def detener_registrador(timeout: float = 5.0) -> None:
    """Para el hilo registrador (para tests). No lanza si no hay hilo."""
    global _hilo
    with _bloqueo_hilo:
        hilo = _hilo
        _hilo = None
    if hilo is None:
        return
    _parada.set()
    if threading.current_thread() is not hilo:
        hilo.join(timeout=timeout)


# Carga inicial (tolerante: fichero ausente o corrupto -> vacío).
try:
    cargar_registro()
except Exception:  # pragma: no cover - cargar_registro ya no lanza
    pass
