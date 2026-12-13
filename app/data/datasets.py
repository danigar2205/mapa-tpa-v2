"""Carga y catálogo de datos GTFS por concesión de transporte.

Convención de ficheros por concesión:
  gtfs_t05_map.json.gz.b64
  gtfs_t05_lookup.json.gz.b64
  gtfs_t05_timetable.json.gz.b64

Los mismos nombres se usan para las demás concesiones cambiando el código.

Las correcciones de coordenadas y los grupos de paradas fusionadas ya no
viven hardcodeados aqui: se leen de ``correcciones_runtime.json`` (mismo
directorio), un fichero de datos versionado (DESIGN.md §4.3). Si el fichero
falta o es invalido, se usan valores vacios y se registra un aviso; los
datasets GTFS en si no se reescriben nunca.
"""
from __future__ import annotations

import base64
import gzip
import json
import logging
import unicodedata
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger(__name__)

CATALOGO_CONCESIONES: dict[str, dict[str, str]] = {
    "T01": {"descripcion": "Jacetania y Alto Gállego - Zaragoza"},
    "T02": {"descripcion": "Sobrarbe y Ribagorza - Barbastro"},
    "T03": {"descripcion": "Fraga - Huesca por Monzón"},
    "T04": {"descripcion": "Monegros - Huesca y Zaragoza"},
    "T05": {"descripcion": "Área de Fraga-Zaragoza por el eje del Ebro"},
    "T06": {"descripcion": "Bajo Aragón - Zaragoza"},
    "T07": {"descripcion": "Bajo Aragón y Cuencas Mineras - Teruel"},
    "T08": {"descripcion": "Maestrazgo - Teruel"},
    "T09": {"descripcion": "Gúdar-Javalambre - Teruel"},
    "T10": {"descripcion": "Serranía de Albarracín - Teruel"},
    "T11": {"descripcion": "Teruel - Zaragoza por Calamocha"},
    "T12": {"descripcion": "Campo de Belchite - Zaragoza"},
    "T13": {"descripcion": "Calatayud y Aranda - Zaragoza"},
    "T14": {"descripcion": "Moncayo y Campo de Borja - Zaragoza"},
    "T15": {"descripcion": "Cinco Villas - Zaragoza"},
}

# Concesiones preparadas para tiempo real: el feed GTFS-RT de GMV es
# único para la red y cada vehículo/viaje se identifica contra los
# datasets de las 15 (app/gtfsrt/identidad.py). Hoy GMV solo publica
# la T05; si añade otra concesión, aparece sin tocar código. Que
# una concesión esté preparada no significa que haya vehículos en
# vivo ahora: eso lo dice la presencia observada en el feed
# (/api/v2/estado, concesiones_en_feed), nunca esta lista.
CONCESIONES_CON_TIEMPO_REAL = frozenset(CATALOGO_CONCESIONES)

# Concesiones revisadas contra sus horarios oficiales en PDF (o en servicio,
# como T05, la de tiempo real): solo estas se pueden seleccionar en el menú
# de inicio. Las demás quedan bloqueadas («En preparación») hasta que se
# revisen; al revisar una concesión nueva basta con añadirla aquí.
CONCESIONES_REVISADAS = frozenset({"T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15"})

def _cargar_correcciones_runtime() -> dict:
    """Lee correcciones_runtime.json (coordenadas y grupos fusionados)."""
    ruta = Path(__file__).resolve().parent / "correcciones_runtime.json"
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        LOGGER.warning("No se pudo leer %s: %s; sin correcciones runtime.", ruta, exc)
        return {"coordenadas_corregidas": {}, "grupos_paradas_fusionadas": []}
    if not isinstance(datos, dict):
        LOGGER.warning("%s no contiene un objeto; sin correcciones runtime.", ruta)
        return {"coordenadas_corregidas": {}, "grupos_paradas_fusionadas": []}
    return datos


_CORRECCIONES_RUNTIME = _cargar_correcciones_runtime()

# Coordenadas verificadas por el usuario (desde correcciones_runtime.json).
# Las claves son los nombres EXACTOS (normalizados) del GTFS: la coincidencia
# es por nombre completo, no por subcadena.
COORDENADAS_CORREGIDAS_T05 = {
    nombre: tuple(coords)
    for nombre, coords in
    _CORRECCIONES_RUNTIME.get("coordenadas_corregidas", {}).get("T05", {}).items()
}
COORDENADAS_CORREGIDAS_T11 = {
    nombre: tuple(coords)
    for nombre, coords in
    _CORRECCIONES_RUNTIME.get("coordenadas_corregidas", {}).get("T11", {}).items()
}

# Grupos confirmados por el usuario para mostrar una sola parada por estación.
# Se conservan todos los stop_id originales para no perder horarios GTFS.
GRUPOS_PARADAS_FUSIONADAS = tuple(
    {
        "clave": grupo["clave"],
        "nombre": grupo["nombre"],
        "ids": tuple(grupo["ids"]),
        "lat": grupo["lat"],
        "lon": grupo["lon"],
    }
    for grupo in _CORRECCIONES_RUNTIME.get("grupos_paradas_fusionadas", [])
)

# Expediciones concretas a la demanda (no la línea entera ni unas
# paradas): {concesión: {línea: [{direccion, hora_salida, telefono}]}}.
# La hora es la salida de la primera parada del viaje ("HH:MM"). Solo
# esa expedición es a la demanda (p. ej. T14-53, dir. 0, 06:23 desde
# Añón de Moncayo; las de las 07:45 y 09:00 por las mismas paradas no).
def _normalizar_demanda_expediciones(raw: dict) -> dict:
    """Normaliza a_demanda_expediciones; una entrada rota se descarta."""
    normalizado: dict[str, dict[str, list[dict]]] = {}
    for codigo, lineas in (raw or {}).items():
        if not isinstance(lineas, dict):
            continue
        por_linea: dict[str, list[dict]] = {}
        for linea, expediciones in lineas.items():
            entradas = []
            for expedicion in expediciones or []:
                if not isinstance(expedicion, dict):
                    continue
                try:
                    direccion = int(expedicion.get("direccion"))
                except (TypeError, ValueError):
                    continue
                hora = str(expedicion.get("hora_salida") or "")[:5]
                if not hora:
                    continue
                entradas.append({
                    "direccion": direccion,
                    "hora_salida": hora,
                    "telefono": str(expedicion.get("telefono") or ""),
                })
            if entradas:
                por_linea[str(linea)] = entradas
        if por_linea:
            normalizado[str(codigo)] = por_linea
    return normalizado


A_DEMANDA_EXPEDICIONES = _normalizar_demanda_expediciones(
    _CORRECCIONES_RUNTIME.get("a_demanda_expediciones"))


MAPA_VACIO: dict[str, Any] = {"routes": {}, "shapes": {}, "stops": {}}
LOOKUP_VACIO: dict[str, Any] = {"stops": {}, "trips": {}}
HORARIOS_VACIOS: dict[str, Any] = {
    "routes": {}, "services": {}, "exceptions": [], "stop_times": []
}


def _normalizar_nombre_parada(nombre: Any) -> str:
    """Normaliza un nombre para localizar paradas sin depender de tildes."""
    texto = unicodedata.normalize("NFKD", str(nombre or "").casefold())
    return "".join(caracter for caracter in texto if not unicodedata.combining(caracter))


def _corregir_coordenadas_t05(mapa: dict[str, Any]) -> None:
    """Corrige las coordenadas de Lugarico y El Condado en todas las líneas T05.

    Coincidencia EXACTA por nombre normalizado (sin tildes, espacios
    colapsados): una parada llamada p. ej. "Lugarico Alto" no se corrige.
    """
    for paradas in mapa.get("stops", {}).values():
        if not isinstance(paradas, list):
            continue
        for parada in paradas:
            if not isinstance(parada, dict):
                continue
            nombre = " ".join(_normalizar_nombre_parada(parada.get("name")).split())
            coordenadas = COORDENADAS_CORREGIDAS_T05.get(nombre)
            if coordenadas is not None:
                parada["lat"], parada["lon"] = coordenadas


def _corregir_coordenadas_t11(mapa: dict[str, Any]) -> None:
    """Corrige dos paradas de la T11 con las coordenadas confirmadas por el usuario."""
    for paradas in mapa.get("stops", {}).values():
        if not isinstance(paradas, list):
            continue
        for parada in paradas:
            nombre = " ".join(_normalizar_nombre_parada(parada.get("name")).split())
            coordenadas = COORDENADAS_CORREGIDAS_T11.get(nombre)
            if coordenadas is not None:
                parada["lat"], parada["lon"] = coordenadas


def _fusionar_paradas_equivalentes(mapa: dict[str, Any]) -> None:
    """Agrupa marcadores de una misma estación y conserva sus stop_id originales."""
    paradas_por_linea = mapa.get("stops", {})
    ids_presentes = {
        str(parada.get("id") or parada.get("stop_id") or "")
        for paradas in paradas_por_linea.values()
        if isinstance(paradas, list)
        for parada in paradas
    }

    grupos_activos = {}
    grupo_por_id = {}
    for grupo in GRUPOS_PARADAS_FUSIONADAS:
        ids_grupo = sorted(ids_presentes.intersection(grupo["ids"]))
        if not ids_grupo:
            continue
        grupos_activos[grupo["clave"]] = {
            **grupo,
            "ids_activos": ids_grupo,
            "id_canonico": ids_grupo[0],
        }
        for stop_id in ids_grupo:
            grupo_por_id[stop_id] = grupo["clave"]

    for nombre_linea, paradas in list(paradas_por_linea.items()):
        if not isinstance(paradas, list):
            continue
        resultado = []
        grupos_emitidos = set()
        for parada in paradas:
            stop_id = str(parada.get("id") or parada.get("stop_id") or "")
            clave_grupo = grupo_por_id.get(stop_id)
            if not clave_grupo:
                resultado.append(parada)
                continue
            if clave_grupo in grupos_emitidos:
                continue

            grupo = grupos_activos[clave_grupo]
            fusionada = dict(parada)
            fusionada.update({
                "id": grupo["id_canonico"],
                "name": grupo["nombre"],
                "lat": grupo["lat"],
                "lon": grupo["lon"],
                "stop_ids": list(grupo["ids_activos"]),
            })
            resultado.append(fusionada)
            grupos_emitidos.add(clave_grupo)

        paradas_por_linea[nombre_linea] = resultado


def _validar_tipos(datos: dict[str, Any], valor_vacio: dict[str, Any], ruta: Path) -> None:
    """Rechaza documentos con tipos inesperados en vez de tumbar el arranque.

    Un JSON con, p. ej., "routes": "texto" no es un mapa válido: se trata
    como fichero corrupto y se devuelven los datos vacíos.
    """
    for clave, vacio in valor_vacio.items():
        if clave in datos and not isinstance(datos[clave], type(vacio)):
            raise ValueError(
                f"El campo {clave!r} de {ruta} debe ser {type(vacio).__name__}, "
                f"no {type(datos[clave]).__name__}."
            )
    rutas = datos.get("routes")
    if isinstance(rutas, dict) and any(not isinstance(v, dict) for v in rutas.values()):
        raise ValueError(f"Las rutas de {ruta} deben ser objetos.")
    # En el mapa, "stops" agrupa listas de paradas por línea; en el lookup,
    # en cambio, "stops" es un diccionario stop_id -> nombre, así que esta
    # comprobación solo se aplica a los documentos de mapa (con "shapes").
    paradas = datos.get("stops")
    if "shapes" in valor_vacio and isinstance(paradas, dict) and any(
        not isinstance(v, list) for v in paradas.values()
    ):
        raise ValueError(f"Las paradas de {ruta} deben ser listas.")
    servicios = datos.get("services")
    if isinstance(servicios, dict) and any(not isinstance(v, dict) for v in servicios.values()):
        raise ValueError(f"Los servicios de {ruta} deben ser objetos.")
    for clave_lista in ("exceptions", "stop_times"):
        lista = datos.get(clave_lista)
        if isinstance(lista, list) and any(not isinstance(v, dict) for v in lista):
            raise ValueError(f"Los elementos de {clave_lista!r} en {ruta} deben ser objetos.")


def _leer_json_gzip_b64(ruta: Path, valor_vacio: dict[str, Any]) -> dict[str, Any]:
    """Lee un JSON comprimido con gzip y codificado en Base64."""
    if not ruta.is_file():
        LOGGER.warning("Falta el fichero GTFS %s; se usan datos vacíos.", ruta)
        return dict(valor_vacio)
    try:
        contenido = base64.b64decode(ruta.read_text(encoding="ascii"), validate=True)
        datos = json.loads(gzip.decompress(contenido).decode("utf-8"))
        if not isinstance(datos, dict):
            raise ValueError("El documento JSON debe contener un objeto.")
        _validar_tipos(datos, valor_vacio, ruta)
        return datos
    except (OSError, UnicodeError, ValueError, gzip.BadGzipFile, EOFError) as exc:
        LOGGER.exception("No se pudo cargar el fichero GTFS %s: %s", ruta, exc)
        return dict(valor_vacio)


def _aplicar_demanda_expediciones(mapa: dict[str, Any],
                                  horarios: dict[str, Any],
                                  codigo: str) -> None:
    """Anota las expediciones a la demanda en la info de la ruta.

    Se aplica en runtime desde correcciones_runtime.json (no va en los
    datasets horneados: el importador solo marca líneas enteras o
    paradas). Se anota tanto en el mapa como en el horario porque las
    salidas y el planificador leen las rutas del horario y el
    recorrido las del mapa; el teléfono y la nota de la línea no se
    tocan (la línea no es a la demanda entera).
    """
    lineas = A_DEMANDA_EXPEDICIONES.get(codigo) or {}
    if not lineas:
        return
    for rutas in (mapa.get("routes", {}), horarios.get("routes", {})):
        if not isinstance(rutas, dict):
            continue
        for info in rutas.values():
            if not isinstance(info, dict):
                continue
            expediciones = lineas.get(str(info.get("short_name", "")))
            if expediciones:
                info["a_demanda_expediciones"] = [
                    dict(expedicion) for expedicion in expediciones
                ]


def cargar_datasets_gtfs(data_dir: str | Path) -> dict[str, dict[str, Any]]:
    """Carga los tres ficheros normalizados de cada concesión."""
    directorio = Path(data_dir)
    datasets: dict[str, dict[str, Any]] = {}
    for codigo in CATALOGO_CONCESIONES:
        prefijo = directorio / f"gtfs_{codigo.lower()}"
        mapa = _leer_json_gzip_b64(
            Path(f"{prefijo}_map.json.gz.b64"), MAPA_VACIO
        )
        lookup = _leer_json_gzip_b64(
            Path(f"{prefijo}_lookup.json.gz.b64"), LOOKUP_VACIO
        )
        horarios = _leer_json_gzip_b64(
            Path(f"{prefijo}_timetable.json.gz.b64"), HORARIOS_VACIOS
        )

        if codigo == "T05":
            _corregir_coordenadas_t05(mapa)
        elif codigo == "T11":
            _corregir_coordenadas_t11(mapa)

        _fusionar_paradas_equivalentes(mapa)
        _aplicar_demanda_expediciones(mapa, horarios, codigo)

        # Un mapa solo se considera disponible si contiene rutas y paradas.
        tiene_mapa = bool(mapa.get("routes")) and any(
            isinstance(paradas, list) and paradas for paradas in mapa.get("stops", {}).values()
        )
        tiene_calendario = bool(horarios.get("services")) or bool(horarios.get("exceptions"))
        tiene_horarios = (
            bool(horarios.get("stop_times")) and
            bool(horarios.get("routes")) and
            tiene_calendario
        )
        datasets[codigo] = {
            "map": mapa,
            "lookup": lookup,
            "schedule": horarios,
            "has_map": tiene_mapa,
            "has_schedules": tiene_horarios,
            "has_realtime": codigo in CONCESIONES_CON_TIEMPO_REAL and tiene_mapa,
        }
    return datasets


def construir_catalogo_publico(
    datasets: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Devuelve al navegador los datos descriptivos y las capacidades reales."""
    catalogo = []
    for codigo, metadata in CATALOGO_CONCESIONES.items():
        dataset = datasets.get(codigo, {})
        funciones = {
            "paradas": bool(dataset.get("has_map")),
            "horarios": bool(dataset.get("has_schedules")),
            "tiempo_real": bool(dataset.get("has_realtime")),
        }
        disponible = (
            codigo in CONCESIONES_REVISADAS and funciones["paradas"]
        )
        if disponible:
            estado = (
                "Paradas · horarios oficiales · tiempo real "
                "cuando el feed lo publica"
                if funciones["tiempo_real"] and funciones["horarios"]
                else "Paradas · horarios oficiales"
                if funciones["horarios"]
                else "Paradas disponibles"
            )
        elif codigo not in CONCESIONES_REVISADAS:
            estado = "En preparación"
        else:
            estado = "Pendiente de incorporar datos GTFS"
        catalogo.append({
            "codigo": codigo,
            "descripcion": metadata["descripcion"],
            "disponible": disponible,
            "funciones": funciones,
            "estado": estado,
        })
    return catalogo
