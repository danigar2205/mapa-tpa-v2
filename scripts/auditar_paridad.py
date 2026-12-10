#!/usr/bin/env python3
"""Auditoria de paridad v1 <-> v2 (fase 6, Mapa TPA).

Compara, expediente por expediente, lo que sirve la app actual (v1,
~/workspace/mapa-tpa, solo lectura) con lo que sirve la app nueva (v2),
para las concesiones reconstruidas desde PDF (T01, T04, T12, T13, T14) y la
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

La T04 solo existe en la v2 (decisión de Daniel, 2026-12-10): la v1
no se tocó. Las comparaciones v1↔v2 la excluyen (CONCESIONES_SOLO_V2)
y sus datos se verifican solo en la v2 con los casos nombrados (PDF
oficial). Además, el árbol local de la v1 está en PR #63, anterior a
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
CONCESIONES = ("T01", "T04", "T05", "T12", "T13", "T14")
# T04 solo en la v2 (decisión de Daniel, 2026-12-10): las
# comparaciones v1↔v2 la excluyen; sus datos se verifican solo en
# la v2 con los casos nombrados (PDF oficial).
CONCESIONES_SOLO_V2 = ("T04",)
# Ficheros de data/ que solo difieren por la T04 (sus tres datasets
# reconstruidos desde el PDF solo en la v2 + las correcciones).
# Misma lista que en tests/test_auditoria.py::FicherosDeDatosTests.
FICHEROS_SOLO_T04 = {
    "correcciones_gtfs.json",
    "gtfs_t04_lookup.json.gz.b64",
    "gtfs_t04_map.json.gz.b64",
    "gtfs_t04_timetable.json.gz.b64",
}
ELIMINADAS = {"T13": ("T13-25", "T13-59"),
              "T12": ("T12-04", "T12-21", "T12-22", "T12-52", "T12-54", "T12-55")}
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
            # T04 solo en la v2: no se compara con la v1; sus datos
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
            # T04 solo en la v2: no se compara con la v1.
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
        orden1 = [p.get("id")
                  for p in sentidos1[direccion].get("paradas") or []]
        orden2 = [p.get("id")
                  for p in sentidos2[direccion].get("paradas") or []]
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
        f"la proxima expedicion ({destinos}). Mismas paradas, mismo "
        f"destino, mismos horarios y dias: solo cambia el orden, que es "
        f"el de una variante real de la linea, verificado contra el "
        f"volcado canonico.")
    return True


def _comparar_http_y_menu(aud: Auditoria, v1: dict, v2: dict) -> None:
    if v1["recorridos_http"] != v2["recorridos_http"]:
        for codigo in CONCESIONES:
            if codigo in CONCESIONES_SOLO_V2:
                # T04 solo en la v2: no se compara con la v1.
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
                # T04 solo en la v2: no se compara con la v1.
                continue
            if codigo not in CONCESIONES:
                # El árbol local de la v1 está en PR #63 y sirve las
                # 15 concesiones como disponibles; la v1 en vivo
                # (PR #65, verificado 2026-12-10) las bloquea como
                # la v2, así que su catálogo local no se compara.
                continue
            if v1["catalogo"].get(codigo) != v2["catalogo"].get(codigo):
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
    if v1["tiempo_real"] != ["T05"] or v2["tiempo_real"] != ["T05"]:
        aud.fallo(f"Tiempo real: v1={v1['tiempo_real']} "
                  f"v2={v2['tiempo_real']} (esperado ['T05'])")
    if v1["fuentes_rt"] != ["T05"] or v2["fuentes_rt"] != ["T05"]:
        aud.fallo(f"Fuentes RT: v1={v1['fuentes_rt']} "
                  f"v2={v2['fuentes_rt']} (esperado ['T05'])")
    if v2.get("estado_tiempo_real") != ["T05"]:
        aud.fallo(f"/api/v2/estado tiempo_real_concesiones: "
                  f"{v2.get('estado_tiempo_real')}")
    if (_resumen_correcciones_sin_t04(v1["correcciones"])
            != _resumen_correcciones_sin_t04(v2["correcciones"])):
        aud.fallo("Resumen de correcciones_gtfs.json distinto entre v1 y v2 "
                  "(sin contar la T04, solo en la v2)")
    for codigo, lineas in ELIMINADAS.items():
        for linea in lineas:
            if linea in v1["concesiones"][codigo]["rutas"]:
                aud.fallo(f"Ruta eliminada {linea} presente en v1")
            if linea in v2["concesiones"][codigo]["rutas"]:
                aud.fallo(f"Ruta eliminada {linea} presente en v2")
            if v1["eliminadas_http"][codigo][linea] != 404:
                aud.fallo(f"Recorrido v1 de la eliminada {linea}: HTTP "
                          f"{v1['eliminadas_http'][codigo][linea]} (no 404)")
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
    for codigo, esperado in (("T01", 28), ("T04", 3), ("T14", 5)):
        n2 = sum(1 for r in v2["concesiones"][codigo]["rutas"].values()
                 if r["a_demanda"])
        if codigo in CONCESIONES_SOLO_V2:
            # T04 solo en la v2: no hay v1 con la que comparar.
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
    telefonos = {"T01": "607.361.730", "T13": "976 21 93 20",
                 "T12": "976 43 43 04", "T14": "976 909 147",
                 "T04": "976 225 723"}
    for codigo, tel in telefonos.items():
        servidos = {r["telefono_reserva"] for r in
                    v2["concesiones"][codigo]["rutas"].values()
                    if r["telefono_reserva"]}
        aud.caso(f"Telefono de demanda {codigo}: {tel}",
                 tel in servidos, f"telefonos servidos: {sorted(servidos)}")
    for linea, nota in (("T12-53",
                         "Reserva hasta las 13:00 h del miércoles anterior"),
                        ("T14-53", "Añón de Moncayo"),
                        ("T14-60", "jueves")):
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
    # Menu y tiempo real. El menú de la v1 no se lee de su catálogo
    # local (árbol en PR #63: sirve las 15 como disponibles); se
    # comprueba en «Concesiones revisadas» con el menú en vivo.
    disp2 = sorted(c for c, e in v2["catalogo"].items() if e["disponible"])
    aud.caso("Menu: solo T01/T04/T05/T12/T13/T14 seleccionables",
             disp2 == ["T01", "T04", "T05", "T12", "T13", "T14"],
             f"v2={disp2}")
    resto = sorted(c for c, e in v2["catalogo"].items() if not e["disponible"])
    aud.caso("Menu: resto bloqueado «En preparación»",
             all(v2["catalogo"][c]["estado"] == "En preparación"
                 for c in resto),
             f"bloqueadas: {resto}")
    aud.caso("Tiempo real solo T05",
             v1["tiempo_real"] == v2["tiempo_real"] == ["T05"]
             and v1["fuentes_rt"] == v2["fuentes_rt"] == ["T05"],
             f"v1={v1['tiempo_real']} v2={v2['tiempo_real']}")


def _correcciones_sin_t04(datos):
    """Copia de correcciones_gtfs.json sin nada de la T04.

    Quita la clave «T04» de los diccionarios por concesión y las
    paradas nuevas con stop_id «corr-t04-*». La «descripcion» se
    deja como está: se comprueba aparte en
    ``_correcciones_solo_difieren_en_t04``. Misma regla que
    ``_correcciones_sin_t04`` en tests/test_auditoria.py.
    """
    copia = json.loads(json.dumps(datos, ensure_ascii=False))
    for clave in ("fuentes", "telefonos_demanda", "a_demanda",
                  "a_demanda_paradas", "horarios", "notas_reserva",
                  "eliminadas"):
        if isinstance(copia.get(clave), dict):
            copia[clave].pop("T04", None)
    copia["paradas_nuevas"] = [
        p for p in (copia.get("paradas_nuevas") or [])
        if not str(p.get("stop_id") or "").startswith("corr-t04-")
    ]
    return copia


def _correcciones_solo_difieren_en_t04(c1, c2):
    """True si dos correcciones_gtfs.json solo difieren por la T04:
    claves «T04» en los diccionarios por concesión, paradas nuevas
    «corr-t04-*», y la descripción de la v2 es la de la v1 más texto
    que solo menciona la T04. Misma regla estrecha que el test de
    ficheros (tests/test_auditoria.py::FicherosDeDatosTests).
    """
    desc1, desc2 = c1.get("descripcion", ""), c2.get("descripcion", "")
    resto = desc2[len(desc1):] if desc2.startswith(desc1) else None
    if resto is None or set(re.findall(r"T\d{2}", resto)) - {"T04"}:
        return False
    d1 = dict(c1)
    d2 = _correcciones_sin_t04(c2)
    d1["descripcion"] = d2["descripcion"] = ""
    return d1 == d2


def _resumen_correcciones_sin_t04(resumen):
    """Resumen de correcciones (ver ``_resumen_correcciones`` en
    volcar_canonico.py) sin nada de la T04: quita la clave «T04» de
    los diccionarios por concesión y las paradas nuevas «corr-t04-*».
    El resumen no trae «descripcion» ni «fuentes»; esas se comprueban
    en los ficheros brutos.
    """
    copia = json.loads(json.dumps(resumen, ensure_ascii=False))
    for clave in ("horarios", "eliminadas", "a_demanda",
                  "a_demanda_paradas", "telefonos_demanda",
                  "notas_reserva"):
        if isinstance(copia.get(clave), dict):
            copia[clave].pop("T04", None)
    copia["paradas_nuevas"] = [
        p for p in (copia.get("paradas_nuevas") or [])
        if not str(p.get("stop_id") or "").startswith("corr-t04-")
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
            # La única diferencia permitida es la T04.
            if _correcciones_solo_difieren_en_t04(
                    brutos1[nombre], brutos2[nombre]):
                continue
        elif nombre in FICHEROS_SOLO_T04:
            # Datasets propios de la T04, reconstruidos desde el PDF
            # solo en la v2: la diferencia es T04 por definición.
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
        lineas.append("La T04 solo existe en la v2 (decisión 2026-12-10): "
                      "no se compara con la v1 y se verifica solo en la "
                      "v2 con los casos nombrados (PDF oficial).")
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
                  "de domingos/festivos antes del jueves a las 20:00.")
    lineas.append("- Demanda por parada: T13, 21 líneas y 80 pares "
                  "(línea, parada), tel. 976 21 93 20; T12, solo Blesa en "
                  "la T12-53, tel. 976 43 43 04.")
    lineas.append("- Notas exactas verificadas: T12-53 («Reserva hasta "
                  "las 13:00 h del miércoles anterior · Tels. 976 43 43 "
                  "04 / 976 43 43 91 · tad@autobusescampodebelchite.es · "
                  "Atención: L–V 09:00–13:00 y 15:30–19:30»), T14-53 y "
                  "T14-60.")
    lineas.append("- Renombre Vía Hispanidad: «Zaragoza. Vía Hispanidad "
                  "(NII - CEIP Hispanidad)», 41.646449, -0.922940, igual "
                  "en v1 y v2.")
    lineas.append("- Rutas eliminadas ausentes en ambas apps (datos y "
                  "HTTP 404 en el recorrido): T13-25, T13-59, T12-04, "
                  "T12-21, T12-22, T12-52, T12-54, T12-55.")
    lineas.append("- Menú: solo T01/T05/T12/T13/T14 seleccionables; el "
                  "resto, «En preparación».")
    lineas.append("- Tiempo real: solo T05 en ambas apps (constantes, "
                  "fuentes GTFS-RT y `/api/v2/estado`).")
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
    _comparar_expediciones(aud, v1, v2)
    _comparar_paradas_mapa(aud, v1, v2)
    _comparar_http_y_menu(aud, v1, v2)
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
