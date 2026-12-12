"""Fase 6: tests de auditoria/paridad v1 <-> v2.

La app nueva debe servir EXACTAMENTE los mismos datos que la actual
(v1, ~/workspace/mapa-tpa, solo lectura como referencia): mismos
horarios, mismos dias, misma demanda, mismas notas y renombres, mismo
menu y tiempo real solo en T05. Ningun horario ni dia cambia.

- Los tests directos comprueban en la v2 los casos que ya dieron
  problemas (T13-01 22:00/20:30, T14-04, T01-12, T13-08), la demanda,
  las notas exactas, los renombres, las rutas eliminadas, el menu, el
  tiempo real y la fusion de Delicias, con la semantica de dias que
  sirve la propia app (``servicio_activo_gtfs``).
- ``test_auditoria_completa_sin_discrepancias`` ejecuta el script de
  auditoria (``scripts/auditar_paridad.py``), que vuelca los datos
  canonicos de CADA app con su propio codigo y los compara expediente
  por expediente (5.021 expediciones), y exige 0 discrepancias.

Estilo unittest (lo ejecutan tanto `pytest` como `unittest discover`).
"""
import base64
import gzip
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import app, state
from app import config as cfg
from app.data import datasets as ds_mod
from app.dominio import horarios as horarios_mod

RAIZ = Path(__file__).resolve().parent.parent
V1_ROOT = Path("/home/hatch/workspace/mapa-tpa")
CONCESIONES = ("T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15")
# Reconstruidas desde PDF solo en la v2 (la v1 no se tocó): no se
# comparan con la v1. Misma lista que en scripts/auditar_paridad.py.
CONCESIONES_SOLO_V2 = ("T02", "T03", "T04", "T06", "T07", "T08", "T09", "T10", "T11", "T15")

DELICIAS_T01 = "77159a86-d1bd-4527-9c6b-272795da770b"
DELICIAS_T13 = "0b291231-f435-4bf6-8cf5-1ba10cab0e78"
HISPANIDAD = "e57975a6-1f9f-429c-a6b0-e998dc9608da"
CALATAYUD_EST = "2e9df172-3660-40db-83fa-a03da770073c"
NOTA_T12_53 = (
    "Reserva hasta las 13:00 h del miércoles anterior · Tels. 976 43 43 04 / "
    "976 43 43 91 · tad@autobusescampodebelchite.es · Atención: L–V 09:00–13:00 "
    "y 15:30–19:30"
)
NOTA_T14_53 = (
    "La expedición con salida a las 6:23 desde Añón de Moncayo es un "
    "servicio a la demanda · Tel. 976 909 147 · Atención: L–V 9h–20h · "
    "Reservas con al menos 24h de antelación")
NOTA_T14_60 = (
    "Las reservas de plaza del transporte a la demanda de Domingos y "
    "Festivos deben hacerse antes del Jueves a las 20:00h, llamando al "
    "teléfono 976 909 147")
ELIMINADAS = {"T13": ("T13-25", "T13-59"),
              "T12": ("T12-04", "T12-21", "T12-22",
                      "T12-52", "T12-54", "T12-55"),
              # T03-11 no está en el PDF oficial T03 (solo v2).
              "T03": ("T03-11",),
              # T06-23 y T06-62 no están en el PDF oficial T06.
              "T06": ("T06-23", "T06-62")}


def _viajes_por_salida(codigo):
    """{(direction_id, primera_hora): [trip_id]} de una concesion."""
    dataset = state.obtener_dataset_gtfs(codigo)
    horario = dataset.get("schedule") or {}
    rutas = {str(info.get("short_name") or rid): rid
             for rid, info in (dataset.get("map") or {}).get("routes", {}).items()}
    primeros: dict[str, tuple] = {}
    for registro in horario.get("stop_times", []):
        trip_id = str(registro.get("trip_id") or "")
        try:
            secuencia = int(registro.get("stop_sequence") or 0)
        except (TypeError, ValueError):
            continue
        clave = (str(registro.get("route_id") or ""),
                 str(registro.get("direction_id") or ""))
        anterior = primeros.get(trip_id)
        if anterior is None or secuencia < anterior[0]:
            primeros[trip_id] = (
                secuencia, clave,
                str(registro.get("departure_time") or ""),
                str(registro.get("service_id") or ""))
    grupos: dict[tuple, list] = {}
    for trip_id, (_, (route_id, direccion), hora, service_id) in primeros.items():
        nombre = next((n for n, rid in rutas.items() if rid == route_id), None)
        grupos.setdefault((nombre, direccion, hora), []).append(
            (trip_id, service_id))
    return grupos, horario


def _dias_activos(horario, service_ids, inicio, fin):
    """Dias de semana en los que algun servicio esta activo (regla GTFS)."""
    dias: set[int] = set()
    fecha = inicio
    while fecha <= fin:
        if any(horarios_mod.servicio_activo_gtfs(sid, fecha, horario)
               for sid in service_ids):
            dias.add(fecha.weekday())
        fecha += timedelta(days=1)
    return dias


FICHEROS_SOLO_V2 = {
    # La T02, la T03 y la T04 solo existen reconstruidas en la v2
    # (decisión de Daniel, 2026-12-10 y 2026-12-12): sus datasets se
    # reconstruyeron desde el PDF oficial solo en la v2, y sus
    # correcciones solo están en la v2. Son los únicos ficheros de
    # data/ que pueden diferir de la v1.
    "correcciones_gtfs.json",
    "gtfs_t02_lookup.json.gz.b64",
    "gtfs_t02_map.json.gz.b64",
    "gtfs_t02_timetable.json.gz.b64",
    "gtfs_t03_lookup.json.gz.b64",
    "gtfs_t03_map.json.gz.b64",
    "gtfs_t03_timetable.json.gz.b64",
    "gtfs_t04_lookup.json.gz.b64",
    "gtfs_t04_map.json.gz.b64",
    "gtfs_t04_timetable.json.gz.b64",
    "gtfs_t06_lookup.json.gz.b64",
    "gtfs_t06_map.json.gz.b64",
    "gtfs_t06_timetable.json.gz.b64",
    "gtfs_t07_lookup.json.gz.b64",
    "gtfs_t07_map.json.gz.b64",
    "gtfs_t07_timetable.json.gz.b64",
    "gtfs_t08_lookup.json.gz.b64",
    "gtfs_t08_map.json.gz.b64",
    "gtfs_t08_timetable.json.gz.b64",
    "gtfs_t09_lookup.json.gz.b64",
    "gtfs_t09_map.json.gz.b64",
    "gtfs_t09_timetable.json.gz.b64",
    "gtfs_t10_lookup.json.gz.b64",
    "gtfs_t10_map.json.gz.b64",
    "gtfs_t10_timetable.json.gz.b64",
    "gtfs_t11_lookup.json.gz.b64",
    "gtfs_t11_map.json.gz.b64",
    "gtfs_t11_timetable.json.gz.b64",
    "gtfs_t15_lookup.json.gz.b64",
    "gtfs_t15_map.json.gz.b64",
    "gtfs_t15_timetable.json.gz.b64",
}

# Renombres de paradas solo en la v2 (orden de Daniel, 2026-12-12):
# paradas nombradas en el GTFS solo con la calle, sin pueblo delante
# (como el Consorcio/CTAZ), que el buscador no encontraba y cuya
# localidad salía vacía — en la v2 llevan la localidad delante —,
# más las erratas de nombre corregidas en la auditoría del
# 2026-12-12 (Loarre/Linás de Broto «(vuelta)», Villanúa N-330 y
# Sabiñánigo con tilde; esta última es una parada nueva
# «corr-t01-*», así que el nombre corregido vive en
# paradas_nuevas.stop_name, no en renombres_paradas). La v1 no se
# toca. stop_id -> (nombre en la v1, nombre en la v2). Misma lista
# que en scripts/auditar_paridad.py.
RENOMBRES_SOLO_V2 = {
    "aa9131d5-20a5-4d5c-b8bc-cea1f04ec1e6": ("Av. Zaragoza, 20", "Zuera. Av. Zaragoza, 20"),
    "bf5751b8-24cc-462a-a1ce-42933450ea45": ("Av. Zaragoza, 21", "Zuera. Av. Zaragoza, 21"),
    "5b2e82ff-8b06-4c08-b993-ab2f65b571dd": ("Avda. Pirineos, 13", "Zuera. Avda. Pirineos, 13"),
    "6e4dbb75-8d4d-41a2-8da1-c91acd202a93": ("Avda. Pirineos, 13 (vuelta)", "Zuera. Avda. Pirineos, 13 (vuelta)"),
    "b1eef845-bd05-4f61-b38f-33984e2d1bd8": ("Rotonda Maz", "Zaragoza. Rotonda Maz"),
    "39ca94fc-91d2-4ce3-b42e-ca8d6ac50b1d": ("Rotonda Maz Ida", "Zaragoza. Rotonda Maz Ida"),
    "171d3d84-ca56-4d96-b41b-bab074c5feb8": ("Av. De Cataluña N.º 159", "Zaragoza. Av. De Cataluña N.º 159"),
    "56f91658-acde-4025-bb67-301ed703bb1e": ("Av. De Cataluña N.º 188", "Zaragoza. Av. De Cataluña N.º 188"),
    "726cdf5a-713a-4a3e-b424-2149314de398": ("Av. Pablo Gargallo / Plaza Europa", "Zaragoza. Av. Pablo Gargallo / Plaza Europa"),
    "8de52d34-0019-463a-8f05-d808799b5289": ("Av. Salvador Allende / San Juan De La Peña", "Zaragoza. Av. Salvador Allende / San Juan De La Peña"),
    "a2026306-12f1-4f88-8a5e-a22b331a975f": ("Av. Salvador Allende N.º 107", "Zaragoza. Av. Salvador Allende N.º 107"),
    "9051a889-28f9-46d3-bd9d-34f2e8dc3fc0": ("Plaza Europa", "Zaragoza. Plaza Europa"),
    "40f4f9d0-1519-4e23-8ea1-2e827e0e1f1c": ("Av. Cesáreo Alierta, 15", "Zaragoza. Av. Cesáreo Alierta, 15"),
    "e3165e6d-b3c7-4d1a-abf5-01840d56e079": ("Av. Cesáreo Alierta, 36", "Zaragoza. Av. Cesáreo Alierta, 36"),
    "1b24105e-a12e-47d8-8241-c120392f23cb": ("Av. Cesáreo Alierta, 72", "Zaragoza. Av. Cesáreo Alierta, 72"),
    "85af9e0c-62d0-4acb-a425-d1d0e5874449": ("Av. Cesáreo Alierta, 95", "Zaragoza. Av. Cesáreo Alierta, 95"),
    "cafa38b2-d843-44e3-b072-b9dd835736de": ("Pso. Isabel la Católica, 2", "Zaragoza. Pso. Isabel la Católica, 2"),
    "bc435794-168d-41c7-8499-77774804f112": ("Gomez Laguna,15", "Zaragoza. Gomez Laguna,15"),
    "de7f6af5-57cb-4574-a6cf-ace68237c31c": ("Gomez Laguna,15", "Zaragoza. Gomez Laguna,15"),
    "b3dae25e-287f-43ed-a52b-62bb3c9bad79": ("Avda Jurançon", "Borja. Avda Jurançon"),
    "acdbd811-a73d-412e-87cd-43f67cf92f5d": ("Loarre (vuelt)", "Loarre (vuelta)"),
    "051ef616-2718-4848-8adc-c0c4b8a8719b": ("Linás de Broto. Marquesina N-260 (vulelta)", "Linás de Broto. Marquesina N-260 (vuelta)"),
    "7d734e80-55e2-410a-8b76-2e3d0168cfd3": ("Villanúa. Marquesina Ctra. Nacional N-33 (vuelta)", "Villanúa. Marquesina Ctra. Nacional N-330 (vuelta)"),
    "corr-t01-av-ejercito": ("Sabiñanigo. Avenida del Ejército, 35", "Sabiñánigo. Avenida del Ejército, 35"),
    "6757f44c-60fd-4de1-b2f3-c9c7a7cef976": ("Hospital Obispo Polanco", "Teruel. Hospital Obispo Polanco"),
    "fee75bfb-7e01-4474-9792-8663dfce34cf": ("Avda. Sagunto, 56", "Teruel. Avda. Sagunto, 56"),
    "06b7f634-35fa-4a55-b2d9-244b4dfbdcfd": ("Rotonda Maz", "Zaragoza. Rotonda Maz"),
    "874d1e3d-d565-4165-9b2e-5211b1783deb": ("Av. Cesáreo Alierta, 15", "Zaragoza. Av. Cesáreo Alierta, 15"),
    "10b9f878-4784-4ec8-a0b3-c6670fa26918": ("Av. Cesáreo Alierta, 36", "Zaragoza. Av. Cesáreo Alierta, 36"),
    "08786542-bcd9-40a3-aefe-1132f1980145": ("Av. Cesáreo Alierta, 72", "Zaragoza. Av. Cesáreo Alierta, 72"),
    "e2016f40-cfa2-4ada-ae15-f3069904c6c2": ("Av. Cesáreo Alierta, 95", "Zaragoza. Av. Cesáreo Alierta, 95"),
    "2aed3a87-1432-45d0-8148-465d474b52a8": ("Camino de la Escaleruela S/N", "Sarrión. Camino de la Escaleruela S/N"),
    "cc20a540-56a0-41ed-b2cd-a18d7172e27d": ("C/ Violante De Hungría (Escuela de Idiomas)", "Zaragoza. C/ Violante De Hungría (Escuela de Idiomas)"),
}

# Coordenadas corregidas solo en la v2 (auditoría 2026-12-12,
# paradas duplicadas entre concesiones): la misma parada física
# tenía coordenadas distintas en dos concesiones y se alinean con
# las correctas para que la fusión de parada física las trate como
# una. El nombre no cambia; la corrección vive en
# renombres_paradas (stop_lat/stop_lon) de correcciones_gtfs.json.
# stop_id -> (nombre, (lat, lon) en la v1, (lat, lon) en la v2).
# Misma lista que en scripts/auditar_paridad.py.
COORDENADAS_SOLO_V2 = {
    # Opel (T13-09): alineada con la Opel de la T14-03, sobre la
    # A-122 en Figueruelas.
    "66a0e392-37d9-480a-928c-fca90cd6f7a5": (
        "Opel", (41.7496951, -1.1691562), (41.7508198, -1.1691193)),
    # Asín de Broto (T02-01): alineada con la de la T01-76, en el
    # pueblo. La T02 es solo-v2, así que su dataset no se compara
    # con la v1; se declara para las correcciones y se verifica
    # servida en la v2.
    "1afad254-21fd-4168-a597-61b5374ea04d": (
        "Asín de Broto. Parada Bus",
        (42.5331451, -0.13259), (42.5339375, -0.1299276)),
}

# Datasets que difieren de la v1 solo por esos renombres (map y
# lookup llevan los nombres; timetable no).
FICHEROS_CON_RENOMBRES_SOLO_V2 = {
    "gtfs_t01_map.json.gz.b64", "gtfs_t01_lookup.json.gz.b64",
    "gtfs_t05_map.json.gz.b64", "gtfs_t05_lookup.json.gz.b64",
    "gtfs_t12_map.json.gz.b64", "gtfs_t12_lookup.json.gz.b64",
    "gtfs_t13_map.json.gz.b64", "gtfs_t13_lookup.json.gz.b64",
    "gtfs_t14_map.json.gz.b64", "gtfs_t14_lookup.json.gz.b64",
}


def _revertir_renombres_solo_v2(datos):
    """Copia decodificada de un dataset con los nombres renombrados
    solo en la v2 revertidos a su nombre de la v1 y las coordenadas
    corregidas solo en la v2 revertidas a las de la v1, para
    comparar. Solo revierte si el valor servido es exactamente el
    declarado en RENOMBRES_SOLO_V2 / COORDENADAS_SOLO_V2.
    Devuelve (copia, stop_ids con nombre revertido,
    stop_ids con coordenadas revertidas)."""
    copia = json.loads(json.dumps(datos, ensure_ascii=False))
    revertidos = set()
    coordenadas_revertidas = set()
    if isinstance(copia.get("stops"), dict):
        for paradas in copia["stops"].values():
            if isinstance(paradas, list):
                for parada in paradas:
                    renombre = RENOMBRES_SOLO_V2.get(parada.get("id"))
                    if renombre and parada.get("name") == renombre[1]:
                        parada["name"] = renombre[0]
                        revertidos.add(parada["id"])
                    coordenadas = COORDENADAS_SOLO_V2.get(
                        parada.get("id"))
                    if coordenadas and (
                            parada.get("lat"), parada.get("lon")) == \
                            coordenadas[2]:
                        parada["lat"], parada["lon"] = coordenadas[1]
                        coordenadas_revertidas.add(parada["id"])
            elif isinstance(paradas, str):
                pass
        for stop_id, nombre in list(copia["stops"].items()):
            renombre = RENOMBRES_SOLO_V2.get(stop_id)
            if renombre and nombre == renombre[1]:
                copia["stops"][stop_id] = renombre[0]
                revertidos.add(stop_id)
    return copia, revertidos, coordenadas_revertidas

# Claves de correcciones_gtfs.json que son diccionarios por concesión.
_CORRECCIONES_POR_CONCESION = (
    "fuentes", "telefonos_demanda", "a_demanda", "a_demanda_paradas",
    "horarios", "notas_reserva", "eliminadas",
)


def _correcciones_sin_solo_v2(datos):
    """Copia de correcciones_gtfs.json sin nada de la T02/T03/T04 ni
    de los renombres solo-v2.

    Quita las claves «T02»/«T03»/«T04» de los diccionarios por
    concesión, las paradas nuevas con stop_id
    «corr-t02-*»/«corr-t03-*»/«corr-t04-*» y los renombres de
    RENOMBRES_SOLO_V2 y COORDENADAS_SOLO_V2; el nombre corregido
    de una parada nueva declarada en RENOMBRES_SOLO_V2
    (corr-t01-av-ejercito) se revierte al de la v1. La
    «descripcion» se deja como está: se
    comprueba aparte (la v2 es la v1 más frases solo de
    T02/T03/T04). La misma regla vive en scripts/auditar_paridad.py
    (``_resumen_correcciones_sin_solo_v2``) para el resumen.
    """
    copia = json.loads(json.dumps(datos, ensure_ascii=False))
    for clave in _CORRECCIONES_POR_CONCESION:
        if isinstance(copia.get(clave), dict):
            for codigo in CONCESIONES_SOLO_V2:
                copia[clave].pop(codigo, None)
    copia["paradas_nuevas"] = [
        p for p in (copia.get("paradas_nuevas") or [])
        if p.get("concesion") not in CONCESIONES_SOLO_V2
        and not str(p.get("stop_id") or "").startswith(
            tuple(f"corr-{c.lower()}-" for c in CONCESIONES_SOLO_V2))
    ]
    for parada in copia["paradas_nuevas"]:
        renombre = RENOMBRES_SOLO_V2.get(parada.get("stop_id"))
        if renombre and parada.get("stop_name") == renombre[1]:
            parada["stop_name"] = renombre[0]
    copia["renombres_paradas"] = [
        r for r in (copia.get("renombres_paradas") or [])
        if r.get("stop_id") not in RENOMBRES_SOLO_V2
        and r.get("stop_id") not in COORDENADAS_SOLO_V2
    ]
    return copia


class FicherosDeDatosTests(unittest.TestCase):
    def test_ficheros_de_datos_identicos_a_la_v1_salvo_solo_v2(self):
        """Los datasets y correcciones de la v2 son los mismos de
        la v1, salvo la T02/T03/T04 (solo en la v2 por decisión de
        Daniel, 2026-12-10 y 2026-12-12) y los renombres y
        coordenadas de parada solo en la v2 (orden de Daniel,
        2026-12-12: RENOMBRES_SOLO_V2 y COORDENADAS_SOLO_V2).
        Cualquier otra diferencia es un fallo.
        """
        v1 = sorted((V1_ROOT / "data").glob("*"))
        v2 = sorted((RAIZ / "data").glob("*"))
        self.assertEqual([p.name for p in v1], [p.name for p in v2])
        renombradas_encontradas = set()
        coordenadas_encontradas = set()
        for p1, p2 in zip(v1, v2):
            if p1.name in FICHEROS_SOLO_V2:
                continue
            if p1.name in FICHEROS_CON_RENOMBRES_SOLO_V2:
                # Difieren solo por los renombres: decodificados y
                # revertidos los nombres, deben ser idénticos.
                datos1 = json.loads(gzip.decompress(base64.b64decode(
                    p1.read_text(encoding="utf-8"))))
                datos2 = json.loads(gzip.decompress(base64.b64decode(
                    p2.read_text(encoding="utf-8"))))
                revertido, ids, ids_coords = \
                    _revertir_renombres_solo_v2(datos2)
                renombradas_encontradas |= ids
                coordenadas_encontradas |= ids_coords
                self.assertEqual(
                    revertido, datos1,
                    f"data/{p1.name} distinto de la v1 en algo que "
                    f"no son los renombres solo-v2")
                continue
            h1 = hashlib.sha256(p1.read_bytes()).hexdigest()
            h2 = hashlib.sha256(p2.read_bytes()).hexdigest()
            self.assertEqual(h1, h2, f"data/{p1.name} distinto de la v1")
        # Los 24 renombres están realmente servidos en la v2, y las
        # coordenadas corregidas de Opel (T13, comparada con la v1)
        # también. Las de Asín de Broto van en el dataset T02, que
        # es solo-v2 y no se compara: se verifican abajo.
        # Los renombres de paradas de concesiones solo-v2
        # (Hospital Obispo Polanco T08, Avda. Sagunto T09, Rotonda
        # Maz T15) viven en datasets no comparados: se verifican
        # en correcciones, abajo.
        self.assertEqual(
            renombradas_encontradas,
            set(RENOMBRES_SOLO_V2) - {
                "6757f44c-60fd-4de1-b2f3-c9c7a7cef976",
                "fee75bfb-7e01-4474-9792-8663dfce34cf",
                "06b7f634-35fa-4a55-b2d9-244b4dfbdcfd",
                "874d1e3d-d565-4165-9b2e-5211b1783deb",
                "10b9f878-4784-4ec8-a0b3-c6670fa26918",
                "08786542-bcd9-40a3-aefe-1132f1980145",
                "e2016f40-cfa2-4ada-ae15-f3069904c6c2",
                "2aed3a87-1432-45d0-8148-465d474b52a8",
                "cc20a540-56a0-41ed-b2cd-a18d7172e27d"})
        self.assertEqual(coordenadas_encontradas,
                         {"66a0e392-37d9-480a-928c-fca90cd6f7a5"})
        # correcciones_gtfs.json: las ÚNICAS diferencias son la
        # T02/T03/T04 y los renombres/coordenadas solo-v2.
        c1 = json.loads((V1_ROOT / "data" / "correcciones_gtfs.json")
                        .read_text(encoding="utf-8"))
        c2 = json.loads((RAIZ / "data" / "correcciones_gtfs.json")
                        .read_text(encoding="utf-8"))
        renombres_v2 = {
            r["stop_id"]: r["nombre"]
            for r in c2.get("renombres_paradas") or []
            if r.get("stop_id") in RENOMBRES_SOLO_V2
            or r.get("stop_id") in COORDENADAS_SOLO_V2}
        # corr-t01-av-ejercito no es un renombre: es una parada
        # nueva y su nombre corregido vive en paradas_nuevas.
        esperado = {
            sid: nuevo for sid, (_, nuevo) in RENOMBRES_SOLO_V2.items()
            if sid != "corr-t01-av-ejercito"}
        esperado.update(
            {sid: nombre
             for sid, (nombre, _, _) in COORDENADAS_SOLO_V2.items()})
        self.assertEqual(
            renombres_v2, esperado,
            "renombres solo-v2 en correcciones distintos de los "
            "documentados")
        # Las coordenadas declaradas son exactamente las de
        # correcciones (nuevas y anteriores GTFS).
        entradas = {r["stop_id"]: r
                    for r in c2.get("renombres_paradas") or []}
        for sid, (_, coords_v1, coords_v2) in \
                COORDENADAS_SOLO_V2.items():
            entrada = entradas[sid]
            self.assertEqual(
                (entrada.get("stop_lat"), entrada.get("stop_lon")),
                coords_v2, sid)
            self.assertEqual(
                entrada.get("coordenadas_anteriores_gtfs"),
                list(coords_v1), sid)
        parada_nueva = next(
            p for p in c2.get("paradas_nuevas") or []
            if p.get("stop_id") == "corr-t01-av-ejercito")
        self.assertEqual(
            parada_nueva.get("stop_name"),
            RENOMBRES_SOLO_V2["corr-t01-av-ejercito"][1])
        desc1, desc2 = c1["descripcion"], c2["descripcion"]
        self.assertTrue(
            desc2.startswith(desc1),
            "descripcion v2 no es la v1 más frases de T02/T03/T04")
        resto = desc2[len(desc1):]
        self.assertTrue(resto.strip(),
                        "descripcion v2 sin añadido T02/T03/T04")
        mencionados = set(re.findall(r"T\d{2}", resto))
        self.assertTrue(
            set(CONCESIONES_SOLO_V2) <= mencionados
            and not mencionados - set(CONCESIONES),
            f"descripcion v2 no describe las solo-v2: {resto[:200]!r}")
        c1["descripcion"] = c2["descripcion"] = ""
        self.assertEqual(_correcciones_sin_solo_v2(c2), c1,
                         "correcciones distintas en algo que no es "
                         "T02/T03/T04 ni los renombres solo-v2")
        # Los datasets T04 de la v2 son la reconstrucción desde el
        # PDF: 19 rutas, 303 viajes y la parada nueva del P. Bus.
        mapa_t04 = json.loads(gzip.decompress(base64.b64decode(
            (RAIZ / "data" / "gtfs_t04_map.json.gz.b64")
            .read_text(encoding="utf-8"))))
        self.assertEqual(len(mapa_t04["routes"]), 19)
        self.assertTrue(any(
            p.get("id") == "corr-t04-huesca-p-bus"
            for paradas in mapa_t04["stops"].values() for p in paradas))
        # Los datasets T02/T03 de la v2 son la reconstrucción desde
        # el PDF: T02 45 rutas (incluida la T02-83, ausente en el
        # GTFS) y T03 33 rutas (sin la T03-11, ausente en el PDF).
        for codigo, n_rutas, presente, ausente in (
                ("t02", 45, "T02-83", None), ("t03", 33, None, "T03-11")):
            mapa = json.loads(gzip.decompress(base64.b64decode(
                (RAIZ / "data" / f"gtfs_{codigo}_map.json.gz.b64")
                .read_text(encoding="utf-8"))))
            self.assertEqual(len(mapa["routes"]), n_rutas)
            nombres = {i.get("short_name")
                       for i in mapa["routes"].values()}
            if presente:
                self.assertIn(presente, nombres)
            if ausente:
                self.assertNotIn(ausente, nombres)
        # Asín de Broto (T02) se sirve con las coordenadas
        # corregidas declaradas en COORDENADAS_SOLO_V2 (alineadas
        # con la parada de la T01-76).
        mapa_t02 = json.loads(gzip.decompress(base64.b64decode(
            (RAIZ / "data" / "gtfs_t02_map.json.gz.b64")
            .read_text(encoding="utf-8"))))
        asin = [p for paradas in mapa_t02["stops"].values()
                for p in paradas
                if p.get("id") == "1afad254-21fd-4168-a597-61b5374ea04d"]
        self.assertTrue(asin)
        for parada in asin:
            self.assertEqual(
                (parada.get("lat"), parada.get("lon")),
                COORDENADAS_SOLO_V2[
                    "1afad254-21fd-4168-a597-61b5374ea04d"][2])


class DiasDeCirculacionTests(unittest.TestCase):
    INICIO = date(2026, 12, 3)
    FIN = date(2027, 1, 3)

    def test_t14_04_dias_segun_el_pdf_oficial(self):
        # PDF T14: ida (Tabuenca -> Zaragoza) 7:15 en LXV y S; vuelta
        # (Zaragoza -> Tabuenca) 15:30 LX, 18:30 V y 18:00 S.
        grupos, horario = _viajes_por_salida("T14")
        self.assertEqual(
            _dias_activos(horario,
                          [s for _, s in grupos[("T14-04", "0", "07:15:00")]],
                          self.INICIO, self.FIN),
            {0, 2, 4, 5})
        self.assertEqual(
            _dias_activos(horario,
                          [s for _, s in grupos[("T14-04", "1", "15:30:00")]],
                          self.INICIO, self.FIN),
            {0, 2})
        self.assertEqual(
            _dias_activos(horario,
                          [s for _, s in grupos[("T14-04", "1", "18:30:00")]],
                          self.INICIO, self.FIN),
            {4})
        self.assertEqual(
            _dias_activos(horario,
                          [s for _, s in grupos[("T14-04", "1", "18:00:00")]],
                          self.INICIO, self.FIN),
            {5})

    def test_t01_12_solo_domingo_y_sabado(self):
        # PDF T01: Jaca -> Tiermas 13:30 solo domingos (servicio DF del
        # GTFS: tambien festivos); 08:20 solo sabados.
        grupos, horario = _viajes_por_salida("T01")
        servicios_1330 = [s for _, s in grupos[("T01-12", "1", "13:30:00")]]
        self.assertTrue(horarios_mod.servicio_activo_gtfs(
            servicios_1330[0], date(2026, 12, 6), horario))
        for sid in servicios_1330:
            self.assertFalse(horarios_mod.servicio_activo_gtfs(
                sid, date(2026, 12, 5), horario))
            self.assertFalse(horarios_mod.servicio_activo_gtfs(
                sid, date(2026, 12, 9), horario))
        servicios_0820 = [s for _, s in grupos[("T01-12", "1", "08:20:00")]]
        self.assertEqual(
            _dias_activos(horario, servicios_0820, self.INICIO, self.FIN),
            {5})

    def test_t04_21_0650_lectivo_y_no_lectivo(self):
        # PDF T04: la T04-21 06:50 Usón -> Huesca tiene variante
        # lectiva (16 paradas, llega 08:35) y no lectiva (14 paradas,
        # llega 08:12, sin las paradas de los IES). El GTFS solo trae
        # la lectiva: la no lectiva se añade (lectivo por viaje).
        grupos, horario = _viajes_por_salida("T04")
        viajes = grupos[("T04-21", "0", "06:50:00")]
        self.assertTrue(viajes)
        lectivos, no_lectivos = [], []
        for trip_id, sid in viajes:
            if horarios_mod.servicio_activo_gtfs(
                    sid, date(2026, 12, 9), horario):
                lectivos.append((trip_id, sid))
            elif horarios_mod.servicio_activo_gtfs(
                    sid, date(2026, 12, 23), horario):
                no_lectivos.append((trip_id, sid))
        self.assertTrue(lectivos, "sin variante lectiva")
        self.assertTrue(no_lectivos, "sin variante no lectiva")
        por_trip = {}
        for registro in horario.get("stop_times", []):
            por_trip.setdefault(str(registro.get("trip_id") or ""), []).append(registro)
        for trip_id, _ in lectivos:
            pasos = por_trip[trip_id]
            self.assertEqual(len(pasos), 16)
            self.assertEqual(
                max(p["departure_time"] for p in pasos), "08:35:00")
        for trip_id, _ in no_lectivos:
            pasos = por_trip[trip_id]
            self.assertEqual(len(pasos), 14)
            self.assertEqual(
                max(p["departure_time"] for p in pasos), "08:12:00")

    def test_t04_25_0725_segunda_expedicion(self):
        # PDF T04: la T04-25 tiene dos expediciones dir. 0 (06:25 y
        # 07:25 desde Orillena); el GTFS solo trae la 06:25.
        grupos, _ = _viajes_por_salida("T04")
        self.assertTrue(grupos[("T04-25", "0", "07:25:00")])
        self.assertTrue(grupos[("T04-25", "0", "06:25:00")])

    def test_t04_25_vicien_1536_errata_del_pdf(self):
        # Errata del PDF (diciembre 2026): en la T04-25 dir. 1 no
        # lectiva, Vicién figura a las 15:36, la misma hora que
        # Cantalobos, entre Tabernas (14:27) y Sangarrén (14:32). Se
        # conserva el valor impreso.
        dataset = state.obtener_dataset_gtfs("T04")
        vicien = next(
            p["id"] for lista in (dataset.get("map") or {}).get("stops", {}).values()
            for p in lista if p.get("name") == "Vicién")
        grupos, horario = _viajes_por_salida("T04")
        viajes = grupos[("T04-25", "1", "14:15:00")]
        no_lectivo = [tid for tid, sid in viajes
                      if horarios_mod.servicio_activo_gtfs(
                          sid, date(2026, 12, 23), horario)]
        self.assertTrue(no_lectivo)
        horas = {r["departure_time"]
                 for r in horario.get("stop_times", [])
                 if str(r.get("trip_id")) in no_lectivo
                 and str(r.get("stop_id")) == vicien}
        self.assertEqual(horas, {"15:36:00"})

    def test_t04_25_parada_nueva_p_bus(self):
        # «Huesca. P. Bus / frente estación de autobuses» (T04-25
        # dir. 0) no está en el GTFS: se añade con las coordenadas de
        # la Estación de Autobuses, pendientes de confirmar.
        dataset = state.obtener_dataset_gtfs("T04")
        parada = next(
            p for lista in (dataset.get("map") or {}).get("stops", {}).values()
            for p in lista if p.get("id") == "corr-t04-huesca-p-bus")
        self.assertEqual(
            parada["name"], "Huesca. P. Bus / frente estación de autobuses")
        self.assertAlmostEqual(parada["lat"], 42.1337222, places=5)
        self.assertAlmostEqual(parada["lon"], -0.4096834, places=5)

    def test_t13_01_22h_y_2030_son_lmxjv(self):
        # PR #64: 22:00 Zaragoza -> Calatayud y 20:30 Calatayud ->
        # Zaragoza eran solo sabados; el PDF dice LMXJV.
        grupos, horario = _viajes_por_salida("T13")
        for hora, direccion in (("22:00:00", "1"), ("20:30:00", "0")):
            servicios = [s for _, s in grupos[("T13-01", direccion, hora)]]
            self.assertTrue(servicios)
            dias = _dias_activos(horario, servicios, self.INICIO, self.FIN)
            self.assertEqual(dias, {0, 1, 2, 3, 4})
            self.assertTrue(any(
                horarios_mod.servicio_activo_gtfs(
                    sid, date(2026, 12, 9), horario) for sid in servicios))
            self.assertFalse(any(
                horarios_mod.servicio_activo_gtfs(
                    sid, date(2026, 12, 12), horario) for sid in servicios))


class DemandaYNotasTests(unittest.TestCase):
    def test_demanda_por_linea_conteos_y_telefonos(self):
        esperados = {"T01": ("607.361.730", 28),
                     "T02": ("619 35 85 17", 32),
                     "T03": ("607.361.730", 2),
                     "T04": ("976 225 723", 3),
                     "T14": ("976 909 147", 5)}
        for codigo, (telefono, n_lineas) in esperados.items():
            dataset = state.obtener_dataset_gtfs(codigo)
            rutas = (dataset.get("map") or {}).get("routes", {})
            a_demanda = [i for i in rutas.values() if i.get("a_demanda")]
            self.assertEqual(len(a_demanda), n_lineas,
                             f"{codigo}: lineas a la demanda")
            telefonos = {i.get("telefono_reserva") for i in a_demanda
                         if i.get("telefono_reserva")}
            self.assertIn(telefono, telefonos)

    def test_demanda_por_parada_t04(self):
        # PDF T04: demanda por parada con * (8 líneas, 17 pares) y
        # teléfono 976 225 723; Lanaja solo en la T04-20 17:00.
        dataset = state.obtener_dataset_gtfs("T04")
        rutas = (dataset.get("map") or {}).get("routes", {})
        pares = sum(len(i.get("a_demanda_paradas") or [])
                    for i in rutas.values())
        lineas = sum(1 for i in rutas.values() if i.get("a_demanda_paradas"))
        self.assertEqual((lineas, pares), (8, 17))

    def test_demanda_por_parada_t02_y_t03(self):
        # PDF T02: 8 líneas con paradas a la demanda (16 pares,
        # Parzán solo en la ida de la T02-22); PDF T03: 7 líneas,
        # 10 pares. Teléfonos 619 35 85 17 y 607.361.730.
        for codigo, esperado, telefono in (
                ("T02", (8, 16), "619 35 85 17"),
                ("T03", (7, 10), "607.361.730")):
            dataset = state.obtener_dataset_gtfs(codigo)
            rutas = (dataset.get("map") or {}).get("routes", {})
            pares = sum(len(i.get("a_demanda_paradas") or [])
                        for i in rutas.values())
            lineas = sum(1 for i in rutas.values()
                         if i.get("a_demanda_paradas"))
            self.assertEqual((lineas, pares), esperado, codigo)
            telefonos = {i.get("telefono_reserva") for i in rutas.values()
                         if i.get("telefono_reserva")}
            self.assertIn(telefono, telefonos)
        dataset = state.obtener_dataset_gtfs("T02")
        info22 = next(i for i in dataset["map"]["routes"].values()
                      if i.get("short_name") == "T02-22")
        self.assertEqual(
            info22.get("a_demanda_paradas_sentido"),
            {"4461c6cc-65f0-4d0a-bd1b-e7d12071d48a": [0]})

    def test_demanda_por_parada_t13_y_t12(self):
        dataset = state.obtener_dataset_gtfs("T13")
        rutas = (dataset.get("map") or {}).get("routes", {})
        pares = sum(len(i.get("a_demanda_paradas") or [])
                    for i in rutas.values())
        lineas = sum(1 for i in rutas.values() if i.get("a_demanda_paradas"))
        self.assertEqual((lineas, pares), (21, 80))
        dataset = state.obtener_dataset_gtfs("T12")
        rutas = (dataset.get("map") or {}).get("routes", {})
        con_demanda = [i.get("short_name") for i in rutas.values()
                       if i.get("a_demanda_paradas")]
        self.assertEqual(con_demanda, ["T12-53"])

    def test_notas_de_reserva_exactas(self):
        rutas_t12 = state.obtener_dataset_gtfs("T12")["map"]["routes"]
        rutas_t14 = state.obtener_dataset_gtfs("T14")["map"]["routes"]
        notas = {}
        for rutas in (rutas_t12, rutas_t14):
            for info in rutas.values():
                if info.get("nota_reserva"):
                    notas[info.get("short_name")] = info["nota_reserva"]
        self.assertEqual(notas.get("T12-53"), NOTA_T12_53)
        self.assertEqual(notas.get("T14-53"), NOTA_T14_53)
        self.assertEqual(notas.get("T14-60"), NOTA_T14_60)

    def test_t13_08_tramo_por_sentido(self):
        from app.dominio import recorrido as recorrido_mod
        dataset = state.obtener_dataset_gtfs("T13")
        mapa = dataset.get("map") or {}
        route_id, info = next(
            (rid, i) for rid, i in mapa.get("routes", {}).items()
            if i.get("short_name") == "T13-08")
        sentidos = recorrido_mod.sentidos_recorrido_linea(
            dataset, route_id, info)
        tramos = {s["direccion"]: s.get("tramos_a_demanda") or []
                  for s in sentidos}
        self.assertEqual(len(tramos[0]), 1)
        self.assertEqual(len(tramos[1]), 1)
        self.assertEqual(tramos[0][0]["desde_corto"], "Purujosa")
        self.assertEqual(tramos[1][0]["hasta_corto"], "Purujosa")
        cortas = {tuple(t["paradas_cortas"]) for t in tramos[0] + tramos[1]}
        self.assertEqual(cortas, {("Purujosa", "Calcena", "Trasobares",
                                   "Tierga"),
                                  ("Tierga", "Trasobares", "Calcena",
                                   "Purujosa")})


class RenombresYEliminadasTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_hispanidad_nombre_y_coordenadas_servidas(self):
        dataset = state.obtener_dataset_gtfs("T13")
        nombre = (dataset.get("lookup") or {}).get("stops", {}).get(HISPANIDAD)
        self.assertEqual(
            nombre, "Zaragoza. Vía Hispanidad (NII - CEIP Hispanidad)")
        mapa = self.client.get("/api/v2/concesiones/T13/mapa").get_json()
        parada = next(p for p in mapa["stops"] if p["id"] == HISPANIDAD)
        self.assertEqual((parada["lat"], parada["lon"]),
                         (41.646449, -0.922940))

    def test_rutas_eliminadas_ausentes_y_recorrido_404(self):
        for codigo, lineas in ELIMINADAS.items():
            dataset = state.obtener_dataset_gtfs(codigo)
            nombres = {i.get("short_name")
                       for i in (dataset.get("map") or {}).get("routes", {}).values()}
            for linea in lineas:
                self.assertNotIn(linea, nombres)
                r = self.client.get(
                    f"/api/v2/lineas/{codigo}/{linea}/recorrido")
                self.assertEqual(r.status_code, 404, linea)


class MenuYRTTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_menu_solo_revisadas_seleccionables(self):
        catalogo = self.client.get("/api/v2/concesiones").get_json()
        entradas = {c["codigo"]: c for c in catalogo["concesiones"]}
        disponibles = sorted(c for c, e in entradas.items()
                             if e["disponible"])
        self.assertEqual(disponibles, sorted(CONCESIONES))
        for codigo, entrada in entradas.items():
            if codigo not in disponibles:
                self.assertEqual(entrada["estado"], "En preparación")

    def test_tiempo_real_solo_t05(self):
        self.assertEqual(ds_mod.CONCESIONES_CON_TIEMPO_REAL, frozenset({"T05"}))
        self.assertEqual(set(cfg.FUENTES_GTFSRT_POR_CONCESION.keys()), {"T05"})
        estado = self.client.get("/api/v2/estado").get_json()
        self.assertEqual(estado["tiempo_real_concesiones"], ["T05"])
        self.assertEqual(sorted(estado["concesiones_revisadas"]),
                         sorted(CONCESIONES))
        catalogo = self.client.get("/api/v2/concesiones").get_json()
        for entrada in catalogo["concesiones"]:
            esperado = entrada["codigo"] == "T05"
            self.assertEqual(entrada["funciones"]["tiempo_real"], esperado)


class DeliciasFusionTests(unittest.TestCase):
    def test_t01_en_el_grupo_fusionado_de_delicias(self):
        runtime = json.loads(
            (RAIZ / "app" / "data" / "correcciones_runtime.json")
            .read_text(encoding="utf-8"))
        grupo = next(g for g in runtime["grupos_paradas_fusionadas"]
                     if g["clave"] == "zaragoza-delicias")
        self.assertIn(DELICIAS_T01, grupo["ids"])
        self.assertEqual(len(grupo["ids"]), 14)
        self.assertEqual((grupo["lat"], grupo["lon"]),
                         (41.659593, -0.910664))


class AuditoriaCompletaTests(unittest.TestCase):
    def test_auditoria_completa_sin_discrepancias(self):
        """La auditoria v1 <-> v2 (5.021 expediciones) da 0 discrepancias."""
        with tempfile.TemporaryDirectory() as tmp:
            informe = str(Path(tmp) / "AUDIT.md")
            proc = subprocess.run(
                [sys.executable,
                 str(RAIZ / "scripts" / "auditar_paridad.py"),
                 "--informe", informe],
                capture_output=True, text=True, timeout=600,
                cwd=str(RAIZ))
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("Discrepancias: 0", proc.stdout)
            # 45 casos antes; 41 tras la T04 solo-v2 (los 4 casos
            # (v1) de la T04 ya no se comparan con la v1), 42 con
            # el caso de los renombres de paradas-calle solo-v2 y
            # 55 con la T02/T03 solo-v2 (demanda, teléfonos, nota,
            # Parzán por sentido, T02-83, verano, lectivo T03 y
            # T03-11 eliminada).
            self.assertIn("Casos nombrados: 62/62", proc.stdout)
            # La correccion del orden de los recorridos queda
            # registrada como mejora deliberada, no como discrepancia.
            informe_texto = Path(informe).read_text(encoding="utf-8")
            self.assertIn("Recorridos con el orden corregido en la v2",
                          informe_texto)
            self.assertIn("Recorrido T05 T05-20", informe_texto)
            # El orden por variante (I10) y la fusión de Figueruelas
            # también quedan registrados como mejoras deliberadas.
            self.assertIn("Recorrido T13 T13-01", informe_texto)
            self.assertIn("Recorrido T12 T12-02", informe_texto)
            self.assertIn("Figueruelas. Casa Beltrán", informe_texto)


if __name__ == "__main__":
    unittest.main()
