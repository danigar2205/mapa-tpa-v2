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
  NO_DATA se ignoran.
- De VehiclePositions solo aportan horas los vehículos con
  ``current_status == STOPPED_AT``: la parada de
  ``current_stop_sequence`` con el timestamp del vehículo. Los
  vehículos IN_TRANSIT_TO o INCOMING_AT no aportan horas: no se
  puede saber a qué hora pasaron por las paradas anteriores y nunca
  se inventan horas.
- El fichero es de runtime y NO se versiona (ver ``.gitignore``).
- Persistencia: el almacén principal es Redis (la misma instancia
  gratuita que Avanza, clave ``mapa-tpa:registro-vivo``), que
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

# Store en memoria: {"fecha": "YYYY-MM-DD", "pasos": {trip_id: {stop_id: epoch}}}.
_BLOQUEO = threading.RLock()
_store: dict = {"fecha": "", "pasos": {}}
_sucio = False

# Cliente Redis (perezoso; ver _obtener_cliente_redis) y si la última
# operación con Redis fue bien.
_cliente_redis_cache = None
_redis_ok = False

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
# que se cuelgue ni bloquee la web). Solo se acorta a 25 s cuando
# el último tick descargó bien, rápido y con vehículos en el feed;
# sin servicio se queda en 60 s. Cortocircuito: cualquier tick
# fallido o lento (>10 s) desactiva el modo adaptativo 30 min y
# vuelve a 60 s+ con el backoff de siempre. Las peticiones de
# usuario nunca esperan al registrador: leen la foto compartida.
INTERVALO_ACTIVO_TICK_SEGUNDOS = 25
DURACION_MAXIMA_TICK_ACTIVO_SEGUNDOS = 10
BLOQUEO_ADAPTATIVO_SEGUNDOS = 1800
_ultimo_tick_entidades: int = 0
_ultimo_tick_duracion_segundos: float | None = None
_adaptativo_bloqueado_hasta_epoch: int | None = None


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
        _sucio = False


def _validar_pasos(datos) -> dict | None:
    """Pasos limpios {trip_id: {stop_id: epoch}} de un dict cargado
    (fichero o Redis), o None si la fecha no es hoy o no es válido."""
    if not isinstance(datos, dict):
        return None
    if datos.get("fecha") != _hoy_iso():
        return None
    pasos = datos.get("pasos")
    if not isinstance(pasos, dict):
        return None
    limpios: dict[str, dict[str, int]] = {}
    for trip_id, por_parada in pasos.items():
        if not isinstance(por_parada, dict):
            continue
        entradas = {}
        for stop_id, epoch in por_parada.items():
            try:
                entradas[str(stop_id)] = int(epoch)
            except (TypeError, ValueError):
                continue
        if entradas:
            limpios[str(trip_id)] = entradas
    return limpios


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
            socket_connect_timeout=2,
            socket_timeout=2,
            health_check_interval=30,
        )
    except Exception:
        return None
    return _cliente_redis_cache


def _reiniciar_cliente_redis() -> None:
    """Olvida el cliente Redis cacheado (para tests)."""
    global _cliente_redis_cache, _redis_ok
    _cliente_redis_cache = None
    _redis_ok = False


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
    """Pasos de hoy guardados en Redis, o None si no hay nada válido
    (sin Redis, clave ausente, fecha de otro día o error). Nunca
    lanza."""
    global _redis_ok
    cliente = _obtener_cliente_redis()
    if cliente is None:
        return None
    try:
        crudo = cliente.get(config.REGISTRO_VIVO_REDIS_KEY)
    except Exception as exc:
        _redis_ok = False
        print(f"[REGISTRO VIVO ERROR] no se pudo leer Redis: {exc}")
        return None
    if crudo is None:
        return None
    try:
        datos = json.loads(crudo)
    except (ValueError, TypeError, UnicodeError):
        return None
    limpios = _validar_pasos(datos)
    if limpios is not None:
        _redis_ok = True
    return limpios


def _escribir_redis(datos) -> bool:
    """Escribe todo el store en Redis (clave única, TTL hasta fin de
    día). Devuelve True si se escribió, False si no hay Redis o
    falló (sin lanzar)."""
    global _redis_ok
    cliente = _obtener_cliente_redis()
    if cliente is None:
        return False
    try:
        cliente.set(
            config.REGISTRO_VIVO_REDIS_KEY,
            json.dumps(datos, ensure_ascii=False),
            ex=_segundos_hasta_fin_dia(),
        )
    except Exception as exc:
        _redis_ok = False
        print(f"[REGISTRO VIVO ERROR] no se pudo guardar en Redis: {exc}")
        return False
    _redis_ok = True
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


def cargar_registro() -> None:
    """Carga el registro en el store en memoria.

    Fuente principal: Redis (sobrevive a los reinicios del servicio
    web). Si Redis no tiene nada válido para hoy, se usa el fichero
    local; si el fichero tampoco, se empieza vacío. Cuando los pasos
    vienen de Redis, se escriben también en el fichero como espejo.

    Tolera fichero inexistente o JSON corrupto (empieza vacío, sin
    lanzar). Si la fecha guardada no es hoy, se descarta el contenido.
    """
    global _sucio
    hoy = _hoy_iso()
    pasos_redis = _leer_redis()
    pasos_fichero = None
    try:
        datos = json.loads(RUTA_REGISTRO.read_text(encoding="utf-8"))
        pasos_fichero = _validar_pasos(datos)
    except (OSError, ValueError, UnicodeError):
        pasos_fichero = None
    with _BLOQUEO:
        _store["fecha"] = hoy
        _store["pasos"] = {}
        _sucio = False
        if pasos_redis is not None:
            _store["pasos"] = pasos_redis
        elif pasos_fichero is not None:
            _store["pasos"] = pasos_fichero
    if pasos_redis is not None and pasos_fichero != pasos_redis:
        _guardar_fichero({"fecha": hoy, "pasos": pasos_redis})


def guardar_registro() -> bool:
    """Escribe el store en el fichero local y en Redis (si hay).

    Devuelve True si al menos uno de los dos guardó, False si los
    dos fallaron (sin lanzar). Si el fichero falla, el store queda
    marcado como modificado para que el próximo tick reintente el
    espejo local.
    """
    with _BLOQUEO:
        global _sucio
        _asegurar_hoy_bloqueado()
        datos = {"fecha": _store["fecha"], "pasos": _store["pasos"]}
        ok_fichero = _guardar_fichero(datos)
        ok_redis = _escribir_redis(datos)
        if ok_fichero:
            _sucio = False
        return ok_fichero or ok_redis


def hora_real_paso(trip_id, stop_id) -> int | None:
    """Epoch registrado para hoy de (trip_id, stop_id), o None.

    Lee del store en memoria; si el fichero cambió en disco no hace
    falta re-leerlo en caliente.
    """
    with _BLOQUEO:
        if _store.get("fecha") != _hoy_iso():
            return None
        return _store.get("pasos", {}).get(str(trip_id), {}).get(str(stop_id))


def registrar_paso(trip_id, stop_id, epoch, fuente="tu") -> bool:
    """Registra un paso; si ya existe uno para ese par, queda el PRIMERO.

    Devuelve True si el paso es nuevo (el store queda marcado como
    modificado), False si ya existía uno. ``fuente`` es informativa
    («tu» TripUpdates, «vp» VehiclePositions).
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
    with _BLOQUEO:
        _asegurar_hoy_bloqueado()
        por_viaje = _store["pasos"].setdefault(trip_id, {})
        if stop_id in por_viaje:
            return False
        por_viaje[stop_id] = epoch
        _sucio = True
        return True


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
        feed = gtfs_realtime_pb2.FeedMessage()
        feed.ParseFromString(_descomprimir(contenido))
    except Exception:
        return []
    try:
        dataset = state.obtener_dataset_gtfs(concesion)
    except Exception:
        return []
    rutas_validas = set(dataset.get("map", {}).get("routes", {}).keys())
    pasos = []
    try:
        for entidad in feed.entity:
            if not entidad.HasField("trip_update"):
                continue
            tu = entidad.trip_update
            if not tu.HasField("trip"):
                continue
            viaje = tu.trip
            route_id = str(viaje.route_id or "")
            trip_id = str(viaje.trip_id or "")
            if not trip_id or route_id not in rutas_validas:
                continue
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
                evento_time = None
                for nombre_evento in ("departure", "arrival"):
                    if not stu.HasField(nombre_evento):
                        continue
                    candidato = getattr(stu, nombre_evento)
                    if candidato.HasField("time"):
                        evento_time = int(candidato.time)
                        break
                if evento_time is None or evento_time > ahora_epoch:
                    continue
                stop_id = (
                    str(stu.stop_id)
                    if stu.HasField("stop_id") and stu.stop_id
                    else None
                )
                if not stop_id and stu.HasField("stop_sequence"):
                    stop_id = _resolver_stop_id(
                        dataset, trip_id, stu.stop_sequence
                    )
                if not stop_id:
                    continue
                pasos.append((trip_id, stop_id, evento_time))
    except Exception:
        return []
    return pasos


def extraer_pasos_vehiclepositions(contenido, concesion, ahora_epoch) -> list:
    """Pasos de un FeedMessage VehiclePositions.

    Solo los vehículos con current_status == STOPPED_AT: el stop de
    current_stop_sequence con el timestamp del vehículo (si no hay
    timestamp, ahora_epoch). IN_TRANSIT_TO e INCOMING_AT no aportan
    horas. Si el stop no se puede resolver con el lookup, se ignora
    ese vehículo.
    """
    try:
        from google.transit import gtfs_realtime_pb2
    except Exception:
        return []
    try:
        feed = gtfs_realtime_pb2.FeedMessage()
        feed.ParseFromString(_descomprimir(contenido))
    except Exception:
        return []
    try:
        dataset = state.obtener_dataset_gtfs(concesion)
    except Exception:
        return []
    rutas_validas = set(dataset.get("map", {}).get("routes", {}).keys())
    pasos = []
    try:
        for entidad in feed.entity:
            if not entidad.HasField("vehicle"):
                continue
            v = entidad.vehicle
            if not v.HasField("trip"):
                continue
            trip_id = str(v.trip.trip_id or "")
            if not trip_id:
                continue
            route_id = str(v.trip.route_id or "")
            if route_id and route_id not in rutas_validas:
                continue
            if v.current_status != gtfs_realtime_pb2.VehiclePosition.STOPPED_AT:
                continue
            if not _tiene_campo(v, "current_stop_sequence"):
                continue
            stop_id = _resolver_stop_id(
                dataset, trip_id, v.current_stop_sequence
            )
            if not stop_id:
                continue
            if _tiene_campo(v, "timestamp"):
                epoch = int(v.timestamp)
            else:
                epoch = int(ahora_epoch)
            pasos.append((trip_id, stop_id, epoch))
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
    """Espera hasta el siguiente tick: 25 s en modo activo (con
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

        feed = gtfs_realtime_pb2.FeedMessage()
        feed.ParseFromString(_descomprimir(contenido))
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
        tareas = []
        for concesion in sorted(datasets.CONCESIONES_CON_TIEMPO_REAL):
            fuentes = config.FUENTES_GTFSRT_POR_CONCESION.get(concesion, {})
            for familia, extractor in (
                ("tripupdates", extraer_pasos_tripupdates),
                ("vehiclepositions", extraer_pasos_vehiclepositions),
            ):
                for url in cliente.urls_sin_duplicadas(
                        fuentes.get(familia, [])):
                    tareas.append((concesion, familia, extractor, url))

        def _sondear(tarea):
            concesion, familia, extractor, url = tarea
            try:
                res = cliente.obtener_respuesta_cacheada(
                    url, familia, 15, _HEADERS, 8
                )
                if res.status_code != 200 or not res.content:
                    return 0, False, 0
                fuente = "tu" if familia == "tripupdates" else "vp"
                return sum(
                    1 for trip_id, stop_id, epoch in extractor(
                        res.content, concesion, ahora_epoch)
                    if registrar_paso(trip_id, stop_id, epoch,
                                      fuente=fuente)), True, \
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
        # Revivir el hilo SIEMPRE que esté muerto, aunque el último
        # tick sea reciente: visto en vivo el 2026-12-11, el estado
        # marcaba «activo: false» con un tick de hacía 14 s porque
        # esta función salía por la recencia sin mirar el hilo, y
        # hasta la siguiente petición pasados 20 s nadie lo revivía.
        if _hilo is None or not _hilo.is_alive():
            iniciar_registrador()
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
        fecha = _store.get("fecha", "")
    return {
        "activo": _hilo is not None and _hilo.is_alive(),
        "fecha": fecha,
        "ultimo_tick": _iso(_ultimo_tick_epoch),
        "ultimo_tick_nuevos": _ultimo_tick_nuevos,
        "pasos_registrados": total,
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
    ultimo_ping = 0.0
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
