import json
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path

from gtfs_datasets import cargar_datasets_gtfs
from scripts.importar_gtfs import convertir_gtfs
from scripts.importar_gtfs_lote import importar_gtfs_lote


GTFS_FILES = {
    "routes.txt": (
        "route_id,agency_id,route_short_name,route_long_name,route_color\n"
        "ruta-1,T01,T01-01,Ejemplo - Zaragoza,1255CC\n"
    ),
    "stops.txt": (
        "stop_id,stop_name,stop_lat,stop_lon\n"
        "parada-1,Parada de prueba,41.6500,-0.8800\n"
        "parada-2,Destino de prueba,41.6600,-0.8900\n"
    ),
    "trips.txt": (
        "route_id,service_id,trip_id,trip_headsign,direction_id\n"
        "ruta-1,servicio-1,viaje-1,Zaragoza,0\n"
    ),
    "stop_times.txt": (
        "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
        "viaje-1,08:00:00,08:00:00,parada-1,1\n"
        "viaje-1,08:30:00,08:30:00,parada-2,2\n"
    ),
    "calendar.txt": (
        "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
        "servicio-1,1,1,1,1,1,0,0,20260101,20271231\n"
    ),
    "calendar_dates.txt": (
        "service_id,date,exception_type\n"
        "servicio-1,20261225,2\n"
    ),
}


def escribir_zip(ruta, contenidos):
    with zipfile.ZipFile(ruta, "w") as archivo:
        for nombre, contenido in contenidos.items():
            archivo.writestr("feed/" + nombre, contenido)


class ImportadorGTFSLoteTests(unittest.TestCase):
    def test_importa_agencias_con_rutas_y_conserva_agencias_vacias(self):
        with tempfile.TemporaryDirectory() as temporal:
            raiz = Path(temporal)
            zip_path = raiz / "gtfs_aragon.zip"
            data_dir = raiz / "data"
            multi = dict(GTFS_FILES)
            multi["agency.txt"] = (
                "agency_id,agency_name,agency_url,agency_timezone\n"
                "T01,Concesión T01,,Europe/Madrid\n"
                "T02,Concesión T02,,Europe/Madrid\n"
                "T03,Concesión T03,,Europe/Madrid\n"
            )
            multi["routes.txt"] += "ruta-2,T02,T02-01,Ejemplo T02,0088CC\n"
            multi["stops.txt"] += "parada-3,Parada T02,41.6700,-0.9000\n"
            multi["trips.txt"] += "ruta-2,servicio-2,viaje-2,Barbastro,1\n"
            multi["stop_times.txt"] += (
                "viaje-2,09:00:00,09:00:00,parada-3,1\n"
            )
            multi["calendar.txt"] += (
                "servicio-2,0,0,0,0,0,1,1,20260101,20271231\n"
            )
            escribir_zip(zip_path, multi)

            data_dir.mkdir()
            sentinel = data_dir / "gtfs_t03_map.json.gz.b64"
            sentinel.write_text("datos T03 anteriores", encoding="ascii")

            resultado = importar_gtfs_lote(zip_path, data_dir)

            self.assertEqual(set(resultado["importadas"]), {"T01", "T02"})
            self.assertEqual(resultado["sin_rutas"], ["T03"])
            self.assertEqual(
                sentinel.read_text(encoding="ascii"),
                "datos T03 anteriores",
            )
            self.assertTrue((data_dir / "gtfs_t01_map.json.gz.b64").is_file())
            self.assertTrue((data_dir / "gtfs_t02_map.json.gz.b64").is_file())

class ImportadorGTFSTests(unittest.TestCase):
    def test_importa_zip_y_deja_datos_listos_para_la_aplicacion(self):
        with tempfile.TemporaryDirectory() as temporal:
            raiz = Path(temporal)
            zip_path = raiz / "gtfs_t01.zip"
            data_dir = raiz / "data"
            escribir_zip(zip_path, GTFS_FILES)

            resumen = convertir_gtfs("T01", zip_path, data_dir)
            t01 = cargar_datasets_gtfs(data_dir)["T01"]

            self.assertEqual(resumen["rutas"], 1)
            self.assertTrue(t01["has_map"])
            self.assertTrue(t01["has_schedules"])
            self.assertFalse(t01["has_realtime"])
            self.assertEqual(t01["map"]["routes"]["ruta-1"]["short_name"], "T01-01")
            self.assertEqual(
                {parada["id"] for parada in t01["map"]["stops"]["T01-01"]},
                {"parada-1", "parada-2"}
            )
            self.assertEqual(t01["lookup"]["trips"]["viaje-1"]["2"], "parada-2")
            self.assertEqual(len(t01["schedule"]["stop_times"]), 2)
            self.assertEqual(t01["schedule"]["exceptions"][0]["exception_type"], "2")

    def test_separa_concesiones_de_un_gtfs_multiactor_por_agency_id(self):
        with tempfile.TemporaryDirectory() as temporal:
            raiz = Path(temporal)
            zip_path = raiz / "gtfs_multiagencia.zip"
            data_dir = raiz / "data"
            multi = dict(GTFS_FILES)
            multi["routes.txt"] += "ruta-2,T02,T02-01,Ejemplo T02,0088CC\n"
            multi["stops.txt"] += "parada-3,Parada T02,41.6700,-0.9000\n"
            multi["trips.txt"] += "ruta-2,servicio-2,viaje-2,Barbastro,1\n"
            multi["stop_times.txt"] += "viaje-2,09:00:00,09:00:00,parada-3,1\n"
            multi["calendar.txt"] += (
                "servicio-2,0,0,0,0,0,1,1,20260101,20271231\n"
            )
            multi["calendar_dates.txt"] += "servicio-2,20261226,1\n"
            escribir_zip(zip_path, multi)

            convertir_gtfs("T01", zip_path, data_dir)
            convertir_gtfs("T02", zip_path, data_dir)
            datasets = cargar_datasets_gtfs(data_dir)
            t01 = datasets["T01"]
            t02 = datasets["T02"]

            self.assertEqual(set(t01["map"]["routes"]), {"ruta-1"})
            self.assertEqual(set(t02["map"]["routes"]), {"ruta-2"})
            self.assertEqual(
                {p["id"] for lista in t01["map"]["stops"].values() for p in lista},
                {"parada-1", "parada-2"}
            )
            self.assertEqual(
                {p["id"] for lista in t02["map"]["stops"].values() for p in lista},
                {"parada-3"}
            )
            self.assertEqual({x["service_id"] for x in t01["schedule"]["stop_times"]}, {"servicio-1"})
            self.assertEqual({x["service_id"] for x in t02["schedule"]["stop_times"]}, {"servicio-2"})
            self.assertEqual(set(t02["schedule"]["services"]), {"servicio-2"})
            self.assertEqual(
                {x["service_id"] for x in t02["schedule"]["exceptions"]},
                {"servicio-2"}
            )

    def test_rechaza_agencia_que_no_esta_en_el_gtfs(self):
        with tempfile.TemporaryDirectory() as temporal:
            raiz = Path(temporal)
            zip_path = raiz / "gtfs.zip"
            escribir_zip(zip_path, GTFS_FILES)
            with self.assertRaisesRegex(ValueError, "no contiene rutas para T02"):
                convertir_gtfs("T02", zip_path, raiz / "data")

    def test_corrige_las_dos_paradas_t05_en_todas_las_lineas(self):
        with tempfile.TemporaryDirectory() as temporal:
            raiz = Path(temporal)
            zip_path = raiz / "gtfs_t05.zip"
            data_dir = raiz / "data"
            archivos_gtfs = dict(GTFS_FILES)
            archivos_gtfs["routes.txt"] = (
                archivos_gtfs["routes.txt"]
                .replace(",T01,", ",T05,")
                .replace("T01-01", "T05-01")
            )
            archivos_gtfs["stops.txt"] = (
                "stop_id,stop_name,stop_lat,stop_lon\n"
                "lugarico,Lugarico de Cerdán,40.0000,-1.0000\n"
                "condado,Condado (El),40.1000,-1.1000\n"
            )
            archivos_gtfs["stop_times.txt"] = (
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                "viaje-1,08:00:00,08:00:00,lugarico,1\n"
                "viaje-1,08:30:00,08:30:00,condado,2\n"
            )
            escribir_zip(zip_path, archivos_gtfs)

            convertir_gtfs("T05", zip_path, data_dir)
            t05 = cargar_datasets_gtfs(data_dir)["T05"]
            paradas = {
                parada["id"]: parada
                for lista in t05["map"]["stops"].values()
                for parada in lista
            }

            self.assertEqual((paradas["lugarico"]["lat"], paradas["lugarico"]["lon"]),
                             (41.649452, -0.790304))
            self.assertAlmostEqual(paradas["condado"]["lat"], 41.59113888888889)
            self.assertAlmostEqual(paradas["condado"]["lon"], -0.66819444444444)

    def test_elimina_rutas_sin_pdf_y_marca_demanda_por_parada(self):
        # data/correcciones_gtfs.json: "eliminadas" borra rutas enteras
        # (viajes y pasos horarios) y "a_demanda_paradas" marca solo
        # algunas paradas de una línea, sin marcar la línea entera.
        import json

        with tempfile.TemporaryDirectory() as temporal:
            raiz = Path(temporal)
            zip_path = raiz / "gtfs.zip"
            data_dir = raiz / "data"
            archivos_gtfs = dict(GTFS_FILES)
            archivos_gtfs["routes.txt"] += (
                "ruta-2,T01,T01-02,Ejemplo borrado,0088CC\n"
            )
            archivos_gtfs["trips.txt"] += (
                "ruta-2,servicio-1,viaje-2,Zaragoza,1\n"
            )
            archivos_gtfs["stop_times.txt"] += (
                "viaje-2,09:00:00,09:00:00,parada-1,1\n"
                "viaje-2,09:30:00,09:30:00,parada-2,2\n"
            )
            escribir_zip(zip_path, archivos_gtfs)

            data_dir.mkdir()
            (data_dir / "correcciones_gtfs.json").write_text(
                json.dumps({
                    "eliminadas": {"T01": ["T01-02"]},
                    "a_demanda_paradas": {"T01": {"T01-01": ["parada-1"]}},
                    "telefonos_demanda": {"T01": "600 000 000"},
                }),
                encoding="utf-8",
            )

            resumen = convertir_gtfs("T01", zip_path, data_dir)
            t01 = cargar_datasets_gtfs(data_dir)["T01"]

            self.assertEqual(resumen["rutas_eliminadas"], 1)
            self.assertEqual(resumen["viajes_eliminados"], 1)
            self.assertEqual(resumen["rutas"], 1)
            self.assertEqual(set(t01["map"]["routes"]), {"ruta-1"})
            self.assertEqual(
                {r["trip_id"] for r in t01["schedule"]["stop_times"]},
                {"viaje-1"},
            )
            ruta = t01["map"]["routes"]["ruta-1"]
            self.assertNotIn("a_demanda", ruta)
            self.assertEqual(ruta["a_demanda_paradas"], ["parada-1"])
            self.assertEqual(ruta["telefono_reserva"], "600 000 000")

    def test_rechaza_codigo_de_concesion_no_valido(self):
        with tempfile.TemporaryDirectory() as temporal:
            raiz = Path(temporal)
            zip_path = raiz / "gtfs.zip"
            escribir_zip(zip_path, GTFS_FILES)
            with self.assertRaises(ValueError):
                convertir_gtfs("T5", zip_path, raiz / "data")

    def test_reimporta_t13_real_aplicando_renombre_hispanidad(self):
        # Reimportar la T13 desde el ZIP GTFS real con el registro
        # duradero (data/correcciones_gtfs.json) renombra la parada
        # "Vía Hispanidad, 80" (nombre GTFS que no existe) a
        # "Zaragoza. Vía Hispanidad (NII - CEIP Hispanidad)", nombre
        # del PDF oficial, y corrige sus coordenadas a 41.646449,
        # -0.922940 (las del GTFS, 41.6474829, -0.9174902, tampoco
        # eran correctas). Los horarios (T13-01 ida 06:30 pasa a las
        # 07:25) no se tocan. Si el ZIP real no está, se salta.
        import shutil

        repo = Path(__file__).resolve().parents[1]
        zip_real = (
            repo.parent / "user" / "files" /
            "20261203_050107_AUTOBUSES_DEL_GOBIERNO_DE_ARAGON_0_746c.zip"
        )
        if not zip_real.is_file():
            self.skipTest("ZIP GTFS real no disponible")
        with tempfile.TemporaryDirectory() as temporal:
            data_dir = Path(temporal) / "data"
            data_dir.mkdir()
            shutil.copy(
                repo / "data" / "correcciones_gtfs.json",
                data_dir / "correcciones_gtfs.json",
            )
            resumen = convertir_gtfs("T13", zip_real, data_dir)
            t13 = cargar_datasets_gtfs(data_dir)["T13"]

            stop_id = "e57975a6-1f9f-429c-a6b0-e998dc9608da"
            nombre = "Zaragoza. Vía Hispanidad (NII - CEIP Hispanidad)"
            # Se aplican todos los renombres registrados (Vía
            # Hispanidad + las 20 paradas-calle con localidad de
            # 2026-12-12): el importador renombra sobre el dict
            # completo de paradas del GTFS.
            correcciones = json.loads(
                (repo / "data" / "correcciones_gtfs.json")
                .read_text(encoding="utf-8"))
            self.assertEqual(
                resumen["paradas_renombradas"],
                len(correcciones["renombres_paradas"]))
            self.assertEqual(resumen["rutas"], 34)
            # 517 viajes: 507 con los días correctos según el PDF más
            # 10 instancias extra de las dos últimas salidas LMXJV de
            # la T13-01 (20:30 y 22:00), que antes se expandían a una
            # sola instancia de sábado y ahora a 6 de lunes a viernes.
            self.assertEqual(resumen["viajes"], 517)
            self.assertEqual(
                t13["lookup"]["stops"][stop_id], nombre
            )
            self.assertNotIn("Vía Hispanidad, 80",
                             t13["lookup"]["stops"].values())
            paradas_mapa = [
                parada
                for lista in t13["map"]["stops"].values()
                for parada in lista
                if parada["id"] == stop_id
            ]
            self.assertTrue(paradas_mapa)
            self.assertTrue(all(
                (p["name"], p["lat"], p["lon"]) ==
                (nombre, 41.646449, -0.92294)
                for p in paradas_mapa
            ))

    def test_reimporta_t13_real_ultimas_salidas_lmxjv(self):
        # Regresión (diciembre 2026): las últimas salidas LMXJV de la
        # T13-01 se grabaron como "S" en data/correcciones_gtfs.json
        # (la última columna LMXJV caía en el segmento S al parsear
        # el PDF), así que la vuelta de las 22:00 y la ida de las
        # 20:30 solo salían el sábado y NO el miércoles 2026-12-09.
        # Tras la corrección deben salir el miércoles 2026-12-09
        # (LMXJV) y no el sábado 2026-12-05. Si el ZIP real no está,
        # se salta.
        import shutil

        repo = Path(__file__).resolve().parents[1]
        zip_real = (
            repo.parent / "user" / "files" /
            "20261203_050107_AUTOBUSES_DEL_GOBIERNO_DE_ARAGON_0_746c.zip"
        )
        if not zip_real.is_file():
            self.skipTest("ZIP GTFS real no disponible")
        with tempfile.TemporaryDirectory() as temporal:
            data_dir = Path(temporal) / "data"
            data_dir.mkdir()
            shutil.copy(
                repo / "data" / "correcciones_gtfs.json",
                data_dir / "correcciones_gtfs.json",
            )
            resumen = convertir_gtfs("T13", zip_real, data_dir)
            t13 = cargar_datasets_gtfs(data_dir)["T13"]
            horario = t13["schedule"]

            # 517 viajes: las dos últimas salidas LMXJV de la T13-01
            # (20:30 y 22:00) pasan de 1 instancia de sábado a 6 de
            # lunes a viernes cada una (+10 respecto a los 507 previos
            # al arreglo de días).
            self.assertEqual(resumen["viajes"], 517)

            # El registro duradero ya trae los días correctos.
            registro = json.loads(
                (data_dir / "correcciones_gtfs.json").read_text(encoding="utf-8")
            )
            viajes_t13_01 = registro["horarios"]["T13"]["T13-01"]["viajes"]
            for direccion, hora in ((0, "20:30"), (1, "22:00")):
                dias = [
                    viaje["dias"]
                    for viaje in viajes_t13_01
                    if viaje["direccion"] == direccion
                    and viaje["paradas"][0]["hora"] == hora
                ]
                self.assertEqual(
                    dias, [["J", "L", "M", "V", "X"]],
                    (direccion, hora),
                )

            # Y los datos servidos las expanden a instancias LMXJV:
            # miércoles 2026-12-09 sí, sábado 2026-12-05 no.
            for prefijo, hora in (
                ("corr-T13-T13-01-0-015", "20:30"),
                ("corr-T13-T13-01-1-017", "22:00"),
            ):
                activas_miercoles = self._instancias_activas(
                    horario, prefijo, hora, date(2026, 12, 9)
                )
                activas_sabado = self._instancias_activas(
                    horario, prefijo, hora, date(2026, 12, 5)
                )
                self.assertTrue(activas_miercoles, (prefijo, hora))
                self.assertEqual(activas_sabado, [], (prefijo, hora))

    @staticmethod
    def _instancias_activas(horario, prefijo_trip, hora_salida, fecha):
        from app import servicio_activo_gtfs

        por_trip = {}
        for paso in horario["stop_times"]:
            if paso["trip_id"].startswith(prefijo_trip):
                por_trip.setdefault(paso["trip_id"], []).append(paso)
        activas = []
        for trip_id, pasos in por_trip.items():
            primero = min(pasos, key=lambda p: int(p["stop_sequence"]))
            if primero["departure_time"][:5] != hora_salida:
                continue
            if servicio_activo_gtfs(primero["service_id"], fecha, horario):
                activas.append(trip_id)
        return activas

    def test_dias_registrados_coinciden_con_pdf_oficial(self):
        # Auditoría de días (diciembre 2026): los días grabados en
        # data/correcciones_gtfs.json para estas expediciones son los
        # del PDF oficial (Horarios_T01, Horarios_T12 y Horarios_T13).
        # Cubre los casos de riesgo: últimas salidas LMXJV junto a
        # columnas S/DF, días de una sola letra, la columna de
        # periodo lectivo y las variantes por día (deltas de la
        # T12-20). Excepción conocida: la "D" del PDF de la T01-12
        # se graba como DF (el modelo GTFS no tiene servicio
        # solo-domingo).
        repo = Path(__file__).resolve().parents[1]
        registro = json.loads(
            (repo / "data" / "correcciones_gtfs.json").read_text(encoding="utf-8")
        )
        horarios = registro["horarios"]
        # (concesión, línea, dirección, hora de salida) ->
        # lista de (días, nº de paradas) esperados.
        esperados = {
            ("T13", "T13-01", 0, "06:30"): [(["J", "L", "M", "V", "X"], 6)],
            ("T13", "T13-01", 0, "10:45"): [
                (["J", "L", "M", "V", "X"], 8),
                (["DF", "S"], 8),
            ],
            ("T13", "T13-01", 0, "20:30"): [(["J", "L", "M", "V", "X"], 10)],
            ("T13", "T13-01", 1, "09:00"): [
                (["DF", "J", "L", "M", "S", "V", "X"], 6),
            ],
            ("T13", "T13-01", 1, "22:00"): [(["J", "L", "M", "V", "X"], 7)],
            ("T13", "T13-02", 0, "07:30"): [(["J", "L", "M", "V", "X"], 14)],
            ("T13", "T13-02", 0, "08:25"): [(["J", "L", "M", "V", "X"], 3)],
            ("T13", "T13-02", 0, "09:45"): [(["DF", "S"], 14)],
            ("T13", "T13-53", 0, "08:55"): [(["V", "X"], 5)],
            ("T01", "T01-06", 1, "15:00"): [(["S"], 17), (["DF"], 17)],
            ("T01", "T01-12", 0, "07:20"): [(["J", "L", "M", "V", "X"], 12)],
            ("T01", "T01-12", 1, "13:30"): [(["DF"], 12)],
            ("T01", "T01-32", 0, "06:55"): [(["J"], 2)],
            ("T01", "T01-76", 0, "08:00"): [(["M"], 2)],
            ("T12", "T12-01", 0, "10:30"): [
                (["J", "L", "M", "V", "X"], 14),
                (["DF", "S"], 14),
            ],
            ("T12", "T12-20", 0, "06:45"): [
                (["L"], 10),
                (["J", "M", "V", "X"], 9),
            ],
            ("T12", "T12-20", 1, "17:00"): [
                (["L", "V"], 10),
                (["J", "M", "X"], 9),
            ],
            ("T12", "T12-53", 0, "08:30"): [(["J"], 2)],
            ("T12", "T12-53", 1, "14:00"): [(["J"], 2)],
            ("T12", "T12-56", 0, "19:45"): [(["J", "L", "M", "V", "X"], 2)],
            # T14: últimas salidas LMXJV junto a columnas S/DF, la
            # columna DF 14:45 de la T14-02 (el GTFS trae 15:00), los
            # días LXV/V de la T14-04 (el GTFS trae J en su lugar y no
            # tiene la vuelta de las 18:30 del viernes), las columnas
            # M y J con la misma salida de la T14-53 y la T14-60.
            ("T14", "T14-01", 0, "06:35"): [(["J", "L", "M", "V", "X"], 12)],
            ("T14", "T14-01", 0, "18:45"): [(["J", "L", "M", "V", "X"], 8)],
            ("T14", "T14-01", 0, "20:50"): [(["S"], 9)],
            ("T14", "T14-01", 0, "18:15"): [(["DF"], 9)],
            ("T14", "T14-01", 1, "20:30"): [(["J", "L", "M", "V", "X"], 8)],
            ("T14", "T14-01", 1, "22:15"): [(["S"], 9)],
            ("T14", "T14-01", 1, "19:45"): [(["DF"], 9)],
            ("T14", "T14-02", 0, "14:45"): [(["DF"], 10)],
            ("T14", "T14-02", 1, "09:15"): [(["DF"], 10)],
            ("T14", "T14-04", 0, "07:15"): [
                (["L", "V", "X"], 12),
                (["S"], 12),
            ],
            ("T14", "T14-04", 1, "15:30"): [(["L", "X"], 12)],
            ("T14", "T14-04", 1, "18:30"): [(["V"], 12)],
            ("T14", "T14-05", 0, "09:00"): [(["J", "L", "M", "V", "X"], 14)],
            ("T14", "T14-05", 0, "09:45"): [
                (["DF"], 13),
                (["S"], 13),
            ],
            ("T14", "T14-53", 0, "06:23"): [(["J"], 7), (["M"], 7)],
            ("T14", "T14-53", 0, "09:00"): [(["J"], 7)],
            ("T14", "T14-53", 1, "13:50"): [(["J"], 6), (["M"], 6)],
            ("T14", "T14-60", 0, "20:30"): [(["L", "V"], 9)],
            ("T14", "T14-60", 1, "17:05"): [(["DF"], 10)],
        }
        for (concesion, linea, direccion, hora), casos in esperados.items():
            viajes = [
                viaje
                for viaje in horarios[concesion][linea]["viajes"]
                if viaje["direccion"] == direccion
                and viaje["paradas"][0]["hora"] == hora
            ]
            obtenidos = sorted(
                (list(viaje["dias"]), len(viaje["paradas"])) for viaje in viajes
            )
            self.assertEqual(
                obtenidos, sorted(casos), (linea, direccion, hora)
            )

    def test_reimporta_t12_real_aplicando_correcciones_del_pdf(self):
        # Reimportar la T12 desde el ZIP GTFS real con el registro
        # duradero (data/correcciones_gtfs.json) reconstruye las 7 rutas
        # del PDF, elimina las 6 que no están en él y marca la demanda
        # por parada de la T12-53. Si el ZIP real no está, se salta.
        import shutil

        repo = Path(__file__).resolve().parents[1]
        zip_real = (
            repo.parent / "user" / "files" /
            "20261203_050107_AUTOBUSES_DEL_GOBIERNO_DE_ARAGON_0_746c.zip"
        )
        if not zip_real.is_file():
            self.skipTest("ZIP GTFS real no disponible")
        with tempfile.TemporaryDirectory() as temporal:
            data_dir = Path(temporal) / "data"
            data_dir.mkdir()
            shutil.copy(
                repo / "data" / "correcciones_gtfs.json",
                data_dir / "correcciones_gtfs.json",
            )
            resumen = convertir_gtfs("T12", zip_real, data_dir)
            t12 = cargar_datasets_gtfs(data_dir)["T12"]

            self.assertEqual(resumen["rutas"], 7)
            self.assertEqual(resumen["rutas_eliminadas"], 6)
            self.assertEqual(resumen["viajes_eliminados"], 94)
            self.assertEqual(resumen["rutas_corregidas"], 7)
            self.assertEqual(
                {info["short_name"] for info in t12["map"]["routes"].values()},
                {"T12-01", "T12-02", "T12-03", "T12-20",
                 "T12-51", "T12-53", "T12-56"},
            )
            ruta_53 = next(
                info for info in t12["map"]["routes"].values()
                if info["short_name"] == "T12-53"
            )
            self.assertEqual(
                ruta_53["a_demanda_paradas"],
                ["7b38f4ef-3681-46bb-b54f-cfa6259869e2"],  # Blesa
            )
            self.assertEqual(ruta_53["telefono_reserva"], "976 43 43 04")
            # La nota exacta de reserva de la T12-53 (miércoles anterior)
            # también se reaplica al reimportar; las demás líneas no
            # llevan nota y usan el aviso genérico de 24 h.
            self.assertIn("miércoles", ruta_53["nota_reserva"])
            self.assertIn("13:00", ruta_53["nota_reserva"])
            self.assertIn("976 43 43 91", ruta_53["nota_reserva"])
            self.assertIn(
                "tad@autobusescampodebelchite.es", ruta_53["nota_reserva"]
            )
            for info in t12["map"]["routes"].values():
                if info["short_name"] != "T12-53":
                    self.assertEqual(
                        info.get("nota_reserva", ""), "",
                        info["short_name"],
                    )

    def test_reimporta_t14_real_aplicando_correcciones_del_pdf(self):
        # Reimportar la T14 desde el ZIP GTFS real con el registro
        # duradero (data/correcciones_gtfs.json) reconstruye las 16
        # rutas del PDF oficial (Horarios_T14.pdf, a 19 de octubre de
        # 2026) con sus horas (el GTFS trae las intermedias
        # interpoladas), marca las 5 líneas a la demanda con el
        # teléfono 976 909 147 y añade la parada de Pradilla de Ebro
        # (C/Costa), que no está en los viajes GTFS de la T14. Las 16
        # rutas GTFS están en el PDF: ninguna se elimina. Si el ZIP
        # real no está, se salta.
        import shutil

        repo = Path(__file__).resolve().parents[1]
        zip_real = (
            repo.parent / "user" / "files" /
            "20261203_050107_AUTOBUSES_DEL_GOBIERNO_DE_ARAGON_0_746c.zip"
        )
        if not zip_real.is_file():
            self.skipTest("ZIP GTFS real no disponible")
        with tempfile.TemporaryDirectory() as temporal:
            data_dir = Path(temporal) / "data"
            data_dir.mkdir()
            shutil.copy(
                repo / "data" / "correcciones_gtfs.json",
                data_dir / "correcciones_gtfs.json",
            )
            resumen = convertir_gtfs("T14", zip_real, data_dir)
            t14 = cargar_datasets_gtfs(data_dir)["T14"]

            self.assertEqual(resumen["rutas"], 16)
            self.assertEqual(resumen["rutas_corregidas"], 16)
            # 79 expediciones del PDF expandidas por día de servicio.
            self.assertEqual(resumen["viajes"], 209)
            self.assertEqual(resumen["rutas_eliminadas"], 0)
            self.assertEqual(resumen["viajes_eliminados"], 0)
            self.assertEqual(resumen["paradas_nuevas"], 1)
            self.assertEqual(
                {info["short_name"] for info in t14["map"]["routes"].values()},
                {"T14-{:02d}".format(n) for n in (1, 2, 3, 4, 5)}
                | {"T14-{}".format(n) for n in range(50, 61)},
            )
            # Demanda por línea entera con su teléfono; las demás
            # líneas no son a la demanda.
            for info in t14["map"]["routes"].values():
                if info["short_name"] in (
                    "T14-50", "T14-51", "T14-58", "T14-59", "T14-60",
                ):
                    self.assertTrue(info["a_demanda"], info["short_name"])
                    self.assertEqual(
                        info["telefono_reserva"], "976 909 147",
                        info["short_name"],
                    )
                else:
                    self.assertFalse(
                        info.get("a_demanda", False), info["short_name"]
                    )
            # Notas exactas de reserva: la T14-53 solo tiene a la
            # demanda la expedición de las 6:23 desde Añón, y la
            # T14-60 exige reservar los DF antes del jueves 20:00.
            ruta_53 = next(
                info for info in t14["map"]["routes"].values()
                if info["short_name"] == "T14-53"
            )
            self.assertIn("6:23", ruta_53["nota_reserva"])
            self.assertIn("Añón de Moncayo", ruta_53["nota_reserva"])
            self.assertIn("976 909 147", ruta_53["nota_reserva"])
            ruta_60 = next(
                info for info in t14["map"]["routes"].values()
                if info["short_name"] == "T14-60"
            )
            self.assertIn("Jueves a las 20:00h", ruta_60["nota_reserva"])
            self.assertIn("976 909 147", ruta_60["nota_reserva"])
            for info in t14["map"]["routes"].values():
                if info["short_name"] not in ("T14-53", "T14-60"):
                    self.assertEqual(
                        info.get("nota_reserva", ""), "",
                        info["short_name"],
                    )
            # Parada nueva: Pradilla de Ebro (C/Costa) en la T14-05,
            # con las horas del PDF (9:28 y 16:32 en la ida).
            paradas_t14_05 = t14["map"]["stops"]["T14-05"]
            pradilla = next(
                p for p in paradas_t14_05
                if p["id"] == "corr-t14-pradilla-costa"
            )
            self.assertEqual(
                pradilla["name"], "Pradilla de Ebro. Marquesina C/Costa"
            )
            self.assertAlmostEqual(pradilla["lat"], 41.8616393)
            self.assertAlmostEqual(pradilla["lon"], -1.2631579)
            horas_pradilla = {
                paso["departure_time"][:5]
                for paso in t14["schedule"]["stop_times"]
                if paso["stop_id"] == "corr-t14-pradilla-costa"
                and paso["direction_id"] == "0"
            }
            self.assertEqual(horas_pradilla, {"09:28", "10:17", "16:32"})
            # Las expediciones que solo existen en el GTFS (horas
            # distintas a las del PDF) ya no se sirven; las del PDF sí.
            salidas = {}
            por_trip = {}
            for paso in t14["schedule"]["stop_times"]:
                por_trip.setdefault(paso["trip_id"], []).append(paso)
            rutas_horario = t14["schedule"]["routes"]
            for trip_id, pasos in por_trip.items():
                primero = min(pasos, key=lambda p: int(p["stop_sequence"]))
                nombre = rutas_horario[primero["route_id"]]["short_name"]
                salidas.setdefault(
                    (nombre, primero["direction_id"]), set()
                ).add(primero["departure_time"][:5])
            self.assertEqual(
                salidas[("T14-02", "0")],
                {"11:00", "14:00", "14:45", "20:50", "21:15"},
            )
            self.assertEqual(salidas[("T14-50", "0")], {"09:15"})
            self.assertEqual(salidas[("T14-50", "1")], {"12:00"})
            self.assertEqual(salidas[("T14-57", "0")], {"08:40"})
            self.assertEqual(
                salidas[("T14-04", "1")], {"15:30", "18:00", "18:30"}
            )

    def test_reimporta_t14_real_dias_t14_04_viernes_no_jueves(self):
        # Regresión (diciembre 2026): el GTFS trae la T14-04 en jueves
        # y no en viernes (ida 7:15 y vuelta 15:30), pero el PDF oficial
        # dice LXV en la ida (lunes, miércoles y viernes) y V 18:30 en
        # la vuelta. Tras la corrección, la ida de las 7:15 y la vuelta
        # de las 18:30 salen el viernes 2026-12-11 y NO el jueves
        # 2026-12-10. Si el ZIP real no está, se salta.
        import shutil

        repo = Path(__file__).resolve().parents[1]
        zip_real = (
            repo.parent / "user" / "files" /
            "20261203_050107_AUTOBUSES_DEL_GOBIERNO_DE_ARAGON_0_746c.zip"
        )
        if not zip_real.is_file():
            self.skipTest("ZIP GTFS real no disponible")
        with tempfile.TemporaryDirectory() as temporal:
            data_dir = Path(temporal) / "data"
            data_dir.mkdir()
            shutil.copy(
                repo / "data" / "correcciones_gtfs.json",
                data_dir / "correcciones_gtfs.json",
            )
            convertir_gtfs("T14", zip_real, data_dir)
            t14 = cargar_datasets_gtfs(data_dir)["T14"]
            horario = t14["schedule"]
            for prefijo, hora in (
                ("corr-T14-T14-04-0-000", "07:15"),
                ("corr-T14-T14-04-1-004", "18:30"),
            ):
                activas_viernes = self._instancias_activas(
                    horario, prefijo, hora, date(2026, 12, 11)
                )
                activas_jueves = self._instancias_activas(
                    horario, prefijo, hora, date(2026, 12, 10)
                )
                self.assertTrue(activas_viernes, (prefijo, hora))
                self.assertEqual(activas_jueves, [], (prefijo, hora))


    def test_clasificacion_lectivo_servicio(self):
        # Un servicio laborable con fechas solo hasta 2026-12-22 es
        # lectivo; solo desde 2026-12-23, no lectivo; sábado y DF
        # abarcan ambos periodos y valen para los dos (T04).
        from scripts.importar_gtfs import clasificacion_lectivo_servicio

        self.assertEqual(
            clasificacion_lectivo_servicio(
                [date(2026, 12, 3), date(2026, 12, 10), date(2026, 12, 17)]),
            "lectivo")
        self.assertEqual(
            clasificacion_lectivo_servicio(
                [date(2026, 12, 23), date(2026, 12, 30)]),
            "no_lectivo")
        self.assertEqual(
            clasificacion_lectivo_servicio(
                [date(2026, 12, 5), date(2026, 12, 12), date(2026, 12, 19),
                 date(2026, 12, 26), date(2027, 1, 2)]),
            "ambos")
        self.assertEqual(
            clasificacion_lectivo_servicio(
                [date(2026, 12, 6), date(2026, 12, 25), date(2027, 1, 3)]),
            "ambos")
        self.assertEqual(clasificacion_lectivo_servicio([]), "ambos")

    def test_clasificacion_verano_servicio(self):
        # Columnas «Julio y Agosto» (T02): un servicio es de verano
        # solo si todas sus fechas caen en julio/agosto; si abarca
        # también invierno es «ambos» y el viaje de verano NO se crea
        # en él (no debe circular en invierno).
        from scripts.importar_gtfs import clasificacion_verano_servicio

        self.assertEqual(
            clasificacion_verano_servicio(
                [date(2026, 7, 6), date(2026, 8, 3)]),
            "verano")
        self.assertEqual(
            clasificacion_verano_servicio(
                [date(2026, 12, 7), date(2027, 1, 4)]),
            "no_verano")
        self.assertEqual(
            clasificacion_verano_servicio(
                [date(2026, 7, 6), date(2026, 12, 7)]),
            "ambos")
        self.assertEqual(clasificacion_verano_servicio([]), "ambos")

    def test_viaje_verano_no_se_crea_en_invierno_y_demanda_por_sentido(self):
        # T02: viaje «Julio y Agosto» (verano: true) con un GTFS de
        # todo el año solo circula en lunes de julio/agosto (servicio
        # sintético de fechas exactas; antes no se creaba porque el
        # único servicio era «ambos»); y una entrada {stop_id,
        # direccion} en a_demanda_paradas (Parzán, T02-22) guarda la
        # unión en a_demanda_paradas y el detalle en
        # a_demanda_paradas_sentido.
        with tempfile.TemporaryDirectory() as temporal:
            raiz = Path(temporal)
            zip_path = raiz / "gtfs.zip"
            data_dir = raiz / "data"
            archivos = dict(GTFS_FILES)
            # Servicio solo de lunes todo el año: etiqueta «L» y
            # clasificación de verano «ambos» (julio + invierno).
            archivos["calendar.txt"] = (
                "service_id,monday,tuesday,wednesday,thursday,friday,"
                "saturday,sunday,start_date,end_date\n"
                "servicio-1,1,0,0,0,0,0,0,20260101,20271231\n")
            archivos["calendar_dates.txt"] = (
                "service_id,date,exception_type\n")
            escribir_zip(zip_path, archivos)
            data_dir.mkdir()
            (data_dir / "correcciones_gtfs.json").write_text(
                json.dumps({
                    "a_demanda_paradas": {"T01": {"T01-01": [
                        {"stop_id": "parada-1", "direccion": 0},
                        "parada-2",
                    ]}},
                    "telefonos_demanda": {"T01": "600 000 000"},
                    "horarios": {"T01": {"T01-01": {"viajes": [
                        {"dias": ["L"], "direccion": 0,
                         "paradas": [
                             {"hora": "08:00", "stop_id": "parada-1"},
                             {"hora": "08:30", "stop_id": "parada-2"}]},
                        {"dias": ["L"], "direccion": 0,
                         "verano": True,
                         "paradas": [
                             {"hora": "09:00", "stop_id": "parada-1"},
                             {"hora": "09:30", "stop_id": "parada-2"}]},
                    ]}}},
                }),
                encoding="utf-8",
            )
            convertir_gtfs("T01", zip_path, data_dir)
            t01 = cargar_datasets_gtfs(data_dir)["T01"]
            horas = {r["departure_time"]
                     for r in t01["schedule"]["stop_times"]}
            self.assertIn("08:00:00", horas)
            self.assertIn("09:00:00", horas)
            # El viaje de verano solo tiene fechas en julio/agosto.
            from app.dominio.horarios import servicio_activo_gtfs
            servicios_verano = {
                r["service_id"] for r in t01["schedule"]["stop_times"]
                if r["departure_time"] == "09:00:00"}
            self.assertEqual(len(servicios_verano), 1)
            servicio = servicios_verano.pop()
            self.assertTrue(servicio_activo_gtfs(
                servicio, date(2026, 7, 6), t01["schedule"]))
            self.assertFalse(servicio_activo_gtfs(
                servicio, date(2026, 12, 7), t01["schedule"]))
            ruta = t01["map"]["routes"]["ruta-1"]
            self.assertEqual(ruta["a_demanda_paradas"],
                             ["parada-1", "parada-2"])
            self.assertEqual(ruta["a_demanda_paradas_sentido"],
                             {"parada-1": [0]})

    def test_reimporta_t04_real_aplicando_correcciones_del_pdf(self):
        # Reimportar la T04 desde el ZIP GTFS real con el registro
        # duradero (data/correcciones_gtfs.json) reconstruye las 19
        # rutas del PDF oficial (Horarios_T04__1.pdf, a 16 de
        # noviembre de 2026) con sus horas (el GTFS trae las
        # intermedias interpoladas), marca las 3 líneas a la demanda
        # enteras y las 8 con paradas a la demanda con el teléfono
        # 976 225 723, y añade la parada «Huesca. P. Bus / frente
        # estación de autobuses». Las 19 rutas GTFS están en el PDF:
        # ninguna se elimina. Las variantes no lectivas de T04-21,
        # T04-25 y T04-26 no existen en el GTFS y se añaden (lectivo
        # por viaje). Si el ZIP real no está, se salta.
        import shutil

        repo = Path(__file__).resolve().parents[1]
        zip_real = (
            repo.parent / "user" / "files" /
            "20261203_050107_AUTOBUSES_DEL_GOBIERNO_DE_ARAGON_0_746c.zip"
        )
        if not zip_real.is_file():
            self.skipTest("ZIP GTFS real no disponible")
        with tempfile.TemporaryDirectory() as temporal:
            data_dir = Path(temporal) / "data"
            data_dir.mkdir()
            shutil.copy(
                repo / "data" / "correcciones_gtfs.json",
                data_dir / "correcciones_gtfs.json",
            )
            resumen = convertir_gtfs("T04", zip_real, data_dir)
            t04 = cargar_datasets_gtfs(data_dir)["T04"]

            self.assertEqual(resumen["rutas"], 19)
            self.assertEqual(resumen["rutas_corregidas"], 19)
            # 64 expediciones del PDF expandidas por día de servicio.
            self.assertEqual(resumen["viajes"], 303)
            self.assertEqual(resumen["rutas_eliminadas"], 0)
            self.assertEqual(resumen["viajes_eliminados"], 0)
            self.assertEqual(resumen["paradas_nuevas"], 1)
            self.assertEqual(
                {info["short_name"] for info in t04["map"]["routes"].values()},
                {"T04-{:02d}".format(n) for n in range(1, 8)}
                | {"T04-{}".format(n) for n in range(20, 29) if n != 24}
                | {"T04-{}".format(n) for n in range(50, 54)},
            )
            # Demanda por línea entera con su teléfono; demanda por
            # parada en 8 líneas (17 pares).
            rutas = t04["map"]["routes"]
            for info in rutas.values():
                if info["short_name"] in ("T04-51", "T04-52", "T04-53"):
                    self.assertTrue(info["a_demanda"], info["short_name"])
                    self.assertEqual(
                        info["telefono_reserva"], "976 225 723",
                        info["short_name"])
                else:
                    self.assertFalse(
                        info.get("a_demanda", False), info["short_name"])
            pares = sum(len(i.get("a_demanda_paradas") or [])
                        for i in rutas.values())
            lineas_demanda = sum(
                1 for i in rutas.values() if i.get("a_demanda_paradas"))
            self.assertEqual((lineas_demanda, pares), (8, 17))
            # Parada nueva: Huesca. P. Bus en la T04-25 dir. 0.
            paradas_t04_25 = t04["map"]["stops"]["T04-25"]
            p_bus = next(
                p for p in paradas_t04_25
                if p["id"] == "corr-t04-huesca-p-bus")
            self.assertEqual(
                p_bus["name"],
                "Huesca. P. Bus / frente estación de autobuses")
            self.assertAlmostEqual(p_bus["lat"], 42.1337222, places=5)
            self.assertAlmostEqual(p_bus["lon"], -0.4096834, places=5)
            # Primeras salidas por línea y sentido según el PDF.
            salidas = {}
            por_trip = {}
            for paso in t04["schedule"]["stop_times"]:
                por_trip.setdefault(paso["trip_id"], []).append(paso)
            rutas_horario = t04["schedule"]["routes"]
            for trip_id, pasos in por_trip.items():
                primero = min(pasos, key=lambda p: int(p["stop_sequence"]))
                nombre = rutas_horario[primero["route_id"]]["short_name"]
                salidas.setdefault(
                    (nombre, primero["direction_id"]), set()
                ).add(primero["departure_time"][:5])
            self.assertEqual(salidas[("T04-01", "0")], {"08:00"})
            self.assertEqual(salidas[("T04-01", "1")], {"19:00"})
            self.assertEqual(salidas[("T04-20", "0")], {"09:10", "16:00"})
            self.assertEqual(salidas[("T04-20", "1")], {"08:10", "17:00"})
            self.assertEqual(salidas[("T04-21", "0")], {"06:50"})
            self.assertEqual(salidas[("T04-23", "1")], {"11:00"})
            self.assertEqual(salidas[("T04-25", "0")], {"06:25", "07:25"})
            self.assertEqual(salidas[("T04-26", "1")], {"14:28", "14:45"})
            self.assertEqual(salidas[("T04-27", "1")], {"18:35"})
            # Lectivo/no lectivo (T04-21 06:50): la lectiva circula el
            # miércoles 2026-12-09 y no el 2026-12-23; la no lectiva
            # al revés; con 16 y 14 paradas respectivamente.
            horario = t04["schedule"]
            lectiva = self._instancias_activas(
                horario, "corr-T04-T04-21-0-000", "06:50", date(2026, 12, 9))
            self.assertEqual(
                self._instancias_activas(
                    horario, "corr-T04-T04-21-0-000", "06:50",
                    date(2026, 12, 23)),
                [])
            no_lectiva = self._instancias_activas(
                horario, "corr-T04-T04-21-0-001", "06:50", date(2026, 12, 23))
            self.assertEqual(
                self._instancias_activas(
                    horario, "corr-T04-T04-21-0-001", "06:50",
                    date(2026, 12, 9)),
                [])
            self.assertEqual(len(lectiva), 1)
            self.assertEqual(len(no_lectiva), 1)
            conteos = {}
            for trip_id in lectiva + no_lectiva:
                conteos[trip_id] = sum(
                    1 for p in horario["stop_times"]
                    if p["trip_id"] == trip_id)
            self.assertEqual(conteos[lectiva[0]], 16)
            self.assertEqual(conteos[no_lectiva[0]], 14)

    def test_servicios_fusionados_fechas_exactas(self):
        # T06/T07: el GTFS fusiona patrones (LXV lectivo, LX no
        # lectivo, DF de otra concesión que revela los festivos).
        # Un viaje LX y uno DF deben circular en sus fechas exactas
        # (servicio sintético), y el LMXJV no en festivos.
        with tempfile.TemporaryDirectory() as temporal:
            raiz = Path(temporal)
            zip_path = raiz / "gtfs.zip"
            data_dir = raiz / "data"
            archivos = dict(GTFS_FILES)
            archivos["calendar.txt"] = (
                "service_id,monday,tuesday,wednesday,thursday,friday,"
                "saturday,sunday,start_date,end_date\n"
                # LXV lectivo fusionado (fechas por excepción)
                "svc-lxv,0,0,0,0,0,0,0,20261203,20270103\n"
                # DF de otra concesión: domingos + festivos 7/8/25/1
                "svc-df,0,0,0,0,0,0,0,20261203,20270103\n")
            excepciones = ["service_id,date,exception_type"]
            for fecha in ("20261204", "20261209", "20261211", "20261214",
                          "20261216", "20261218", "20261221"):
                excepciones.append(f"svc-lxv,{fecha},1")
            for fecha in ("20261206", "20261207", "20261208", "20261213",
                          "20261220", "20261225", "20261227", "20270101",
                          "20270103"):
                excepciones.append(f"svc-df,{fecha},1")
            archivos["calendar_dates.txt"] = "\n".join(excepciones) + "\n"
            archivos["trips.txt"] = (
                "route_id,service_id,trip_id,trip_headsign,direction_id\n"
                "ruta-1,svc-lxv,viaje-1,Zaragoza,0\n"
                "ruta-1,svc-df,viaje-2,Zaragoza,0\n")
            archivos["stop_times.txt"] = (
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                "viaje-1,08:00:00,08:00:00,parada-1,1\n"
                "viaje-1,08:30:00,08:30:00,parada-2,2\n"
                "viaje-2,10:00:00,10:00:00,parada-1,1\n"
                "viaje-2,10:30:00,10:30:00,parada-2,2\n")
            escribir_zip(zip_path, archivos)
            data_dir.mkdir()
            (data_dir / "correcciones_gtfs.json").write_text(
                json.dumps({"horarios": {"T01": {"T01-01": {"viajes": [
                    {"dias": ["L", "X"], "direccion": 0, "paradas": [
                        {"hora": "08:00", "stop_id": "parada-1"},
                        {"hora": "08:30", "stop_id": "parada-2"}]},
                    {"dias": ["DF"], "direccion": 0, "paradas": [
                        {"hora": "10:00", "stop_id": "parada-1"},
                        {"hora": "10:30", "stop_id": "parada-2"}]},
                    {"dias": ["L", "M", "X", "J", "V"], "direccion": 0,
                     "paradas": [
                         {"hora": "12:00", "stop_id": "parada-1"},
                         {"hora": "12:30", "stop_id": "parada-2"}]},
                ]}}}}),
                encoding="utf-8")
            convertir_gtfs("T01", zip_path, data_dir)
            horario = cargar_datasets_gtfs(data_dir)["T01"]["schedule"]
            from app.dominio.horarios import servicio_activo_gtfs

            def activo(hora, fecha):
                servicios = {r["service_id"] for r in horario["stop_times"]
                             if r["departure_time"] == hora}
                return any(servicio_activo_gtfs(s, fecha, horario)
                           for s in servicios)

            # LX: lunes/miércoles laborables, no festivo ni viernes.
            self.assertTrue(activo("08:00:00", date(2026, 12, 14)))
            self.assertTrue(activo("08:00:00", date(2026, 12, 23)))
            self.assertFalse(activo("08:00:00", date(2026, 12, 7)))
            self.assertFalse(activo("08:00:00", date(2026, 12, 11)))
            # DF: domingos y festivos, no laborables.
            self.assertTrue(activo("10:00:00", date(2026, 12, 6)))
            self.assertTrue(activo("10:00:00", date(2026, 12, 8)))
            self.assertFalse(activo("10:00:00", date(2026, 12, 9)))
            # LMXJV: laborables no festivos.
            self.assertTrue(activo("12:00:00", date(2026, 12, 9)))
            self.assertFalse(activo("12:00:00", date(2026, 12, 8)))
            self.assertFalse(activo("12:00:00", date(2026, 12, 25)))


if __name__ == "__main__":
    unittest.main()
