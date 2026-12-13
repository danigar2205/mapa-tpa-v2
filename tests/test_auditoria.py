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
    "aa9131d5-20a5-4d5c-b8bc-cea1f04ec1e6": ("Av. Zaragoza, 20", "Zuera. Av. Zaragoza, 20 (sentido Zaragoza)"),
    "bf5751b8-24cc-462a-a1ce-42933450ea45": ("Av. Zaragoza, 21", "Zuera. Av. Zaragoza, 21 (sentido Huesca)"),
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
    "bc435794-168d-41c7-8499-77774804f112": ("Gomez Laguna,15", "Zaragoza. Gómez Laguna, 15"),
    "de7f6af5-57cb-4574-a6cf-ace68237c31c": ("Gomez Laguna,15", "Zaragoza. Gómez Laguna, 15"),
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
    # Auditoría de nombres 2026-12-13: doble espacio y espacios
    # junto al punto de localidad, tildes inequívocas, localidad
    # delante cuando faltaba o iba mal separada y erratas de
    # escritura (134 stop_id; los dos de Gómez Laguna ya estaban
    # declarados arriba y solo se les actualiza el nombre nuevo).
    "584310e3-f522-4289-a07c-a1cf5d56e8e1": ("Anzánigo.Casco urbano", "Anzánigo. Casco urbano"),  # T01
    "6c335882-a6f0-4ff0-a48e-93ec560d6d4f": ("Anzánigo.Casco urbano (vuelta)", "Anzánigo. Casco urbano (vuelta)"),  # T01
    "e6a3b762-a2d3-4d4c-9761-39501c01a1c4": ("Ardisa. Marquesina A-125 (Vuelta)", "Ardisa. Marquesina A-125 (vuelta)"),  # T01
    "6c0b4171-8483-403f-bd8d-df8230f5f55c": ("Aísa.(vuelta)", "Aísa (vuelta)"),  # T01
    "849e26e6-1fec-4d1b-9225-0cde60a2a3ca": ("Aísa.Candanchú. Rioseta", "Aísa. Candanchú. Rioseta"),  # T01
    "56e5822a-15b6-457c-b228-b5f780409cf1": ("Belsué Carretera", "Belsué. Carretera"),  # T01
    "7c770b50-6063-4d43-82bc-b7cedc02ca86": ("Bernués.Casco urbano", "Bernués. Casco urbano"),  # T01
    "8ff73ab0-faf4-429b-9024-d804dbb95c02": ("Botaya .Casco urbano", "Botaya. Casco urbano"),  # T01
    "d1ff487e-51fc-4cac-beae-577ff761fe98": ("Canfranc . Santa Cristina", "Canfranc. Santa Cristina"),  # T01
    "f4203f77-2058-43d6-aef2-527a776afb29": ("Canfranc-Estación.Pza. Farmacia", "Canfranc-Estación. Plaza Farmacia"),  # T01
    "7e805376-b3db-489b-ae6c-bc6090b2299b": ("Centenero .Casco urbano", "Centenero. Casco urbano"),  # T01
    "2e97b309-505a-457d-8506-6b208b26ef3b": ("Ena . Casco urbano", "Ena. Casco urbano"),  # T01
    "04fbfbf4-f2ec-44b6-b45b-596c1928a943": ("Gurrea de Gállego, C/Mayor, nº 75", "Gurrea de Gállego. C/ Mayor, nº 75"),  # T01
    "dd875a8c-32e8-4e92-a2f7-cb9fc48aba0d": ("IES Domingo Miral", "Jaca. IES Domingo Miral"),  # T01
    "70fac294-f1ce-4ee9-b0e1-34da07f481a0": ("IES Domingo Miral (vuelta)", "Jaca. IES Domingo Miral (vuelta)"),  # T01
    "dca7cf2e-ea05-4189-989b-184405262c70": ("La Paúl. Marquesina C/ Zaragoza Nº 1 (Vuelta)", "La Paúl. Marquesina C/ Zaragoza Nº 1 (vuelta)"),  # T01
    "f2bd5fc9-33a0-496e-a4b5-cc78bc889ebe": ("Osia . Casco urbano", "Osia. Casco urbano"),  # T01
    "6aea61b0-ab20-4f16-a2e9-a80799f0963a": ("Patraco. Desvío (Vuelta)", "Patraco. Desvío (vuelta)"),  # T01
    "859cfc63-8fd5-4fa6-839f-1d1a1cc5d2c7": ("Quinzano . Cruce-Marquesina A-132", "Quinzano. Cruce-Marquesina A-132"),  # T01
    "40b4c478-3558-4a49-aee5-d6cb629731f5": ("Rasal . Casco urbano", "Rasal. Casco urbano"),  # T01
    "be58e263-3b9a-4045-af92-b9f818070be2": ("San Jorge.N-330 PK 545+600 (Cruce)", "San Jorge. N-330 PK 545+600 (Cruce)"),  # T01
    "2161eb0a-3112-4e56-934d-c8ba112aa1a6": ("Villanueva de Gállego, Avda. Gómez Acebo, 120", "Villanueva de Gállego. Avda. Gómez Acebo, 120"),  # T01
    "ae087407-07f6-4b2f-b675-8143def00d47": ("Villanueva de Gállego, Avda. Gómez Acebo, 65", "Villanueva de Gállego. Avda. Gómez Acebo, 65"),  # T01
    "404faf45-7b05-4469-877a-2e3dc0ac470e": ("Campo.  Rte Cotella", "Campo. Rte Cotella"),  # T02
    "4a6ca407-2066-4842-b956-d6949d441f8c": ("Las Ventas de Santa Lucía.  Restaurante Las Ventas", "Las Ventas de Santa Lucía. Restaurante Las Ventas"),  # T02
    "18d83c4d-af32-4cb2-bfbb-18f6081e6006": ("Montañana. A-123 P.K 7+300", "Montañana. A-123 P.K. 7+300"),  # T02
    "a6a8bbb5-5b1d-4f17-9ed1-b8fb61a22c18": ("Purroy de la Solana.  Marquesina  N-230", "Purroy de la Solana. Marquesina N-230"),  # T02
    "9c02159a-2b45-49ac-9582-da196e5de68b": ("Saganta . Cruce-Marquesina N-230", "Saganta. Cruce-Marquesina N-230"),  # T02
    "292fd6de-05ba-4786-9af9-be9cc2363098": ("Santaliestra y San quílez.  Marquesina A-139", "Santaliestra y San Quílez. Marquesina A-139"),  # T02
    "fc1d4f9b-c6f0-4280-a799-28ed201475dd": ("Villanova.  Marquesina Bus A-139", "Villanova. Marquesina Bus A-139"),  # T02
    "0ecf151e-80ae-4d6e-8ec0-e26aadc34b77": ("Alcala del Obispo", "Alcalá del Obispo"),  # T03
    "e87475a0-f9ff-4c0f-ac51-66315f270acf": ("Alcampell.  Marquesina. Plaza España", "Alcampell. Marquesina. Plaza España"),  # T03
    "4c8555f6-4e2a-4aa5-9957-bad2f10c1482": ("Azanuy.   Marquesina", "Azanuy. Marquesina"),  # T03
    "18b556fd-18e4-417a-b219-2b6962e5062a": ("Baells.  Marquesina  N-230", "Baells. Marquesina N-230"),  # T03
    "755ffc0d-e2b5-403d-8b22-25006c78ad20": ("Baldellou. Marquesina A-2218. Bascula", "Baldellou. Marquesina A-2218. Báscula"),  # T03
    "14367d34-8d5a-4d5e-820e-1cdbe52ac110": ("Bandalies", "Bandalíes"),  # T03
    "02c79a63-a8ab-4107-b1a0-14aa0978e2f8": ("Barbastro . Colegio San Vicente de Paul", "Barbastro. Colegio San Vicente de Paúl"),  # T03
    "4a78bcca-c95f-4102-9c58-5d1d6467e8ef": ("Barbastro. Poligono Industrial", "Barbastro. Polígono Industrial"),  # T03
    "36300582-f7be-423f-af46-c7e7cfbd23a1": ("Binéfar.  I.E.S. SIERRA DE SAN QUILEZ", "Binéfar. I.E.S. Sierra de San Quílez"),  # T03
    "b0c9fde0-2897-4033-b9b2-8f5091146f8f": ("Castejon de Arbaniés.", "Castejón de Arbaniés"),  # T03
    "0a274c3b-8645-4188-8c11-8b972a7f7a79": ("Castejon del Puente", "Castejón del Puente"),  # T03
    "cf79ad7c-c301-459c-8474-84bb118b5591": ("Colungo . Cruce", "Colungo. Cruce"),  # T03
    "cb1b4215-8d75-46e0-9ac4-730b94aa6916": ("Coscullano .", "Coscullano"),  # T03
    "fa010ee6-e3bc-48cf-87df-67c67f0ddecd": ("Cruce Calasanz. Crtra. A2215-Cruce Calasanz", "Cruce Calasanz. Ctra. A-2215 - Cruce Calasanz"),  # T03
    "19eb6348-2cc0-4327-aed0-b0df10dfc7d6": ("Hospital de Barbastro", "Barbastro. Hospital"),  # T03
    "d80501bf-106e-47db-ba6b-0a7a33b04ab0": ("IES Hermanos Argensola", "Barbastro. IES Hermanos Argensola"),  # T03
    "fc28763f-327a-413c-9f79-b4a32e00eeb1": ("IES Martínez Vargas", "Barbastro. IES Martínez Vargas"),  # T03
    "66f3c04d-317f-46d1-a277-c1d7974eb525": ("Monzón.  I.E.S. José Mor de Fuentes", "Monzón. I.E.S. José Mor de Fuentes"),  # T03
    "c3705c12-e14b-432b-bbb4-841fa71389e1": ("Monzón.  I.E.S. Salesianos", "Monzón. I.E.S. Salesianos"),  # T03
    "6d94a1f2-4202-45a7-91b7-3d0f73cb733b": ("Peralta de Calasanz. Marquesina Plaza Escuelas Pias.", "Peralta de Calasanz. Marquesina Plaza Escuelas Pías"),  # T03
    "32af02d2-99a7-4157-8211-dae2e1bdb163": ("Purroy de la Solana.  Marquesina  N-230", "Purroy de la Solana. Marquesina N-230"),  # T03
    "14a4e0fd-cca4-4e4a-9aa0-db2a00b10970": ("Radiquero. Marquesina carretera  A-1233", "Radiquero. Marquesina carretera A-1233"),  # T03
    "3c71a272-4bd0-4aea-b0ec-f1bbfb912766": ("San Esteban de Litera.   Marquesina C/ Molino 43", "San Esteban de Litera. Marquesina C/ Molino 43"),  # T03
    "8d51ef18-a4ef-4d0b-b996-63753db96c12": ("Tamarite de Litera.  IES", "Tamarite de Litera. IES"),  # T03
    "4335066e-f9a9-4cad-b537-1dd82f04457d": ("Tamarite de Litera.  Marquesina  Avenida San Vicente de Paul", "Tamarite de Litera. Marquesina Avenida San Vicente de Paúl"),  # T03
    "c2c40312-ff7b-4608-80c0-153aba2cbd82": ("Alcubierre.  Marquesina Plaza Mayor nº 21", "Alcubierre. Marquesina Plaza Mayor nº 21"),  # T04
    "b27c7f72-a598-4d79-a308-52beef7a3f3d": ("Almuniente. Marquesina Ctra. Sangarren a Grañén.", "Almuniente. Marquesina Ctra. Sangarrén a Grañén"),  # T04
    "d39a392b-caeb-4a63-a933-cda9ee821ecd": ("Farlete. Marquesina Avenida de Los Caidos 12", "Farlete. Marquesina Avenida de los Caídos 12"),  # T04
    "2b0054a4-a544-41bf-b47a-e3425bed92df": ("Grañén. Marquesina  Ramón y Cajal nº 5", "Grañén. Marquesina Ramón y Cajal nº 5"),  # T04
    "3dfaac40-0750-4c4f-ac1a-6eb19452fe9f": ("Hospital San Jorge y Colegio Alcoraz", "Huesca. Hospital San Jorge y Colegio Alcoraz"),  # T04
    "f834e0e6-2822-4f4c-b58a-223ba1af3c32": ("Hospital San Jorge y Colegio Alcoraz", "Huesca. Hospital San Jorge y Colegio Alcoraz"),  # T04
    "93c0b44f-b67d-4bfe-a8e1-b98e93454672": ("Sangarrén. Marquesina C/ Buenos aires", "Sangarrén. Marquesina C/ Buenos Aires"),  # T04
    "870bbe81-0cd1-43e2-bb25-574ae29fde6c": ("Zaragoza.  Estación Intermodal", "Zaragoza. Estación Intermodal"),  # T04
    "8ddaeb32-d3d4-4d85-85b9-b553093d0507": ("Zaragoza.  Estación Intermodal", "Zaragoza. Estación Intermodal"),  # T05
    "c1b2fb25-531c-4bdd-8773-b3c0ddbed193": ("Castejón de Monegros.", "Castejón de Monegros"),  # T05, integración 2026-12-13
    "bab3d1a0-c8ed-464c-a944-377fb3deab61": ("Caspe. Poligono Los Arcos", "Caspe. Polígono Los Arcos"),  # T06
    "a35de985-fb2d-4399-b9b5-c4e889f1c10e": ("Gelsa Plaza", "Gelsa. Plaza"),  # T06
    "c474a9aa-b3c4-4294-959c-918929ecc2b1": ("La Zaida Marquesina", "La Zaida. Marquesina"),  # T06
    "8361c3ef-8696-4092-b8c3-fa5d8477d763": ("Muniesa.  Marquesina C/Los Muros 35", "Muniesa. Marquesina C/Los Muros 35"),  # T06
    "055b4f74-7f5e-432d-a96e-e0028c5fed46": ("Vinaceite . Plaza", "Vinaceite. Plaza"),  # T06
    "61b93163-92e4-4a72-a9cb-3f724fa69085": ("Zaragoza.  Estación Intermodal", "Zaragoza. Estación Intermodal"),  # T06
    "321af1c6-cd43-4f03-96d0-675c75666304": ("Zaragoza.  Estación Intermodal", "Zaragoza. Estación Intermodal"),  # T06
    "65dc8c55-79db-42d6-b8b6-8b4c4def8415": ("Muniesa.  Marquesina C/Los Muros 35", "Muniesa. Marquesina C/Los Muros 35"),  # T07
    "697e79b9-93fb-4b12-9249-9443efde6659": ("Utrillas. C/ San Vicente de Paul", "Utrillas. C/ San Vicente de Paúl"),  # T07
    "edc053ba-4f2c-497a-8d1a-f681bd185c14": ("Teruel. Estacion de tren", "Teruel. Estación de tren"),  # T08
    "402b1943-21c5-47b8-b82c-58e6412a9264": ("Albarracín IES", "Albarracín. IES"),  # T10
    "34c7af75-3058-437d-91ab-2e74c620b25a": ("Bronchales.  Marquesina", "Bronchales. Marquesina"),  # T10
    "aded52ce-3b46-4ee3-9fb0-dea7025d0d05": ("Gea de Albarracín. Parada bus C/ Gonzalez Palencia 27", "Gea de Albarracín. Parada bus C/ González Palencia 27"),  # T10
    "ea851b78-4458-416e-8d49-253685bac37f": ("Tramacastilla . Plaza del lavadero", "Tramacastilla. Plaza del lavadero"),  # T10
    "09d262c0-f93e-43b6-9acf-332d816199b2": ("Bello.  Marquesina  Plaza Mayor", "Bello. Marquesina Plaza Mayor"),  # T11
    "592604ec-2ada-434f-91a5-4146e7acf7de": ("Blancas.  Marquesina", "Blancas. Marquesina"),  # T11
    "bb448d7e-a51f-4e6e-8018-da34b18327b7": ("Botorrita.  Marquesina C/ Zaragoza S/N", "Botorrita. Marquesina C/ Zaragoza S/N"),  # T11
    "5e381bd6-15de-411a-aadc-cd71f49fdeb7": ("Burbáguena. Marquesina DGA  C/ García Esteban 26.", "Burbáguena. Marquesina DGA C/ García Esteban 26"),  # T11
    "ab04c442-5fe9-4736-9cf0-ebd59cbbfeb9": ("Cella.  Marquesina  N-234", "Cella. Marquesina N-234"),  # T11
    "d4338dfa-69ba-44c4-892f-1b01cfe4b000": ("Longares.  Marquesina Carretera de valencia Nº 7", "Longares. Marquesina Carretera de Valencia Nº 7"),  # T11
    "d0ec58d0-5571-4b20-825c-8c8d906cc12d": ("Luco de Jiloca.  Marquesina C/ Real 16", "Luco de Jiloca. Marquesina C/ Real 16"),  # T11
    "65441a82-9bcd-442c-bf24-0923572747d9": ("Monreal del Campo Centro de salud (N-211)", "Monreal del Campo. Centro de salud (N-211)"),  # T11
    "366f4acf-d557-4920-bdf5-d336636c19fb": ("Monreal del Campo.  Marquesina. Avda de Madrid, Nº 37", "Monreal del Campo. Marquesina. Avda de Madrid, Nº 37"),  # T11
    "3f57a8ed-44af-4fd0-a1c7-224e2ee7eabf": ("Odón.  Marquesina Plaza iglesia", "Odón. Marquesina Plaza Iglesia"),  # T11
    "fbc8e971-61ed-48b7-a84b-6afdca9a4b09": ("Ojos Negros.  Marquesina Plaza escultor Kpis", "Ojos Negros. Marquesina Plaza Escultor Kpis"),  # T11
    "255ffa3e-72c5-40c9-9579-1b66cad7edbc": ("Paniza.  Marquesina. Cooperativa vinicola N-330", "Paniza. Marquesina. Cooperativa vinícola N-330"),  # T11
    "e0360ae5-7387-4498-baa2-b566fb3594f6": ("San Martín del Río. Marquesina  N-234", "San Martín del Río. Marquesina N-234"),  # T11
    "9bf3376a-183f-48e2-990c-b133370cbf86": ("Santa Eulalia (Centro salud)", "Santa Eulalia. Centro salud"),  # T11
    "ae90fccf-9887-475b-96e7-8836ba4e07fc": ("Sierra Menera.  Marquesina", "Sierra Menera. Marquesina"),  # T11
    "49a64c3d-f37d-40c1-8896-bf502c209b0e": ("Singra.  Marquesina", "Singra. Marquesina"),  # T11
    "e2a26671-f560-4e93-bdfc-b1bbec0e28b0": ("Torralba de los Sisones.  Marquesina  Con de bello S/N", "Torralba de los Sisones. Marquesina Con de bello S/N"),  # T11
    "cbfd9720-7738-4fb9-aff1-516f78588bab": ("Torrecilla del rebollar. Carretera Nº 1", "Torrecilla del Rebollar. Carretera Nº 1"),  # T11
    "293b048e-d281-4a71-8bfc-a7ab8049a2de": ("Torremocha de Jiloca.  Marquesina  Carretera N-234", "Torremocha de Jiloca. Marquesina Carretera N-234"),  # T11
    "36af5b99-f70c-430f-98de-cb61483d8038": ("Val de san Martín. Carretera A-211 P.k. 9+401", "Val de San Martín. Carretera A-211 P.k. 9+401"),  # T11
    "89c656f2-c109-4550-abff-ea7b72a7e83e": ("Villafranca del Campo.  Marquesina. Avda. La Virgen 1", "Villafranca del Campo. Marquesina. Avda. La Virgen 1"),  # T11
    "646e36a1-427a-4612-be25-f272d8f3dc48": ("Villar del Salz.  Marquesina", "Villar del Salz. Marquesina"),  # T11
    "43d6e3a6-b89d-4776-8e50-546d013041d9": ("Zaragoza Vía Ibérica (Hospital Militar)", "Zaragoza. Vía Ibérica (Hospital Militar)"),  # T11
    "556d02af-04bf-4d14-8ed9-031f2f45cf38": ("Zaragoza.  Estación Intermodal", "Zaragoza. Estación Intermodal"),  # T11
    "c14e5c9f-4afa-4072-9ce3-84140df2c9c8": ("Aguarón. Ctra_esquina Marin Bosqued", "Aguarón. Ctra. esquina Marin Bosqued"),  # T11/T13
    "4ef7cfc8-1b8d-4eba-a109-165e7a581946": ("Botorrita.  Marquesina C/ Zaragoza S/N", "Botorrita. Marquesina C/ Zaragoza S/N"),  # T12
    "d1ee03fb-0cd4-4a30-aaa2-e74eceb6f70c": ("Mediana de Aragon. Calle Mayor", "Mediana de Aragón. Calle Mayor"),  # T12
    "a2beda4c-a111-48f0-840c-527a9ca63f4f": ("Muniesa.  Marquesina C/Los Muros 35", "Muniesa. Marquesina C/Los Muros 35"),  # T12
    "36d884ce-3db7-449a-993f-a692a5f77e87": ("Utrillas. C/ San Vicente de Paul", "Utrillas. C/ San Vicente de Paúl"),  # T12
    "33c439d3-2da6-4575-b5b1-4a9df9e36d8c": ("Zaragoza.  Estación Intermodal", "Zaragoza. Estación Intermodal"),  # T12
    "299433fa-77ca-4396-b354-190c54442375": ("Zaragoza.  Estación Intermodal", "Zaragoza. Estación Intermodal"),  # T12
    "a053b47a-6f69-474d-ad7c-cc02b838c788": ("Alagón. Marquesina Esq. C/ Mayor  con C/ Fernando el Católico.", "Alagón. Marquesina Esq. C/ Mayor con C/ Fernando el Católico"),  # T13
    "b1a0b6c8-491b-4a18-856a-c704188f4550": ("Ariza. Marquesina  C/ del Pilar", "Ariza. Marquesina C/ del Pilar"),  # T13
    "8225f89b-4847-4e5c-b02d-08f06e5800a3": ("Arándiga.  C/ del Arrabal", "Arándiga. C/ del Arrabal"),  # T13
    "76c87d2f-118d-4850-8bc6-12499f2c4c45": ("Campillo de Aragón . Plaza", "Campillo de Aragón. Plaza"),  # T13
    "8afb7971-66a9-4840-8517-ad9422b5b081": ("Contamina.   Marquesina Diputación C/ Real", "Contamina. Marquesina Diputación C/ Real"),  # T13
    "a8dad8c8-94dd-414a-8c19-eb66737ec91e": ("Illueca.  Marquesina Avenida Diagonal 1L", "Illueca. Marquesina Avenida Diagonal 1L"),  # T13
    "e01dfe70-e84b-4e5b-baec-88eb161461b1": ("Jaraba . Marquesina C/ San Vicente", "Jaraba. Marquesina C/ San Vicente"),  # T13
    "e7855852-f39f-46fb-891e-982b0a89aba6": ("Maluenda. Marquesina Avenida Jose Antonio Nº 110", "Maluenda. Marquesina Avenida José Antonio Nº 110"),  # T13
    "b23f9658-44fb-4519-99ff-1e9d3ec73ac5": ("Nigüella. A-2302 P.K.59", "Nigüella. A-2302 P.K. 59"),  # T13
    "0b291231-f435-4bf6-8cf5-1ba10cab0e78": ("Zaragoza.  Estación Intermodal", "Zaragoza. Estación Intermodal"),  # T13
    "530c250e-cfbd-49a9-a2f9-4b631527cdbb": ("Alagón. Marquesina Esq. C/ Mayor  con C/ Fernando el Católico.", "Alagón. Marquesina Esq. C/ Mayor con C/ Fernando el Católico"),  # T14
    "34cd3303-f1f0-4161-aa3a-96a6ad838e35": ("Cabañas de Ebro. Marquesina C/ Joaquín Costa S/N  esquina C/ Diputación", "Cabañas de Ebro. Marquesina C/ Joaquín Costa S/N esquina C/ Diputación"),  # T14
    "d77b8064-8c4a-4ec8-8770-24953308cec6": ("Gallur - Colonia San Antonio", "Gallur. Colonia San Antonio"),  # T14
    "ec38688e-1814-4323-a1d9-1063e734143e": ("Tarazona Avenida de Ciudad de Teruel", "Tarazona. Avenida de Ciudad de Teruel"),  # T14
    "a8eb32fe-9a1f-4e51-8662-e96f944853bd": ("Zaragoza.  Estación Intermodal", "Zaragoza. Estación Intermodal"),  # T14
    "c7535fb1-a0e5-49ee-82d0-60197036212c": ("Alagón. Marquesina Esq. C/ Mayor  con C/ Fernando el Católico.", "Alagón. Marquesina Esq. C/ Mayor con C/ Fernando el Católico"),  # T15
    "490c9bd0-82d3-4564-a8b5-2569dd522101": ("Biota-Barrio Venta", "Biota. Barrio Venta"),  # T15
    "8105646d-b4a9-4045-8c53-1db54893bc73": ("Ejea de los Caballeros. IES Reyes católicos", "Ejea de los Caballeros. IES Reyes Católicos"),  # T15
    "0da9bc7f-ef50-4833-9dfd-429b3c6f0a8b": ("Pradilla de Ebro. Marquesina C/ San Sebastian", "Pradilla de Ebro. Marquesina C/ San Sebastián"),  # T15
    "a99c1269-cc80-483a-a149-ef7a9ba76eed": ("Tauste - Parque La Rosaleda", "Tauste. Parque La Rosaleda"),  # T15
    "14be5346-4b64-4fb2-855a-f0c144a55dba": ("Undues-Pintano. Marquesina", "Undués-Pintano. Marquesina"),  # T15
    "d319c8cc-f5d5-4247-9642-7e9b01ddc6f5": ("Zaragoza.  Estación Intermodal", "Zaragoza. Estación Intermodal"),  # T15
    "42456162-021d-4ef1-b4fb-78df6b874fd3": ("Zaragoza. Via Universitas, 4  / H.Clinico (vuelta)", "Zaragoza. Vía Universitas, 4 / H. Clínico (vuelta)"),  # T15
    # Pasada visual + Sariñena (2026-12-13): punto final, Pza.,
    # localidad (Miraflores, Estación (La)), Sariñena y sentido Zuera.
    "8f1ab662-b29f-45b5-9406-58eb9d2894c4": ("Abay.", "Abay"),  # T01
    "78f0bf6f-5090-4363-9856-77f0e0f0ae32": ("Villalangua.", "Villalangua"),  # T01
    "e7276709-bc5f-472d-bb41-96c9ff5e5592": ("Esposa.", "Esposa"),  # T01
    "4445ad00-4b2f-4dac-ac96-ee37ceee58b6": ("Murillo de Gállego.", "Murillo de Gállego"),  # T01
    "027ec3c6-9906-44d7-9ee2-0bdcd3266e4f": ("Salinas de Jaca.", "Salinas de Jaca"),  # T01
    "79e57ed6-2333-48fe-8491-fb18b64a0c37": ("Huesca. I.E.S. Pirámide.", "Huesca. I.E.S. Pirámide"),  # T01
    "c389336f-1af1-455f-91ba-025f98f02c96": ("Aísa.", "Aísa"),  # T01
    "314a2708-e0d4-4cb9-b51a-5686a775a1b0": ("Alcalá de Gurrea. Marquesina Avda. San Jorge nº 2.", "Alcalá de Gurrea. Marquesina Avda. San Jorge nº 2"),  # T01
    "d7f6aa60-c895-432f-b7fa-0af08e502c47": ("Jaca. Estación de autobuses.", "Jaca. Estación de autobuses"),  # T01
    "1a67b7b3-987c-49ce-81c9-a9a9fac099ad": ("Aragüés del Puerto. Plaza del Consistorio.", "Aragüés del Puerto. Plaza del Consistorio"),  # T01
    "bc267fc9-2d60-438c-9fd1-d815b65ee927": ("Mediano.", "Mediano"),  # T02
    "e97e667e-0fcf-422a-b736-3471bc899cf8": ("Benasque.", "Benasque"),  # T02
    "c5cb3c79-e34c-4b7d-9ab0-11d5fa8f298a": ("Puente de Montañana.", "Puente de Montañana"),  # T02
    "a0bcccb0-1afe-403d-ae63-6987ae3c9465": ("Morillo de Liena. Marquesina.", "Morillo de Liena. Marquesina"),  # T02
    "9132461e-3a8d-4aba-b23a-da2e24b18743": ("Ibieca.", "Ibieca"),  # T03
    "5ad161f6-5f4f-4678-8fb6-805554fe97d5": ("Argavieso. C/ Callizo.", "Argavieso. C/ Callizo"),  # T03
    "154bf5ef-6068-4087-87cd-aca0a1930117": ("Loporzano.", "Loporzano"),  # T03
    "bc473503-4ebb-41b9-9261-6388854979e7": ("Salas Altas.", "Salas Altas"),  # T03
    "d1145f8c-d957-4440-992b-375caf485ca8": ("Ola.", "Ola"),  # T03
    "0a9e982e-3d75-4281-b57f-c081ba184b3f": ("Sipán.", "Sipán"),  # T03
    "85edb810-c32c-434b-b854-bb3e071f39e0": ("Bespén.", "Bespén"),  # T03
    "4432493c-34d6-4905-a92b-28c3df3c5298": ("Arbaniés.", "Arbaniés"),  # T03
    "6bd67e06-4355-4869-80c5-bf836b3b1f25": ("Aguas.", "Aguas"),  # T03
    "7cb06c42-a787-4b31-8ab4-274f012f4ea0": ("Lascellas.", "Lascellas"),  # T03
    "a2d47edb-cb01-40bd-ad96-70e24f75d81c": ("Naval.", "Naval"),  # T03
    "0c890488-34e1-49f7-b585-e879234bcb1a": ("Salinas de Hoz.", "Salinas de Hoz"),  # T03
    "d60e8871-cca1-4891-b1e8-47f35069f4f8": ("Binéfar. Estación de Autobuses.", "Binéfar. Estación de Autobuses"),  # T03
    "b1a9d6ff-07f0-4ed6-89fb-cfd977449a15": ("Morrano.", "Morrano"),  # T03
    "83e16e98-2b9d-47f1-a66f-7039327b33f4": ("Sena.", "Sena"),  # T04
    "ef04c662-5164-4c55-b2fc-ae4a9c714c8b": ("Alberuela del Tubo. Marquesina. C/ Sodeto.", "Alberuela del Tubo. Marquesina. C/ Sodeto"),  # T04
    "e1384158-9752-473e-8ad2-7950aea5db71": ("Mazaleón.", "Mazaleón"),  # T06
    "20aa76d7-768f-45d5-befd-964223e6ffac": ("Arens de Lledó.", "Arens de Lledó"),  # T06
    "1aadc532-47b6-4066-972a-4b505bab46f8": ("Jatiel. Marquesina entrada Pueblo.", "Jatiel. Marquesina entrada Pueblo"),  # T06
    "3c49feaa-164a-4b99-a43f-531841c5d24b": ("Cretas. Ctra. Valderrobres, Nº6.", "Cretas. Ctra. Valderrobres, Nº6"),  # T06
    "e278d9b2-0b01-4577-a6e7-e2b208c7dcd9": ("Lledó.", "Lledó"),  # T06
    "72a53a9d-a2a5-418c-b750-ccf4601c956f": ("Mequinenza.", "Mequinenza"),  # T06
    "cb2b7d8b-0f81-4185-9270-00fab4471087": ("Calanda. Parada bus.", "Calanda. Parada bus"),  # T06
    "31eab762-953a-4ce7-806a-03eca317a782": ("Alcorisa.", "Alcorisa"),  # T07
    "4d7b9377-e0f7-42c4-b1a4-59e803fccf58": ("Alloza.", "Alloza"),  # T07
    "f40e26f5-b28c-4e7f-814a-1d8fac7c8495": ("Barriada Obrera del Sur.", "Barriada Obrera del Sur"),  # T07
    "4829db32-bffe-46ec-8979-b4f3eb0d763e": ("Josa.", "Josa"),  # T07
    "bf3c1ac4-f358-46af-82fb-ad0913de202c": ("Maicas.", "Maicas"),  # T07
    "6b7ba8e2-c941-49e6-ad99-21afe4ac511e": ("Segura de los Baños.", "Segura de los Baños"),  # T07
    "43cccc94-5801-41d2-8cdd-ff11254c7a57": ("Palomar de Arroyos.", "Palomar de Arroyos"),  # T07
    "96081379-62eb-4ed8-bf16-0c1930ef4a41": ("Galve.", "Galve"),  # T07
    "fae92b75-0412-491e-bb2c-6db42f83e2d7": ("Alcaine.", "Alcaine"),  # T07
    "c4a8d8db-b856-4b3a-a532-5cdf8eb89ff0": ("Obón.", "Obón"),  # T07
    "6da9f93d-9452-4c6f-9a90-bae23105d4d7": ("Calanda. Parada bus.", "Calanda. Parada bus"),  # T07
    "c10c6c55-b737-49d5-8fd4-6b673e18ed98": ("Mezquita de Jarque.", "Mezquita de Jarque"),  # T07
    "959a5bde-355c-4e61-95de-de47123eaa14": ("Castel de Cabra. Cruce de entrada al pueblo.", "Castel de Cabra. Cruce de entrada al pueblo"),  # T07
    "61467e14-73cf-4e05-9d4a-4108f6bc80c0": ("Alfambra. Cruce de entrada al pueblo.", "Alfambra. Cruce de entrada al pueblo"),  # T07
    "3b23c0e5-4ecf-403a-8fba-35152a55db72": ("Escucha.", "Escucha"),  # T07
    "8a7cb734-47fe-420a-86ae-fa1f8deaacc4": ("Tortajada.", "Tortajada"),  # T07
    "a7a920a7-8aea-42b3-9020-5550ea696203": ("El Pobo.", "El Pobo"),  # T08
    "12f6bb83-3662-4657-acf8-47842a5daa4e": ("Monteagudo del Castillo.", "Monteagudo del Castillo"),  # T08
    "fcf1ccb0-a494-47ba-9af5-40e77ddc511a": ("Calanda. Parada bus.", "Calanda. Parada bus"),  # T08
    "91b20f7c-3b08-4ac4-8b21-9d8b06ab6b06": ("Jorcas.", "Jorcas"),  # T08
    "ebd63fdb-c5c5-4b28-acb8-c3aa778a083d": ("Romanos.", "Romanos"),  # T11
    "02fa602c-d99c-4396-acbf-a2e4b325e9dd": ("Badules.", "Badules"),  # T11
    "483e6f2e-2ea5-40df-8b4f-dcaaab1df6bc": ("Used.", "Used"),  # T11
    "b42fa489-754c-450d-8640-ec4845b0ed69": ("Calamocha. Estación de autobuses.", "Calamocha. Estación de autobuses"),  # T11
    "368fd6dc-ffc7-496a-83c0-fd433e401460": ("Olalla. Parada bus.", "Olalla. Parada bus"),  # T11
    "39683116-d875-4c96-8a85-f565ce582559": ("Torralbilla.", "Torralbilla"),  # T11
    "9012d8d4-593d-4914-a2d8-ecad02459af7": ("Villadoz.", "Villadoz"),  # T11
    "2bace3cc-8b7a-4b1e-ab79-3bf10a4cd261": ("Langa del Castillo.", "Langa del Castillo"),  # T11
    "01d01e50-25d0-4432-9aa9-c001edf2f19c": ("Lechón.", "Lechón"),  # T11
    "e31dc282-6bf6-42ea-a259-1ae39bd9eae9": ("Balconchán.", "Balconchán"),  # T11
    "7c6b8544-c084-41c8-8300-ab4644ffd924": ("Anento.", "Anento"),  # T11
    "cbea5bec-7d5b-4393-b142-119314ae890b": ("Valdehorna.", "Valdehorna"),  # T11
    "014d94eb-60f7-46d1-a573-0ecc1f69f28a": ("Daroca.", "Daroca"),  # T11
    "1e503471-e2b3-4d32-8262-ba2b5ece3549": ("Aguilón. Calle Barranco.", "Aguilón. Calle Barranco"),  # T11
    "0e63adc9-8cf0-441b-b77d-fdaa81227c61": ("Berrueco.", "Berrueco"),  # T11
    "dbee01d6-512d-4dcd-9a95-2b53dc1c73e1": ("Orcajo.", "Orcajo"),  # T11
    "fa92ccee-a694-420e-8c52-a5f8850af8b5": ("Nogueras.", "Nogueras"),  # T11
    "40a7a133-79c7-4374-9e6a-334b20e2818f": ("Mainar.", "Mainar"),  # T11
    "6bf5dd40-0158-4291-aef7-0c53bf0f8561": ("Purroy.", "Purroy"),  # T13
    "62e0cf2d-f8c6-4b6d-b209-16881e86a070": ("Cubel.", "Cubel"),  # T13
    "1b1ef1d0-9513-4c10-889a-6b137a18aba5": ("Atea.", "Atea"),  # T13
    "61f142c2-edef-443f-b82b-a90a8530c1d8": ("Monterde.", "Monterde"),  # T13
    "585f2b30-80b6-448a-9309-431379c5b706": ("Abanto.", "Abanto"),  # T13
    "74bd0907-4c82-413f-a9f6-af762ae0b81b": ("Torrijo de la Cañada. Marquesina carretera.", "Torrijo de la Cañada. Marquesina carretera"),  # T13
    "98082ee1-0991-4ace-9cb3-45c2e92c420d": ("Alarba.", "Alarba"),  # T13
    "85d2f43b-e10f-4f76-b6a0-159b2099603f": ("Castejón de Alarba.", "Castejón de Alarba"),  # T13
    "06fcf772-7581-4a4a-a012-c639db53f935": ("Aniñón. Marquesina Avenida de la Constitución.", "Aniñón. Marquesina Avenida de la Constitución"),  # T13
    "7afd3526-f6f6-4d11-a7eb-c2f58616d86e": ("Belmonte de Gracián.", "Belmonte de Gracián"),  # T13
    "49872899-9401-41b3-a90f-af71bb69ebe9": ("Moros. Marquesina barrio San José.", "Moros. Marquesina barrio San José"),  # T13
    "26b35463-6033-4275-94e1-26773beaa424": ("Embid de Ariza. Plaza Mayor.", "Embid de Ariza. Plaza Mayor"),  # T13
    "55fa72b2-36a8-4815-8110-1a54d88598c5": ("Pomer.", "Pomer"),  # T13
    "44b53eb9-869d-4d77-882b-141c1ac033ce": ("Litago.", "Litago"),  # T14
    "10b478e0-690d-4103-8e51-580041ac3a4a": ("Mallén.", "Mallén"),  # T14
    "06916c57-cc6b-49c3-8e77-007d2a38674c": ("Añón de Moncayo. Plaza de la Cochera.", "Añón de Moncayo. Plaza de la Cochera"),  # T14
    "9bf9e252-b0b9-40f2-9217-e2ddc441073a": ("San Martín de la Virgen Moncayo.", "San Martín de la Virgen Moncayo"),  # T14
    "581a1e19-2bed-4dda-9ede-08aefaf3632a": ("Agón.", "Agón"),  # T14
    "aee4a99e-73f2-441a-95a1-58e0d7767b3b": ("El Buste.", "El Buste"),  # T14
    "5a633dc0-8945-4a44-a6c0-a5eb2ddca51e": ("Ambel. Carretera.", "Ambel. Carretera"),  # T14
    "0420aa39-3969-4508-ae91-3c96889cecc2": ("Trasmoz.", "Trasmoz"),  # T14
    "9b2e589c-47b8-448d-bb0d-5f43c8ce81eb": ("Santa Cruz de Moncayo.", "Santa Cruz de Moncayo"),  # T14
    "1f4147d9-3f95-48b2-bbec-4f70bde2110c": ("Fréscano.", "Fréscano"),  # T14
    "59c3e235-9588-4598-be4b-70ad2ab50558": ("Valareña.", "Valareña"),  # T15
    "a9f61340-9031-4ede-bfd2-ed87a3467c9c": ("El Sabinar.", "El Sabinar"),  # T15
    "515d948f-67a6-4fcd-898a-82a6eb23da85": ("Ejea de los Caballeros. Estación de Autobuses.", "Ejea de los Caballeros. Estación de Autobuses"),  # T15
    "2ddd5b29-895c-45b5-a800-99057dd0d66c": ("El Bayo.", "El Bayo"),  # T15
    "0bce75cd-3bac-498d-bb2c-9c7d2ebcac5d": ("Pinsoro.", "Pinsoro"),  # T15
    "c0909713-f336-43be-9f46-6ca0f293611a": ("Santa Anastasia.", "Santa Anastasia"),  # T15
    "9e0c3aea-b857-498e-8a73-c5c04fcbbbf3": ("Biel. C/ Mayor.", "Biel. C/ Mayor"),  # T15
    "e512c52b-a50c-46e6-9534-ac4abc53db1b": ("Bielsa. Pza. Mayor", "Bielsa. Plaza Mayor"),  # T02
    "6b8d784d-c96e-40da-bd1c-0fa183ee25f9": ("Sariñena", "Sariñena. Ayuntamiento"),  # T03
    "bbcf6935-c364-4fd1-afb1-52218b58f4f6": ("Estación (La)", "La Puebla de Híjar. La Estación"),  # T06
    "a0342bbd-4761-4aed-8c10-028d9506d4f1": ("Miraflores", "Caspe. Miraflores"),  # T06
    "41d2be54-d461-4a81-86fc-50c4e2faa9a2": ("Valjunquera. Pza. inauguración", "Valjunquera. Plaza inauguración"),  # T06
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

# Renombres de paradas NUEVAS solo en la v2 (confirmado por Daniel
# el 2026-12-13): la parada no existe en la v1 (es «corr-*» de
# paradas_nuevas en una concesión solo-v2), así que no hay nombre
# antiguo que revertir ni verificar en la v1; el nombre vive en
# paradas_nuevas.stop_name y se verifica servido en la v2. Es el
# mecanismo para fusionar una parada nueva con la homóloga de otra
# concesión (misma parada física, mismo nombre y coordenadas).
# stop_id -> (nombre anterior en la v2, nombre actual en la v2).
# Misma lista que en scripts/auditar_paridad.py.
RENOMBRES_PARADAS_NUEVAS_SOLO_V2 = {
    # Grande Covián (T15): misma parada física que la «Zaragoza.
    # Av. Cataluña 115 - Grande Covián» de la T04 (coordenadas
    # idénticas, 0 m); se renombra como la de la T04 para que la
    # fusión las trate como una con líneas T04+T15.
    "corr-t15-zaragoza-avd-cataluna-grande-covian": (
        "Zaragoza. Avd. Cataluña (Grande Covian)",
        "Zaragoza. Av. Cataluña 115 - Grande Covián"),
    # Nuevo Hospital (T07): el PDF lo nombra «Nuevo Hospital
    # Teruel» y la localidad salía mal extraída; con la localidad
    # delante como el resto, y coordenadas investigadas el
    # 2026-12-13 (aparcamiento norte del nuevo hospital en El
    # Planizar; ver descripcion de correcciones).
    "corr-t07-nuevo-hospital-teruel": (
        "Nuevo Hospital Teruel", "Teruel. Nuevo Hospital"),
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
        ids_en_comparados = set()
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
                # stop_id presentes en los datasets comparados con
                # la v1 (lookup: claves de stops; map: id de cada
                # parada): todo renombre declarado cuyo stop_id esté
                # aquí debe encontrarse renombrado abajo.
                paradas = datos2.get("stops") or {}
                if isinstance(paradas, dict):
                    for clave, valor in paradas.items():
                        if isinstance(valor, list):
                            ids_en_comparados.update(
                                parada.get("id") for parada in valor
                                if isinstance(parada, dict))
                        else:
                            ids_en_comparados.add(clave)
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
        # Todos los renombres cuyo stop_id vive en un dataset
        # comparado con la v1 están realmente servidos renombrados
        # en la v2, y las coordenadas corregidas de Opel (T13,
        # comparada con la v1) también. Las de Asín de Broto van en
        # el dataset T02, que es solo-v2 y no se compara: se
        # verifican abajo. Los renombres de paradas que solo viven
        # en concesiones solo-v2 (p. ej. Hospital Obispo Polanco
        # T08, Avda. Sagunto T09, Rotonda Maz T15 y los de la
        # auditoría de nombres 2026-12-13 en T02/T03/T04/T06/T07/
        # T08/T10/T11/T15) no aparecen en los datasets comparados:
        # se verifican en correcciones, abajo.
        self.assertEqual(
            renombradas_encontradas,
            set(RENOMBRES_SOLO_V2) & ids_en_comparados)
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
        # Paradas nuevas solo-v2 renombradas para fusionar con la
        # homóloga de otra concesión (Grande Covián T15 = T04,
        # confirmado por Daniel el 2026-12-13): no existen en la
        # v1; el nombre declarado vive en paradas_nuevas y se
        # sirve así en los datasets de su concesión.
        for sid, (_, nombre_nuevo) in \
                RENOMBRES_PARADAS_NUEVAS_SOLO_V2.items():
            parada = next(
                q for q in c2.get("paradas_nuevas") or []
                if q.get("stop_id") == sid)
            self.assertEqual(parada.get("stop_name"), nombre_nuevo)
            codigo = sid.split("-")[1]  # corr-t15-... -> t15
            for tipo in ("map", "lookup"):
                datos = json.loads(gzip.decompress(base64.b64decode(
                    (RAIZ / "data" /
                     f"gtfs_{codigo}_{tipo}.json.gz.b64")
                    .read_text(encoding="utf-8"))))
                paradas = datos.get("stops") or {}
                if tipo == "lookup":
                    self.assertEqual(paradas.get(sid), nombre_nuevo)
                else:
                    self.assertTrue(any(
                        q.get("id") == sid
                        and q.get("name") == nombre_nuevo
                        for lista in paradas.values() for q in lista))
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
        # dir. 0) no está en el GTFS: parada urbana «Estación
        # Intermodal (I)» 75045 de la C2, en José Gil Cávez frente
        # a la puerta de la estación (investigado el 2026-12-13).
        dataset = state.obtener_dataset_gtfs("T04")
        parada = next(
            p for lista in (dataset.get("map") or {}).get("stops", {}).values()
            for p in lista if p.get("id") == "corr-t04-huesca-p-bus")
        self.assertEqual(
            parada["name"], "Huesca. P. Bus / frente estación de autobuses")
        self.assertAlmostEqual(parada["lat"], 42.133684, places=5)
        self.assertAlmostEqual(parada["lon"], -0.409711, places=5)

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

    def test_tiempo_real_preparado_en_las_15(self):
        # Feed único de GMV: las 15 están preparadas y cada entidad
        # se identifica por concesión; hoy el feed solo trae T05,
        # pero otra concesión aparecería sin tocar código.
        self.assertEqual(ds_mod.CONCESIONES_CON_TIEMPO_REAL,
                         frozenset(CONCESIONES))
        self.assertEqual(set(cfg.FUENTES_GTFSRT_POR_CONCESION.keys()),
                         set(CONCESIONES))
        estado = self.client.get("/api/v2/estado").get_json()
        self.assertEqual(estado["tiempo_real_concesiones"],
                         sorted(CONCESIONES))
        self.assertIn("concesiones_en_feed", estado)
        self.assertEqual(sorted(estado["concesiones_revisadas"]),
                         sorted(CONCESIONES))
        catalogo = self.client.get("/api/v2/concesiones").get_json()
        for entrada in catalogo["concesiones"]:
            self.assertTrue(entrada["funciones"]["tiempo_real"])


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
