# Mapa TPA v2 — aplicación web de transporte público de Aragón

Este repositorio contiene el código de **Mapa TPA v2**, una aplicación web Flask con API versionada, cartografía, horarios GTFS, seguimiento en vivo y planificación de viajes. Es el repositorio de la v2; no debe confundirse con el repositorio histórico de la v1, que se mantiene separado.

> **Estado del repositorio (28 de diciembre de 2026):** la v2 está publicada en GitHub. Este repositorio incluye configuración para Render, pero el código por sí solo no confirma qué servicio está desplegado ni qué variables están cargadas en el panel de Render. La versión urbana de Avanza se retiró de la v2; que una concesión interurbana tenga Avanza como operador no significa que exista integración con los autobuses urbanos de Zaragoza.

Diseño: [`DESIGN.md`](DESIGN.md). Progreso: [`PROGRESS.md`](PROGRESS.md). La auditoría de paridad de datos se documenta en [`AUDIT.md`](AUDIT.md).

## Funcionalidades principales

- Backend Flask modular y API `/api/v2`, con compatibilidad de rutas antiguas donde sigue siendo necesaria.
- Datos GTFS de concesiones interurbanas, correcciones de coordenadas y agrupaciones de paradas.
- Mapa de líneas y paradas, búsqueda, fichas de parada, recorridos por sentido y salidas programadas.
- Feed GTFS-RT de GMV; la disponibilidad real depende de lo que publique el proveedor en cada momento. El código no debe presentar como oficial una posición compartida por un viajero.
- Planificador de rutas RAPTOR, con transbordos y tramos a pie.
- Integración de trenes de Aragón y datos de horarios sujetos a su vigencia.
- Buzón de sugerencias y quejas, con validación y límites antiabuso.
- Sesiones temporales de posición compartida por viajeros en el backend: caducidad, validación geográfica, deduplicación frente al GPS oficial y límites de inicio.
- Centro de gestión y recordatorios privados, habilitados únicamente cuando se configuran sus credenciales en variables de entorno.
- Interfaz web adaptable e instalable como PWA.

## Arquitectura

```
mapa-tpa-v2/
  app/
    __init__.py        # create_app(): blueprints, seguridad, catch-all SPA
                       #   + reexports de compatibilidad con la v1
    wsgi.py            # entrypoint gunicorn: gunicorn app.wsgi:app
    config.py          # constantes y ajustes por entorno (sin estado)
    state.py           # estado runtime: datasets cargados, caches, locks
    data/
      datasets.py      # carga de los 45 datasets + correcciones runtime
      correcciones_runtime.json   # coordenadas y grupos fusionados (datos)
      correcciones.py  # lectura de data/correcciones_gtfs.json (referencia)
      catalogo.py      # catalogo v2: operador y logo por concesion
      indice.py        # indice stop -> viajes (base del planificador)
    dominio/
      horarios.py      # servicio activo, vigencia, sentido por destino real
      demanda.py       # tramos a la demanda por sentido, textos cortos
      recorrido.py     # recorrido ordenado por sentido (viaje mas largo)
    gtfsrt/
      cliente.py       # cache 5 s por feed, parseo protobuf, ocupacion...
      llegadas.py      # llegadas RT (fusion GMV + Sintram)
      vehiculos.py     # vehiculos en vivo + detalle de viaje (funciones puras)
    api/
      v2.py            # blueprint /api/v2 (estado, concesiones, mapa...)
      paradas.py       # blueprint /api/v2 (busqueda, detalle, salidas)
      planificador_api.py  # POST /api/v2/rutas/planificar (Fase 4)
      buzon.py         # blueprint /api/v2/buzon (cuotas, moderacion)
      compat_v1.py     # shim /api/* y /api/v1/* -> handlers v2
    dominio/
      planificador.py  # RAPTOR puro (Fase 4; testeable sin servidor)
    avanza/
      estado.py  barrido.py  gps.py  flota.py  orquestador.py
      app_avanza.py    # login/logout/urbanos (sin cambios de logica)
  bot_worker.py        # worker de Telegram (sin cambios; importa `app`)
  scripts/             # importador GTFS reutilizado tal cual
  data/                # datasets GTFS + correcciones_gtfs.json (intactos)
  static/js/router.js  # tabla de rutas SPA + History API (cableado)
  templates/index.html # shell SPA + mapa en vivo T05 + vistas Inicio
                       #   (buscador), Parada, Linea, Bus, Buzon,
                       #   Planificador y Detalle de ruta (una zona de
                       #   contenido; Inicio/Planificador a pantalla
                       #   completa sin mapa)
  tests/               # 214 heredados (adaptados a los nuevos imports)
                       #   + 118 nuevos (API v2, buscador y planificador,
                       #     favoritos/alertas/Avanza, auditoría de paridad)
                       # Total: 332 tests en verde, 0 fallidos (2026-12-09).
```

Reglas que no se negocian (DESIGN.md §1): tiempo real **solo T05**;
menú solo con **T01/T05/T12/T13/T14** seleccionables (resto
«En preparación»); Avanza intacto; datos corregidos sin reescribir.

## Arrancar en local

```bash
cd ~/workspace/mapa-tpa-v2
python3 -m venv mapa-tpa-venv        # o reutilizar ~/workspace/mapa-tpa-venv
source mapa-tpa-venv/bin/activate
pip install -r requirements.txt
pip install pytest                   # solo para los tests (dev)

# Desarrollo (puerto 5000, recarga manual):
FLASK_ENV=development python -m app.wsgi
# o con gunicorn (como en Render):
gunicorn app.wsgi:app

# Tests:
python -m pytest tests/ -q
# o bien:
python -m unittest discover -s tests
```

Variables de entorno (mismas que la v1, ver `render.yaml`):
`FLASK_SECRET_KEY`, `AVANZA_LOGIN_USER` / `AVANZA_LOGIN_PASSWORD`,
`BUZON_RESEND_API_KEY` (o SMTP `BUZON_SMTP_*`), `TELEGRAM_BOT_TOKEN`,
`BOT_POLL_INTERVAL`, `BOT_STATE_DB`, `LOG_LEVEL`. Sin secretos en el repo.

## Despliegue en Render

El repositorio incluye un `render.yaml` con un servicio web Flask y una definición opcional del worker de Telegram. Antes de desplegar o actualizar el servicio, comprueba los valores y recursos en el Dashboard de Render: el YAML declara nombres de variables, pero no contiene sus secretos.

Variables principales:

- `FLASK_SECRET_KEY`: obligatoria en producción; el arranque rechaza valores ausentes o de menos de 32 caracteres cuando el entorno se identifica como producción.
- `REGISTRO_VIVO_REDIS_URL`: Redis para persistir estado temporal del registro en vivo y otros módulos que lo utilizan.
- `RELOJ_RUTA_SECRETA` y `CENTRO_GESTION_RUTA`: credenciales privadas de las páginas correspondientes.
- Variables `BUZON_*`: necesarias para activar el envío del buzón.
- `TELEGRAM_BOT_TOKEN` y `BOT_STATE_DB`: solo si se despliega también el worker.

No guardes valores secretos en GitHub. Después de cualquier cambio de variables, comprueba el arranque, los registros y las rutas principales desde el servicio de prueba. Esta documentación no afirma que el servicio esté actualmente desplegado ni que las variables estén configuradas: eso requiere comprobar el panel de Render.

## API v2 (contrato común: JSON; errores `{error, codigo}` + HTTP correcto)

| Método y ruta | Qué devuelve |
|---|---|
| `GET /api/v2/estado` | vigencia GTFS, revisadas, feeds RT, versión de datos |
| `GET /api/v2/concesiones` | 15 concesiones con operador, logo, disponible, estado |
| `GET /api/v2/concesiones/{codigo}` | una concesión + nº de líneas y paradas |
| `GET /api/v2/concesiones/{codigo}/mapa` | rutas y paradas fusionadas (rojo solo si `a_demanda_exclusiva`) |
| `GET /api/v2/concesiones/{codigo}/lineas` | líneas (ligero, para filtros) |
| `GET /api/v2/lineas/{concesion}/{linea}/recorrido?fecha=` | sentidos, paradas con `hora_proxima`, tramos a la demanda |
| `GET /api/v2/paradas?q=&cerca=lat,lon&radio_m=&concesion=&limite=` | búsqueda de paradas |
| `GET /api/v2/lineas/buscar?q=&concesion=&limite=` | búsqueda de líneas (código o nombre del recorrido) |
| `POST /api/v2/rutas/planificar` | planificador RAPTOR (ver ejemplo abajo) |
| `GET /api/v2/paradas/{stop_id}?concesion=` | detalle + demanda por línea |
| `GET /api/v2/paradas/{stop_id}/salidas?concesion=&fecha=` | RT + programado fusionados (deduplica por `trip_id`, manda el RT) |
| `GET /api/v2/paradas/{stop_id}/llegadas?concesion=&stop_ids=` | solo tiempo real |
| `GET /api/v2/paradas/{stop_id}/horarios?concesion=&fecha=&stop_ids=` | solo programados |
| `GET /api/v2/vehiculos?concesion=T05&linea=` | buses en vivo (200 `[]` sin buses, 404, 503 si cae el feed) |
| `GET /api/v2/viaje/{concesion}/{trip_id}` | recorrido con programada/estimada/retraso por parada |
| `GET /api/v2/buzon/estado` · `POST /api/v2/buzon` | buzón (mismas validaciones, cuotas y moderación que la v1) |
| `POST /api/avanza/login` · `POST /api/avanza/logout` · `GET /api/avanza/urbanos` | Avanza, **sin versionar**, sin cambios |

El planificador (`POST /api/v2/rutas/planificar`, Fase 4) recibe
`{origen: {stop_id|lat,lon|favorito}, destino: {…}, fecha, hora,
criterios?: {max_transbordos (0–3, por defecto 2), max_a_pie_m (0–800,
por defecto 400), evitar_a_demanda}}` y devuelve hasta 3 opciones
ordenadas por llegada, con tramos bus/a pie, demanda (teléfono y nota)
y tiempo real solo en T05. Sin ruta: `opciones: []` con `motivo` y
`sugerencia` (nunca inventa horarios).

Ejemplo — Tiermas → Zaragoza, miércoles 2026-12-09, 07:00:

```json
{"origen": {"stop_id": "corr-t01-tiermas", "concesion": "T01"},
 "destino": {"stop_id": "0b291231-f435-4bf6-8cf5-1ba10cab0e78", "concesion": "T13"},
 "fecha": "2026-12-09", "hora": "07:00"}
```

→ `{"salida": "07:20", "llegada": "11:31", "duracion_min": 251,
"transbordos": 1, "tramos": [{"tipo": "bus", "linea": "T01-12",
"desde": {"name": "Tiermas", "hora": "07:20"}, "hasta": {"name":
"Jaca. Estación de autobuses.", "hora": "08:47"}, "a_demanda": true,
"telefono": "607.361.730"}, {"tipo": "bus", "linea": "T01-01",
"desde": {"hora": "09:00"}, "hasta": {"name": "Zaragoza. Estación
Intermodal", "hora": "11:30"}}, {"tipo": "a_pie", "distancia_m": 101,
"duracion_min": 1}]}` (la parada T01 de Delicias está a 101 m de la
parada T13; el bus llega a las 11:30).

### Ejemplos (datos reales, 2026-12-09)

`GET /api/v2/estado`:

```json
{"app": "mapa-tpa-v2", "vigencia_gtfs_hasta": "2027-01-03",
 "concesiones_revisadas": ["T01", "T05", "T12", "T13", "T14"],
 "tiempo_real_concesiones": ["T05"],
 "feeds_rt": {"T05": {"vehiclepositions": "sin datos",
   "tripupdates": "sin datos", "actualizado": null}},
 "version_datos": "2026-12-03+correcciones v1"}
```

`GET /api/v2/concesiones/T13` (una entrada de `/api/v2/concesiones`):

```json
{"codigo": "T13", "descripcion": "Calatayud y Aranda - Zaragoza",
 "disponible": true, "estado": "Paradas · horarios oficiales",
 "funciones": {"paradas": true, "horarios": true, "tiempo_real": false},
 "operador": "Monbus", "logo": null, "lineas": 34, "paradas": 148}
```

`GET /api/v2/paradas/0b291231-f435-4bf6-8cf5-1ba10cab0e78/salidas?concesion=T13&fecha=2026-12-09`
(la 22:00 Zaragoza → Calatayud sale el miércoles):

```json
{"fecha": "2026-12-09", "tiempo_real_disponible": false, "actualizado": null,
 "vigencia_gtfs_hasta": "2027-01-03", "proxima_fecha_disponible": null,
 "salidas": [{"linea": "T13-01", "destino": "Calatayud", "sentido": "Calatayud",
   "hora": "22:00", "timestamp": 1796850000, "fuente": "Horario oficial",
   "trip_id": "corr-T13-T13-01-1-017-d8fdb5b8", "direccion": "1",
   "direction_id": 1, "a_demanda": false, "tramo_a_demanda": []}]}
```

`GET /api/v2/lineas/T13/T13-08/recorrido` (tramo por sentido, nombres cortos):

```json
{"linea": "T13-08", "telefono_reserva": "976 21 93 20",
 "sentidos": [{"direccion": 1, "destino": "Purujosa",
   "tramos_a_demanda": [{"desde": "Tierga", "hasta": "Purujosa",
     "paradas_cortas": ["Tierga", "Trasobares", "Calcena", "Purujosa"]}]}]}
```

`GET /api/v2/lineas/T12/T12-53/recorrido` — `nota_reserva` exacta del PDF:
«Reserva hasta las 13:00 h del miércoles anterior · Tels. 976 43 43 04 /
976 43 43 91 · tad@autobusescampodebelchite.es · Atención: L–V 09:00–13:00
y 15:30–19:30».

`GET /api/v2/paradas?q=Hispanidad` — «Zaragoza. Vía Hispanidad (NII - CEIP
Hispanidad)», `lat` 41.646449, `lon` -0.92294.

`GET /api/v2/vehiculos?concesion=T05` — lista de buses (vacía `[]` si no
hay servicio; 503 si ningún feed responde):

```json
[{"id": "veh-1", "trip_id": "…", "linea": "T05-01", "coche": "Coche 7",
  "matricula": "", "lat": 41.6, "lon": -0.9, "ocupacion": "Sin datos",
  "velocidad_kmh": 43.2, "retraso": "Sin datos", "retraso_segundos": null,
  "proxima_parada": "En trayecto", "destino": "Fraga",
  "timestamp": 1765300000}]
```

### Rutas profundas (SPA, catch-all)

El servidor sirve la shell en `/`, `/mapa/:concesion`,
`/parada/:concesion/:stopId`, `/linea/:concesion/:linea`,
`/bus/:concesion/:tripId`, `/planificar`, `/favoritos`, `/buzon` y
`/avanza`. Ejemplos: `/linea/T13/T13-01`, `/parada/T05/<id>`,
`/mapa/T05` → 200 con la shell; `/ruta-inexistente` y `/api/inexistente`
→ 404. Al navegar dentro de la app no hay recarga (History API,
`static/js/router.js`); al recargar o abrir un enlace, el servidor
sirve la shell y el router resuelve la vista.

## Qué se reutilizó y qué se reescribió

- **Reutilizado tal cual:** datasets GTFS (45 ficheros),
  `data/correcciones_gtfs.json`, `scripts/importar_gtfs*.py`,
  `bot_worker.py`, `static/` (logos/marca). Toda la lógica de dominio,
  GTFS-RT, demanda, buzón y Avanza se **portó** desde `app.py`
  (5.409 líneas) a módulos sin cambiar su comportamiento: los 214
  tests heredados siguen en verde y lo demuestran (incluidos
  `/api/viaje` y el `timestamp` de `/api/buses` del mapa en vivo).
  `templates/index.html` se amplió en la Fase 3 con las vistas de
  horarios sin reescribir el mapa en vivo, y en la Fase 5 con las
  vistas Favoritos (`/favoritos`) y Avanza (`/avanza`).
- **Reescrito:** la organización en paquetes/blueprints, la API v2
  (endpoints nuevos y fusión RT+programado en backend), el catálogo con
  operador/logo, la búsqueda de paradas, el catch-all SPA, el router
  cableado (`static/js/router.js`) y las vistas Parada, Línea, Bus,
  Buzón, Favoritos y Avanza.
- **Eliminado:** el monolito `app.py` (sustituido por el paquete `app/`);
  la v1 sigue intacta en `~/workspace/mapa-tpa`. `gtfs_datasets.py` en
  raíz queda como shim que reexporta `app.data.datasets` (lo usan los
  tests del importador).
- **Adaptación mínima en tests heredados:** solo los objetivos de los
  `patch()` de `unittest.mock` (ahora apuntan al módulo real donde vive
  cada función) y ningún cambio en las aserciones de comportamiento.

## Tests y automatización

La carpeta `tests/` contiene pruebas unitarias, de API, de horarios y de regresión. Las pruebas nuevas de seguridad cubren, entre otros puntos, la autenticación del reloj, el rechazo de claves de Flask débiles en producción, la caducidad de sesiones de viajeros almacenadas en Redis y el control del cupo de sesiones.

El workflow `.github/workflows/tests.yml` ejecuta `python -m pytest -q` con Python 3.11 en cada push a `main` y en las solicitudes de cambios. El estado que debe considerarse válido es el resultado real de GitHub Actions para el commit correspondiente; las cifras históricas de pruebas de fases anteriores no se presentan como una ejecución reciente.

## Fase 6: auditoría de datos (terminada)

Ver [AUDIT.md](AUDIT.md): la v2 sirve exactamente los mismos datos
que la v1 — **0 discrepancias** en 1.709 expediciones auditadas
(T01 706, T05 24, T12 253, T13 517, T14 209; 18.583 filas de horario),
con los ficheros de datos idénticos a la v1 (sha256) y 34/34 casos
nombrados en verde (T13-01 22:00/20:30 LMXJV, T14-04, T01-12
solo-domingo, T13-08 por sentido, demanda, notas, Hispanidad,
eliminadas, menú y RT solo T05). Única corrección: la parada T01 de
Delicias (`77159a86…`) es la misma parada física que la Delicias
fusionada de la T13 (mismo nombre y mismas coordenadas exactas que
dos miembros del grupo), así que se fusionó en la v2 — mejora
deliberada, no un cambio de horarios: el planificador ya no añade el
tramo a pie de 101 m y Tiermas → Delicias llega a las 11:30.
Herramienta reutilizable: `scripts/auditar_paridad.py` (con
`scripts/volcar_canonico.py --app v1|v2`).

## Pendientes conocidos

- Revisar la autenticación de las páginas privadas para no transportar credenciales en el propio camino URL; aunque las credenciales se obtienen del entorno y no están en el código, una ruta secreta puede acabar en historiales o registros de acceso.
- Completar los datos de contacto que todavía aparecen como marcadores en los textos legales y someter la política de privacidad a una revisión legal antes de abrir el servicio al público.
- Verificar el funcionamiento real del despliegue, Redis, buzón y feeds externos en Render. Las pruebas automáticas no sustituyen esa comprobación en producción.
- Mantener actualizados los datasets GTFS y las fechas de vigencia; los horarios caducados no deben mostrarse como vigentes.
