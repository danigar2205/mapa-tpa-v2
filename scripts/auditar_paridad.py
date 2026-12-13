#!/usr/bin/env python3
"""Auditoria de paridad v1 <-> v2 (fase 6, Mapa TPA).

Compara, expediente por expediente, lo que sirve la app actual (v1,
~/workspace/mapa-tpa, solo lectura) con lo que sirve la app nueva (v2),
para las concesiones reconstruidas desde PDF (T01, T02, T03, T04,
T12, T13, T14) y la
T05 de tiempo real:

1. Ficheros de datos brutos (los 45 datasets + correcciones_gtfs.json).
2. Expediciones canonicas: ruta, sentido, servicio (dias), paradas en
   orden con horas de llegada/salida; servicios y excepciones.
3. Recorridos HTTP servidos (orden de paradas, demanda por sentido,
   telefonos y notas) y catalogo de concesiones (menu).
4. Casos que ya dieron problemas: T13-01 22:00/20:30 (LMXJV), T14-04,
   T01-12 solo-domingo, T13-08 tramo por sentido.
5. Demanda, renombres (Via Hispanidad), rutas eliminadas, menu y RT.

La fusion de la parada T01 de Delicias en el grupo fusionado es una
mejora deliberada de la v2 sobre la v1 (misma parada fisica, mismas
horas): se verifica que sea el UNICO cambio en las paradas del mapa y
se informa aparte, sin contarla como discrepancia. La misma regla vale
para cualquier grupo fusionado de ``correcciones_runtime.json`` (p. ej.
Figueruelas. Casa Beltrán, con un registro en T13 y otro en T14): cada
parada cambiada debe servirse con las coordenadas canonicas del grupo,
mismo nombre y mismas lineas. Lo mismo vale para el orden de los
recorridos de la T05: la v1 los sirve ordenados por el codigo interno
de la parada (sus stop_times no traen stop_sequence) y la v2 en el
orden de la ruta (secuencia real del lookup); se verifica contra el
volcado canonico y se informa aparte, sin contarla como discrepancia.
Y para el resto de lineas (I10): la v1 sirve el orden de la linea
(viaje mas largo) y la v2 el de la proxima expedicion (una variante
que ordena algunas paradas distinto, p. ej. la T13-01 dir. 1 sirve
Maria Agustin 07:00 antes que Intermodal 07:05); se verifica que
ambos ordenes sean el de algun viaje real de ese sentido, con las
mismas paradas y el mismo destino.

La T02, la T03 y la T04 solo existen reconstruidas en la v2
(decisión de Daniel, 2026-12-10 para la T04 y 2026-12-12 para la
T02/T03): la v1 no se tocó. Las comparaciones v1↔v2 las excluyen
(CONCESIONES_SOLO_V2) y sus datos se verifican solo en la v2 con los
casos nombrados (PDF oficial). Además, el árbol local de la v1 está en PR #63, anterior a
la restricción del menú a concesiones revisadas (PR #65): su catálogo
sirve las 15 como disponibles, así que el menú de la v1 no se lee de
su catálogo local (se usa REVISADAS_V1_EN_VIVO, el menú en vivo
verificado 2026-12-10) y el catálogo solo se compara en las
concesiones revisadas compartidas.

Uso::

    python scripts/auditar_paridad.py [--informe AUDIT.md]

Escribe el informe en ``--informe`` (por defecto ``AUDIT.md`` en la
raiz de la v2) y sale con codigo 0 solo si hay 0 discrepancias y todos
los casos nombrados pasan. Solo lectura sobre la v1.
"""

from __future__ import annotations

import argparse
import base64
import gzip
import json
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

# La constante vive en volcar_canonico.py (el volcado la usa para la
# v1); este script se ejecuta desde scripts/, así que la importación
# directa funciona.
from volcar_canonico import REVISADAS_V1_EN_VIVO

V2_ROOT = Path(__file__).resolve().parent.parent
V1_ROOT = Path("/home/hatch/workspace/mapa-tpa")
VENV_PYTHON = Path("/home/hatch/workspace/mapa-tpa-venv/bin/python")
TMP_DIR = Path("/tmp/auditoria-fase6")
CONCESIONES = ("T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15")
# T02, T03 y T04 solo en la v2 (decisión de Daniel, 2026-12-10 y
# 2026-12-12): las comparaciones v1↔v2 las excluyen; sus datos se
# verifican solo en la v2 con los casos nombrados (PDF oficial).
CONCESIONES_SOLO_V2 = ("T02", "T03", "T04", "T06", "T07", "T08", "T09", "T10", "T11", "T15")
# Ficheros de data/ que solo difieren por la T02/T03/T04 (sus
# datasets reconstruidos desde el PDF solo en la v2 + las
# correcciones). Misma lista que en
# tests/test_auditoria.py::FicherosDeDatosTests.
FICHEROS_SOLO_V2 = {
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
ELIMINADAS = {"T13": ("T13-25", "T13-59"),
              "T12": ("T12-04", "T12-21", "T12-22", "T12-52", "T12-54", "T12-55"),
              # T03-11 no está en el PDF oficial T03; la v1 aún la
              # sirve (la T03 reconstruida solo existe en la v2).
              "T03": ("T03-11",),
              # T06-23 y T06-62 no están en el PDF oficial T06.
              "T06": ("T06-23", "T06-62")}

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
# que en tests/test_auditoria.py. Las comparaciones revierten estos
# nombres en el volcado v2 y un caso nombrado verifica que la v2
# los sirve renombrados: es la única diferencia de nombres
# permitida.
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
# Misma lista que en tests/test_auditoria.py. Las comparaciones
# revierten estas coordenadas en el volcado v2 solo si el valor
# servido es exactamente el declarado.
COORDENADAS_SOLO_V2 = {
    # Opel (T13-09): alineada con la Opel de la T14-03, sobre la
    # A-122 en Figueruelas.
    "66a0e392-37d9-480a-928c-fca90cd6f7a5": (
        "Opel", (41.7496951, -1.1691562), (41.7508198, -1.1691193)),
    # Asín de Broto (T02-01): alineada con la de la T01-76, en el
    # pueblo. La T02 es solo-v2 y no se compara con la v1; se
    # declara para las correcciones y el caso nombrado.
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
# Misma lista que en tests/test_auditoria.py.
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

def _revertir_renombres_solo_v2(obj, clave=None):
    """Copia con los nombres renombrados solo en la v2 revertidos a
    su nombre de la v1 y las coordenadas corregidas solo en la v2
    revertidas a las de la v1, para comparar el resto expediente
    por expediente. La reversión es por stop_id, nunca por cadena
    suelta: un nombre nuevo puede ya existir en otra parada que no
    se renombró (p. ej. «Zaragoza. Estación Intermodal» ya era el
    nombre correcto de la parada T01 y solo se corrigió el doble
    espacio en otras concesiones; revertir por cadena estropearía
    la T01). Solo se revierte el campo de nombre (name/stop_name/
    nombre) del registro de la parada declarada (id/stop_id propio
    o clave del diccionario, como en paradas_lookup/paradas_mapa),
    el valor de paradas_lookup[stop_id] y el «destino» de un
    sentido cuyo último parada es la renombrada (el destino servido
    es el nombre completo de esa parada). Las coordenadas solo se
    revierten en el registro de la parada declarada y si el valor
    servido es exactamente el declarado en COORDENADAS_SOLO_V2."""
    if isinstance(obj, dict):
        # Sentido de un recorrido: los tramos a la demanda citan las
        # paradas por nombre (desde/hasta/paradas), sin stop_id; se
        # revierten solo los nombres de las paradas renombradas de
        # este sentido, identificados por su id en «paradas».
        nombres_tramo = {}
        if isinstance(obj.get("paradas"), list) \
                and obj.get("tramos_a_demanda"):
            for parada in obj["paradas"]:
                if isinstance(parada, dict):
                    renombre = RENOMBRES_SOLO_V2.get(
                        parada.get("id") or parada.get("stop_id"))
                    if renombre and parada.get("name") == renombre[1]:
                        nombres_tramo[renombre[1]] = renombre[0]
        copia = {k: _revertir_renombres_solo_v2(v, k)
                 for k, v in obj.items()}
        if nombres_tramo:
            def _revertir_tramo(valor):
                if isinstance(valor, dict):
                    # Los nombres cortos (*_corto/*_cortas) se derivan
                    # quitando localidad/detalle y no cambian con el
                    # renombre (p. ej. «Pomer.» -> «Pomer» sigue
                    # cortando a «Pomer» en v1 y v2): no revertirlos.
                    return {k: (v if k.endswith(("_corto", "_cortas"))
                                else _revertir_tramo(v))
                            for k, v in valor.items()}
                if isinstance(valor, list):
                    return [_revertir_tramo(v) for v in valor]
                if isinstance(valor, str):
                    return nombres_tramo.get(valor, valor)
                return valor
            copia["tramos_a_demanda"] = _revertir_tramo(
                copia.get("tramos_a_demanda"))
        sid = copia.get("id") or copia.get("stop_id") or clave
        renombre = RENOMBRES_SOLO_V2.get(sid) \
            if isinstance(sid, str) else None
        # Una entrada de paradas_mapa con stop_ids se sirve con el
        # nombre canónico de su grupo de fusión runtime, idéntico
        # en v1 y v2 (p. ej. la Intermodal/Delicias ya se servía
        # con un solo espacio en ambas): no se revierte, porque el
        # nombre servido no viene del dataset renombrado.
        if renombre and not copia.get("stop_ids"):
            viejo, nuevo = renombre
            for campo in ("name", "stop_name", "nombre"):
                if copia.get(campo) == nuevo:
                    copia[campo] = viejo
        paradas = copia.get("paradas")
        if isinstance(paradas, list) and paradas \
                and isinstance(paradas[-1], dict):
            ultimo = paradas[-1].get("id") \
                or paradas[-1].get("stop_id")
            renombre = RENOMBRES_SOLO_V2.get(ultimo) \
                if isinstance(ultimo, str) else None
            if renombre and copia.get("destino") == renombre[1]:
                copia["destino"] = renombre[0]
        coordenadas = COORDENADAS_SOLO_V2.get(sid) \
            if isinstance(sid, str) else None
        if coordenadas:
            _, coords_v1, coords_v2 = coordenadas
            if (copia.get("lat"), copia.get("lon")) == coords_v2:
                copia["lat"], copia["lon"] = coords_v1
            if (copia.get("stop_lat"), copia.get("stop_lon")) == \
                    coords_v2:
                copia["stop_lat"], copia["stop_lon"] = coords_v1
        return copia
    if isinstance(obj, list):
        return [_revertir_renombres_solo_v2(v) for v in obj]
    if isinstance(obj, str) and isinstance(clave, str):
        # paradas_lookup: {stop_id: nombre}.
        renombre = RENOMBRES_SOLO_V2.get(clave)
        if renombre and obj == renombre[1]:
            return renombre[0]
    return obj
DELICIAS_T01 = "77159a86-d1bd-4527-9c6b-272795da770b"
DELICIAS_T13 = "0b291231-f435-4bf6-8cf5-1ba10cab0e78"
HISPANIDAD = "e57975a6-1f9f-429c-a6b0-e998dc9608da"
NOMBRE_HISPANIDAD = "Zaragoza. Vía Hispanidad (NII - CEIP Hispanidad)"
COORDS_HISPANIDAD = (41.646449, -0.922940)


# ------------------------------------------------------------------ volcados

def _volcar() -> tuple[dict, dict]:
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    rutas = {}
    for app in ("v1", "v2"):
        salida = TMP_DIR / f"canonico-{app}.json"
        proc = subprocess.run(
            [str(VENV_PYTHON), str(V2_ROOT / "scripts" / "volcar_canonico.py"),
             "--app", app, "--salida", str(salida)],
            capture_output=True, text=True, timeout=600, cwd=str(V2_ROOT))
        if proc.returncode != 0:
            print(proc.stdout)
            print(proc.stderr, file=sys.stderr)
            raise SystemExit(f"El volcado de la {app} fallo (codigo "
                             f"{proc.returncode}).")
        print(proc.stdout.strip())
        rutas[app] = json.loads(salida.read_text(encoding="utf-8"))
    return rutas["v1"], rutas["v2"]


def _decodificar_datos(data_dir: Path) -> dict:
    """Datasets decodificados (map/lookup/timetable) + correcciones."""
    datos: dict[str, object] = {}
    for ruta in sorted(data_dir.glob("gtfs_*.json.gz.b64")):
        datos[ruta.name] = json.loads(
            gzip.decompress(base64.b64decode(ruta.read_text())))
    datos["correcciones_gtfs.json"] = json.loads(
        (data_dir / "correcciones_gtfs.json").read_text(encoding="utf-8"))
    return datos


# ------------------------------------------------------------- dias activos

def _fechas_servicio(datos_concesion: dict, service_id: str) -> set[str]:
    """Fechas en las que un servicio circula (misma regla que
    ``servicio_activo_gtfs`` en la v1: las excepciones mandan sobre el
    calendario; si no, fecha dentro de [start, end] con su dia a 1)."""
    from datetime import timedelta

    servicios = datos_concesion["servicios"]
    servicio = servicios.get(service_id) or {}
    dias = ("monday", "tuesday", "wednesday", "thursday", "friday",
            "saturday", "sunday")
    fechas: set[str] = set()
    inicio = str(servicio.get("start_date") or "")
    fin = str(servicio.get("end_date") or "")
    if len(inicio) == 8 and len(fin) == 8:
        actual = date(int(inicio[:4]), int(inicio[4:6]), int(inicio[6:8]))
        ultimo = date(int(fin[:4]), int(fin[4:6]), int(fin[6:8]))
        while actual <= ultimo:
            if str(servicio.get(dias[actual.weekday()], "0")) == "1":
                fechas.add(actual.strftime("%Y%m%d"))
            actual += timedelta(days=1)
    for sid, fecha, tipo in datos_concesion["excepciones"]:
        if sid == service_id and tipo == "1":
            fechas.add(fecha)
        elif sid == service_id and tipo == "2":
            fechas.discard(fecha)
    return fechas


def _dias_semana(fechas: set[str]) -> set[int]:
    return {date(int(f[:4]), int(f[4:6]), int(f[6:8])).weekday()
            for f in fechas}


# ------------------------------------------------------------------- informe

class Auditoria:
    def __init__(self) -> None:
        self.discrepancias: list[str] = []
        self.fusiones: list[str] = []
        self.casos: list[tuple[str, bool, str]] = []
        self.totales: dict[str, dict] = {}
        self.delicias: list[str] = []
        self.mejoras: list[str] = []

    def fallo(self, texto: str) -> None:
        self.discrepancias.append(texto)

    def caso(self, nombre: str, ok: bool, detalle: str) -> None:
        self.casos.append((nombre, ok, detalle))
        if not ok:
            self.fallo(f"Caso {nombre}: {detalle}")


def _comparar_expediciones(aud: Auditoria, v1: dict, v2: dict) -> None:
    for codigo in CONCESIONES:
        c1, c2 = v1["concesiones"][codigo], v2["concesiones"][codigo]
        if codigo in CONCESIONES_SOLO_V2:
            # Solo en la v2: no se compara con la v1; sus datos
            # se verifican solo en la v2 con los casos nombrados.
            # Los totales se registran desde la v2 para el informe.
            viajes2 = c2["viajes"]
            aud.totales[codigo] = {
                "rutas": len(c2["rutas"]),
                "expediciones": len(viajes2),
                "filas_horario": sum(len(v["paradas"])
                                   for v in viajes2.values()),
                "servicios": len(c2["servicios"]),
                "excepciones": len(c2["excepciones"]),
            }
            continue
        viajes1, viajes2 = c1["viajes"], c2["viajes"]
        filas1 = sum(len(v["paradas"]) for v in viajes1.values())
        filas2 = sum(len(v["paradas"]) for v in viajes2.values())
        aud.totales[codigo] = {
            "rutas": len(c1["rutas"]),
            "expediciones": len(viajes1),
            "filas_horario": filas1,
            "servicios": len(c1["servicios"]),
            "excepciones": len(c1["excepciones"]),
        }
        if c1["rutas"] != c2["rutas"]:
            for nombre in sorted(set(c1["rutas"]) | set(c2["rutas"])):
                if c1["rutas"].get(nombre) != c2["rutas"].get(nombre):
                    aud.fallo(f"{codigo} ruta {nombre}: metadatos distintos "
                              f"v1={c1['rutas'].get(nombre)} "
                              f"v2={c2['rutas'].get(nombre)}")
        if c1["rutas_horario"] != c2["rutas_horario"]:
            aud.fallo(f"{codigo}: rutas del horario distintas "
                      f"(v1 {len(c1['rutas_horario'])}, "
                      f"v2 {len(c2['rutas_horario'])})")
        if c1["servicios"] != c2["servicios"]:
            aud.fallo(f"{codigo}: servicios (dias) distintos: "
                      f"{len(c1['servicios'])} vs {len(c2['servicios'])}")
        if c1["excepciones"] != c2["excepciones"]:
            aud.fallo(f"{codigo}: excepciones de calendario distintas")
        if c1["viajes_lookup"] != c2["viajes_lookup"]:
            aud.fallo(f"{codigo}: indice de viajes (lookup) distinto")
        if c1["paradas_lookup"] != c2["paradas_lookup"]:
            diffs = [sid for sid in
                     set(c1["paradas_lookup"]) | set(c2["paradas_lookup"])
                     if c1["paradas_lookup"].get(sid)
                     != c2["paradas_lookup"].get(sid)]
            aud.fallo(f"{codigo}: nombres de paradas distintos en "
                      f"{len(diffs)} paradas (p. ej. {diffs[:3]})")
        faltan = sorted(set(viajes1) - set(viajes2))
        sobran = sorted(set(viajes2) - set(viajes1))
        distintas = sorted(tid for tid in set(viajes1) & set(viajes2)
                           if viajes1[tid] != viajes2[tid])
        for tid in faltan[:5]:
            aud.fallo(f"{codigo}: expedicion que falta en v2: {tid} "
                      f"({viajes1[tid]['route_id']}, "
                      f"salida {viajes1[tid]['paradas'][0][2] if viajes1[tid]['paradas'] else '?'})")
        if len(faltan) > 5:
            aud.fallo(f"{codigo}: ... y {len(faltan) - 5} expediciones mas "
                      f"que faltan en v2")
        for tid in sobran[:5]:
            aud.fallo(f"{codigo}: expedicion que sobra en v2: {tid}")
        if len(sobran) > 5:
            aud.fallo(f"{codigo}: ... y {len(sobran) - 5} expediciones mas "
                      f"que sobran en v2")
        for tid in distintas[:5]:
            aud.fallo(f"{codigo}: expedicion distinta: {tid} "
                      f"v1={viajes1[tid]} v2={viajes2[tid]}")
        if len(distintas) > 5:
            aud.fallo(f"{codigo}: ... y {len(distintas) - 5} expediciones "
                      f"mas distintas")
        if filas1 != filas2:
            aud.fallo(f"{codigo}: filas de horario distintas "
                      f"({filas1} vs {filas2})")


def _grupos_fusion_runtime() -> dict[str, dict]:
    """Grupos de paradas fusionadas de correcciones_runtime.json.

    Devuelve stop_id -> grupo. Solo se usa para verificar que una
    diferencia en las paradas del mapa es la fusion conocida (ver
    _comparar_paradas_mapa).
    """
    ruta = V2_ROOT / "app" / "data" / "correcciones_runtime.json"
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    grupos: dict[str, dict] = {}
    for grupo in datos.get("grupos_paradas_fusionadas") or []:
        for sid in grupo.get("ids") or []:
            grupos[str(sid)] = grupo
    return grupos


def _comparar_paradas_mapa(aud: Auditoria, v1: dict, v2: dict) -> None:
    """Paradas servidas en el mapa; las fusiones runtime son deliberadas.

    La unica diferencia permitida es la fusion de un grupo de
    ``correcciones_runtime.json``: cada parada cambiada pertenece a un
    grupo y se sirve con sus coordenadas canonicas, mismo nombre y
    mismas lineas (Delicias T01, Figueruelas. Casa Beltran). La fusion
    es por dataset: en cada dataset solo esta presente un miembro del
    grupo, asi que la entrada conserva su id pero pasa a servirse con
    las coordenadas canonicas del grupo y con stop_ids. El planificador
    une ambas paradas con un tramo a pie de 0 m, que se descarta en el
    resumen.
    """
    grupos = _grupos_fusion_runtime()
    for codigo in CONCESIONES:
        if codigo in CONCESIONES_SOLO_V2:
            # Solo en la v2: no se compara con la v1.
            continue
        m1 = v1["concesiones"][codigo]["paradas_mapa"]
        m2 = v2["concesiones"][codigo]["paradas_mapa"]
        if m1 == m2:
            continue
        solo_v1 = {sid for sid in set(m1) - set(m2)}
        solo_v2 = {sid for sid in set(m2) - set(m1)}
        cambiadas = {sid for sid in set(m1) & set(m2)
                     if m1[sid] != m2[sid]}
        fusion_ok = not solo_v1 and not solo_v2 and bool(cambiadas)
        detalle: list[tuple[str, dict]] = []
        if fusion_ok:
            for sid in sorted(cambiadas):
                grupo = grupos.get(sid)
                entrada_v1 = m1[sid]
                entrada_v2 = m2[sid]
                if (grupo is None
                        or entrada_v2.get("lat") != grupo.get("lat")
                        or entrada_v2.get("lon") != grupo.get("lon")
                        or entrada_v2.get("name") != entrada_v1.get("name")
                        or entrada_v2.get("lineas") != entrada_v1.get("lineas")
                        or entrada_v2.get("stop_ids") != [sid]):
                    fusion_ok = False
                    break
                detalle.append((sid, grupo))
        if fusion_ok:
            for sid, grupo in detalle:
                nombre = grupo.get("nombre") or m2[sid].get("name")
                lineas = ", ".join(m2[sid].get("lineas") or [])
                texto = (
                    f"La parada {nombre} ({sid[:8]}…) de {codigo} forma "
                    f"parte del grupo fusionado «{nombre}» y se sirve con "
                    f"sus coordenadas canónicas ({grupo.get('lat')}, "
                    f"{grupo.get('lon')}). Mismo nombre, mismas líneas "
                    f"({lineas}), mismas horas y mismos días: solo cambia "
                    f"la agrupación en el mapa.")
                if sid == DELICIAS_T01:
                    aud.delicias.append(texto)
                else:
                    aud.fusiones.append(texto)
            continue
        aud.fallo(f"{codigo}: paradas del mapa distintas en "
                  f"{len(solo_v1 | solo_v2 | cambiadas)} paradas "
                  f"(p. ej. {sorted(solo_v1 | solo_v2 | cambiadas)[:3]})")


def _recorrido_orden_corregido(aud: Auditoria, v1: dict, v2: dict,
                               codigo: str, linea: str, r1: dict, r2: dict,
                               ) -> bool:
    """True si la diferencia de un recorrido es solo el orden (corrección
    conocida) y se registra como mejora deliberada.

    T05: la v1 sirve los recorridos ordenados por el codigo interno de
    la parada: sus stop_times no traen stop_sequence (todos valen 0) y
    ordenar por (secuencia, stop_id) degenera en orden alfabetico de
    UUID, con el destino mal en ambos sentidos. La v2 los sirve en el
    orden de la ruta (secuencia real del lookup). Se verifica contra el
    volcado canonico (paradas de cada viaje en orden de fichero): el
    recorrido v2 debe respetar el orden de cada viaje de la linea, con
    las mismas paradas y con el destino igual a la ultima parada del
    viaje mas largo de cada sentido; el de v1 debe incumplirlo.

    Resto de lineas (I10): la v1 sirve el orden de la linea (viaje mas
    largo) y la v2 el de la proxima expedicion: una variante puede
    ordenar sus paradas distinto que la linea (p. ej. la T13-01 dir. 1
    sirve Maria Agustin 07:00 antes que Intermodal 07:05; la T12-02
    dir. 1 sirve Codo antes que Belchite). Se verifica que ambos
    ordenes sean el de algun viaje real de ese sentido, con las mismas
    paradas y el mismo destino, y que el de la v2 sea el de una
    variante que la v1 no sigue. Si no es exactamente esa diferencia,
    devuelve False y quien llama la cuenta como discrepancia.
    """
    resto1 = {k: v for k, v in (r1 or {}).items() if k != "sentidos"}
    resto2 = {k: v for k, v in (r2 or {}).items() if k != "sentidos"}
    if resto1 != resto2:
        return False
    concesion = v1["concesiones"][codigo]
    rid = (concesion["rutas"].get(linea) or {}).get("route_id")
    if not rid:
        return False
    viajes = [t for t in concesion["viajes"].values()
              if t.get("route_id") == rid]
    if not viajes:
        return False
    nombres = concesion.get("paradas_lookup") or {}
    por_direccion: dict[int, list[list[str]]] = {}
    for viaje in viajes:
        try:
            direccion = int(viaje.get("direction_id"))
        except (TypeError, ValueError):
            continue
        paradas = [p[1] for p in viaje.get("paradas") or []]
        por_direccion.setdefault(direccion, []).append(paradas)

    def _orden_ok(recorrido) -> bool:
        sentidos = {s.get("direccion"): s
                    for s in (recorrido or {}).get("sentidos") or []}
        if set(sentidos) != set(por_direccion):
            return False
        for direccion, listas in por_direccion.items():
            orden = [p.get("id")
                     for p in sentidos[direccion].get("paradas") or []]
            if set(orden) != set().union(*[set(l) for l in listas]):
                return False
            posicion = {sid: i for i, sid in enumerate(orden)}
            for lista in listas:
                indices = [posicion[sid] for sid in lista
                           if sid in posicion]
                if indices != sorted(indices):
                    return False
            mas_largo = max(listas, key=len)
            if not mas_largo:
                return False
            if sentidos[direccion].get("destino") != nombres.get(
                    mas_largo[-1]):
                return False
        return True

    sentidos2 = {s.get("direccion"): s for s in r2.get("sentidos") or []}
    sentidos1 = {s.get("direccion"): s for s in r1.get("sentidos") or []}
    destinos = ", ".join(
        f"sentido {d}: {s.get('destino')}"
        for d, s in sorted(sentidos2.items()))
    destinos_v1 = ", ".join(
        f"sentido {d}: {s.get('destino')}"
        for d, s in sorted(sentidos1.items()))
    if codigo == "T05":
        if not _orden_ok(r2) or _orden_ok(r1):
            return False
        aud.mejoras.append(
            f"Recorrido {codigo} {linea}: la v1 lo servia ordenado por el "
            f"codigo interno de la parada ({destinos_v1}) y la v2 lo sirve "
            f"en el orden de la ruta ({destinos}). Mismos horarios y dias: "
            f"solo cambia el orden y el destino, verificados contra el "
            f"volcado canonico.")
        return True

    def _consistente(orden, paradas_viaje) -> bool:
        posicion = {sid: i for i, sid in enumerate(orden)}
        indices = [posicion[s] for s in paradas_viaje if s in posicion]
        return indices == sorted(indices)

    hay_diferencia = False
    for direccion in sentidos1:
        if direccion not in sentidos2:
            return False
        paradas1 = sentidos1[direccion].get("paradas") or []
        paradas2 = sentidos2[direccion].get("paradas") or []
        # Dos paradas del PDF mapeadas al mismo stop_id seguidas
        # (Almonacid de la Cuba y su cruce en la T12-51): la v1 las
        # sirve dos veces seguidas y la v2 una sola, que es la
        # parada física del timeline. Mejora deliberada si el resto
        # del recorrido es idéntico.
        dedup1 = [p for i, p in enumerate(paradas1)
                  if i == 0 or p.get("id") != paradas1[i - 1].get("id")]
        if paradas1 != paradas2 and dedup1 == paradas2:
            if (sentidos1[direccion].get("destino")
                    != sentidos2[direccion].get("destino")):
                return False
            hay_diferencia = True
            continue
        orden1 = [p.get("id") for p in paradas1]
        orden2 = [p.get("id") for p in paradas2]
        if (set(orden1) != set(orden2)
                or sentidos1[direccion].get("destino")
                != sentidos2[direccion].get("destino")):
            return False
        if orden1 == orden2:
            continue
        hay_diferencia = True
        listas = por_direccion.get(direccion) or []
        if not listas:
            return False
        mas_largo = max(listas, key=len)
        if not _consistente(orden1, mas_largo):
            return False
        solo_v2 = [lista for lista in listas
                   if _consistente(orden2, lista)
                   and not _consistente(orden1, lista)]
        if not solo_v2:
            return False
    if not hay_diferencia:
        return False
    aud.mejoras.append(
        f"Recorrido {codigo} {linea}: la v1 lo servia en el orden de la "
        f"linea (viaje mas largo; {destinos_v1}) y la v2 en el orden de "
        f"la proxima expedicion ({destinos}), sin repetir seguidas dos "
        f"paradas del PDF mapeadas al mismo stop_id. Mismas paradas, "
        f"mismo destino, mismos horarios y dias: solo cambia el orden "
        f"(el de una variante real de la linea) o el duplicado "
        f"consecutivo, verificado contra el volcado canonico.")
    return True


def _comparar_http_y_menu(aud: Auditoria, v1: dict, v2: dict) -> None:
    if v1["recorridos_http"] != v2["recorridos_http"]:
        for codigo in CONCESIONES:
            if codigo in CONCESIONES_SOLO_V2:
                # Solo en la v2: no se compara con la v1.
                continue
            for linea in sorted(set(v1["recorridos_http"][codigo])
                                | set(v2["recorridos_http"][codigo])):
                r1 = v1["recorridos_http"][codigo].get(linea)
                r2 = v2["recorridos_http"][codigo].get(linea)
                if r1 != r2:
                    if _recorrido_orden_corregido(aud, v1, v2, codigo, linea,
                                               r1, r2):
                        continue
                    aud.fallo(f"Recorrido HTTP {codigo} {linea} distinto "
                              f"v1={r1} v2={r2}")
    if v1["catalogo"] != v2["catalogo"]:
        for codigo in sorted(set(v1["catalogo"]) | set(v2["catalogo"])):
            if codigo in CONCESIONES_SOLO_V2:
                # Solo en la v2: no se compara con la v1.
                continue
            if codigo not in CONCESIONES:
                # El árbol local de la v1 está en PR #63 y sirve las
                # 15 concesiones como disponibles; la v1 en vivo
                # (PR #65, verificado 2026-12-10) las bloquea como
                # la v2, así que su catálogo local no se compara.
                continue
            if v1["catalogo"].get(codigo) != v2["catalogo"].get(codigo):
                # Mejora deliberada (2026-12-13): la v2 está
                # preparada para tiempo real de cualquier concesión
                # del feed único; la v1 sigue solo T05. Solo se
                # permite esa diferencia de estado/tiempo_real.
                c1 = dict(v1["catalogo"].get(codigo) or {})
                c2 = dict(v2["catalogo"].get(codigo) or {})
                f1 = dict(c1.get("funciones") or {})
                f2 = dict(c2.get("funciones") or {})
                rt_deliberado = (
                    f2.get("tiempo_real") is True
                    and c2.get("estado") == (
                        "Paradas · horarios oficiales · tiempo real "
                        "cuando el feed lo publica"))
                f1.pop("tiempo_real", None)
                f2.pop("tiempo_real", None)
                c1.pop("estado", None)
                c2.pop("estado", None)
                c1["funciones"] = f1
                c2["funciones"] = f2
                if not (rt_deliberado and c1 == c2):
                    aud.fallo(f"Catalogo (menu) {codigo} distinto "
                              f"v1={v1['catalogo'].get(codigo)} "
                              f"v2={v2['catalogo'].get(codigo)}")
    revisadas_v2 = set(CONCESIONES)
    if (set(v1["revisadas"]) != set(REVISADAS_V1_EN_VIVO)
            or set(v2["revisadas"]) != revisadas_v2):
        aud.fallo(f"Concesiones revisadas: v1={v1['revisadas']} "
                  f"(esperado {sorted(REVISADAS_V1_EN_VIVO)}) "
                  f"v2={v2['revisadas']} "
                  f"(esperado {sorted(revisadas_v2)})")
    # v1 solo T05; v2 preparada para las 15 (feed único, mejora
    # deliberada pedida por Daniel el 2026-12-13).
    if (v1["tiempo_real"] != ["T05"]
            or v2["tiempo_real"] != sorted(CONCESIONES)):
        aud.fallo(f"Tiempo real: v1={v1['tiempo_real']} "
                  f"v2={v2['tiempo_real']} "
                  f"(esperado v1 ['T05'], v2 las 15)")
    if (v1["fuentes_rt"] != ["T05"]
            or v2["fuentes_rt"] != sorted(CONCESIONES)):
        aud.fallo(f"Fuentes RT: v1={v1['fuentes_rt']} "
                  f"v2={v2['fuentes_rt']} "
                  f"(esperado v1 ['T05'], v2 las 15)")
    if v2.get("estado_tiempo_real") != sorted(CONCESIONES):
        aud.fallo(f"/api/v2/estado tiempo_real_concesiones: "
                  f"{v2.get('estado_tiempo_real')}")
    if (_resumen_correcciones_sin_solo_v2(v1["correcciones"])
            != _resumen_correcciones_sin_solo_v2(v2["correcciones"])):
        aud.fallo("Resumen de correcciones_gtfs.json distinto entre v1 y v2 "
                  "(sin contar la T02/T03/T04, solo en la v2)")
    for codigo, lineas in ELIMINADAS.items():
        for linea in lineas:
            # En las concesiones solo-v2 la v1 aún sirve la ruta
            # eliminada (no se tocó): solo se exige su ausencia en v2.
            if codigo not in CONCESIONES_SOLO_V2:
                if linea in v1["concesiones"][codigo]["rutas"]:
                    aud.fallo(f"Ruta eliminada {linea} presente en v1")
                if v1["eliminadas_http"][codigo][linea] != 404:
                    aud.fallo(f"Recorrido v1 de la eliminada {linea}: HTTP "
                              f"{v1['eliminadas_http'][codigo][linea]} (no 404)")
            if linea in v2["concesiones"][codigo]["rutas"]:
                aud.fallo(f"Ruta eliminada {linea} presente en v2")
            if v2["eliminadas_http"][codigo][linea] != 404:
                aud.fallo(f"Recorrido v2 de la eliminada {linea}: HTTP "
                          f"{v2['eliminadas_http'][codigo][linea]} (no 404)")


def _casos_nombrados(aud: Auditoria, v1: dict, v2: dict) -> None:
    # T13-01 22:00 Zaragoza -> Calatayud y 20:30 Calatayud -> Zaragoza (LMXJV).
    # Cada instancia (un trip_id por servicio/dia-tipo) se une: la union de
    # fechas activas debe ser solo laborables, con el miercoles 2026-12-09
    # y sin el sabado 2026-12-12.
    CALATAYUD_EST = "2e9df172-3660-40db-83fa-a03da770073c"
    for linea, hora, origen, destino in (
            ("T13-01", "22:00:00", DELICIAS_T13, "Calatayud"),
            ("T13-01", "20:30:00", CALATAYUD_EST, "Zaragoza")):
        for etiqueta, datos in (("v1", v1), ("v2", v2)):
            c = datos["concesiones"]["T13"]
            rid = c["rutas"][linea]["route_id"]
            instancias = [t for t in c["viajes"].values()
                          if t["route_id"] == rid and t["paradas"]
                          and t["paradas"][0][2] == hora
                          and t["paradas"][0][1] == origen]
            fechas = set()
            for t in instancias:
                fechas |= _fechas_servicio(c, t["service_id"])
            dias = _dias_semana(fechas)
            ok = (len(instancias) >= 1 and "20261209" in fechas
                  and "20261212" not in fechas and dias <= {0, 1, 2, 3, 4})
            aud.caso(f"{linea} {hora} {destino} LMXJV ({etiqueta})", ok,
                     f"{len(instancias)} instancias; activa miercoles "
                     f"2026-12-09, no sabado 2026-12-12; dias de semana "
                     f"{sorted(dias)} en {len(fechas)} fechas")
    # T14-04: PDF oficial: ida (Tabuenca -> Zaragoza) 7:15 en LXV y S;
    # vuelta (Zaragoza -> Tabuenca) 15:30 LX, 18:30 V y 18:00 S.
    for etiqueta, datos in (("v1", v1), ("v2", v2)):
        c = datos["concesiones"]["T14"]
        rid = c["rutas"]["T14-04"]["route_id"]
        viajes = [t for t in c["viajes"].values() if t["route_id"] == rid]

        def dias_de(hora: str, direccion: str) -> set[int]:
            dias: set[int] = set()
            for t in viajes:
                if (t["direction_id"] == direccion and t["paradas"]
                        and t["paradas"][0][2] == hora):
                    dias |= _dias_semana(_fechas_servicio(c, t["service_id"]))
            return dias

        aud.caso(f"T14-04 ida 7:15 LXV+S ({etiqueta})",
                 dias_de("07:15:00", "0") == {0, 2, 4, 5},
                 f"dias de semana: {sorted(dias_de('07:15:00', '0'))}")
        aud.caso(f"T14-04 vuelta 15:30 LX ({etiqueta})",
                 dias_de("15:30:00", "1") == {0, 2},
                 f"dias de semana: {sorted(dias_de('15:30:00', '1'))}")
        aud.caso(f"T14-04 vuelta 18:30 solo viernes ({etiqueta})",
                 dias_de("18:30:00", "1") == {4},
                 f"dias de semana: {sorted(dias_de('18:30:00', '1'))}")
        aud.caso(f"T14-04 vuelta 18:00 solo sabado ({etiqueta})",
                 dias_de("18:00:00", "1") == {5},
                 f"dias de semana: {sorted(dias_de('18:00:00', '1'))}")
    # T01-12 solo-domingo (D, en el servicio DF del GTFS): la expedicion
    # Jaca -> Tiermas de las 13:30 solo circula domingos y festivos; la
    # de las 08:20, solo sabados.
    for etiqueta, datos in (("v1", v1), ("v2", v2)):
        c = datos["concesiones"]["T01"]
        rid = c["rutas"]["T01-12"]["route_id"]

        def fechas_de(hora: str, direccion: str) -> set[str]:
            fechas: set[str] = set()
            for t in c["viajes"].values():
                if (t["route_id"] == rid and t["direction_id"] == direccion
                        and t["paradas"] and t["paradas"][0][2] == hora):
                    fechas |= _fechas_servicio(c, t["service_id"])
            return fechas

        f1330 = fechas_de("13:30:00", "1")
        f0820 = fechas_de("08:20:00", "1")
        ok = ("20261206" in f1330 and "20261205" not in f1330
              and "20261209" not in f1330)
        aud.caso(f"T01-12 13:30 solo-domingo/festivo ({etiqueta})", ok,
                 f"activa domingo 2026-12-06, no sabado 05 ni miercoles 09; "
                 f"{len(f1330)} fechas (DF: tambien festivos)")
        aud.caso(f"T01-12 08:20 solo sabado ({etiqueta})",
                 _dias_semana(f0820) == {5},
                 f"dias de semana: {sorted(_dias_semana(f0820))}")
    # T13-08 tramo a la demanda por sentido: en ambos sentidos el tramo
    # cubre Tierga-Trasobares-Calcena-Purujosa, pero en distinto extremo
    # (desde Purujosa al principio hacia Calatayud; hacia Purujosa al
    # final desde Calatayud). Desde Calatayud la primera parte no es a la
    # demanda; para ir a Tierga-Purujosa si hay que reservar.
    for etiqueta, datos in (("v1", v1), ("v2", v2)):
        rec = datos["recorridos_http"]["T13"]["T13-08"]
        sentidos = {s["direccion"]: s for s in rec["sentidos"]}
        tramos = {d: s.get("tramos_a_demanda") or []
                  for d, s in sentidos.items()}
        t0 = tramos.get(0) or []
        t1 = tramos.get(1) or []
        cortas0 = {p for t in t0 for p in (t.get("paradas_cortas") or [])}
        cortas1 = {p for t in t1 for p in (t.get("paradas_cortas") or [])}
        ok = (len(t0) == 1 and len(t1) == 1
              and t0[0].get("desde_corto") == "Purujosa"
              and t1[0].get("hasta_corto") == "Purujosa"
              and cortas0 == cortas1
              == {"Tierga", "Trasobares", "Calcena", "Purujosa"})
        aud.caso(f"T13-08 tramo por sentido ({etiqueta})", ok,
                 f"dir 0 (a Calatayud): tramo {t0[0].get('desde_corto') if t0 else '-'}"
                 f"–{t0[0].get('hasta_corto') if t0 else '-'}; dir 1 (a "
                 f"Purujosa): tramo {t1[0].get('desde_corto') if t1 else '-'}"
                 f"–{t1[0].get('hasta_corto') if t1 else '-'}")
    # Via Hispanidad: renombre y coordenadas del PDF.
    for etiqueta, datos in (("v1", v1), ("v2", v2)):
        c = datos["concesiones"]["T13"]
        nombre = c["paradas_lookup"].get(HISPANIDAD)
        parada = c["paradas_mapa"].get(HISPANIDAD) or {}
        coords = (parada.get("lat"), parada.get("lon"))
        ok = (nombre == NOMBRE_HISPANIDAD and coords == COORDS_HISPANIDAD)
        aud.caso(f"Via Hispanidad renombre y coords ({etiqueta})", ok,
                 f"nombre={nombre!r} coords={coords}")
    # Demanda: conteos y telefonos servidos coinciden con correcciones.
    corr = v2["correcciones"]
    for codigo, esperado in (("T01", 28), ("T02", 32), ("T03", 2),
                             ("T04", 3), ("T06", 2), ("T07", 10),
                             ("T08", 6), ("T09", 7), ("T10", 4),
                             ("T11", 6), ("T14", 5), ("T15", 4)):
        n2 = sum(1 for r in v2["concesiones"][codigo]["rutas"].values()
                 if r["a_demanda"])
        if codigo in CONCESIONES_SOLO_V2:
            # Solo en la v2: no hay v1 con la que comparar.
            aud.caso(f"Demanda por linea {codigo}: {esperado} lineas",
                     n2 == esperado, f"v2={n2}")
            continue
        n1 = sum(1 for r in v1["concesiones"][codigo]["rutas"].values()
                 if r["a_demanda"])
        aud.caso(f"Demanda por linea {codigo}: {esperado} lineas",
                 n1 == n2 == esperado, f"v1={n1} v2={n2}")
    pares1 = sum(len(r["a_demanda_paradas"]) for r in
                 v1["concesiones"]["T13"]["rutas"].values())
    pares2 = sum(len(r["a_demanda_paradas"]) for r in
                 v2["concesiones"]["T13"]["rutas"].values())
    lineas1 = sum(1 for r in v1["concesiones"]["T13"]["rutas"].values()
                  if r["a_demanda_paradas"])
    aud.caso("Demanda por parada T13: 21 lineas, 80 pares",
             pares1 == pares2 == 80 and lineas1 == 21,
             f"v1={pares1} pares/{lineas1} lineas, v2={pares2} pares")
    blesa = [n for n, r in v2["concesiones"]["T12"]["rutas"].items()
             if r["a_demanda_paradas"]]
    aud.caso("Demanda por parada T12: solo Blesa (T12-53)",
             blesa == ["T12-53"], f"lineas con paradas a la demanda: {blesa}")
    pares_t04 = sum(len(r["a_demanda_paradas"]) for r in
                    v2["concesiones"]["T04"]["rutas"].values())
    lineas_t04 = sum(1 for r in v2["concesiones"]["T04"]["rutas"].values()
                     if r["a_demanda_paradas"])
    aud.caso("Demanda por parada T04: 8 lineas, 17 pares",
             pares_t04 == 17 and lineas_t04 == 8,
             f"v2={pares_t04} pares/{lineas_t04} lineas")
    # T02/T03 (solo v2): demanda por parada con punto rojo en el PDF.
    for codigo, lineas_esp, pares_esp in (("T02", 8, 16), ("T03", 7, 10)):
        pares = sum(len(r["a_demanda_paradas"]) for r in
                    v2["concesiones"][codigo]["rutas"].values())
        lineas = sum(1 for r in v2["concesiones"][codigo]["rutas"].values()
                     if r["a_demanda_paradas"])
        aud.caso(f"Demanda por parada {codigo}: {lineas_esp} lineas, "
                 f"{pares_esp} pares",
                 pares == pares_esp and lineas == lineas_esp,
                 f"v2={pares} pares/{lineas} lineas")
    telefonos = {"T01": "607.361.730", "T13": "976 21 93 20",
                 "T12": "976 43 43 04", "T14": "976 909 147",
                 "T04": "976 225 723", "T02": "619 35 85 17",
                 "T03": "607.361.730"}
    for codigo, tel in telefonos.items():
        servidos = {r["telefono_reserva"] for r in
                    v2["concesiones"][codigo]["rutas"].values()
                    if r["telefono_reserva"]}
        aud.caso(f"Telefono de demanda {codigo}: {tel}",
                 tel in servidos, f"telefonos servidos: {sorted(servidos)}")
    for linea, nota in (("T12-53",
                         "Reserva hasta las 13:00 h del miércoles anterior"),
                        ("T14-53", "Añón de Moncayo"),
                        ("T14-60", "jueves"),
                        ("T02-51", "reservas@autocaresbergua.com")):
        codigo = linea.split("-")[0]
        texto = (v2["concesiones"][codigo]["rutas"][linea]["nota_reserva"]
                 or v2["recorridos_http"][codigo][linea]["nota_reserva"])
        aud.caso(f"Nota de reserva {linea}", nota.lower() in texto.lower(),
                 f"nota={texto[:80]!r}")
    # T04: variantes lectivas y no lectivas (T04-21 06:50 Uson ->
    # Huesca: lectiva 16 paradas, llega 08:35; no lectiva 14 paradas,
    # llega 08:12), segunda expedicion T04-25 07:25 desde Orillena (no
    # esta en el GTFS original) y la errata del PDF en la T04-25 no
    # lectiva (Vicien 15:36, entre Tabernas 14:27 y Sangarren 14:32;
    # se conserva el valor impreso). Solo se comprueba en la v2: la
    # T04 no existe en la v1.
    for etiqueta, datos in (("v2", v2),):
        c = datos["concesiones"]["T04"]
        rid21 = c["rutas"]["T04-21"]["route_id"]
        variantes_0650 = []
        for viaje in c["viajes"].values():
            if (viaje["route_id"] == rid21
                    and viaje["direction_id"] == "0" and viaje["paradas"]
                    and viaje["paradas"][0][2] == "06:50:00"):
                fechas = _fechas_servicio(c, viaje["service_id"])
                lectivo = bool(fechas) and all(f <= "20261222" for f in fechas)
                variantes_0650.append(
                    (lectivo, len(viaje["paradas"]), viaje["paradas"][-1][2]))
        lec = [v for v in variantes_0650 if v[0]]
        nolec = [v for v in variantes_0650 if not v[0]]
        aud.caso(f"T04-21 06:50 lectiva 16 paradas, 08:35 ({etiqueta})",
                 any(n == 16 and h == "08:35:00" for _, n, h in lec),
                 f"variantes lectivas: {lec}")
        aud.caso(f"T04-21 06:50 no lectiva 14 paradas, 08:12 ({etiqueta})",
                 any(n == 14 and h == "08:12:00" for _, n, h in nolec),
                 f"variantes no lectivas: {nolec}")
        rid25 = c["rutas"]["T04-25"]["route_id"]
        hay_0725 = any(
            viaje["route_id"] == rid25 and viaje["direction_id"] == "0"
            and viaje["paradas"] and viaje["paradas"][0][2] == "07:25:00"
            for viaje in c["viajes"].values())
        aud.caso(f"T04-25 07:25 desde Orillena ({etiqueta})", hay_0725,
                 "segunda expedicion dir. 0 del PDF, ausente en el GTFS")
        vicien = None
        for viaje in c["viajes"].values():
            if (viaje["route_id"] == rid25
                    and viaje["direction_id"] == "1" and viaje["paradas"]
                    and viaje["paradas"][0][2] == "14:15:00"):
                fechas = _fechas_servicio(c, viaje["service_id"])
                if fechas and all(f > "20261222" for f in fechas):
                    for paso in viaje["paradas"]:
                        if c["paradas_lookup"].get(paso[1]) == "Vicién":
                            vicien = paso[2]
        aud.caso(f"T04-25 Vicien 15:36 no lectiva ({etiqueta})",
                 vicien == "15:36:00", f"Vicien: {vicien}")
    # T02/T03 (solo v2, PDF oficiales 2026-05-18 y 2026-11-04):
    # Parzán solo a la demanda en la ida de la T02-22 (roja en la
    # ida, amarilla en la vuelta); la T02-83 no está en el GTFS y se
    # añade entera a la demanda; las columnas «Julio y Agosto» no
    # circulan en invierno (sin sábados en la T02-20 con el GTFS de
    # diciembre); la T03-66 es solo lectiva y la T03-59 solo no
    # lectiva; la T03-11 no está en el PDF y no existe en la v2.
    rec22 = v2["recorridos_http"]["T02"]["T02-22"]
    sentidos22 = {s_["direccion"]: s_ for s_ in rec22["sentidos"]}
    parzan = {}
    for direccion, sentido in sentidos22.items():
        for parada in sentido.get("paradas") or []:
            if parada.get("name") == "Parzán":
                parzan[direccion] = bool(parada.get("a_demanda"))
    aud.caso("T02-22 Parzan a la demanda solo en la ida (v2)",
             parzan.get(0) is True and parzan.get(1) is False,
             f"a_demanda por sentido: {parzan}")
    ruta83 = v2["concesiones"]["T02"]["rutas"].get("T02-83") or {}
    aud.caso("T02-83 nueva desde el PDF, entera a la demanda (v2)",
             bool(ruta83.get("a_demanda"))
             and ruta83.get("telefono_reserva") == "619 35 85 17",
             f"ruta={ruta83.get('long_name')!r} "
             f"a_demanda={ruta83.get('a_demanda')}")
    c02 = v2["concesiones"]["T02"]
    rid20 = c02["rutas"]["T02-20"]["route_id"]
    dias20 = set()
    for viaje in c02["viajes"].values():
        if viaje["route_id"] == rid20:
            dias20 |= _dias_semana(_fechas_servicio(c02, viaje["service_id"]))
    aud.caso("T02-20 sin sabados en invierno (Julio y Agosto) (v2)",
             5 not in dias20 and 6 in dias20,
             f"dias de semana con servicio: {sorted(dias20)}")
    c03 = v2["concesiones"]["T03"]
    for linea, lectiva in (("T03-66", True), ("T03-59", False)):
        rid = c03["rutas"][linea]["route_id"]
        fechas = set()
        for viaje in c03["viajes"].values():
            if viaje["route_id"] == rid:
                fechas |= _fechas_servicio(c03, viaje["service_id"])
        ok = bool(fechas) and all(
            (f <= "20261222") == lectiva for f in fechas)
        aud.caso(f"{linea} solo {'lectiva' if lectiva else 'no lectiva'} (v2)",
                 ok, f"{len(fechas)} fechas, "
                     f"{min(fechas) if fechas else '-'}.."
                     f"{max(fechas) if fechas else '-'}")
    aud.caso("T03-11 eliminada en la v2 (no esta en el PDF)",
             "T03-11" not in c03["rutas"]
             and v2["eliminadas_http"]["T03"]["T03-11"] == 404,
             f"rutas T03 v2: {len(c03['rutas'])}")
    # Menu y tiempo real. El menú de la v1 no se lee de su catálogo
    # local (árbol en PR #63: sirve las 15 como disponibles); se
    # comprueba en «Concesiones revisadas» con el menú en vivo.
    disp2 = sorted(c for c, e in v2["catalogo"].items() if e["disponible"])
    aud.caso("Menu: las 15 concesiones seleccionables",
             disp2 == sorted(CONCESIONES),
             f"v2={disp2}")
    resto = sorted(c for c, e in v2["catalogo"].items() if not e["disponible"])
    aud.caso("Menu: resto bloqueado «En preparación»",
             all(v2["catalogo"][c]["estado"] == "En preparación"
                 for c in resto),
             f"bloqueadas: {resto}")
    aud.caso("Tiempo real: v1 solo T05, v2 cualquier concesión",
             v1["tiempo_real"] == ["T05"]
             and v2["tiempo_real"] == sorted(CONCESIONES)
             and v1["fuentes_rt"] == ["T05"]
             and v2["fuentes_rt"] == sorted(CONCESIONES),
             f"v1={v1['tiempo_real']} v2={v2['tiempo_real']}")
    # Renombres y coordenadas solo en la v2 (2026-12-12): la v2
    # sirve los nombres corregidos declarados (localidad
    # delante, erratas y auditoría de nombres 2026-12-13)
    # y las 2 coordenadas alineadas; la v1, los valores GTFS
    # originales. Es la única diferencia de nombres/coordenadas
    # permitida.
    renombres_ok = []
    for stop_id, (viejo, nuevo) in RENOMBRES_SOLO_V2.items():
        en_v2 = any(
            c["paradas_lookup"].get(stop_id) == nuevo
            for c in v2["concesiones"].values())
        en_v1 = any(
            c["paradas_lookup"].get(stop_id) == viejo
            for c in v1["concesiones"].values())
        renombres_ok.append(en_v2 and en_v1)
    # Paradas nuevas solo-v2 renombradas para fusionar con la
    # homóloga de otra concesión (Grande Covián T15 = T04): no
    # existen en la v1, solo se verifica el nombre servido en v2.
    for stop_id, (_, nuevo) in \
            RENOMBRES_PARADAS_NUEVAS_SOLO_V2.items():
        renombres_ok.append(any(
            c["paradas_lookup"].get(stop_id) == nuevo
            for c in v2["concesiones"].values()))
    coordenadas_ok = []
    for stop_id, (_, coords_v1, coords_v2) in \
            COORDENADAS_SOLO_V2.items():
        en_v2 = any(
            (c["paradas_mapa"].get(stop_id) or {}).get("lat") ==
            coords_v2[0]
            and (c["paradas_mapa"].get(stop_id) or {}).get("lon") ==
            coords_v2[1]
            for c in v2["concesiones"].values())
        en_v1 = any(
            (c["paradas_mapa"].get(stop_id) or {}).get("lat") ==
            coords_v1[0]
            and (c["paradas_mapa"].get(stop_id) or {}).get("lon") ==
            coords_v1[1]
            for c in v1["concesiones"].values())
        coordenadas_ok.append(en_v2 and en_v1)
    aud.caso(f"Renombres y coordenadas solo-v2 "
             f"({len(RENOMBRES_SOLO_V2) + len(RENOMBRES_PARADAS_NUEVAS_SOLO_V2)} nombres, "
             f"{len(COORDENADAS_SOLO_V2)} coordenadas)",
             all(renombres_ok) and all(coordenadas_ok),
             f"{sum(renombres_ok)}/{len(RENOMBRES_SOLO_V2) + len(RENOMBRES_PARADAS_NUEVAS_SOLO_V2)} paradas "
             f"renombradas en v2 y originales en v1; "
             f"{sum(coordenadas_ok)}/{len(COORDENADAS_SOLO_V2)} "
             f"coordenadas corregidas en v2 y originales en v1")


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
    comprueba aparte en ``_correcciones_solo_difieren_en_solo_v2``.
    Misma regla que ``_correcciones_sin_solo_v2`` en
    tests/test_auditoria.py.
    """
    copia = json.loads(json.dumps(datos, ensure_ascii=False))
    for clave in ("fuentes", "telefonos_demanda", "a_demanda",
                  "a_demanda_paradas", "horarios", "notas_reserva",
                  "eliminadas"):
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


def _correcciones_solo_difieren_en_solo_v2(c1, c2):
    """True si dos correcciones_gtfs.json solo difieren por la
    T02/T03/T04: claves de esas concesiones en los diccionarios por
    concesión, paradas nuevas «corr-t02-*»/«corr-t03-*»/«corr-t04-*»,
    y la descripción de la v2 es la de la v1 más texto que solo
    menciona la T02, la T03 o la T04. Misma regla estrecha que el
    test de ficheros (tests/test_auditoria.py::FicherosDeDatosTests).
    """
    desc1, desc2 = c1.get("descripcion", ""), c2.get("descripcion", "")
    resto = desc2[len(desc1):] if desc2.startswith(desc1) else None
    # El texto añadido describe las concesiones solo-v2 y puede
    # citar concesiones compartidas al hablar de duplicadas
    # (p. ej. Alagón T13/T14/T15): debe mencionar todas las
    # solo-v2 y ningún código fuera del catálogo T01-T15.
    mencionados = set(re.findall(r"T\d{2}", resto)) if resto else set()
    if (resto is None or not set(CONCESIONES_SOLO_V2) <= mencionados
            or mencionados - set(CONCESIONES)):
        return False
    d1 = dict(c1)
    d2 = _correcciones_sin_solo_v2(c2)
    d1["descripcion"] = d2["descripcion"] = ""
    return d1 == d2


def _resumen_correcciones_sin_solo_v2(resumen):
    """Resumen de correcciones (ver ``_resumen_correcciones`` en
    volcar_canonico.py) sin nada de la T02/T03/T04 ni de los
    renombres solo-v2: quita las claves de esas concesiones de los
    diccionarios por concesión, las paradas nuevas
    «corr-t02-*»/«corr-t03-*»/«corr-t04-*» y los renombres de
    RENOMBRES_SOLO_V2 y COORDENADAS_SOLO_V2; el nombre corregido
    de una parada nueva declarada en RENOMBRES_SOLO_V2
    (corr-t01-av-ejercito) se revierte al de la v1. El resumen no
    trae «descripcion» ni «fuentes»;
    esas se comprueban en los ficheros brutos.
    """
    copia = json.loads(json.dumps(resumen, ensure_ascii=False))
    for clave in ("horarios", "eliminadas", "a_demanda",
                  "a_demanda_paradas", "telefonos_demanda",
                  "notas_reserva"):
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


def _comparar_datos_brutos(aud: Auditoria) -> dict:
    brutos1 = _decodificar_datos(V1_ROOT / "data")
    brutos2 = _decodificar_datos(V2_ROOT / "data")
    distintos = []
    for nombre in sorted(set(brutos1) | set(brutos2)):
        if brutos1.get(nombre) == brutos2.get(nombre):
            continue
        if nombre == "correcciones_gtfs.json":
            # Las únicas diferencias permitidas son la T02/T03/T04 y
            # los renombres/coordenadas solo-v2.
            if _correcciones_solo_difieren_en_solo_v2(
                    brutos1[nombre], brutos2[nombre]):
                continue
        elif nombre in FICHEROS_SOLO_V2:
            # Datasets propios de la T02/T03/T04, reconstruidos
            # desde el PDF solo en la v2.
            continue
        elif _revertir_renombres_solo_v2(brutos2.get(nombre)) == \
                brutos1.get(nombre):
            # Dataset que difiere solo por los renombres solo-v2.
            continue
        distintos.append(nombre)
    for nombre in distintos:
        aud.fallo(f"Fichero de datos distinto: {nombre}")
    return {"ficheros": len(brutos1), "distintos": distintos}


def _escribir_informe(ruta: Path, aud: Auditoria, brutos: dict,
                      totales_exp: int) -> None:
    lineas = []
    lineas.append("# Auditoría de paridad v1 ↔ v2 — Mapa TPA (fase 6)")
    lineas.append("")
    lineas.append("Comparación expediente por expediente entre la app actual "
                  "(v1, `~/workspace/mapa-tpa`, solo lectura) y la app nueva "
                  "(v2, `~/workspace/mapa-tpa-v2`), con el código de carga y "
                  "los endpoints de cada una. Método: volcado canónico por "
                  "app (`scripts/volcar_canonico.py --app v1|v2`) + "
                  "comparación de ficheros de datos decodificados.")
    lineas.append("")
    lineas.append("## Resultado")
    lineas.append("")
    if not aud.discrepancias:
        lineas.append("**0 discrepancias.** La v2 sirve exactamente los "
                      "mismos horarios, días, paradas, demanda, notas, "
                      "renombres y menú que la v1 en las concesiones "
                      "auditadas.")
        lineas.append("")
        lineas.append("La T02, la T03 y la T04 solo existen "
                      "reconstruidas en la v2 (decisiones 2026-12-10 y "
                      "2026-12-12): no se comparan con la v1 y se "
                      "verifican solo en la v2 con los casos nombrados "
                      "(PDF oficial).")
    else:
        lineas.append(f"**{len(aud.discrepancias)} discrepancias:**")
        for texto in aud.discrepancias:
            lineas.append(f"- {texto}")
    if aud.mejoras:
        lineas.append("")
        lineas.append("Mejoras deliberadas de la v2 sobre la v1 (mismo "
                      "servicio, mejor presentado; no son discrepancias): "
                      "el orden de los recorridos (ver "
                      "«Recorridos con el orden corregido en la v2»).")
    lineas.append("")
    lineas.append("## Totales auditados por concesión")
    lineas.append("")
    lineas.append("| Concesión | Rutas | Expediciones | Filas de horario "
                  "| Servicios | Excepciones |")
    lineas.append("|---|---:|---:|---:|---:|---:|")
    for codigo in CONCESIONES:
        t = aud.totales[codigo]
        lineas.append(f"| {codigo} | {t['rutas']} | {t['expediciones']} | "
                      f"{t['filas_horario']} | {t['servicios']} | "
                      f"{t['excepciones']} |")
    lineas.append(f"| **Total** | **{sum(t['rutas'] for t in aud.totales.values())}** "
                  f"| **{totales_exp}** | "
                  f"**{sum(t['filas_horario'] for t in aud.totales.values())}** "
                  f"| **{sum(t['servicios'] for t in aud.totales.values())}** "
                  f"| **{sum(t['excepciones'] for t in aud.totales.values())}** |")
    lineas.append("")
    lineas.append("Ficheros de datos brutos comparados (decodificados): "
                  f"{brutos['ficheros']} "
                  f"({brutos['distintos'] and 'DISTINTOS: ' + ', '.join(brutos['distintos']) or 'idénticos'}).")
    lineas.append("")
    lineas.append("## Casos que ya dieron problemas")
    lineas.append("")
    for nombre, ok, detalle in aud.casos:
        lineas.append(f"- {'✅' if ok else '❌'} **{nombre}**: {detalle}")
    lineas.append("")
    lineas.append("## Caso Delicias (T01)")
    lineas.append("")
    lineas.append("La parada T01 `77159a86-d1bd-4527-9c6b-272795da770b` y la "
                  "Delicias fusionada de la T13 (`0b291231…`) son la misma "
                  "parada física:")
    lineas.append("")
    lineas.append("- Mismo nombre en el GTFS: «Zaragoza. Estación "
                  "Intermodal».")
    lineas.append("- Mismas coordenadas exactas (41.6597844, -0.911852) que "
                  "dos miembros ya fusionados del grupo (T06 `321af1c6…` y "
                  "T12 `33c439d3…`): distancia 0,0 m al miembro más "
                  "cercano.")
    lineas.append("- A 101 m del punto canónico del grupo (41.659593, "
                  "-0.910664), dentro de su dispersión: el grupo ya "
                  "reúne paradas a hasta 205 m entre sí.")
    lineas.append("- Sirve 10 líneas T01 (T01-01 a T01-07, T01-20, T01-21 "
                  "y T01-29).")
    lineas.append("")
    lineas.append("**Decisión: corregida la fusión en la v2** "
                  "(`app/data/correcciones_runtime.json`, grupo "
                  "`zaragoza-delicias`, ahora 14 ids). Es una mejora "
                  "deliberada sobre la v1, no un cambio de horarios: "
                  "mismas horas, mismos días, mejor agrupación. La "
                  "parada T01 se sirve ahora con las coordenadas "
                  "canónicas del grupo (41.659593, -0.910664), las "
                  "mismas que la Delicias de la T13, así que el "
                  "planificador ya no añade el tramo a pie de 1 min "
                  "(101 m) en trayectos T01 → Zaragoza: Tiermas → "
                  "Delicias llega a las 11:30, no a las 11:31 (el "
                  "tramo a pie resultante es de 0 m y se descarta en "
                  "el resumen, como ya pasaba con la Delicias de la "
                  "T05). La v1 no se toca: su grupo sigue sin la "
                  "parada T01, y esta es la única diferencia en las "
                  "paradas servidas en el mapa.")
    for texto in aud.delicias:
        lineas.append("")
        lineas.append(f"> {texto}")
    lineas.append("")
    lineas.append("## Recorridos con el orden corregido en la v2")
    lineas.append("")
    lineas.append("Los stop_times de la T05 no traen stop_sequence (todos "
                  "valen 0): la v1 ordenaba las paradas de cada viaje por "
                  "tuplas (secuencia, stop_id), lo que degeneraba en "
                  "orden alfabetico por el codigo interno de la parada y "
                  "dejaba el destino mal en ambos sentidos (p. ej. "
                  "«La Puebla Alfindén» en la T05-20, cuyo viaje real es "
                  "Castejón de Monegros 08:00 → Zaragoza Intermodal "
                  "09:59). La v2 ordena por la secuencia real del lookup "
                  "y las horas de paso de cada sentido pertenecen a una "
                  "sola expedicion (la proxima); las paradas que esa "
                  "expedicion no sirve quedan sin hora en vez de tomar "
                  "la de otra expedicion (p. ej. Plenas ya no muestra "
                  "las 18:28 dentro de la expedicion de las 10:00 de la "
                  "T12-20, que va por Moneva). En el resto de lineas "
                  "(I10) la v1 sirve el orden de la linea (viaje mas "
                  "largo) y la v2 el de la proxima expedicion, que puede "
                  "ordenar sus paradas distinto (p. ej. la T13-01 dir. 1 "
                  "sirve María Agustín 07:00 antes que Intermodal 07:05; "
                  "la T12-02 dir. 1 sirve Codo antes que Belchite). "
                  "Mismos horarios y dias: solo cambia el orden, el "
                  "destino y la coherencia de las horas, verificados "
                  "contra el volcado canonico.")
    for texto in aud.mejoras:
        lineas.append("")
        lineas.append(f"> {texto}")
    lineas.append("")
    if aud.fusiones:
        lineas.append("## Fusiones de paradas en la v2")
        lineas.append("")
        lineas.append("Paradas que son el mismo punto fisico con dos "
                      "registros GTFS y que la v2 sirve como un solo "
                      "marcador con las coordenadas canonicas del grupo "
                      "(ver «Caso Delicias (T01)» para la de Delicias).")
        for texto in aud.fusiones:
            lineas.append("")
            lineas.append(f"> {texto}")
        lineas.append("")
    lineas.append("")
    lineas.append("## Demanda, renombres, eliminadas, menú y tiempo real")
    lineas.append("")
    lineas.append("- Demanda por línea: T01, 28 líneas (tel. 607.361.730); "
                  "T14, 5 líneas enteras (T14-50, T14-51, T14-58, T14-59, "
                  "T14-60; tel. 976 909 147) + T14-53 solo la expedición "
                  "de las 6:23 desde Añón de Moncayo y T14-60 con reserva "
                  "de domingos/festivos antes del jueves a las 20:00; "
                  "T02, 32 líneas enteras (tel. 619 35 85 17) y T03, 2 "
                  "(T03-57 y T03-58; tel. 607.361.730), solo en la v2.")
    lineas.append("- Demanda por parada: T13, 21 líneas y 80 pares "
                  "(línea, parada), tel. 976 21 93 20; T12, solo Blesa en "
                  "la T12-53, tel. 976 43 43 04; T02, 8 líneas y 16 pares "
                  "(Parzán solo en la ida de la T02-22), tel. 619 35 85 "
                  "17; T03, 7 líneas y 10 pares, tel. 607.361.730; "
                  "T04, 8 líneas y 17 pares, tel. 976 225 723.")
    lineas.append("- Notas exactas verificadas: T12-53 («Reserva hasta "
                  "las 13:00 h del miércoles anterior · Tels. 976 43 43 "
                  "04 / 976 43 43 91 · tad@autobusescampodebelchite.es · "
                  "Atención: L–V 09:00–13:00 y 15:30–19:30»), T14-53, "
                  "T14-60 y la nota de la T02 (reserva con 24h, "
                  "reservas@autocaresbergua.com).")
    lineas.append("- Renombre Vía Hispanidad: «Zaragoza. Vía Hispanidad "
                  "(NII - CEIP Hispanidad)», 41.646449, -0.922940, igual "
                  "en v1 y v2.")
    lineas.append("- Renombres y coordenadas solo en la v2 "
                  "(2026-12-12, orden de Daniel y auditoría, y "
                  "auditoría de nombres 2026-12-13): 20 paradas que "
                  "el GTFS nombraba solo con la calle, sin pueblo "
                  "(p. ej. «Av. Zaragoza, 21» en Zuera, «Avda "
                  "Jurançon» en Borja), llevan ahora la localidad "
                  "delante en la v2; 4 erratas de nombre corregidas "
                  "(Loarre/Linás de Broto «(vuelta)», Villanúa "
                  "N-330, Sabiñánigo con tilde); y 134 stop_id con "
                  "nombre sucio corregidos el 2026-12-13 (doble "
                  "espacio, tildes inequívocas, localidad mal "
                  "separada o ausente y erratas de escritura; "
                  "«Zaragoza.  Estación Intermodal» a un solo "
                  "espacio sin forzar la fusión de sus dos clusters "
                  "a unos 198 m) (RENOMBRES_SOLO_V2); y 2 "
                  "coordenadas alineadas "
                  "entre concesiones para la misma parada física "
                  "(Opel T13 con la de la T14, Asín de Broto T02 "
                  "con la de la T01) (COORDENADAS_SOLO_V2). La v1 "
                  "no se toca. Mismos horarios y días: solo cambian "
                  "el nombre visible y esas coordenadas, y es la "
                  "única diferencia de nombres/coordenadas.")
    lineas.append("- Rutas eliminadas ausentes en ambas apps (datos y "
                  "HTTP 404 en el recorrido): T13-25, T13-59, T12-04, "
                  "T12-21, T12-22, T12-52, T12-54, T12-55. La T03-11 no "
                  "está en el PDF oficial T03 y está eliminada solo en "
                  "la v2 (la v1 no se tocó); la T02-83 solo está en el "
                  "PDF y existe solo en la v2.")
    lineas.append("- Menú: las 15 concesiones seleccionables en la "
                  "v2 (todas revisadas contra su PDF oficial).")
    lineas.append("- Tiempo real: la v1 solo T05; la v2 preparada "
                  "para cualquier concesión del feed único de GMV "
                  "(constantes, fuentes GTFS-RT y `/api/v2/estado`), "
                  "mejora deliberada pedida por Daniel el 2026-12-13.")
    lineas.append("")
    lineas.append("## Correcciones aplicadas en la v2 durante la auditoría")
    lineas.append("")
    lineas.append("- Fusión de Delicias T01 en el grupo "
                  "`zaragoza-delicias` (ver arriba): única corrección; "
                  "no es una discrepancia de horarios.")
    lineas.append("- Fusión de Figueruelas. Casa Beltrán en el grupo "
                  "`figueruelas-casa-beltran` (un registro en T13 y otro "
                  "en T14, servidos con las coordenadas canónicas del "
                  "grupo): misma parada física, no es una discrepancia "
                  "de horarios.")
    lineas.append("- Orden de los recorridos de la T05 por la secuencia "
                  "real del lookup y horas de una sola expedición por "
                  "sentido (ver arriba): corrección, no discrepancia.")
    lineas.append("- Orden de los recorridos por la próxima expedición "
                  "(I10: T13-01 dir. 1 y T12-02 dir. 1 sirven sus paradas "
                  "en el orden de la variante, no en el de la línea): "
                  "corrección, no discrepancia.")
    lineas.append("")
    lineas.append("## Notas")
    lineas.append("")
    lineas.append("- Limitación heredada de la v1 (sin cambios): los "
                  "servicios solo-domingo (D) de la T01-12 van en el "
                  "servicio DF del GTFS, así que también aparecen en "
                  "festivos.")
    lineas.append("- La parada de Enlaces (Zaragoza) sigue faltando en la "
                  "plataforma; pendiente de que Daniel diga dónde está y "
                  "qué líneas paran ahí.")
    lineas.append("- Coordenadas de «Pradilla de Ebro. Marquesina "
                  "C/Costa» sin confirmar (podrían ser las de C/ San "
                  "Sebastián, a unos 90 m).")
    ruta.write_text("\n".join(lineas) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--informe", default=str(V2_ROOT / "AUDIT.md"))
    args = parser.parse_args()

    v1, v2 = _volcar()
    aud = Auditoria()
    brutos = _comparar_datos_brutos(aud)
    # Las comparaciones expediente por expediente revierten los
    # renombres solo-v2 en el volcado v2 (única diferencia de
    # nombres permitida); los casos nombrados usan el volcado tal
    # cual y verifican que la v2 sirve los nombres renombrados.
    v2_sin_renombres = _revertir_renombres_solo_v2(v2)
    _comparar_expediciones(aud, v1, v2_sin_renombres)
    _comparar_paradas_mapa(aud, v1, v2_sin_renombres)
    _comparar_http_y_menu(aud, v1, v2_sin_renombres)
    _casos_nombrados(aud, v1, v2)

    totales_exp = sum(t["expediciones"] for t in aud.totales.values())
    _escribir_informe(Path(args.informe), aud, brutos, totales_exp)

    print(f"Expediciones auditadas: {totales_exp}")
    for codigo in CONCESIONES:
        t = aud.totales[codigo]
        print(f"  {codigo}: {t['rutas']} rutas, {t['expediciones']} "
              f"expediciones, {t['filas_horario']} filas, "
              f"{t['servicios']} servicios, {t['excepciones']} excepciones")
    print(f"Casos nombrados: {sum(1 for _, ok, _ in aud.casos if ok)}/"
          f"{len(aud.casos)} en verde")
    print(f"Discrepancias: {len(aud.discrepancias)}")
    for texto in aud.discrepancias:
        print(f"  - {texto}")
    print(f"Informe: {args.informe}")
    return 0 if not aud.discrepancias else 1


if __name__ == "__main__":
    raise SystemExit(main())
