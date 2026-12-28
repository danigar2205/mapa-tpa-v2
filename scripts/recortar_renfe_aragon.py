#!/usr/bin/env python3
"""Recorta el GTFS de Renfe Larga Distancia/Media Distancia a Aragón.

Uso:
    python3 scripts/recortar_renfe_aragon.py <zip_gtfs_ld> [salida.json]
        [--cercanias data/cercanias_c1.json]

Solo entran trenes Regional, Avant (AVANT en el GTFS) y AVE con al
menos 2 paradas en estaciones aragonesas: un trayecto que se pueda
hacer entero dentro de Aragón. Intercity, AVLO, AVE Euromed y
AVANT EXP quedan fuera (en el zip de 2026-12-19 ninguno da un
trayecto interno: como mucho paran una vez en Aragón). De cada
viaje se guardan SOLO sus paradas aragonesas, con
``viene_de_fuera``/``continua_fuera_de_aragon`` si el tren empieza o
sigue fuera: ninguna estación de fuera entra en los datos, así que
ninguna puede salir en el buscador ni en el planificador.

Las 83 estaciones aragonesas van en una lista explícita
(``ESTACIONES_ARAGON``): es la forma de garantizar que no se cuela
ninguna de fuera por un recorte geográfico aproximado. Si Renfe
añade una estación aragonesa nueva hay que añadirla aquí a mano.

Ramas/duplicados del propio GTFS LD: el mismo número de tren en la
misma fecha puede venir en varias variantes (ramas que se unen, o
relaciones comerciales que se solapan, p. ej. en la línea de
Teruel). Se fusionan en un solo viaje las variantes cuyas paradas
aragonesas son idénticas o compatibles (subconjunto con las mismas
horas, admitiendo la diferencia de llegada/salida en la estación
donde una rama termina y la otra sigue, como el AVE 3272 en
Delicias). Las variantes con horas contradictorias en una misma
estación (relaciones de Teruel: el mismo número pasa por
Encinacorba a dos horas distintas según la relación) NO se
fusionan a la fuerza: quedan como viajes distintos con el mismo
número, y la API deduplica la salida cuando coinciden estación,
número y hora.

Cruce con Cercanías C1 (``--cercanias``): muchos trenes que el GTFS
de Cercanías enseña como C1 son en realidad Regionales que siguen
más allá de Casetas/Miraflores (mismo número de tren, misma fecha y
mismas horas en las estaciones comunes). Esos viajes C1 se marcan
en ``c1_suprimidos`` para que la API enseñe el tren una sola vez,
como Regional y con su recorrido aragonés completo. Si el tramo
C1 prolonga el Regional (18502/18515: el Regional termina/empieza
en Delicias y el mismo tren sigue como C1 hasta/desde Miraflores),
las paradas C1 se cosen al viaje Regional.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
import zipfile
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

ATRIBUCION = "Datos: Renfe Operadora, CC BY 4.0"

# Tipos aprobados: nombre en el GTFS LD -> tipo_tren de la API.
TIPOS = {"Regional": "Regional", "AVANT": "Avant", "AVE": "AVE"}

# Las 83 estaciones de Renfe en Aragón (códigos del GTFS), por
# corredores. Verificado contra stops.txt del zip 2026-12-19: son
# todas las que algún Regional/Avant/AVE usa en Aragón y ninguna
# está fuera (Barracas/Segorbe son de Castellón, Faió de Tarragona,
# Cortes/Ribaforada/Tudela de Navarra, Santa María de Huerta de
# Soria: no están).
ESTACIONES_ARAGON = [
    # Zaragoza ciudad y C1
    "70800", "70801", "04040", "70806", "70807", "71100",
    # Zaragoza-Gallur (hacia Logroño/Pamplona)
    "81210", "81209", "81208", "81207", "81206",
    # Zaragoza-Calatayud-Ariza (hacia Madrid)
    "70706", "70705", "70704", "70703", "70702", "70701", "70700",
    "70607", "70606", "70605", "70604", "70603", "70602", "70600",
    "70505", "70504", "70503", "70502", "70501", "70500", "70405",
    # Zaragoza-Huesca-Canfranc y Huesca-Lleida
    "78005", "78200", "78201", "78203", "78301", "78302",
    "74200", "74204", "74206", "74207", "74208", "74209",
    "74211", "74213", "74214", "74216", "74217",
    # Zaragoza-Caspe (hacia Barcelona)
    "71103", "71105", "71108", "71200", "71201", "71204",
    "71205", "71206", "71207",
    # Zaragoza-Teruel (hacia Valencia)
    "67004", "67007", "67009", "67010", "67011", "67013", "67014",
    "67015", "67016", "67017", "67018", "67019", "67020", "67021",
    "67100", "67101", "67113", "67103", "67105", "67107",
    "67200", "67203", "67205", "67206", "67207",
]

# Nombre para enseñar / localidad / nombre corto, como en
# scripts/recortar_cercanias_c1.py para las 6 de la C1 (mismo id,
# mismo nombre: es la misma estación). El resto se deriva del
# nombre oficial: «<oficial>. Estación de tren».
NOMBRES = {
    "70800": ("Casetas. Estación de tren", "Casetas", "Casetas"),
    "70801": ("Utebo. Estación de tren", "Utebo", "Utebo"),
    "04040": ("Zaragoza. Delicias (tren C1)", "Zaragoza",
              "Zaragoza Delicias"),
    "70806": ("Zaragoza. Portillo (tren C1)", "Zaragoza",
              "Zaragoza-Portillo"),
    "70807": ("Zaragoza. Goya (tren C1)", "Zaragoza", "Zaragoza-Goya"),
    "71100": ("Zaragoza. Miraflores (tren C1)", "Zaragoza",
              "Zaragoza-Miraflores"),
}

# Localidad cuando el nombre oficial es compuesto y la primera
# parte no es la localidad buscable tal cual.
LOCALIDADES = {
    "70700": "Ricla",
    "70603": "Paracuellos de la Ribera",
    "70405": "Monreal de Ariza",
    "70502": "Alhama de Aragón",
    "70704": "Rueda de Jalón",
    "71108": "La Zaida",
    "71200": "La Puebla de Híjar",
    "78301": "Monzón",
    "67100": "Caminreal",
    "67105": "Santa Eulalia del Campo",
    "67113": "Monreal del Campo",
    "67203": "Puebla de Valverde",
    "74207": "Santa María y la Peña",
    "74209": "Caldearenas",
    "74214": "Castiello de Jaca",
}


def _filas(zf, nombre):
    """Filas CSV de un fichero del zip, sin espacios de relleno."""
    with zf.open(nombre) as fichero:
        texto = io.TextIOWrapper(fichero, encoding="utf-8-sig",
                                 newline="")
        for fila in csv.DictReader(texto):
            yield {
                (clave or "").strip(): (valor.strip()
                                        if isinstance(valor, str)
                                        else valor)
                for clave, valor in fila.items() if clave
            }


def _segundos(hora):
    try:
        horas, minutos, segundos = (int(p) for p in hora.split(":"))
    except (AttributeError, ValueError):
        return None
    return horas * 3600 + minutos * 60 + segundos


def _fecha(texto):
    return date(int(texto[:4]), int(texto[4:6]), int(texto[6:8]))


def _fechas_servicio(fila, excepciones):
    """Fechas concretas de un service_id (calendar + calendar_dates).

    En el GTFS LD cada service_id es un rango diario (todos los
    días de la semana a 1) con excepciones de tipo 2 (no circula)
    en calendar_dates; se expande el caso general igualmente.
    """
    try:
        desde = _fecha(fila["start_date"])
        hasta = _fecha(fila["end_date"])
    except (KeyError, ValueError, IndexError):
        return []
    dias = [fila.get(dia) == "1" for dia in (
        "monday", "tuesday", "wednesday", "thursday", "friday",
        "saturday", "sunday")]
    fechas = []
    actual = desde
    while actual <= hasta:
        if dias[actual.weekday()]:
            fechas.append(actual)
        actual += timedelta(days=1)
    quitadas, anadidas = excepciones.get(
        fila.get("service_id"), (set(), set()))
    fechas = [f for f in fechas if f not in quitadas]
    for fecha in sorted(anadidas):
        if fecha not in fechas:
            fechas.append(fecha)
    return sorted(fechas)


def _localidad(estacion_id, nombre_oficial):
    if estacion_id in LOCALIDADES:
        return LOCALIDADES[estacion_id]
    # «Monzón-Río Cinca» -> Monzón; «Huesca» -> Huesca.
    return nombre_oficial.split("-")[0].strip()


def _fusionables(paradas_a, paradas_b):
    """¿Dos variantes del mismo tren se pueden coser en un viaje?

    Sí si una variante es subconjunto de la otra en estaciones
    (rama que termina donde la otra sigue, o la misma rama
    repetida) y en cada estación común las horas coinciden o
    difieren como mucho 5 min (la rama que termina en Delicias
    pone llegada=salida y la que sigue pone la salida real unos
    minutos después). No si cada variante tiene paradas que la
    otra no tiene: en la línea de Teruel eso son relaciones
    comerciales distintas que se solapan y coserlas inventaría un
    recorrido imposible (Cariñena -> Villarreal -> Encinacorba).
    """
    estaciones_a = {p[0] for p in paradas_a}
    estaciones_b = {p[0] for p in paradas_b}
    if not (estaciones_a <= estaciones_b
            or estaciones_b <= estaciones_a):
        return None
    por_estacion = {}
    for paradas in (paradas_a, paradas_b):
        for estacion_id, llegada, salida in paradas:
            previa = por_estacion.get(estacion_id)
            if previa is None:
                por_estacion[estacion_id] = [llegada, salida]
                continue
            for indice, valor in enumerate((llegada, salida)):
                if valor is None:
                    continue
                if previa[indice] is None:
                    previa[indice] = valor
                elif abs(previa[indice] - valor) > 300:
                    return None
                elif indice == 0:
                    previa[indice] = min(previa[indice], valor)
                else:
                    previa[indice] = max(previa[indice], valor)
    union = sorted(
        ([estacion_id, llegada, salida]
         for estacion_id, (llegada, salida) in por_estacion.items()),
        key=lambda p: (p[1] if p[1] is not None else p[2],
                       p[2] if p[2] is not None else p[1]))
    orden = [p[0] for p in union]
    for paradas in (paradas_a, paradas_b):
        secuencia = [p[0] for p in paradas]
        posiciones = [orden.index(e) for e in secuencia]
        if posiciones != sorted(posiciones):
            return None
    # Horas no decrecientes en la unión (salida de una <= llegada
    # de la siguiente, admitiendo el mismo minuto).
    anterior = None
    for _estacion, llegada, salida in union:
        if anterior is not None and llegada is not None \
                and llegada < anterior:
            return None
        anterior = salida if salida is not None else llegada
    return union


def _numero_c1(trip_id):
    """Número de tren de un trip_id C1 («7051V15646C1» -> «15646»)."""
    coincidencia = re.match(r"\d{4}[A-Z](\d+)C1$", str(trip_id or ""))
    return coincidencia.group(1).lstrip("0") if coincidencia else None


def recortar(ruta_zip, ruta_cercanias=None):
    aragon = set(ESTACIONES_ARAGON)
    with zipfile.ZipFile(ruta_zip) as zf:
        rutas = {}
        for fila in _filas(zf, "routes.txt"):
            rutas[fila["route_id"]] = fila.get("route_short_name") or ""

        estaciones = {}
        nombres_todas = {}
        for fila in _filas(zf, "stops.txt"):
            nombres_todas[fila.get("stop_id")] = " ".join(
                (fila.get("stop_name") or "").split())
            if fila.get("stop_id") not in aragon:
                continue
            oficial = " ".join((fila.get("stop_name") or "").split())
            if fila["stop_id"] in NOMBRES:
                nombre, localidad, corto = NOMBRES[fila["stop_id"]]
            else:
                nombre = oficial + ". Estación de tren"
                localidad = _localidad(fila["stop_id"], oficial)
                corto = oficial
            estaciones[fila["stop_id"]] = {
                "id": fila["stop_id"],
                "stop_id": "renfe:" + fila["stop_id"],
                "nombre": nombre,
                "nombre_oficial": oficial,
                "nombre_corto": corto,
                "localidad": localidad,
                "lat": float(fila["stop_lat"]),
                "lon": float(fila["stop_lon"]),
                "orden": ESTACIONES_ARAGON.index(fila["stop_id"]),
                "tipos": [],
            }
        faltan = [e for e in ESTACIONES_ARAGON if e not in estaciones]
        if faltan:
            raise SystemExit("Faltan estaciones en stops.txt: "
                             + ", ".join(faltan))

        excepciones = defaultdict(lambda: (set(), set()))
        if "calendar_dates.txt" in zf.namelist():
            for fila in _filas(zf, "calendar_dates.txt"):
                try:
                    fecha = _fecha(fila["date"])
                except (KeyError, ValueError, IndexError):
                    continue
                quitadas, anadidas = excepciones[fila["service_id"]]
                if fila.get("exception_type") == "2":
                    quitadas.add(fecha)
                elif fila.get("exception_type") == "1":
                    anadidas.add(fecha)
        calendario = {}
        for fila in _filas(zf, "calendar.txt"):
            calendario[fila["service_id"]] = _fechas_servicio(
                fila, excepciones)

        viajes_base = {}
        for fila in _filas(zf, "trips.txt"):
            viajes_base[fila["trip_id"]] = fila

        # Paradas de cada viaje: todas (para saber si viene/sigue
        # fuera) pero solo se guardan las aragonesas.
        paradas_por_viaje = defaultdict(list)
        for fila in _filas(zf, "stop_times.txt"):
            if fila.get("trip_id") in viajes_base:
                paradas_por_viaje[fila["trip_id"]].append(fila)

    # Expansión por fecha y filtrado a trayectos internos.
    descartados = Counter()
    variantes = []  # una por (viaje LD, fecha) con >=2 paradas en Aragón
    for trip_id, base in viajes_base.items():
        tipo_gtfs = rutas.get(base.get("route_id"), "")
        todas = sorted(
            paradas_por_viaje.get(trip_id, []),
            key=lambda f: int(f.get("stop_sequence") or 0))
        en_aragon = [p for p in todas if p.get("stop_id") in aragon]
        if not en_aragon:
            continue
        if tipo_gtfs not in TIPOS:
            descartados["tipo_no_aprobado_" + (tipo_gtfs or "?")] += 1
            continue
        if len(en_aragon) < 2:
            descartados["una_sola_parada_en_aragon_" + tipo_gtfs] += 1
            continue
        fechas = calendario.get(base.get("service_id"), [])
        if not fechas:
            descartados["sin_fecha"] += 1
            continue
        paradas = [[p["stop_id"], _segundos(p.get("arrival_time")),
                    _segundos(p.get("departure_time"))]
                   for p in en_aragon]
        numero = (base.get("trip_short_name") or "").lstrip("0") or "0"
        for fecha in fechas:
            variantes.append({
                "trip_id": trip_id,
                "route_id": base["route_id"],
                "tipo_tren": TIPOS[tipo_gtfs],
                "numero_tren": numero,
                "fecha": fecha.isoformat(),
                "viene_de_fuera": todas[0]["stop_id"] not in aragon,
                "continua_fuera_de_aragon":
                    todas[-1]["stop_id"] not in aragon,
                # Destino/origen reales completos aunque estén
                # fuera de Aragón (Daniel, 2026-12-28: destino
                # Gallur no, Logroño/Pamplona/Vitoria sí). Solo
                # el nombre final, sin paradas de fuera.
                "destino_real": nombres_todas.get(
                    todas[-1]["stop_id"]),
                "origen_real": nombres_todas.get(
                    todas[0]["stop_id"]),
                "accesible": base.get("wheelchair_accessible") == "1",
                "paradas": [list(p) for p in paradas],
            })

    # Fusión de ramas por (fecha, número, tipo).
    por_tren = defaultdict(list)
    for variante in variantes:
        por_tren[(variante["fecha"], variante["numero_tren"],
                   variante["tipo_tren"])].append(variante)
    viajes = []
    fusionadas = 0
    for (fecha, numero, tipo), grupo in sorted(por_tren.items()):
        # Primero las variantes con más paradas: la unión crece
        # desde la más completa y absorbe subconjuntos.
        grupo.sort(key=lambda v: (-len(v["paradas"]), v["trip_id"]))
        cosidos = []
        for variante in grupo:
            for cosido in cosidos:
                union = _fusionables(cosido["paradas"],
                                     variante["paradas"])
                if union is not None:
                    cosido["paradas"] = union
                    cosido["trip_ids"].append(variante["trip_id"])
                    if variante["route_id"] not in cosido["route_ids"]:
                        cosido["route_ids"].append(variante["route_id"])
                    cosido["viene_de_fuera"] = (
                        cosido["viene_de_fuera"]
                        or variante["viene_de_fuera"])
                    if variante["continua_fuera_de_aragon"] and \
                            not cosido["continua_fuera_de_aragon"]:
                        cosido["destino_real"] = \
                            variante.get("destino_real")
                    if variante["viene_de_fuera"] and \
                            not cosido["viene_de_fuera"]:
                        cosido["origen_real"] = \
                            variante.get("origen_real")
                    cosido["continua_fuera_de_aragon"] = (
                        cosido["continua_fuera_de_aragon"]
                        or variante["continua_fuera_de_aragon"])
                    fusionadas += 1
                    break
            else:
                cosidos.append({
                    "trip_id": variante["trip_id"],
                    "trip_ids": [variante["trip_id"]],
                    "route_ids": [variante["route_id"]],
                    "tipo_tren": tipo,
                    "numero_tren": numero,
                    "fecha": fecha,
                    "viene_de_fuera": variante["viene_de_fuera"],
                    "continua_fuera_de_aragon":
                        variante["continua_fuera_de_aragon"],
                    "destino_real": variante.get("destino_real"),
                    "origen_real": variante.get("origen_real"),
                    "accesible": variante["accesible"],
                    "paradas": [list(p) for p in variante["paradas"]],
                })
        viajes.extend(cosidos)

    # Cruce con Cercanías C1: mismo número y fecha = mismo tren.
    c1_suprimidos = []
    cruce = Counter()
    if ruta_cercanias and Path(ruta_cercanias).exists():
        datos_c1 = json.loads(
            Path(ruta_cercanias).read_text(encoding="utf-8"))
        regionales = defaultdict(list)
        for viaje in viajes:
            if viaje["tipo_tren"] == "Regional":
                regionales[(viaje["fecha"],
                            viaje["numero_tren"])].append(viaje)
        for viaje_c1 in datos_c1.get("viajes", []):
            numero = _numero_c1(viaje_c1.get("trip_id"))
            if numero is None:
                continue
            candidatos = regionales.get((viaje_c1["fecha"], numero))
            if not candidatos:
                cruce["c1_sin_regional_ese_dia"] += 1
                continue
            paradas_c1 = {p[0]: (p[1], p[2])
                          for p in viaje_c1["paradas"]}
            mejor = None
            for candidato in candidatos:
                comunes = [p for p in candidato["paradas"]
                           if p[0] in paradas_c1]
                exactas = sum(
                    1 for p in comunes
                    if paradas_c1[p[0]] == (p[1], p[2]))
                clave = (exactas, len(comunes))
                if mejor is None or clave > mejor[0]:
                    mejor = (clave, candidato)
            (exactas, comunes), _mejor = mejor
            if exactas == len(paradas_c1):
                cruce["exacto_todas_las_paradas_c1"] += 1
            elif exactas >= 2:
                cruce["parcial_horas_difieren_en_alguna"] += 1
            else:
                cruce["sin_horas_exactas_comunes"] += 1
            c1_suprimidos.append({
                "fecha": viaje_c1["fecha"],
                "numero_tren": numero,
                "c1_trip_id": viaje_c1["trip_id"],
                "ld_trip_ids": sorted({
                    tid for candidato in candidatos
                    for tid in candidato["trip_ids"]}),
            })
            # Coser el tramo C1 si prolonga el Regional por un
            # extremo (18502 Delicias->Miraflores, 18515 al revés):
            # paradas C1 que el Regional no tiene, antes de su
            # primera parada o después de la última, enlazando en
            # la estación común con espera de hasta 60 min.
            for candidato in candidatos:
                paradas = candidato["paradas"]
                ids = {p[0] for p in paradas}
                extra = [list(p) for p in viaje_c1["paradas"]
                         if p[0] not in ids]
                if not extra:
                    if comunes >= 2:
                        candidato["c1_trip_id"] = viaje_c1["trip_id"]
                        candidato["incluye_tramo_cercanias"] = True
                    continue
                primera, ultima = paradas[0], paradas[-1]
                enlace_final = (
                    ultima[0] == viaje_c1["paradas"][0][0]
                    and viaje_c1["paradas"][0][2] is not None
                    and ultima[1] is not None
                    and 0 <= viaje_c1["paradas"][0][2] - ultima[1]
                    <= 3600
                    and all(p[1] >= ultima[1] for p in extra))
                enlace_inicial = (
                    primera[0] == viaje_c1["paradas"][-1][0]
                    and primera[2] is not None
                    and viaje_c1["paradas"][-1][1] is not None
                    and 0 <= primera[2]
                    - viaje_c1["paradas"][-1][1] <= 3600
                    and all(p[2] <= primera[2] for p in extra))
                if enlace_final:
                    ultima[2] = viaje_c1["paradas"][0][2]
                    candidato["paradas"] = paradas + extra
                    candidato["continua_fuera_de_aragon"] = False
                elif enlace_inicial:
                    primera[1] = viaje_c1["paradas"][-1][1]
                    candidato["paradas"] = extra + paradas
                    candidato["viene_de_fuera"] = False
                else:
                    continue
                candidato["c1_trip_id"] = viaje_c1["trip_id"]
                candidato["incluye_tramo_cercanias"] = True
                cruce["tramo_c1_cosido"] += 1

    for viaje in viajes:
        viaje["origen"] = viaje["paradas"][0][0]
        viaje["destino"] = viaje["paradas"][-1][0]
        if not viaje["continua_fuera_de_aragon"]:
            viaje["destino_real"] = estaciones[
                viaje["destino"]]["nombre_corto"]
        if not viaje["viene_de_fuera"]:
            viaje["origen_real"] = estaciones[
                viaje["origen"]]["nombre_corto"]
        viaje.setdefault("c1_trip_id", None)
        viaje.setdefault("incluye_tramo_cercanias", False)
        for parada in viaje["paradas"]:
            tipos = estaciones[parada[0]]["tipos"]
            if viaje["tipo_tren"] not in tipos:
                tipos.append(viaje["tipo_tren"])
    orden_tipos = {"C1": 0, "Regional": 1, "Avant": 2, "AVE": 3}
    for estacion in estaciones.values():
        estacion["tipos"].sort(key=lambda t: orden_tipos.get(t, 9))
    viajes.sort(key=lambda v: (
        v["fecha"],
        v["paradas"][0][2] if v["paradas"][0][2] is not None else 0,
        v["numero_tren"], v["trip_id"]))
    c1_suprimidos.sort(key=lambda s: (s["fecha"], s["numero_tren"]))
    fechas = sorted({v["fecha"] for v in viajes})
    datos = {
        "version": 1,
        "concesion": "RENFE",
        "operador": "Renfe",
        "atribucion": ATRIBUCION,
        "fuente": Path(ruta_zip).name,
        "vigencia": {
            "desde": fechas[0] if fechas else None,
            "hasta": fechas[-1] if fechas else None,
        },
        "tipos": ["Regional", "Avant", "AVE"],
        "estaciones": [estaciones[e] for e in ESTACIONES_ARAGON],
        "viajes": viajes,
        "c1_suprimidos": c1_suprimidos,
        "cruce_cercanias": dict(cruce),
    }
    resumen = {
        "estaciones": len(estaciones),
        "variantes_ld_por_fecha": len(variantes),
        "viajes_guardados": len(viajes),
        "variantes_fusionadas": fusionadas,
        "viajes_por_tipo": dict(Counter(
            v["tipo_tren"] for v in viajes)),
        "numeros_por_tipo": {
            tipo: len({v["numero_tren"] for v in viajes
                       if v["tipo_tren"] == tipo})
            for tipo in ("Regional", "Avant", "AVE")},
        "descartados": dict(descartados),
        "fechas": (fechas[0], fechas[-1]) if fechas else None,
        "c1_suprimidos": len(c1_suprimidos),
        "cruce_cercanias": dict(cruce),
    }
    return datos, resumen


def escribir(datos, ruta_salida):
    """JSON compacto: cabecera con sangría y un viaje por línea."""
    cabecera = {k: v for k, v in datos.items()
                if k not in ("viajes", "c1_suprimidos")}
    texto_cabecera = json.dumps(cabecera, ensure_ascii=False, indent=1)
    lineas = [texto_cabecera.rstrip()[:-1].rstrip() + ","]
    for clave in ("viajes", "c1_suprimidos"):
        lineas.append(' "%s": [' % clave)
        elementos = datos[clave]
        for i, elemento in enumerate(elementos):
            coma = "," if i < len(elementos) - 1 else ""
            lineas.append("  " + json.dumps(
                elemento, ensure_ascii=False,
                separators=(",", ": ")) + coma)
        lineas.append(" ]," if clave == "viajes" else " ]")
    lineas.append("}")
    ruta_salida.parent.mkdir(parents=True, exist_ok=True)
    ruta_salida.write_text("\n".join(lineas) + "\n", encoding="utf-8")


def main(argv=None):
    raiz = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", help="zip GTFS de Renfe LD/MD")
    parser.add_argument(
        "salida", nargs="?",
        default=str(raiz / "data" / "renfe_aragon.json"),
        help="JSON de salida (por defecto data/renfe_aragon.json)")
    parser.add_argument(
        "--cercanias",
        default=str(raiz / "data" / "cercanias_c1.json"),
        help="JSON C1 para el cruce/deduplicación "
             "(por defecto data/cercanias_c1.json)")
    args = parser.parse_args(argv)
    datos, resumen = recortar(args.zip, args.cercanias)
    escribir(datos, Path(args.salida))
    print(json.dumps(resumen, ensure_ascii=False, indent=1))
    print("Escrito", args.salida)
    return 0


if __name__ == "__main__":
    sys.exit(main())
