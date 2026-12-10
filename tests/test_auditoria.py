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
  por expediente (2.012 expediciones), y exige 0 discrepancias.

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
CONCESIONES = ("T01", "T04", "T05", "T12", "T13", "T14")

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
                      "T12-52", "T12-54", "T12-55")}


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


FICHEROS_SOLO_T04 = {
    # La T04 solo existe en la v2 (decisión de Daniel, 2026-12-10):
    # sus tres datasets se reconstruyeron desde el PDF oficial solo
    # en la v2, y las correcciones T04 solo están en la v2. Son los
    # únicos ficheros de data/ que pueden diferir de la v1.
    "correcciones_gtfs.json",
    "gtfs_t04_lookup.json.gz.b64",
    "gtfs_t04_map.json.gz.b64",
    "gtfs_t04_timetable.json.gz.b64",
}

# Claves de correcciones_gtfs.json que son diccionarios por concesión.
_CORRECCIONES_POR_CONCESION = (
    "fuentes", "telefonos_demanda", "a_demanda", "a_demanda_paradas",
    "horarios", "notas_reserva", "eliminadas",
)


def _correcciones_sin_t04(datos):
    """Copia de correcciones_gtfs.json sin nada de la T04.

    Quita la clave «T04» de los diccionarios por concesión y las
    paradas nuevas con stop_id «corr-t04-*». La «descripcion» se
    deja como está: se comprueba aparte (la v2 es la v1 más frases
    solo de T04). La misma regla vive en scripts/auditar_paridad.py
    (``_resumen_correcciones_sin_t04``) para el resumen.
    """
    copia = json.loads(json.dumps(datos, ensure_ascii=False))
    for clave in _CORRECCIONES_POR_CONCESION:
        if isinstance(copia.get(clave), dict):
            copia[clave].pop("T04", None)
    copia["paradas_nuevas"] = [
        p for p in (copia.get("paradas_nuevas") or [])
        if not str(p.get("stop_id") or "").startswith("corr-t04-")
    ]
    return copia


class FicherosDeDatosTests(unittest.TestCase):
    def test_ficheros_de_datos_identicos_a_la_v1_salvo_t04(self):
        """Los datasets y correcciones de la v2 son los mismos de
        la v1, salvo la T04 (solo en la v2 por decisión de Daniel,
        2026-12-10): sus tres datasets reconstruidos desde el PDF
        y sus correcciones. Cualquier otra diferencia es un fallo.
        """
        v1 = sorted((V1_ROOT / "data").glob("*"))
        v2 = sorted((RAIZ / "data").glob("*"))
        self.assertEqual([p.name for p in v1], [p.name for p in v2])
        for p1, p2 in zip(v1, v2):
            if p1.name in FICHEROS_SOLO_T04:
                continue
            h1 = hashlib.sha256(p1.read_bytes()).hexdigest()
            h2 = hashlib.sha256(p2.read_bytes()).hexdigest()
            self.assertEqual(h1, h2, f"data/{p1.name} distinto de la v1")
        # correcciones_gtfs.json: la ÚNICA diferencia es la T04.
        c1 = json.loads((V1_ROOT / "data" / "correcciones_gtfs.json")
                        .read_text(encoding="utf-8"))
        c2 = json.loads((RAIZ / "data" / "correcciones_gtfs.json")
                        .read_text(encoding="utf-8"))
        desc1, desc2 = c1["descripcion"], c2["descripcion"]
        self.assertTrue(
            desc2.startswith(desc1),
            "descripcion v2 no es la v1 más frases de T04")
        resto = desc2[len(desc1):]
        self.assertTrue(resto.strip(), "descripcion v2 sin añadido T04")
        self.assertEqual(
            set(re.findall(r"T\d{2}", resto)), {"T04"},
            f"descripcion v2 menciona otras concesiones: {resto[:200]!r}")
        c1["descripcion"] = c2["descripcion"] = ""
        self.assertEqual(_correcciones_sin_t04(c2), c1,
                         "correcciones distintas en algo que no es T04")
        # Los datasets T04 de la v2 son la reconstrucción desde el
        # PDF: 19 rutas, 303 viajes y la parada nueva del P. Bus.
        mapa_t04 = json.loads(gzip.decompress(base64.b64decode(
            (RAIZ / "data" / "gtfs_t04_map.json.gz.b64")
            .read_text(encoding="utf-8"))))
        self.assertEqual(len(mapa_t04["routes"]), 19)
        self.assertTrue(any(
            p.get("id") == "corr-t04-huesca-p-bus"
            for paradas in mapa_t04["stops"].values() for p in paradas))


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
        self.assertEqual(disponibles, ["T01", "T04", "T05", "T12", "T13", "T14"])
        for codigo, entrada in entradas.items():
            if codigo not in disponibles:
                self.assertEqual(entrada["estado"], "En preparación")

    def test_tiempo_real_solo_t05(self):
        self.assertEqual(ds_mod.CONCESIONES_CON_TIEMPO_REAL, frozenset({"T05"}))
        self.assertEqual(set(cfg.FUENTES_GTFSRT_POR_CONCESION.keys()), {"T05"})
        estado = self.client.get("/api/v2/estado").get_json()
        self.assertEqual(estado["tiempo_real_concesiones"], ["T05"])
        self.assertEqual(sorted(estado["concesiones_revisadas"]),
                         ["T01", "T04", "T05", "T12", "T13", "T14"])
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
        """La auditoria v1 <-> v2 (2.012 expediciones) da 0 discrepancias."""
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
            # 45 casos antes; 41 ahora: los 4 casos (v1) de la T04
            # (T04-21 lectiva/no lectiva, T04-25 07:25 y Vicién) ya
            # no se comparan con la v1 — la T04 solo existe en la
            # v2 y se verifica solo allí.
            self.assertIn("Casos nombrados: 41/41", proc.stdout)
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
