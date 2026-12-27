# Mapa TPA v2 — Núcleo y horarios (Fases 2–3)

Reconstrucción de [Mapa TPA](https://github.com/danigar2205/mapa-tpa)
(transporte público de Aragón) con backend modular y API v2. La app
actual sigue intacta en `~/workspace/mapa-tpa` (main, PR #65) y no se
toca; todo el trabajo nuevo vive aquí y **no se publica nada** hasta que
la app esté completa y el usuario dé el visto bueno.

> **2026-12-28:** los autobuses urbanos de Zaragoza (integración Avanza: vista `/avanza`, endpoints `/api/avanza/*`, login y barrido GPS) se eliminaron por completo de la v2 por orden de Daniel. Las menciones a Avanza que quedan en este documento son historia de fases anteriores, salvo el operador de las concesiones interurbanas T01/T03 en el catálogo. El Redis compartido se queda para el registro T05-01 y los recordatorios del reloj.

Diseño: [`DESIGN.md`](DESIGN.md) (§3 API v2, §4 arquitectura, §5 fases).
Progreso por fases: [`PROGRESS.md`](PROGRESS.md).

## Qué hay en esta fase (Fase 2, núcleo + Fase 3, horarios)

- Backend Flask modular (`app/`, ningún fichero > ~650 líneas) con
  blueprints, config por entorno, logging y manejo de errores.
- Capa de datos: los 45 datasets GTFS (`data/*.json.gz.b64`) y
  `data/correcciones_gtfs.json` se reutilizan **tal cual, sin reescribir
  ni una hora ni un día**. Las correcciones de coordenadas y los grupos
  de paradas fusionadas, antes hardcodeadas, son ahora datos versionados
  en `app/data/correcciones_runtime.json`.
- API v2 completa, incluido el planificador (Fase 4): estado, concesiones,
  mapa, líneas, recorrido, paradas (búsqueda y detalle), salidas
  unificadas (RT + programado fusionados en backend), llegadas,
  horarios, vehículos en vivo (solo T05), buzón y rutas (`POST
  /api/v2/rutas/planificar`, RAPTOR, máx. 2 transbordos).
- Compatibilidad con la v1 y con el mapa en vivo ya entregado: las rutas
  `/api/...` antiguas siguen respondiendo igual (shim en
  `app/api/compat_v1.py`, también bajo `/api/v1/...`), incluidos
  `/api/buses` (con `timestamp` por autobús) y `/api/viaje`.
- Avanza (`/api/avanza/*`) y el bot de Telegram (`bot_worker.py`) **sin
  cambios de lógica**, solo movidos a módulos.
- Interfaz del mapa en vivo (`templates/index.html`, 1.068 líneas en la
  fase del mapa en vivo; ampliada en la Fase 3 sin reescribirla): al
  entrar carga la T05 en vivo y refresca cada 5 s.
- Navegación SPA con URL propia por vista: el servidor sirve la shell
  (`templates/index.html`) en `/` y en todas las rutas profundas de
  cliente (catch-all), así recargar o abrir un enlace compartido llega a
  la vista sin recargar la página al navegar (History API;
  router cableado en `static/js/router.js` + `templates/index.html`).
- Vistas de horarios (Fase 3, en la misma zona de contenido del mapa,
  sin popups ni paneles apilados): Parada (`/parada/:concesion/:stopId`,
  salidas unificadas RT + programado, selector de fecha hoy … vigencia
  GTFS con `proxima_fecha_disponible` y botón «Ver próximo servicio»,
  demanda por sentido con el tramo completo, teléfono y nota exacta),
  Línea/Recorrido (`/linea/:concesion/:linea`, sentidos ordenados con
  hora de paso y tramo a la demanda por sentido), Bus
  (`/bus/:concesion/:tripId`, detalle en vivo o recorrido programado si
  ya no está en el feed) y Buzón (`/buzon`, formulario propio con las
  mismas validaciones que la v1). Al pulsar una parada o un bus en el
  mapa se navega a su vista; el botón Atrás funciona y abrir una URL
  profunda carga esa vista directamente. Los 11 tests de la v1 sobre
  buzón, selector de fecha, nota de reserva, textos resumen del tramo y
  panel de recorrido quedan resueltos en esta fase.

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

# Tests (332: 214 heredados + 118 nuevos, 0 fallidos):
python -m pytest tests/ -q
# o bien:
python -m unittest discover -s tests
```

Variables de entorno (mismas que la v1, ver `render.yaml`):
`FLASK_SECRET_KEY`, `AVANZA_LOGIN_USER` / `AVANZA_LOGIN_PASSWORD`,
`BUZON_RESEND_API_KEY` (o SMTP `BUZON_SMTP_*`), `TELEGRAM_BOT_TOKEN`,
`BOT_POLL_INTERVAL`, `BOT_STATE_DB`, `LOG_LEVEL`. Sin secretos en el repo.

## Despliegue de prueba en Render (servicio aparte, sin sustituir la v1)

Estado (2026-12-09, fase 7): **todo preparado, nada desplegado**. La v2
está verificada en local (332 tests, 0 fallidos; todas las vistas y la API
responden 200; planificación real Zaragoza→Calatayud 22:00→23:30), el
`render.yaml` es válido como blueprint y no hay secretos en el repo.
**No hay enlace de prueba todavía**: falta lo siguiente, y ninguna de
estas acciones la puede hacer Muse por su cuenta.

### Lo que falta (en orden)

1. **Repositorio con el código de la v2.** La v2 no está en ningún repo
   git (es solo la carpeta `~/workspace/mapa-tpa-v2`). Hay que crear un
   repositorio nuevo en GitHub (p. ej. `danigar2205/mapa-tpa-v2`) y subir
   ahí el contenido de esta carpeta, incluido `render.yaml`. NO usar el
   repo `danigar2205/mapa-tpa` ni su rama `main`: ahí vive la v1 en vivo
   y el servicio actual apunta a él.
2. **Acceso a Render.** Muse no tiene conector ni clave API de Render.
   Opciones:
   - **(a) Con clave API de Render del usuario:** Daniel crea una API Key
     en el panel de Render (Account Settings → API Keys) y se la pasa a
     Muse por el flujo seguro. Con ella Muse puede crear el servicio web
     `mapa-tpa-v2` desde el repo nuevo (Blueprint `render.yaml`) y
     devolver la URL `https://mapa-tpa-v2.onrender.com`.
   - **(b) Creándolo Daniel en el panel:** en Render → New → Web Service
     → Build and deploy from a Git repository → elegir el repo nuevo de
     la v2 → Render detecta `render.yaml` y crea el servicio
     `mapa-tpa-v2` (web, `gunicorn app.wsgi:app`). Después, en
     Environment, rellenar las variables de `render.yaml` (obligatoria
     para producción: `FLASK_SECRET_KEY` con un valor aleatorio propio;
     opcionales al principio: Avanza, buzón y Telegram — sin ellas la
     web funciona, pero Avanza pedirá login sin credenciales guardadas,
     el buzón no enviará correo y el bot no arrancará).
   - **(c) Otra vía — Tailscale Funnel:** sin GitHub ni Render. Daniel
     conecta esta máquina a su red Tailscale (la VM no está conectada
     ahora) y Muse expone el servidor local con `tailscale serve` +
     Funnel, que da una URL pública `https://<nombre>.ts.net`. Requiere
     que Daniel inicie sesión en Tailscale en esta máquina; el enlace
     solo vive mientras el túnel esté en marcha.
   - **No viables en este entorno (probado 2026-12-09):** túnel rápido de
     Cloudflare (`trycloudflare.com`, falla el TLS contra su API) y
     localtunnel (`npx localtunnel`, no llega a publicar la URL).
     Vercel tampoco está conectado y la app es Flask+gunicorn, no
     encaja sin adaptarla.

3. **(Opcional, después de probar la web) el worker de Telegram:**
   crear el servicio `mapa-tpa-telegram-v2` del mismo `render.yaml`
   (o dejarlo sin crear: la web no lo necesita). Si se crea, hacen
   falta `TELEGRAM_BOT_TOKEN` y un disco persistente en `/var/data`
   con `BOT_STATE_DB=/var/data/mapa-tpa-telegram.sqlite3`
   (sin disco, un redeploy puede repetir avisos; ver `TELEGRAM_BOT.md`).

### Sustitución de la v1 (solo cuando Daniel lo diga)

Cuando el enlace de prueba le guste, la sustitución NO es automática:
hay que decidir si la v2 pasa a `danigar2205/mapa-tpa` (rama `main`) y
al servicio `mapa-tpa` de Render, o si el servicio `mapa-tpa-v2` pasa a
ser el definitivo. Antes de eso quedan pendientes: parada de Enlaces
(falta su ubicación y líneas), coordenadas de «Pradilla de Ebro.
Marquesina C/Costa» por confirmar, y ver un autobús real de la T05
moviéndose en el mapa en horario de servicio.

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

## Tests

332 tests en verde (0 fallidos), con `pytest` y con `unittest`:

- 214 heredados de la v1 + mapa en vivo (buzones, horarios, demanda por
  sentido, Avanza, bot, importador).
- 44 nuevos en `tests/test_api_v2.py`: capa de datos (conteos, rutas
  eliminadas T13-25/59 y T12-04/21/22/52/54/55, Hispanidad), cada
  endpoint v2, la 22:00 Zaragoza → Calatayud (miércoles sí, sábado no)
  y la 20:30 de vuelta, el tramo T13-08 por sentido, la nota exacta de
  la T12-53, la fusión RT+programado, vehículos (200 `[]`, 404, 503),
  buzón v2, compat v1 y el catch-all SPA; en la Fase 3 se añaden las
  salidas de Blesa (T12-53, nota exacta y tramo de una sola parada), el
  tramo completo de la T13-08 desde Calatayud, la próxima fecha con
  servicio (Tiermas, T01-12) y el cableado del router SPA (navegación
  sin recarga, Atrás, enlaces profundos, vistas Parada/Línea/Buzón).
- 24 nuevos en `tests/test_fase5.py`: favoritos (misma clave y formato
  que la v1, migración, guardar/quitar parada y línea), alertas
  (sondeo 60 s, ventana ≤ 10 min, anti-duplicado por trip_id, solo
  T05, permiso denegado), Avanza como vista propia (mismos endpoints
  que la v1, sin claves internas ni caché), repaso de demanda
  (T13-07, T14-53/T14-60, T01 entera, Blesa mixta sin rojo) y la
  confirmación de la parada T01 de Delicias a 101 m de la T13
  (fusionada en la Fase 6).
  La lógica JS de favoritos/alertas/Avanza se verificó además
  ejecutando sus funciones tal cual en Node (23 + 16 + 18
  comprobaciones, 0 fallos).
- 14 nuevos en `tests/test_auditoria.py` (Fase 6): ficheros de datos
  idénticos a la v1 (sha256), días de circulación según el PDF
  (T14-04 ida LXV+S, vueltas 15:30 LX / 18:30 V / 18:00 S; T01-12
  13:30 solo-domingo/festivo y 08:20 solo-sábado; T13-01 22:00 y 20:30
  LMXJV), demanda (conteos y teléfonos, T13 21 líneas / 80 pares,
  T12 solo Blesa), notas exactas (T12-53, T14-53, T14-60), tramo
  T13-08 por sentido, Hispanidad, rutas eliminadas (ausentes y 404),
  menú (solo T01/T05/T12/T13/T14) y tiempo real solo T05, fusión de
  Delicias T01, y la auditoría completa v1 ↔ v2 como test
  (1.709 expediciones, 0 discrepancias).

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

## Qué queda para la siguiente fase (Fase 7: entrega con enlace de prueba)
- Pendientes conocidos (no de esta fase): parada de Enlaces (falta
  ubicación y líneas, pendiente de Daniel); coordenadas de «Pradilla de
  Ebro. Marquesina C/Costa» por confirmar; comprobación visual del mapa
  en vivo con autobuses reales en horario de servicio (el feed
  devolvía `[]` fuera de horario).
