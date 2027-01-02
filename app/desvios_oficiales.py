"""Desvíos oficiales vigentes revisados el 2027-01-02.

Fuentes: Avanza Zaragoza, Ayuntamiento de Zaragoza, Tranvías de
Zaragoza, CTAZ y Gobierno de Aragón. Catálogo curado con enlace
oficial por aviso; los feeds GMV/Renfe se suman aparte en
gtfsrt/avisos.py. Sin fecha de fin oficial no se inventa: fin
None y texto «mientras duren las obras» cuando consta.
"""
from datetime import datetime, time

from . import config

REVISADO = "2027-01-02"

# id, fuente, modo, titulo, texto, lineas, inicio, fin, url
_DESVIOS = [
 ("coso", "Avanza Zaragoza", "urbano", "Obras del Coso: desvíos en el centro",
  "21 y 22 por San Vicente de Paúl, Coso, plaza San Miguel, Mina y Constitución. 29 y 39 por Echegaray y San Vicente de Paúl. 32, 35, N1, N2 y N7 por Echegaray, San Vicente de Paúl, plaza San Miguel, Mina y Constitución. 28 termina en Echegaray y Caballero 152. Paradas suprimidas Don Jaime/La Seo y plaza San Miguel según línea.",
  ["21","22","28","29","30","32","35","38","39","40","N1","N2","N5","N7"],
  "2026-12-09", "2027-03-31",
  "https://zaragoza.avanzagrupo.com/obras-coso-apertura-san-vicente-de-paul-y-cierre-de-don-jaime/"),
 ("pedro-porter", "Avanza Zaragoza", "urbano", "Obras en calle Pedro Porter",
  "21 y 53 sentido Miralbueno: desde avenida Madrid por Rodríguez Ayuso, Ibón de Plan y Antonio Leyva hasta Lagos de Coronas, mientras duren los trabajos.",
  ["21","53"], "2026-12-04", None,
  "https://zaragoza.avanzagrupo.com/obras-c-pedro-porter/"),
 ("jesus-maria", "Avanza Zaragoza", "urbano", "Obras en Jesús y María – San Gregorio",
  "Líneas 29 y 50 desviadas por las obras en calle Jesús y María, en San Gregorio. Consulta el itinerario y paradas provisionales en el aviso oficial.",
  ["29","50"], "2026-12-03", None,
  "https://zaragoza.avanzagrupo.com/category/alteraciones-del-servicio/"),
 ("plaza-san-gregorio", "Avanza Zaragoza", "urbano", "Obras en plaza San Gregorio",
  "Líneas 36 y 50 desviadas por las obras en la plaza San Gregorio. Consulta paradas provisionales en el aviso oficial.",
  ["36","50"], "2026-11-16", None,
  "https://zaragoza.avanzagrupo.com/category/alteraciones-del-servicio/"),
 ("portillo-urbano", "Avanza Zaragoza", "urbano", "Obras del Portillo: desvío de la 22",
  "Línea 22 desde paseo María Agustín por Escrivá de Balaguer, cambio de sentido en la rotonda de la Ciudadanía y vuelta por Escrivá de Balaguer hacia Anselmo Clavé.",
  ["22"], "2026-09-17", None,
  "https://zaragoza.avanzagrupo.com/actualizacion-desvios-obras-entorno-antigua-estacion-del-portillo/"),
 ("doctor-iranzo", "Avanza Zaragoza", "urbano", "Obras en Doctor Iranzo: desvío importante de la 44",
  "Línea 44 desviada por las obras en Doctor Iranzo. Consulta el itinerario alternativo y paradas en el aviso oficial.",
  ["44"], "2026-09-14", None,
  "https://zaragoza.avanzagrupo.com/category/alteraciones-del-servicio/"),
 ("avenida-valencia", "Avanza Zaragoza", "urbano", "Obras en avenida Valencia",
  "Líneas 35, 38, 41, N4 y N6 desviadas. Paradas suprimidas en avenida Valencia 63, 41, 8 y 38, Fueros de Aragón 15 y San Juan Bosco según línea.",
  ["35","38","41","N4","N6"], "2026-06-16", None,
  "https://zaragoza.avanzagrupo.com/actualizacion-obras-avenida-valencia/"),
 ("paradas-suprimidas", "Avanza Zaragoza", "urbano", "Paradas suprimidas por obras",
  "Entre otras: Tchaikovsky/Strauss (41 y 54, provisional habilitada), avenida Puerta Sancho 3 (42) y plaza Europa/Puente La Almozara (34, 42, Ci4 y N2, provisional en avenida La Almozara/Mariano Castillo). Lista completa en el aviso oficial.",
  ["34","41","42","54","Ci4","N2"], "2026-12-03", None,
  "https://zaragoza.avanzagrupo.com/paradas-suprimidas-por-obras-en-las-mismas-3/"),
 ("navidad-urbano", "Avanza Zaragoza", "urbano", "Horarios especiales de Navidad en bus urbano",
  "Hoy 1 de enero: inicio general a las 07:30. Consulta tu línea en el aviso oficial.",
  [], "2027-01-01", "2027-01-01",
  "https://zaragoza.avanzagrupo.com/category/alteraciones-del-servicio/"),
 ("urbano-cabalgata", "Avanza Zaragoza", "urbano", "Cabalgata de Reyes: desvíos en bus urbano",
  "5 ene, aprox. 17:30–20:30: desvíos en 21 líneas por Tenor Fleta, Goya, Cortes de Aragón, Hernán Cortés, Puerta del Carmen, César Augusto y Coso. Hacia las 19:00, segunda fase por el corte de Echegaray y Caballero. Consulta tu línea y sentido en el aviso oficial.",
  ["21","22","23","25","28","29","31","32","33","34","35","36","38","39","41","51","52","Ci1","Ci2","Ci3","Ci4"],
  "2027-01-05", "2027-01-05",
  "https://zaragoza.avanzagrupo.com/category/alteraciones-del-servicio/"),
 ("eventos-diciembre", "Avanza Zaragoza", "urbano", "Manifestaciones y eventos de diciembre",
  "Posibles desvíos y retrasos por manifestaciones y eventos durante diciembre en líneas del centro. Consulta el aviso oficial antes de viajar.",
  ["23","29","31","32","33","34","35","36","38","39","42","50","59","Ci1","Ci2","Ci3","Ci4"],
  "2026-12-01", "2026-12-31",
  "https://zaragoza.avanzagrupo.com/category/alteraciones-del-servicio/"),
 ("tranvia-paros", "Tranvías de Zaragoza", "tranvia", "Paros parciales del tranvía con servicios mínimos",
  "Próximos paros: 2 ene 18:00–20:20 (50 %) y 5 ene 20:00–22:20 (50 %). El tranvía circula con servicio reducido en esas franjas.",
  ["L1"], "2026-12-04", "2027-01-05",
  "https://www.tranviasdezaragoza.es/informacion-de-servicio-paros-parciales-y-servicios-minimos-del-4-de-diciembre-al-5-de-enero/"),
 ("tranvia-nocturno", "Tranvías de Zaragoza", "tranvia", "Tranvía: servicio nocturno hasta la 01:30",
  "Últimas salidas desde ambas terminales a la 01:30 las noches del 1, 2 y 5 de enero. Domingo 3 de enero, refuerzo especial: cada 10 min 11:30–17:00 y 21:00–22:00, cada 8,5 min 17:00–21:00.",
  ["L1"], "2027-01-01", "2027-01-05",
  "https://www.tranviasdezaragoza.es/disfruta-de-la-navidad-en-tranvia-2/"),
 ("tranvia-navidad", "Tranvías de Zaragoza", "tranvia", "Tranvía en Cabalgata",
  "5 ene, Cabalgata: interrupciones 17:00–18:00 plaza de España–Romareda, 18:00–19:15 plaza del Pilar-Murallas–Romareda y 19:15–21:00 plaza del Pilar-Murallas–plaza de España.",
  ["L1"], "2027-01-05", "2027-01-05",
  "https://www.tranviasdezaragoza.es/disfruta-de-la-navidad-en-tranvia-2/"),
 ("ctaz-31", "CTAZ", "metropolitano", "CTAZ: afecciones el 31 de diciembre por evento deportivo",
  "Líneas L101/L102/L103, L201/L212, L210 y L211/L213/L214 afectadas durante el evento deportivo en el centro de Zaragoza. Consulta desvíos y últimas salidas en el aviso oficial.",
  ["101","102","103","201","212","210","211","213","214"],
  "2026-12-31", "2026-12-31",
  "https://www.ctaz.es/afecciones-lineas-ctaz-el-jueves-31-de-diciembre-por-evento-deportivo-en-zaragoza/"),
 ("ctaz-cabalgata", "CTAZ", "metropolitano", "CTAZ: Cabalgata de Reyes el 5 de enero",
  "De 15:00 a 20:45, desvíos y cortes en L101/L102/L103, L201, L212, L210, L211/L213/L214, L505, L602/L612, L603/L613 y L604. También afecciones L102/L103 en San Juan de Mozarrifar.",
  ["101","102","103","201","212","210","211","213","214","505","602","612","603","613","604"],
  "2027-01-05", "2027-01-05",
  "https://www.ctaz.es/afecciones-al-recorrido-el-5-de-enero-por-cabalgata-de-reyes-en-zaragoza-3/"),
 ("ctaz-navidad", "CTAZ", "metropolitano", "CTAZ: horarios de Navidad",
  "Hoy 1 de enero: inicio posterior del servicio en barrios rurales y área de Zaragoza. Consulta tu línea en el aviso oficial.",
  [],
  "2027-01-01", "2027-01-01",
  "https://www.ctaz.es/horarios-navidad-2026/"),
 ("ctaz-terminales", "CTAZ", "metropolitano", "CTAZ: terminales trasladadas por obras del Portillo",
  "L619/L620 terminal en avenida Madrid 33 frente a la Aljafería y L110/L111 terminal en calle Diputados por las obras del Portillo. En Utebo, parada de plaza Joaquín Costa suprimida para L612/L700, nueva en Calvo Sotelo 21.",
  ["619","620","110","111","612","700"], "2026-10-09", None,
  "https://www.ctaz.es/tag/destacado/"),
 ("t13-calatayud", "Gobierno de Aragón", "autobus", "T13: parada del Hospital de Calatayud suprimida por obras",
  "Por obras en la N-IIa, líneas T13-08, T13-26, T13-50, T13-51, T13-52, T13-53 y T13-55 sin parada en el Hospital Ernest Lluch; derivación al autobús urbano con prioridad en las obras.",
  ["T13-08","T13-26","T13-50","T13-51","T13-52","T13-53","T13-55"],
  "2026-07-14", None,
  "https://www.aragon.es/documents/d/guest/t13_plancontingencia_obras_acceso_calatayud"),
 ("t13-z453", "Gobierno de Aragón", "autobus", "T13: corte de la Z-453 en las Hoces del río Mesa",
  "Líneas T13-22 Calmarza–Calatayud y T13-61 Cimballa–Alhama desviadas por A-2501 y CV-685 mientras dure el corte; horarios ajustados al mayor recorrido.",
  ["T13-22","T13-61"], "2026-01-10", None,
  "https://www.aragon.es/documents/d/guest/csvys2skeu3ki140xfil-plan-contingencia_desprendimiento_hoces-rio-mesa_calmarza_jaraba_v2"),
]


def _dt(fecha, fin=False):
    if not fecha:
        return None
    d = datetime.fromisoformat(fecha).date()
    return datetime.combine(d, time.max if fin else time.min,
                            tzinfo=config.ZONA_HORARIA)


def avisos_desvios(ahora=None):
    ahora_dt = (datetime.fromtimestamp(ahora, config.ZONA_HORARIA)
                if ahora else datetime.now(config.ZONA_HORARIA))
    salida = []
    for id_, fuente, modo, titulo, texto, lineas, ini, fin, url in _DESVIOS:
        ini_dt, fin_dt = _dt(ini), _dt(fin, fin=True)
        if fin_dt and fin_dt < ahora_dt:
            continue
        salida.append({
            "id": "desvio-" + id_, "fuente": fuente, "modo": modo,
            "titulo": titulo, "texto": texto, "descripcion": texto,
            "causa": 10, "causa_texto": "Obras",
            "efecto": 4, "efecto_texto": "Desvío",
            "severidad": 3, "severidad_texto": "Aviso",
            "url": url,
            "inicio": ini_dt.isoformat() if ini_dt else None,
            "fin": fin_dt.isoformat() if fin_dt else None,
            "periodos": [{"inicio": ini_dt.isoformat() if ini_dt else None,
                          "fin": fin_dt.isoformat() if fin_dt else None}],
            "vigente": bool(not ini_dt or ini_dt <= ahora_dt),
            "rutas": [], "paradas": [], "viajes": [], "agencias": [],
            "concesion": None, "concesiones": [],
            "linea": lineas[0] if len(lineas) == 1 else None,
            "lineas": lineas, "atribucion": fuente,
            "revisado": REVISADO,
        })
    return salida


def estado_desvios(total):
    return {"fuente": "Desvíos oficiales Zaragoza/Aragón",
            "modo": "autobus", "disponible": True,
            "actualizado": REVISADO, "timestamp": None,
            "total": total, "entidades_feed": total,
            "mensaje": None, "error": None}
