# Mapa TPA v2 — Documento de diseño (FASE 1)

> **Estado:** solo diseño. No se ha escrito código de la app nueva y no se ha
> modificado nada de la app actual (`~/workspace/mapa-tpa`) ni de la copia de
> partida en `~/workspace/mapa-tpa-v2` (que el orquestador ya dejó como copia
> de la v1: `app.py`, `templates/index.html`, `data/`, `scripts/`, `tests/`).
> Este documento es la única entrega de esta fase.
>
> **Fecha:** 2026-12-09. **Base auditada:** app actual en `main`, PR #65,
> 202 tests (`tests/test_validaciones.py`, `test_avanza_urbanos.py`,
> `test_bot_worker.py`, `test_importador_gtfs.py`).
> **Repo:** `danigar2205/mapa-tpa`. **Web en vivo:** `mapa-tpa.onrender.com`.
> **Zona horaria de toda la app:** `Europe/Madrid`.

---

> **2026-12-28:** los autobuses urbanos de Zaragoza (integración Avanza: vista `/avanza`, endpoints `/api/avanza/*`, login y barrido GPS) se eliminaron por completo de la v2 por orden de Daniel. Las menciones a Avanza que quedan en este documento son historia de fases anteriores, salvo el operador de las concesiones interurbanas T01/T03 en el catálogo. El Redis compartido se queda para el registro T05-01 y los recordatorios del reloj.

## 0. Principio: interfaz limpia y despejada (regla prioritaria del usuario)

Esta es la regla que rige **todas** las pantallas de la v2, por encima de
cualquier otro criterio estético. La queja del usuario es concreta: la app
actual apila paneles, popups y carteles unos encima de otros y así no es
útil ni queda bien.

### 0.1 La regla, en una frase

**Una sola cosa a la vista cada vez, jerarquía clara, cada elemento en su
sitio, sin apilar paneles ni popups unos encima de otros.**

### 0.2 Reglas operativas (obligatorias, no orientativas)

1. **Una vista a la vez.** La app es una navegación por vistas (pantallas),
   no un escritorio de ventanas. En cada momento el usuario está en UNA
   vista: Inicio, Mapa, Parada, Línea, Planificador, Favoritos, Buzón o
   Avanza. Cambiar de vista es **navegar** (con botón Atrás del sistema y
   del navegador funcionando), no abrir algo encima.
2. **El mapa despejado.** Sobre el mapa solo puede haber, como mucho, **una
   única barra mínima**: la barra de búsqueda o el botón «Volver». Nada de
   panel lateral + panel inferior + popup + cartel de aviso a la vez.
   Los controles de capas (paradas / buses) y de filtros de línea no van
   flotando sobre el mapa: van en la vista de controles de la concesión
   (una vista propia) o en una única barra inferior fija que forma parte
   del layout, nunca como capa flotante apilada.
3. **Sin popups sobre el mapa.** Al pulsar una parada, un bus o una línea
   se **navega a su vista dedicada** (pantalla completa en móvil; en
   escritorio, la vista sustituye al mapa, no lo cubre). No se abre un
   popup de Leaflet sobre un panel que a su vez está sobre el mapa.
   La información de la parada/bus/línea vive en su vista, con su propio
   título, su propio botón Atrás y su propio contenido. El mapa queda
   detrás, inactivo, hasta que el usuario vuelve.
4. **Un solo panel inferior, y solo cuando sustituye al mapa.** Se admite
   como única excepción un panel inferior (bottom sheet) **si y solo si**
   es la única capa visible y su apertura oculta/repliega el resto: al
   abrirse, el mapa pasa a ser fondo inerte y no hay ninguna otra capa
   (ni barra de filtros, ni cartel, ni popup) visible a la vez. En la
   práctica, la v2 prefiere la navegación a vista completa; el bottom
   sheet queda reservado, si acaso, para la vista de parada en móvil y
   debe documentarse como decisión explícita en la fase que lo introduzca.
5. **Los avisos van dentro de la vista que les corresponde.** Demanda,
   notas de reserva, «sin buses en vivo», errores de red, «GTFS vigente
   hasta…» y cuotas del buzón se muestran **inline**, en el lugar del
   contenido al que pertenecen (por ejemplo, la nota de reserva dentro de
   la vista de línea; «sin buses» dentro de la vista de mapa en vivo,
   como estado vacío, no como cartel flotante). Nunca como toast/cartel
   flotante que tape el mapa o se apile sobre otro aviso.
6. **Regla de control (test de aceptación de cada pantalla).** Si una
   pantalla necesita apilar más de un panel flotante, hay que
   **rediseñarla**: no se añade la segunda capa. Ninguna pantalla de la
   v2 puede tener dos o más capas flotantes simultáneas. El inventario de
   capas por pantalla (§2) es parte del criterio de aceptación de cada
   fase (§5): cada pantalla lista explícitamente «capas flotantes: 0 o 1»
   y qué es esa única capa, si la hay.
7. **Excepciones cerradas (las únicas).** Solo se permiten encima de una
   vista: (a) el modal de login de Avanza (pantalla de acceso, sin mapa
   detrás activo) y el modal del buzón —ambos a pantalla completa en
   móvil, con fondo bloqueado y sin ninguna otra capa—; (b) el diálogo
   nativo de permiso de notificaciones/geolocalización del navegador,
   que no controla la app. Todo lo demás es navegación.
8. **Móvil primero, táctil grande.** Android es el dispositivo principal
   del usuario. Zonas táctiles ≥ 44 px, una sola columna, sin hover como
   única vía de acceso a ninguna función, texto legible sin zoom. El
   escritorio es la misma navegación por vistas en un contenedor más
   ancho, no una segunda interfaz con paneles laterales apilados.

### 0.3 Antes (app actual: qué se apila hoy) → Después (v2: cómo queda)

Inventario verificado en `templates/index.html` (11.956 líneas: CSS + HTML
+ JS en un solo archivo) y en `app.py`:

| # | Hoy (v1) — apilamiento real | V2 — cómo queda |
|---|---|---|
| 1 | **Mapa + panel lateral (`#header-card` / dashboard-sidebar) + popup Leaflet de parada + panel de recorrido de línea** encima del mapa, a la vez. El popup muestra llegadas/horarios y el recorrido se abre en otro panel sobre el mismo mapa. | Mapa limpio (solo barra mínima). Pulsar parada → **vista Parada** (pantalla completa). Pulsar «Ver recorrido» → **vista Línea / Recorrido**. Atrás vuelve al mapa. Nunca las tres cosas a la vez. |
| 2 | **Popup de parada con llegadas RT + horarios + tramo a la demanda + botón de favorito + selector de fecha**, todo dentro de un popup flotante sobre el mapa, con cuentas atrás actualizándose cada 5 s. | Vista Parada dedicada (§2.3): cabecera con nombre/localidad, pestañas o secciones apiladas **en flujo vertical** (no en capas): «Próximas» (RT), «Horarios» (por fecha), «Demanda» si aplica. El selector de fecha es un control inline de esa vista. |
| 3 | **Cartel de aviso de capas GTFS (`#aviso-capas-gtfs`)** flotante sobre el mapa cuando falla `/api/mapa`, más el loader a pantalla completa y el panel de filtros. | Estado vacío/error **inline** en la vista Mapa: si falla la carga, la vista muestra el error y el botón «Reintentar» como contenido, no como cartel flotante. |
| 4 | **Panel de filtros de líneas + panel de favoritos (header y home) + resultados de búsqueda**, tres paneles desplegables en la cabecera, sobre el mapa o sobre la portada. | Filtros de línea: sección dentro de la vista Mapa (vista de controles, §2.2) o lista inline bajo la barra; nunca un desplegable flotante sobre marcadores. Favoritos: **vista propia** (§2.7). Búsqueda: **vista Inicio/Buscador** (§2.1); los resultados son una lista en flujo, no un desplegable flotante. |
| 5 | **Panel Avanza urbanos flotante (`#avanza-urbanos-panel`, `position: fixed`) + modal de login Avanza + lista de buses**, con el mapa oculto por CSS (`body.avanza-mode #map {display:none}`) pero el panel flotando sobre la portada. | Avanza es una **vista propia** a pantalla completa (§2.8): login → lista de buses. Sin mapa detrás, sin panel flotante. El login es la única capa modal permitida y va a pantalla completa en móvil. |
| 6 | **Modal del buzón + toasts/avisos de favoritos + aviso de permiso de notificaciones** apilables sobre cualquier pantalla. | Buzón: **vista propia** (§2.7) o modal a pantalla completa sin nada detrás. Avisos de favoritos y de permisos: texto inline en la vista Favoritos. |
| 7 | **Portada «selector de plataforma» (TPA / CTAZ) + portada de inicio + mapa**: dos portadas encadenadas antes de llegar al mapa, con la tarjeta CTAZ desactivada y el acceso Avanza como botón flotante en el pie. | Una sola portada: **Inicio** (§2.1). CTAZ no es una tarjeta que ocupe media pantalla: es una línea informativa al pie («CTAZ: pendiente de datos GTFS/GTFS-RT»). Avanza es un elemento del menú principal, no un botón flotante. |
| 8 | **Marcadores de bus con popup propio + marcadores de parada + polilíneas ausentes** (no hay `shapes.txt`: los trazados están desactivados en el mapa actual). | Mapa en vivo T05 (§2.2): marcadores de bus y de parada sobre mapa limpio. Pulsar un bus → **vista Bus** (detalle del vehículo/servicio). El trazado de la línea, si se incorpora, es una única línea sobre el mapa, no un panel. Ver §6, decisión D-9 (shapes). |

**Consecuencia arquitectónica:** el frontend de la v2 es un **router de
vistas** (hash o History API) con un contenedor único (`#vista`) que
renderiza una vista a la vez y un estado de navegación explícito
(`vista actual, parámetros, pila de atrás`). No existe ningún componente
«popup sobre mapa» ni «panel flotante genérico» en la librería de
componentes. Cada vista nueva debe declarar en su ficha (§2): qué es lo
único que se ve, cuál es la única capa flotante permitida (0 o 1, y cuál)
y a qué vista lleva cada acción. Si una ficha no puede rellenarse sin
dos capas, la vista se rediseña antes de programarse.

---

## 1. Inventario completo de funciones actuales (qué debe conservar la v2)

Leído de `app.py` (5.054 líneas), `templates/index.html` (11.956 líneas),
`gtfs_datasets.py` (338 líneas), `bot_worker.py` (530 líneas),
`TELEGRAM_BOT.md`, `docs/CONFIGURACION_BUZON.md`,
`docs/INCORPORAR_CONCESION.md`, `scripts/importar_gtfs.py` (631 líneas) y
`data/correcciones_gtfs.json` (v1).

### 1.1 Catálogo y datos base

| # | Función | Origen actual | Debe conservarse en v2 |
|---|---|---|---|
| F01 | Catálogo de las 15 concesiones T01–T15 con descripción, operador y logo; estado por concesión | `GET /api/concesiones` ← `gtfs_datasets.construir_catalogo_publico()`; botones `.btn-menu` hardcodeados en `index.html` con `data-operador` y logos externos | Sí. Pero los botones NO se hardcodean en HTML: se renderizan desde la API. Logos: ver riesgo R-6 (URLs externas frágiles) |
| F02 | Solo T01/T05/T12/T13/T14 seleccionables; resto bloqueadas con candado y «En preparación» | `CONCESIONES_REVISADAS = {T01, T05, T12, T13, T14}` en `gtfs_datasets.py`; `disponible = revisada AND has_map` | Sí, regla no negociable. Añadir una concesión revisada = añadir su código a esa lista (un solo punto de cambio) |
| F03 | Tiempo real solo T05 | `CONCESIONES_CON_TIEMPO_REAL = {T05}`; `FUENTES_GTFSRT_POR_CONCESION` solo T05 | Sí, regla no negociable. No inferir RT de que exista GTFS estático |
| F04 | Datos por concesión: 3 ficheros `data/gtfs_tXX_{map,lookup,timetable}.json.gz.b64` (45 ficheros, T01–T15). Totales verificados 2026-12-09: 350 rutas en total; T01 55 rutas / 706 viajes / 8.216 `stop_times`; T05 3 rutas / 24 viajes / 322; T12 7 / 43 viajes reconstruidos; T13 34 / 517 / 5.041; T14 16 / 140 paradas | `gtfs_datasets.cargar_datasets_gtfs()` | Sí, formato de fichero sin cambios en Fase 1–2 (ver §4.3). El importador los regenera |
| F05 | Correcciones duraderas desde PDF oficial (mandan sobre GTFS): horarios reconstruidos, rutas eliminadas, paradas nuevas, renombres, demanda, notas de reserva | `data/correcciones_gtfs.json` v1 + `scripts/importar_gtfs.py:aplicar_correcciones_gtfs()` (se aplica **en la importación**, no en runtime; los datasets ya llevan las correcciones baked) | Sí, sin reescribir horarios. Detalle en §1.6 |
| F06 | Correcciones de coordenadas en runtime (no en el fichero): T05 Lugarico de Cerdán (41.649452, −0.790304) y El Condado (41.59113888888889, −0.66819444444444); T11 Violante de Hungría y Cutanda | `gtfs_datasets._corregir_coordenadas_t05/_t11()` (coincidencia exacta por nombre normalizado) | Sí, mover a tabla de datos explícita (§4.3), no a código hardcodeado |
| F07 | Paradas fusionadas: una sola parada visible por estación, conservando todos los `stop_id` (Huesca Estación, Zaragoza Delicias —13 ids—, Ejea) | `gtfs_datasets.GRUPOS_PARADAS_FUSIONADAS` + `_fusionar_paradas_equivalentes()`; el marcador fusionado expone `stop_ids[]` y las consultas aceptan `?stop_ids=` | Sí. Es imprescindible para horarios/llegadas correctos en Delicias y para el planificador (§3.4) |
| F08 | Vigencia GTFS: `horarios` rechaza fechas fuera de `[hoy, vigencia_gtfs_hasta]` (400) y devuelve `proxima_fecha_disponible` cuando no hay salidas ese día | `app.py:obtener_vigencia_gtfs()`, `obtener_proxima_fecha_servicio_gtfs()`; `calendar.txt`/`calendar_dates.txt` | Sí, y mostrar la vigencia en la vista (inline, §0.2.5), no solo como error |

### 1.2 Mapa y paradas (concesión)

| # | Función | Endpoint / UI actual | Conservar en v2 |
|---|---|---|---|
| F09 | Mapa Leaflet 1.9.4 + OpenStreetMap, marcadores de parada por línea, color GTFS por línea (validado antes de inyectar en `style`) | `GET /api/mapa/<concesion>` → `{concesion, routes[], stops[], funciones{}}`; `initMap()`, `cargarCapasGTFS()` | Sí. Mapa limpio (§2.2). Sin `shapes`: trazados desactivados (ver §6 D-9) |
| F10 | Cada parada muestra las líneas que paran en ella (`stop.lineas[]`, ordenadas) y su concesión | `/api/mapa/<linea>` agrupa por `stop_id` | Sí |
| F11 | Filtro de líneas: activar/desactivar líneas visibles (paradas y buses), con resumen y persistencia local | `actualizarFiltrosLineas()`, `toggleFiltroLinea()`, `guardarSeleccionFiltrosLineas()` (localStorage) | Sí, pero como sección inline de la vista Mapa, no como panel flotante (§0.3.4) |
| F12 | Capas paradas / buses (mostrar/ocultar) | `alternarParadas()`, `actualizarVisibilidadParadas/Flota()` | Sí, como controles inline de la vista Mapa |
| F13 | Búsqueda de paradas por texto (nombre/localidad) y paradas cercanas por geolocalización del usuario (distancia haversine) | `buscarParadasCercanas()`, `mostrarResultadosParadas()`, `distanciaEntrePuntos()`; sin endpoint de búsqueda en backend: busca sobre los datos ya cargados de `/api/mapa` | Sí. En v2 con endpoint propio `GET /api/v2/paradas?q=&cerca=` (§3.2) para no obligar a descargar toda la concesión antes de buscar |
| F14 | Centrar en mi ubicación; centrar en un vehículo (`centrarEnVehiculo(id)`, `centrarEnBus()`) | Geolocalización del navegador; `actualizarBus()` | Sí |
| F15 | Tema claro/oscuro persistente | `data-theme-toggle`, clases `body.theme-dark` | Sí, conservar (preferencia del sistema por defecto; decisión D-6) |

### 1.3 Llegadas en tiempo real y horarios programados (parada)

| # | Función | Endpoint / lógica actual | Conservar en v2 |
|---|---|---|---|
| F16 | Próximas llegadas en tiempo real (solo T05): fusiona `TripUpdates` de dos proveedores (GMV `tpaits.gmv.com` y Sintram `sintram.consorciozaragoza.es`), caché compartida 5 s por feed, timeout 7–8 s | `GET /api/paradas/<stop_id>/llegadas?concesion=T05&stop_ids=<ids fusionados>` → `{llegadas[], tiempo_real_disponible, actualizado}`; `obtener_llegadas_en_tiempo_real()` | Sí. Respuesta por llegada: `linea, destino (=sentido: localidad de la última parada, no el headsign genérico), sentido, headsign, direction_id, hora, minutos, timestamp, retraso_segundos, pasado, fuente:"Tiempo real", trip_id, direccion, vehicle_id, entity_id, stop_id` |
| F17 | Sentido resuelto por destino real: el headsign GTFS es el nombre genérico del corredor en ambos sentidos, así que el sentido es la localidad de la última parada del viaje (p. ej. T05-01: 16:46 y 18:31 → Fraga, 19:42 → Zaragoza). Sin esto las salidas se agrupaban mal | `resolver_sentido_llegada_gtfs()`, `resolver_destino_horario_gtfs()`, `obtener_destino_final_viaje_gtfs()` | Sí, es lógica de negocio crítica; va al módulo de dominio (§4.2), con tests |
| F18 | Horarios programados por parada y fecha: filtra por `calendar`+`exceptions` del día, excluye la última parada de cada viaje (no es una salida hacia sí misma) y los destinos que vuelven a la misma estación, excluye salidas ya pasadas hoy, ordena por hora | `GET /api/paradas/<stop_id>/horarios?concesion=&fecha=YYYY-MM-DD&stop_ids=` → `{fecha, horarios[], vigencia_gtfs_hasta, proxima_fecha_disponible, mensaje}` | Sí. Respuesta por salida: `linea, destino, sentido, headsign, hora, timestamp, a_demanda, telefono_reserva, nota_reserva, tramo_a_demanda[], direccion, direction_id, trip_id, fuente:"Horario oficial"` |
| F19 | Fusión RT + programado en el popup: deduplica por `trip_id`, el RT manda en hora/minutos/retraso; cuentas atrás cada 5 s; refresco 30 s (5 s si hay llegada inminente); solo el día actual mezcla RT | `cargarLlegadasParada()` en `index.html` | Sí, pero la fusión la hace el **backend** en el endpoint unificado de salidas (§3.2, `GET /api/v2/paradas/{id}/salidas`): el frontend no debe reimplementar la deduplicación |
| F20 | Selector de fecha de horarios (hoy … `vigencia_gtfs_hasta`), con mensajes cuando no hay servicio ese día y próxima fecha con servicio | `fechaMadridISO()`, `desplazarFechaISO()`; `proxima_fecha_disponible` del backend | Sí, inline en la vista Parada |

### 1.4 Tiempo real: buses en vivo (T05)

| # | Función | Endpoint / lógica actual | Conservar en v2 |
|---|---|---|---|
| F21 | Posiciones de buses en vivo T05: `VehiclePositions` de GMV + Sintram (gzip si procede), parseo protobuf `gtfs_realtime_pb2`, deduplicación por (trip, route, trip_id) → vehículo → entity/posición, prioridad al primer proveedor | `GET /api/buses/<linea>` → lista de buses o `[]` (concesión válida sin feed / sin vehículos) / 404 (concesión desconocida) / 503 (ningún feed responde) | Sí, renombrado a `GET /api/v2/vehiculos` (§3.2). Conservar la semántica 200 `[]` vs 503 |
| F22 | Datos por bus: `id, trip_id, linea, coche (label), matricula (license_plate, o vacía), lat, lon, ocupacion (texto ES), ocupacion_color, velocidad_kmh, retraso ("Sin datos" si no hay TripUpdate), retraso_segundos, proxima_parada ("En trayecto"), destino` | `obtener_estimaciones_tripupdates()` cruza TripUpdates por `trip_id` → `vehicle_id` → `coche`; `procesar_ocupacion()`, `convertir_velocidad_kmh()`, `formatear_retraso_gtfs()` | Sí. No inventar matrícula, velocidad ni retraso cuando el feed no los da (ver §6) |
| F23 | Polling de buses cada 5 s en el mapa; icono de bus por línea; clic en bus → centrar + detalle | `actualizarBus()`, `setInterval(..., 5000)`, `obtenerIconoBus()` | Sí, pero clic en bus → **vista Bus** (§2.2), no popup. Polling 5 s solo con la vista Mapa visible; pausar en background / al cambiar de vista |
| F24 | Estado de conexión / feed caído visible | `actualizarEstadoConexion()` | Sí, como estado inline de la vista Mapa («Sin conexión con el feed en vivo — mostrando horarios»), nunca cartel flotante |

### 1.5 Recorrido de línea y demanda

| # | Función | Endpoint / lógica actual | Conservar en v2 |
|---|---|---|---|
| F25 | Recorrido ordenado de una línea por sentido (no alfabético): viaje más largo de cada sentido como base + inserción de paradas de otros viajes entre sus vecinas (variantes/desvíos, p. ej. Moneva/Plenas en T12-20) | `GET /api/recorrido/<concesion>/<linea>` → `{concesion, linea, long_name, a_demanda, telefono_reserva, nota_reserva, paradas_a_demanda[], sentidos[]}`; `sentidos_recorrido_linea()`, `tramos_a_demanda_recorrido()` | Sí, renombrado a `GET /api/v2/lineas/{concesion}/{linea}/recorrido` |
| F26 | Demanda por línea entera: T01 28 líneas (tel. 607.361.730), T14 5 líneas T14-50/51/58/59/60 (tel. 976 909 147). En la vista: «· a demanda» en el filtro de línea y en el popup | `info.a_demanda`, `telefono_reserva` en `/api/mapa` y `/api/recorrido` | Sí |
| F27 | Demanda por parada: T13 21 líneas / 80 pares (línea, parada), tel. 976 21 93 20; T12 solo Blesa en T12-53, tel. 976 43 43 04. El usuario dijo «Pulgosa»; el PDF pone **Purujosa** | `a_demanda_paradas[]` (stop_ids) por ruta | Sí |
| F28 | Demanda por sentido/destino: el tramo a la demanda se indica por sentido, no solo por línea (p. ej. T13-08 desde Calatayud NO es a la demanda, pero hacia Tierga–Purujosa sí hay que reservar). Resumen con solo el nombre del pueblo y **todas** las paradas del tramo, no solo los extremos (p. ej. T13-08: Tierga, Trasobares, Calcena, Purujosa) | `tramos_a_demanda_recorrido()` → `tramos_a_demanda[]` por sentido en recorrido y en cada salida programada; `_acortar_lista_paradas()`, `nombre_corto_localidad()` | Sí. Es la regla de demanda más fina y la que más errores ha dado: va con tests propios |
| F29 | Rojo en el mapa SOLO para paradas exclusivamente a la demanda (todas las líneas que paran en ella son a la demanda para esa parada). Paradas mixtas (Blesa en T12; Calatayud Estación en T13) NO van en rojo; la demanda se indica al pulsar la parada | `a_demanda_exclusiva` calculado en `/api/mapa` | Sí, conservar la regla exacta |
| F30 | Notas exactas de reserva (no el aviso genérico de 24 h): T12-53 «Reserva hasta las 13:00 h del miércoles anterior · Tels. 976 43 43 04 / 976 43 43 91 · tad@autobusescampodebelchite.es · Atención: L–V 09:00–13:00 y 15:30–19:30»; T14-53 expedición 6:23 desde Añón de Moncayo; T14-60 reservas de domingos/festivos antes del jueves 20:00 h, tel. 976 909 147 | `nota_reserva` por ruta en `/api/mapa`, `/api/recorrido`, `/api/paradas/.../horarios` | Sí. Teléfono como enlace `tel:` en la vista |
| F31 | Parada renombrada con coordenadas corregidas: «Vía Hispanidad, 80» (GTFS) no existe → «Zaragoza. Vía Hispanidad (NII - CEIP Hispanidad)», 41.646449, −0.922940 | `renombres_paradas[]` en correcciones (aplicado en importación) | Sí, ya baked en los datasets; no tocar |

### 1.6 Contenido exacto de `data/correcciones_gtfs.json` (v1) — lo que la v2 reutiliza sin reescribir

- `fuentes`: T01 PDF a 1-nov-2026, T13 PDF Monbus (sin fecha en título), T12 PDF a 6-nov-2026, T14 PDF a 19-oct-2026. GTFS base 2026-12-03.
- `horarios` (rutas reconstruidas desde PDF, viajes con `direccion`, `dias` en etiquetas L/M/X/J/V/S/DF, paradas con `stop_id`+`hora`): T01 55 rutas, T13 34, T12 7, T14 16.
- `eliminadas`: T13-25 (Calatayud↔Bijuesca, 8 viajes), T13-59 (Peramán↔Alagón, 2 viajes); T12-04, T12-21, T12-22, T12-52, T12-54, T12-55. En T01 nada que borrar (PR #57 la reconstruyó entera).
- `paradas_nuevas`: 16 (ids `corr-t01-*` / `corr-t13-*`, p. ej. Sabiñánigo Av. del Ejército 35, Esco, Ateca IES Zaurín; Pradilla de Ebro Marquesina C/Costa en T14).
- `renombres_paradas`: 1 (Vía Hispanidad, §1.5 F31).
- `telefonos_demanda`: T01 607.361.730 · T13 976 21 93 20 · T12 976 43 43 04 · T14 976 909 147.
- `a_demanda` (por línea): T01 28 líneas, T14 5 líneas (§1.5 F26). `a_demanda_paradas` (por parada): T13 21 líneas, T12 1 línea (T12-53).
- `notas_reserva`: T12-53, T14-53, T14-60 (§1.5 F30).
- **Pendiente conocido:** la parada de Enlaces (Zaragoza) es una parada distinta, en otra ubicación, que falta en la plataforma; está pendiente de que Daniel diga dónde está y qué líneas paran ahí. La v2 no la inventa.

### 1.7 Favoritos y alertas (solo frontend, localStorage)

| # | Función | Lógica actual | Conservar en v2 |
|---|---|---|---|
| F32 | Favoritos de paradas: guardar/quitar, lista en portada y en cabecera del mapa, contador, abrir la parada (navega a su concesión y la selecciona) | `leerFavoritos()/guardarFavoritos()` en localStorage (con recuperación de JSON corrupto: `recuperarFavoritosCorruptos()`); cada favorito: `{id, nombre, concesion, avisos, notificados[]}` | Sí. Vista Favoritos propia (§2.7). Clave de almacenamiento versionada (`mapatpa:favoritos:v2`) con migración desde la v1 |
| F33 | Alertas de favoritos: notificación del navegador cuando una llegada RT de una parada favorita con avisos está a ≤ 10 min (0 = «está llegando»); sondeo cada 60 s; anti-duplicado por clave estable `concesion:stop:fecha:trip:<trip_id>` o `...:servicio:<linea>:<sentido>:<hora HH:MM>` (nunca por timestamp predicho, que cambia en cada sondeo); guarda últimas 30 claves notificadas por favorito | `alternarAvisosFavorito()`, `iniciarSondeoAlertasFavoritos()`, `comprobarAlertasFavoritos()`; solo si la concesión tiene tiempo real (hoy solo T05) y con permiso `Notification` concedido; si el permiso se deniega, desactiva los avisos y avisa inline | Sí, con la limitación honesta: **requiere que la app permanezca abierta** (no hay Service Worker ni push en servidor). Ver §6, decisión D-3 |
| F34 | Búsqueda/filtro de concesiones en portada por texto (nombre, código, operador) | `#buscador-concesiones`, contador «15 concesiones» | Sí, dentro de la vista Inicio |

### 1.8 Buzón de sugerencias y quejas

| # | Función | Lógica actual | Conservar en v2 |
|---|---|---|---|
| F35 | Formulario: tipo (sugerencia/queja), asunto 4–120, mensaje 20–5.000 (contador), nombre opcional ≤ 80, correo opcional válido (Reply-To) | `POST /api/buzon` + `GET /api/buzon/estado` → `{disponible}` (el formulario solo se habilita si hay proveedor configurado) | Sí, renombrado a `/api/v2/buzon*` (§3.2). Validaciones idénticas en backend |
| F36 | Envío por Resend HTTPS (prioridad; `BUZON_RESEND_API_KEY`, remitente `Mapa TPA <onboarding@resend.dev>`, destino `ribota2010@gmail.com` por defecto) o Gmail SMTP (plan de pago Render; SMTP bloqueado en plan gratuito). Sin secretos en el cliente | `obtener_configuracion_resend()`, `obtener_configuracion_buzon()` | Sí, sin cambios de proveedor |
| F37 | Antispam: honeypot `website` (responde `{ok:true}` sin enviar), cuota 2 envíos / navegador / 24 h y 5 / IP / 24 h (cookie HttpOnly `mapatpa_buzon_id`, 30 días), mínimo 60 s entre envíos por IP, cuerpo ≤ 12.000 bytes; si el proveedor falla, se libera la reserva de cuota | `comprobar_cuota_buzon()`, `retirar_reserva_cuota_buzon()`, `limitar_envios_buzon()` | Sí. En v2 la cuota vive en el módulo buzón, no en `app.py`; considerar persistirla (hoy es memoria del proceso: se pierde al reiniciar gunicorn — riesgo R-4) |
| F38 | Moderación básica en servidor: lista de insultos/amenazas (normaliza tildes, leetspeak `0→o, 1→i, 3→e, 4→a, 5→s, 7→t, @→a, $→s`, repeticiones y letras separadas por puntos/espacios); rechaza con 400 | `contenido_inadecuado_buzon()`, `normalizar_texto_buzon()` | Sí, tal cual (es comportamiento verificado por tests) |

### 1.9 Avanza — urbanos de Zaragoza (SIN CAMBIOS, regla no negociable)

> **Todo este bloque se traslada tal cual a la v2.** No se toca el login,
> la `secret_key` de Flask, la flota, el barrido ni la lógica de sondeo.
> Solo cambia su presentación: de panel flotante a vista propia (§2.8).

| # | Función | Lógica actual | En v2 |
|---|---|---|---|
| F39 | Login Avanza: `POST /api/avanza/login` con `{usuario, password}`; compara con `hmac.compare_digest` contra credenciales de entorno (`AVANZA_LOGIN_USER`/`AVANZA_LOGIN_PASSWORD`, por defecto unas credenciales iniciales) **o** credenciales iniciales; guarda `session["avanza_autorizado"]=True`; nunca devuelve las credenciales | `login_avanza()` | **Idéntico.** Mismo endpoint, mismo path (`/api/avanza/login`, sin versionar — ver §3.1), misma sesión |
| F40 | Logout: `POST /api/avanza/logout` limpia la sesión | `logout_avanza()` | Idéntico |
| F41 | Panel urbanos: `GET /api/avanza/urbanos[?forzar=1]` → 401 sin sesión; devuelve el último barrido único + progreso, sin bloquear: `{buses[], actualizado, actualizado_epoch, fase, escaneo_en_curso, seguimiento_en_curso, progreso, total_progreso, paradas_consultadas_count, paradas_sin_respuesta_count, lineas_detectadas[], coches_unicos_detectados, errores[], ...}`; las claves internas (`_postes_red`, `buses_parciales`, …) se eliminan antes de responder; `Cache-Control: no-store` | `get_avanza_urbanos()` | Idéntico (endpoint sin versionar). El frontend lo consume igual, en vista propia |
| F42 | Barrido de toda la red de postes: (1) lee líneas y postes por sentido de la web de Avanza; (2) consulta `fRefrescaEmpresaExternos` una vez por poste (`coche=0`) en `https://gps.avanzabus.com/index.php/zaragoza/fRefrescaEmpresaExternos`; (3) fusiona por coche; un coche puede no aparecer en los dos próximos de un poste pero sí en otro; la fuente limita lo anunciado por poste: **no se puede prometer que un coche ausente no esté circulando** | `descubrir_postes_avanza()`, `consultar_flota_avanza_urbana()`, `_trabajador_barrido_avanza()`, `_trabajador_seguimiento_avanza()` | Idéntico. Mover el código a `app/avanza/` sin cambiar la lógica |
| F43 | Estado compartido entre workers gunicorn: Redis (lock `AVANZA_REDIS_LOCK_TTL=60` s) o JSON atómico en disco; catálogo de postes TTL 6 h (`AVANZA_CATALOGO_POSTES_TTL=21600`); flota TTL 360 s (`AVANZA_URBANOS_TTL`, mín. 120 por env); una carga de > 90 s nunca se presenta como flota actual (`max_antiguedad_visible = min(90, TTL)`) | `_leer/_guardar_avanza_estado_compartido()`, `_sincronizar_avanza_estado_compartido()` | Idéntico |
| F44 | UI Avanza: vista GPS independiente, sin mapa ni marcadores (lista): estadísticas (coches únicos, líneas detectadas), buscador por coche/línea/destino (normalizado sin tildes), lista `coche | línea (color) | destino`, estado en vivo (cargando/error/vacío), refresco cada 3 s, botón «forzar» nuevo barrido | `actualizarAvanzaUrbanos()`, `renderizarListadoAvanza()` | Idéntico en contenido; cambia solo el contenedor: vista propia a pantalla completa, sin panel flotante (§0.3.5) |
| F45 | Seguridad de sesión: cookie segura en producción por defecto, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin` en todas las respuestas | `_anadir_cabeceras_seguridad()`, `_cookie_sesion_segura_por_defecto()` | Sí, para toda la v2 |

### 1.10 Bot de Telegram (worker independiente)

| # | Función | Lógica actual (`bot_worker.py`, `TELEGRAM_BOT.md`) | En v2 |
|---|---|---|---|
| F46 | Aviso **una sola vez** por aparición de un servicio nuevo de T05-01, T05-20 o T05-50 en `VehiclePositions` GTFS-RT. Mensaje: 🚌 Nuevo servicio localizado / Línea / Nº de coche / Matrícula (o «No facilitada por el feed») / Detectado `DD/MM/YYYY HH:MM:SS` | `procesar_servicios_nuevos()`, `formatear_mensaje()` | Sí, idéntico |
| F47 | Anti-duplicado: clave por `trip_id` si existe, si no `vehiculo:ruta:vehiculo`; una ausencia ≥ 15 min (`GAP_NUEVO_SERVICIO`) se considera nueva aparición. Si el feed cae, no se interpreta como fin de los servicios | `clave_servicio()`, tabla SQLite `servicios` | Sí |
| F48 | Comandos (solo en grupos, solo dirigidos al bot): `/start /ayuda /help` (ayuda), `/vincular` (vincula el grupo; quien vincula queda como responsable `owner_user_id`; solo un grupo vinculado a la vez), `/estado`, `/prueba`, `/desvincular` (solo el responsable). En privado responde que hay que añadirlo a un grupo | `TelegramBot.procesar_comando()`; `setMyCommands` con los 5 comandos | Sí |
| F49 | Long polling (`getUpdates`, sin webhook; elimina webhook previo), backoff 2 s / 30 s / 60 s ante fallos de Telegram, `deleteWebhook` al arrancar, reintento de `getMe` | `TelegramBot.preparar/recibir_comandos()`, `ejecutar()` | Sí |
| F50 | Estado en SQLite (`config`, `meta`, `servicios`): `BOT_STATE_DB` o `/var/data/mapa-tpa-telegram.sqlite3` en Render con disco persistente, o `data/telegram_bot.sqlite3` en local (un redeploy sin disco puede repetir avisos). Poll cada 15 s (`BOT_POLL_INTERVAL`, mín. 5). `TELEGRAM_BOT_TOKEN` obligatorio | `abrir_base_datos()`, `ruta_base_datos()`, `leer_intervalo_poll()` | Sí. En v2 el worker importa el cliente GTFS-RT del paquete compartido (§4.2) en vez de `import app as mapa`, pero la lógica no cambia |

### 1.11 Portada / gateway (lo que se simplifica)

| # | Función | Hoy | En v2 |
|---|---|---|---|
| F51 | Selector de plataforma: tarjeta TPA (entra) y tarjeta CTAZ desactivada («se habilitará cuando estén disponibles los datos GTFS y GTFS-RT del Consorcio») | `#selector-plataforma` | **Se elimina como portada doble.** Una sola vista Inicio (§2.1); CTAZ pasa a una línea informativa al pie. No se pierde información: el texto exacto se conserva como nota |
| F52 | Estadísticas de portada (nº concesiones, líneas, paradas) y nota «tiempo real solo T05» | `#pantalla-inicio` | Sí, como cabecera de la vista Inicio, con datos de `/api/v2/concesiones` + `/api/v2/estado` |
| F53 | Logos de operador por concesión (ALSA, Monbus, HIFE, Samar, Jiménez, Therpasa, Aragón Sur, Avanza, LINEcar…) con fallback a texto si la imagen externa falla | `<img onerror="...is-broken">` con URLs de Wikimedia / Busbud / webs de operador | Sí, pero con logos **locales** en `static/logos/` (ver R-6). Operadores verificados: T01 Avanza · T02 Monbus · T03 Avanza · T04 Therpasa · T05 Ágreda Bus / ALSA · T06–T07 HIFE · T08 Aragón Sur · T09 Monbus · T10 Samar · T11 Jiménez · T12 La Veloz / Samar · T13 Monbus · T14 Aragón Movilidad (Monbus–LINEcar) · T15 Therpasa |

---

## 2. Mapa de pantallas (móvil primero)

**Navegación general.** Una sola vista visible a la vez (§0). Router por
History API (`/`, `/mapa/:concesion`, `/parada/:concesion/:stopId`,
`/linea/:concesion/:linea`, `/bus/:concesion/:tripId-o-vehicleId`,
`/planificar`, `/favoritos`, `/buzon`, `/avanza`) con fallback a hash si
hace falta; el botón Atrás del sistema/navegador vuelve a la vista
anterior; cada vista tiene su propio título y su botón Atrás visible.
**Capas flotantes por pantalla: 0, salvo que la ficha diga «1» y cuál es.**
Enlaces profundos: abrir `/parada/T05/<id>` carga directamente esa vista
(sin pasar por el mapa).

**Instantánea, como la actual (decisión del usuario, 2026-12-09).** En la
app actual, al pulsar los botones la URL no cambiaba y la vista cambiaba
directamente sin cargar nada. La v2 sigue siendo INSTANTÁNEA: cambiar de
pantalla no recarga la página completa (navegación SPA por History API,
igual de rápida que ahora), PERO cada pantalla tiene además su propia
dirección (URL) que cambia al navegar: rutas compartibles para línea
(`/linea/:concesion/:linea`), parada (`/parada/:concesion/:stopId`), bus,
mapa en vivo (`/mapa/:concesion`), trayecto planificado y resto de vistas.
El botón Atrás del móvil/navegador funciona, y al recargar o abrir un
enlace compartido se llega directamente a esa pantalla. Requisito de
backend: el servidor debe servir la shell de la app para todas las rutas
de cliente (catch-all), no solo para `/`, para que la recarga y los enlaces
profundos funcionen. Tests: cada vista tiene su ruta, el Atrás funciona,
y abrir una URL profunda carga esa vista sin pasar por Inicio.

**Layout base (todas las vistas).** Cabecera mínima (marca + botón Atrás
cuando no es Inicio + tema claro/oscuro), contenido a una columna,
navegación inferior fija con 4 destinos: **Inicio · Mapa · Planificar ·
Favoritos** (el Buzón y Avanza viven en el menú de Inicio, no en la barra,
para no saturarla). La barra inferior es parte del layout, no una capa
flotante sobre contenido.

### 2.1 P1 — Inicio / Buscador

- **Lo único que se ve:** la portada. Cabecera, buscador, favoritos
  (resumen), lista de las 15 concesiones, pie informativo. Nada encima.
  Capas flotantes: **0**.
- **Qué muestra:** buscador único («Parada, línea o localidad») con
  resultados en lista en flujo (no desplegable flotante); resumen de
  favoritos (contador + 3 primeros, enlace a la vista Favoritos);
  estadísticas (15 concesiones, nº de líneas con horarios, «Tiempo real
  solo en T05»); lista de concesiones con logo, código, descripción,
  operador y estado («Disponible» / «En preparación» con candado).
  Al pie: nota CTAZ («pendiente de datos GTFS/GTFS-RT del Consorcio») y
  vigencia de los datos.
- **Acciones:** buscar (va a resultados en la misma vista, en flujo);
  tocar una concesión disponible → vista Mapa de esa concesión; tocar una
  bloqueada → no navega, muestra su estado inline («En preparación»);
  tocar un favorito → vista Parada; abrir Buzón / Avanza desde el menú.
- **De qué API vive:** `GET /api/v2/concesiones`,
  `GET /api/v2/paradas?q=…` (búsqueda), `GET /api/v2/estado`
  (vigencia, estado RT). Favoritos: localStorage del dispositivo.

### 2.2 P2 — Mapa en vivo T05 (pieza central) y mapa por concesión

- **Lo único que se ve:** el mapa a pantalla completa. Sobre él, **una
  única barra mínima**: búsqueda de parada dentro de la concesión +
  botón Volver a Inicio. Nada más flotando. Capas flotantes: **1** (esa
  barra; es parte del layout del mapa, no un panel).
- **Qué muestra:** Leaflet + OSM; marcadores de parada (rojo solo si
  `a_demanda_exclusiva`, §1.5 F29); en T05, marcadores de bus en vivo
  (icono por línea, posición cada 5 s); controles de capas y filtros de
  línea **no** flotantes: se abren como **sección inline** en la parte
  inferior del layout del mapa (una franja fija que forma parte de la
  vista, que se repliega y no se superpone a marcadores ni a la barra) o
  como vista «Controles» accesible desde la barra. Estado del feed
  inline en la barra («En vivo · actualizado HH:MM:SS» / «Sin conexión
  con el feed — mostrando horarios»).
- **Acciones:** pulsar parada → vista Parada (P3); pulsar bus → vista
  Bus (P2b); pulsar línea en filtros → filtra paradas/buses; centrar en
  mi ubicación; centrar en un bus desde su vista.
- **De qué API vive:** `GET /api/v2/concesiones/{codigo}/mapa`,
  `GET /api/v2/vehiculos?concesion=T05` (poll 5 s, solo con esta vista
  visible), `GET /api/v2/estado` (salud del feed RT).
- **P2b — Vista Bus (detalle de un vehículo/servicio).** Pantalla
  completa que **sustituye** al mapa: línea, destino, coche, matrícula
  (o «No facilitada por el feed»), velocidad, ocupación, retraso,
  próxima parada, posición («Ver en mapa» vuelve al mapa centrado en el
  bus). Sin popup. Capas flotantes: **0**.
  API: `GET /api/v2/vehiculos?concesion=T05` (el bus se busca por
  `trip_id`/`vehicle_id` en la respuesta; si ya no está en el feed, la
  vista muestra «Este servicio ya no está en el feed en vivo» + sus
  horarios programados).

### 2.3 P3 — Parada (horarios y llegadas)

- **Lo único que se ve:** la vista de la parada. Pantalla completa.
  Capas flotantes: **0**.
- **Qué muestra (en flujo vertical, por secciones):** cabecera (nombre,
  localidad, líneas que paran aquí con sus colores, botón favorito
  ★ / avisos 🔔); sección «Próximas» (llegadas RT fusionadas con
  programadas: línea, destino/sentido, minutos / «llegando», hora,
  retraso, fuente «Tiempo real» / «Horario oficial»); sección
  «Horarios» (selector de fecha inline hoy…`vigencia_gtfs_hasta`,
  lista de salidas del día, mensaje inline si no hay servicio +
  `proxima_fecha_disponible`); sección «Demanda» **solo si aplica**
  (tramo a la demanda por sentido con todas sus paradas, teléfono como
  enlace `tel:`, nota exacta de reserva — inline, nunca cartel);
  enlace «Ver recorrido» por línea.
- **Acciones:** guardar/quitar favorito, activar/desactivar avisos
  (solo T05; pide permiso de notificaciones), cambiar fecha, tocar una
  salida → vista Línea/Recorrido de esa línea, llamar al teléfono de
  reserva.
- **De qué API vive:** `GET /api/v2/paradas/{stop_id}?concesion=`,
  `GET /api/v2/paradas/{stop_id}/salidas?concesion=&fecha=` (endpoint
  unificado, §3.2), `GET /api/v2/paradas/{stop_id}/horarios?fecha=`
  (solo programados, para fechas futuras).

### 2.4 P4 — Horarios por línea (vista Línea / Recorrido)

- **Lo único que se ve:** la vista de la línea. Pantalla completa.
  Capas flotantes: **0**.
- **Qué muestra:** cabecera (código, nombre largo, operador, color);
  sentidos como **secciones en flujo** (no pestañas flotantes):
  por cada sentido, destino + lista ordenada de paradas con hora de
  paso de la próxima expedición (o «sin servicio hoy»); tramo a la
  demanda marcado por sentido con sus paradas y teléfono/nota;
  selector de fecha inline (mismo rango que P3).
- **Acciones:** tocar una parada del recorrido → vista Parada (P3);
  cambiar fecha; llamar al teléfono de reserva.
- **De qué API vive:**
  `GET /api/v2/lineas/{concesion}/{linea}/recorrido?fecha=`.

### 2.5 P5 — Planificador de trayectos (origen → destino) — NUEVO

- **Lo único que se ve:** la vista del planificador. Pantalla completa.
  Capas flotantes: **0**. Los resultados son una lista en flujo; el
  detalle de una opción es otra vista (P5b), no un panel encima.
- **Qué muestra:** formulario origen/destino (cada campo es un buscador
  de parada/localidad con resultados en lista en flujo; admite «Mi
  ubicación» como origen y paradas favoritas); fecha y hora de salida
  (por defecto, ahora); opciones de resultado ordenadas por llegada
  (máx. 3–5): hora salida/llegada, duración, nº de transbordos, líneas
  con sus colores, a pie entre paradas si hay transbordo con cambio de
  parada, marca «a demanda» en los tramos que la exigen (con teléfono).
  Si no hay ruta: mensaje inline con el motivo («sin servicio ese día»,
  «origen y destino sin conexión en la red TPA») y sugerencia (otra
  fecha / parada cercana).
- **Acciones:** elegir origen/destino, invertirlos, cambiar fecha/hora,
  tocar una opción → vista Detalle de ruta (P5b) con el itinerario paso
  a paso (cada tramo: línea, paradas, horas, transbordo a pie con
  distancia y minutos); desde un tramo, tocar parada/línea → P3/P4.
- **De qué API vive:** `POST /api/v2/rutas/planificar` (§3.4).
  Sin transbordos a otras redes (solo red TPA interurbana; Avanza y
  CTAZ fuera — §6).

### 2.6 P6 — Demanda (información, no una vista separada)

La demanda **no** es una vista propia: es una sección inline dentro de
P3 (parada) y P4 (línea), y una marca en P5 (planificador) y en el
filtro de líneas del mapa. Decisión deliberada: crear una vista
«Demanda» separada obligaría al usuario a salir de la línea para
entender si tiene que reservar. La información que debe mostrar, donde
toca: tramo por sentido (todas las paradas, solo nombre del pueblo),
teléfono (enlace `tel:`), nota exacta de reserva, y en el mapa el rojo
solo para paradas exclusivamente a la demanda (§1.5 F29).

### 2.7 P7 — Favoritos / Alertas y Buzón

- **Favoritos (vista propia).** Lo único que se ve: la lista de paradas
  favoritas (nombre, localidad, líneas, próxima salida si hay RT).
  Capas flotantes: **0**. Acciones: abrir parada (→ P3), quitar
  favorito, activar/desactivar avisos por parada (🔔; solo T05, con
  explicación inline de que requiere la app abierta y permiso del
  navegador). Si el permiso está denegado, texto inline (no cartel).
  API: localStorage + `GET /api/v2/paradas/{id}/salidas` por favorito
  con RT (sondeo 60 s, umbral ≤ 10 min, anti-duplicado §1.7 F33).
- **Buzón (vista propia).** Lo único que se ve: el formulario (tipo,
  asunto, mensaje con contador, nombre/correo opcionales) y su estado
  (disponible/no disponible, límite alcanzado). Capas flotantes: **0**
  (el modal actual se sustituye por vista; si en alguna fase se
  mantiene modal, será a pantalla completa sin nada detrás).
  API: `GET /api/v2/buzon/estado`, `POST /api/v2/buzon`. Errores y
  cuotas como texto inline bajo el formulario.

### 2.8 P8 — Avanza (sin cambios de lógica, solo de contenedor)

- **Lo único que se ve:** la vista Avanza a pantalla completa, sin mapa
  detrás. Capas flotantes: **0**, salvo el login, que es una vista
  propia a pantalla completa (no un modal flotante sobre la lista).
- **Qué muestra:** si no hay sesión: vista Login (usuario/contraseña,
  error inline si falla). Si hay sesión: cabecera (estado en vivo,
  última actualización), estadísticas (coches únicos, líneas
  detectadas), buscador (coche/línea/destino), lista de buses
  (`coche | línea | destino`), botón «Actualizar» / «Forzar barrido» y
  «Cerrar sesión». Refresco cada 3 s solo con la vista visible.
- **De qué API vive:** `POST /api/avanza/login`,
  `POST /api/avanza/logout`, `GET /api/avanza/urbanos?forzar=`
  (endpoints **sin versionar**, §3.1).

### 2.9 Resumen de navegación

```
Inicio (P1) ──► Mapa concesión (P2) ──► Parada (P3) ──► Línea/Recorrido (P4)
   │               │  └─► Bus (P2b)        │  └─► (vuelve a P3/P4)
   ├──► Planificar (P5) ──► Detalle ruta (P5b) ──► Parada/Línea
   ├──► Favoritos (P7) ──► Parada (P3)
   ├──► Buzón (P7)          (vista propia, sin apilar)
   └──► Avanza (P8: Login → Lista)   (vista propia, sin mapa detrás)
```
Cada flecha es una navegación con Atrás funcional. Ninguna flecha abre
un popup ni un panel flotante sobre la vista de origen.

---

## 3. Diseño de la API nueva

### 3.1 Decisiones de versionado

- **Base: `/api/v2/…` para todo lo nuevo y lo migrado.** Motivos:
  (a) la v1 tiene defectos de diseño que no se pueden corregir sin romper
  clientes (ver §3.3); (b) la app actual seguirá en vivo en `main`
  mientras se construye la v2, y ambas deben poder convivir; (c) el
  frontend v2 solo habla v2, sin mezclar versiones.
- **Compatibilidad durante la migración:** la v2 sirve `/api/v1/…` como
  **shim fino** (mismo handler, distinta envoltura) solo para los
  endpoints v1 que el frontend v1 necesita, y se elimina cuando la v2
  sustituya a la v1 en producción. El shim no añade funciones nuevas.
- **Avanza NO se versiona:** `/api/avanza/login|logout|urbanos` quedan
  exactamente como están (F39–F41). Versionarlos obligaría a tocar el
  bloque que no se debe tocar y no aporta nada: su contrato ya es
  estable y su único cliente es el frontend propio.
- **Contrato común v2:** JSON siempre; errores
  `{error: "<mensaje legible>", codigo: "<CODIGO_ESTABLE>", detalle?}` +
  HTTP correcto (400 validación, 404 no encontrado, 429 cuota, 503 feed
  caído); `Cache-Control: no-store` en RT/buzon-estado; resto con
  `ETag`/`max-age` corto donde sea estático por concesión; fechas
  `YYYY-MM-DD`, horas `HH:MM`, timestamps Unix en segundos; zona
  `Europe/Madrid`; ids opacos tal cual vienen del GTFS (no se
  reescriben); paginación/límite explícito en búsquedas (`limite`,
  máx. 50).

### 3.2 Endpoints v2 (tabla completa)

| Método y path | Parámetros | Respuesta (resumen) | Origen v1 / cambio |
|---|---|---|---|
| `GET /api/v2/estado` **(nuevo)** | — | `{vigencia_gtfs_hasta, concesiones_revisadas[], tiempo_real_concesiones[], feeds_rt:{T05:{vehiclepositions:"ok/error", tripupdates:"ok/error", actualizado}}, version_datos:"2026-12-03+correcciones v1", app:"mapa-tpa-v2"}` | Nuevo: salud y vigencia en un solo sitio (hoy hay que inferirlo de cada endpoint) |
| `GET /api/v2/concesiones` | — | `{concesiones:[{codigo, descripcion, operador, logo, disponible, estado, funciones:{paradas, horarios, tiempo_real}}]}` | `GET /api/concesiones` + `operador` y `logo` (hoy el operador/logo solo viven hardcodeados en el HTML) |
| `GET /api/v2/concesiones/{codigo}` | — | Una concesión (misma forma) + `{lineas: <n>, paradas: <n>}` | Nuevo (detalle para P1/P2) |
| `GET /api/v2/concesiones/{codigo}/mapa` | — | `{concesion, routes:[{route_id, short_name, long_name, color, a_demanda, telefono_reserva, nota_reserva, paradas_a_demanda[]}], stops:[{id, stop_ids[], name, localidad, lat, lon, lineas[], a_demanda_exclusiva}], funciones{}}` | `GET /api/mapa/<linea>` (el parámetro se llamaba `linea` pero era la concesión: **se corrige el nombre**) |
| `GET /api/v2/concesiones/{codigo}/lineas` | — | `{lineas:[{short_name, long_name, color, a_demanda, telefono_reserva, nota_reserva, paradas: <n>}]} ` | Nuevo (lista ligera para filtros y P1 sin descargar paradas) |
| `GET /api/v2/lineas/{concesion}/{linea}/recorrido` | `?fecha=YYYY-MM-DD` (opcional; por defecto hoy, para las horas de paso) | `{concesion, linea, long_name, operador, color, a_demanda, telefono_reserva, nota_reserva, paradas_a_demanda[], sentidos:[{direccion, destino, paradas:[{stop_id, name, localidad, lat, lon, a_demanda, hora_proxima?}], tramos_a_demanda:[{desde, hasta, paradas[], telefono, nota}]}]}` | `GET /api/recorrido/<concesion>/<linea>` + `fecha` y `hora_proxima` por parada |
| `GET /api/v2/paradas?q=&cerca=lat,lon&radio_m=&concesion=&limite=` **(nuevo)** | `q` texto (nombre/localidad/línea), o `cerca` + `radio_m` (por defecto 2.000 m), o ambos | `{paradas:[{stop_id, stop_ids[], name, localidad, lat, lon, concesion, lineas[], distancia_m?, a_demanda_exclusiva}]}` | Nuevo: hoy la búsqueda es solo en cliente sobre la concesión ya descargada (F13) |
| `GET /api/v2/paradas/{stop_id}` | `?concesion=` (obligatorio si el id existe en varias) | `{stop_id, stop_ids[], name, localidad, lat, lon, concesion, lineas[], a_demanda_exclusiva, demanda_por_linea:[{linea, a_demanda, telefono, nota}]}` | Nuevo (detalle para P3 sin cargar todo el mapa) |
| `GET /api/v2/paradas/{stop_id}/salidas` **(nuevo, unificado)** | `?concesion=&fecha=YYYY-MM-DD` (hoy por defecto; solo hoy mezcla RT) | `{fecha, stop_id, tiempo_real_disponible, actualizado, vigencia_gtfs_hasta, proxima_fecha_disponible, salidas:[{linea, destino, sentido, headsign, hora, minutos?, timestamp, retraso_segundos?, fuente:"Tiempo real"\|"Horario oficial", trip_id, direccion, direction_id, vehicle_id?, a_demanda, telefono_reserva, nota_reserva, tramo_a_demanda[]}]}` | **Fusiona** `.../llegadas` + `.../horarios` en backend (F19): deduplica por `trip_id`, manda el RT; el frontend deja de fusionar |
| `GET /api/v2/paradas/{stop_id}/llegadas` | `?concesion=&stop_ids=` | `{llegadas[], tiempo_real_disponible, actualizado}` (igual que v1) | `GET /api/paradas/<id>/llegadas` sin cambios de semántica; lo usa el sondeo de alertas |
| `GET /api/v2/paradas/{stop_id}/horarios` | `?concesion=&fecha=&stop_ids=` | `{fecha, horarios[], vigencia_gtfs_hasta, proxima_fecha_disponible, mensaje}` (igual que v1) | `GET /api/paradas/<id>/horarios` sin cambios; lo usa P3 para fechas futuras |
| `GET /api/v2/vehiculos` | `?concesion=T05&linea=T05-01` (línea opcional) | `[{id, trip_id, linea, coche, matricula, lat, lon, ocupacion, ocupacion_color, velocidad_kmh, retraso, retraso_segundos, proxima_parada, destino}]` o `[]` / 503 (misma semántica que v1) | `GET /api/buses/<linea>` renombrado: el recurso son **vehículos**, la concesión va en query (una concesión puede tener varias líneas y el cliente no debe pedir una URL por línea) |
| `POST /api/v2/rutas/planificar` | JSON `{origen:{stop_id\|lat,lon\|favorito}, destino:{…}, fecha, hora, criterios?:{max_transbordos, max_a_pie_m, evitar_a_demanda?}}` | `{origen, destino, fecha, opciones:[{salida, llegada, duracion_min, transbordos, tramos:[{tipo:"bus"\|"a_pie", linea?, desde:{stop_id,name,hora}, hasta:{…}, duracion_min, distancia_m?, a_demanda?, telefono?, nota?}], aviso?}]}` | **Nuevo** (§3.4) |
| `GET /api/v2/buzon/estado` | — | `{disponible}` | `GET /api/buzon/estado` |
| `POST /api/v2/buzon` | JSON `{tipo, asunto, mensaje, nombre?, correo?, website?}` (honeypot) | `{ok:true, mensaje}` / errores 400/429/502/503 | `POST /api/buzon`, mismas validaciones y cuotas |
| `POST /api/avanza/login` · `POST /api/avanza/logout` · `GET /api/avanza/urbanos` | Sin cambios | Sin cambios | **Sin versionar** (§3.1) |

**Defectos de la v1 que la v2 corrige (y por qué se versiona):**
1. `/api/mapa/<linea>` recibe una **concesión**, no una línea.
2. Llegadas y horarios son dos endpoints que el cliente debe fusionar y
   deduplicar (lógica duplicada y frágil); la v2 fusiona en servidor.
3. `/api/buses/<linea>` es en realidad por concesión y devuelve una lista
   desnuda sin metadatos (no se distingue «sin buses» de «feed caído»
   salvo por el 503; en v2 se mantiene el 503 pero `/estado` lo explica).
4. No hay búsqueda de paradas en servidor ni detalle de parada sin
   descargar la concesión entera.
5. El catálogo no incluye operador ni logo: el frontend los hardcodea.
6. No hay endpoint de salud/vigencia global.

**Lo que NO cambia de semántica:** códigos de error 404/400 de paradas
y concesiones desconocidas; `stop_ids` para paradas fusionadas; reglas
de demanda, rojo exclusivo y sentido por destino (§1.5); cuotas y
moderación del buzón; respuestas de Avanza.

### 3.3 Ejemplo de respuesta (salidas unificadas)

```json
GET /api/v2/paradas/8ddaeb32-d3d4-4d85-85b9-b553093d0507/salidas?concesion=T05
{
  "fecha": "2026-12-09",
  "stop_id": "8ddaeb32-d3d4-4d85-85b9-b553093d0507",
  "tiempo_real_disponible": true,
  "actualizado": "20:15:03",
  "vigencia_gtfs_hasta": "2026-12-31",
  "proxima_fecha_disponible": null,
  "salidas": [
    {"linea": "T05-01", "destino": "Fraga", "sentido": "Fraga",
     "hora": "18:31", "minutos": 12, "timestamp": 1765305060,
     "retraso_segundos": 180, "fuente": "Tiempo real",
     "trip_id": "eacf132d-…", "direccion": "1", "direction_id": 1,
     "vehicle_id": "13444", "a_demanda": false, "tramo_a_demanda": []},
    {"linea": "T05-01", "destino": "Zaragoza", "sentido": "Zaragoza",
     "hora": "19:42", "minutos": null, "timestamp": 1765309320,
     "fuente": "Horario oficial", "trip_id": "…",
     "a_demanda": false, "tramo_a_demanda": []}
  ]
}
```

### 3.4 Planificador: cómo resuelve origen → destino

**Datos de entrada (solo GTFS estático + RT T05, nada inventado).**
Índice en memoria al arrancar (construido desde los datasets ya
cargados + correcciones baked): por cada concesión revisada,
`stop_id → [(trip_id, stop_sequence, hora)]`, `trip_id → {route_id,
direction_id, headsign, service_id, paradas ordenadas con horas}`,
`service_id → días activos (calendar + exceptions)` y grafo de
transbordo: paradas del mismo grupo fusionado (Delicias, Huesca,
Ejea) son el mismo nodo; además, aristas a pie entre paradas
distintas a ≤ **radio configurable (por defecto 400 m, máx. 800 m,
decisión D-2)** con tiempo a pie a 5 km/h. Sin calles reales: la
distancia es haversine y el tiempo estimado; se etiqueta como
«a pie (distancia en línea recta)» para no prometer un itinerario
peatonal verificado.

**Algoritmo.** RAPTOR (rondas por nº de transbordos, el estándar para
GTFS) sobre los viajes activos en la `fecha` pedida, con hora de salida
como earliest-arrival; criterio principal: llegada más temprana;
desempate: menos transbordos, menos tiempo a pie. Máx. 2 transbordos
por defecto (`max_transbordos` configurable, 0–3). Se devuelven hasta
3–5 opciones no dominadas (distinta primera línea u hora de salida).
Complejidad acotada: las 5 concesiones revisadas suman ~150 rutas y
~18.000 `stop_times` aprox.; el índice cabe en memoria y una consulta
debe responder en < 2 s (criterio de aceptación, Fase 3).

**Tiempo real (solo T05).** Para cada tramo en T05 con salida hoy, se
cruza el `trip_id` con TripUpdates: si hay `delay`, la hora de salida
y llegada del tramo se ajustan y la opción se marca
`"tiempo_real": true, "retraso_segundos": N`; si el viaje ya no aparece
en TripUpdates o el feed cae, el tramo queda como programado y la
opción se marca `"tiempo_real": false` (nunca se inventa un retraso).
Si el ajuste RT hace perder un transbordo, esa opción se descarta y se
busca la siguiente (el planificador re-evalúa la conexión con la hora
ajustada, no con la programada).

**Demanda.** Un tramo a la demanda no se excluye por defecto (el
usuario puede necesitarlo), pero la opción lo marca
`"a_demanda": true` con `telefono` y `nota_reserva`, y el detalle
explica que hay que reservar antes de viajar. Parámetro
`evitar_a_demanda=true` lo excluye si hay alternativa.

**Límites honestos.** No hay transbordo con Avanza/CTAZ/otras redes;
no hay precios ni billetes; no hay posición en vivo del bus dentro del
detalle de ruta salvo enlace a la vista Bus si el tramo es T05 y el
vehículo está en el feed; si origen y destino están en la misma parada
o a distancia a pie, se responde con la opción a pie sin bus.

---

## 4. Arquitectura propuesta

### 4.1 Estructura de directorios de `mapa-tpa-v2`

```
mapa-tpa-v2/
  DESIGN.md                  # este documento
  README.md                  # puesta en marcha local + despliegue (Fase 0)
  render.yaml                # web gunicorn + worker bot (misma config, §4.4)
  requirements.txt           # Flask, requests, protobuf, gtfs-realtime-bindings, gunicorn, redis
  app/
    __init__.py              # create_app(): carga datasets, registra blueprints, cabeceras seguridad
    config.py                # env vars, constantes (CONCESIONES_REVISADAS, RT, TTLs, cuotas buzón)
    wsgi.py                  # entrypoint gunicorn: `gunicorn app.wsgi:app`
    data/
      __init__.py
      catalogo.py            # CATALOGO_CONCESIONES, CONCESIONES_REVISADAS, CONCESIONES_CON_TIEMPO_REAL
      datasets.py            # cargar_datasets_gtfs() (desde gtfs_datasets.py; coord. corregidas y
                             #   grupos fusionados como DATOS, no como código hardcodeado)
      correcciones.py        # lectura/validación de data/correcciones_gtfs.json (solo referencia;
                             #   la aplicación en datos la hace el importador, no el runtime)
      indice.py              # índice en memoria: stop→trips, trip→paradas, servicios por fecha
      planificador.py        # RAPTOR (§3.4) — puro, sin Flask, testeable sin servidor
    gtfsrt/
      __init__.py
      cliente.py             # obtener_respuesta_cacheada() + parseo VehiclePositions/TripUpdates
      fuentes.py             # FUENTES_GTFSRT_POR_CONCESION (hoy solo T05: GMV + Sintram)
      llegadas.py            # obtener_llegadas_en_tiempo_real() (fusión RT)
      vehiculos.py           # posiciones + cruce con TripUpdates (retraso, próxima parada, destino)
    dominio/
      __init__.py
      horarios.py            # servicio_activo_gtfs, vigencia, proxima_fecha, sentido/destino (F17)
      demanda.py             # tramos_a_demanda_recorrido, a_demanda_exclusiva, notas/teléfonos
      recorrido.py           # sentidos_recorrido_linea (viaje más largo + inserción de variantes)
    api/
      __init__.py
      v2.py                  # blueprint /api/v2 (concesiones, mapa, paradas, salidas, vehiculos…)
      planificador_api.py    # POST /api/v2/rutas/planificar (validación + llamada a dominio)
      buzon.py               # blueprint /api/v2/buzon (+ estado, cuotas, moderación)
      compat_v1.py           # shim /api/v1 → handlers v2 (solo durante la migración, §3.1)
    avanza/
      __init__.py
      app_avanza.py          # login/logout/urbanos (F39–F41, SIN CAMBIOS de lógica)
      barrido.py             # descubrir_postes_avanza, consultar_flota_avanza_urbana
      estado.py              # estado compartido Redis/disco, locks, TTLs
    bot/
      worker.py              # bot de Telegram (F46–F50; importa gtfsrt, no `import app`)
  scripts/
    importar_gtfs.py         # REUTILIZADO tal cual (admitir correcciones; ver §4.3)
    importar_gtfs_lote.py    # reutilizado tal cual
  data/                      # COPIADO tal cual de la v1 (datasets + correcciones_gtfs.json)
  static/
    css/  main.css  mapa.css  vistas.css      # por vista, no un CSS monolítico
    js/
      main.js                # arranque + router de vistas (§0: una vista a la vez)
      router.js              # rutas, pila de atrás, títulos
      api.js                 # cliente fetch v2 (+ Avanza sin versionar)
      vistas/
        inicio.js  mapa.js  parada.js  linea.js  bus.js
        planificador.js  favoritos.js  buzon.js  avanza.js
      componentes/
        buscador.js  lista.js  aviso-inline.js  selector-fecha.js
      estado/
        favoritos.js         # localStorage versionado + migración v1
        alertas.js           # sondeo 60 s, Notification, anti-duplicado
    logos/                   # logos de operador LOCALES (ver R-6)
    *.svg *.png              # marca TPA (existentes)
  templates/
    base.html                # shell mínimo: <div id="vista"> + barra inferior + <noscript>
  tests/
    test_api_v2.py  test_planificador.py  test_horarios.py  test_demanda.py
    test_recorrido.py  test_buzon.py  test_avanza_urbanos.py  test_bot_worker.py
    test_importador_gtfs.py  test_validaciones.py   # heredados de la v1, adaptados a imports
  docs/
    INCORPORAR_CONCESION.md  CONFIGURACION_BUZON.md  TELEGRAM_BOT.md  # heredados, actualizados
```

**Reglas de modularización (para no repetir la v1).**
- `app.py` de 5.054 líneas y `templates/index.html` de 11.956 líneas
  **desaparecen**: ningún fichero Python > ~600 líneas ni ningún fichero
  JS/CSS > ~800 líneas; si un módulo crece más, se divide.
- El frontend es **vanilla ES modules, sin build** en Fase 1–2 (sin
  framework; Leaflet 1.9.4 por CDN con fallback local — decisión D-8).
  No se introduce React/Vue/Vite hasta que una fase lo justifique por
  escrito; el router es ~150 líneas propias.
- El backend es Flask con blueprints; la lógica de dominio
  (`dominio/`, `data/indice.py`, `data/planificador.py`) es **pura y
  sin Flask**: se testea sin servidor y la puede reutilizar el worker
  del bot.
- Ningún secreto en código ni en respuestas: Avanza, buzón y Telegram
  solo por variables de entorno (como hoy).

### 4.2 Frontend: navegación por vistas, no por popups (§0)

- `router.js`: tabla de rutas (§2.9), un contenedor `#vista`, cada vista
  es un módulo con `render(params) -> {titulo, html, montar(), desmontar()}`.
  `desmontar()` cancela intervalos (polling de buses 5 s, alertas 60 s,
  cuentas atrás) y listeners: **cambiar de vista detiene el trabajo de
  la vista anterior**. No hay dos vistas montadas a la vez.
- No existe componente «popup» ni «panel flotante genérico». Los únicos
  elementos superpuestos permitidos son la barra mínima del mapa (§2.2)
  y el login de Avanza a pantalla completa (§2.8). Un `grep` de
  `position: fixed/absolute` fuera de esos dos casos es un fallo de
  revisión en cada PR.
- Estado global mínimo en `estado/`: concesión activa, favoritos,
  filtros de línea, tema. Nada de estado en `window` ni en variables
  sueltas por vista.
- Accesibilidad: cada vista con `<h1>`, foco al cambiar de vista,
  botones ≥ 44 px, contraste AA, `aria-live` solo para el estado inline
  de la vista activa.

### 4.3 Capa de datos

- **Ficheros:** se copian tal cual `data/*.json.gz.b64` (45) y
  `data/correcciones_gtfs.json` (v1). La v2 **no** reescribe horarios.
- **Carga:** `data/datasets.py` (heredero de `gtfs_datasets.py`) carga
  los 3 ficheros por concesión al arrancar, valida tipos (documento
  corrupto → dataset vacío + log, nunca tumbar el arranque) y calcula
  `has_map / has_schedules / has_realtime`. Las correcciones de
  coordenadas y los grupos de paradas fusionadas se sacan del código a
  `data/correcciones_runtime.json` (nuevo fichero de datos versionado,
  mismo formato explícito que `correcciones_gtfs.json`).
- **Importador:** `scripts/importar_gtfs.py` se reutiliza **sin
  cambios de lógica** (ya aplica `correcciones_gtfs.json`:
  reconstrucción de horarios, eliminadas, paradas nuevas, renombres,
  demanda, notas). Adaptación única: aceptar la ruta de datos de la v2
  y emitir el mismo resumen por concesión. Al reimportar un GTFS nuevo,
  las correcciones se reaplican automáticamente; si un PDF oficial
  nuevo cambia horarios, se actualiza `correcciones_gtfs.json` (v2) y
  se reimporta — nunca se editan los `.b64` a mano.
- **Índice en memoria:** al arrancar se construye el índice del
  planificador (§3.4) y el índice `stop_id → lineas` para la búsqueda.
  Recarga: reinicio del proceso (Render redeploy) — no hay recarga en
  caliente en Fase 1 (decisión D-10).
- **GTFS-RT:** cliente compartido `gtfsrt/cliente.py` con caché 5 s por
  feed (la misma que hoy), dos proveedores con fallback, TLS verificado
  (`verify=True`, sin adaptadores permisivos). El worker del bot usa
  este mismo cliente.

### 4.4 Despliegue en Render (misma config que la v1)

- `render.yaml`: dos servicios, igual que hoy. **Web:** `mapa-tpa-v2`
  (o el nombre que se decida en el cutover, §5 Fase 6),
  `pip install -r requirements.txt`, `gunicorn app.wsgi:app`.
  **Worker:** `mapa-tpa-telegram-v2`, `python -m bot.worker`.
  Mismas variables de entorno (nombres idénticos): `FLASK_SECRET_KEY`,
  `AVANZA_LOGIN_USER/PASSWORD`, `BUZON_*` (Resend/SMTP),
  `TELEGRAM_BOT_TOKEN`, `BOT_POLL_INTERVAL`, `BOT_STATE_DB`
  (`/var/data/mapa-tpa-telegram.sqlite3` con disco persistente),
  `LOG_LEVEL`. Sin secretos en el repo.
- **Convivencia:** mientras la v2 no sustituya a la v1, la v2 se
  despliega como servicio **aparte** (nombre distinto, misma base de
  datos de ficheros copiada). El cutover es un cambio de nombre/ruta,
  no un despliegue con la v1 parada (Fase 6).
- **Costes conocidos:** el worker de Telegram no tiene instancia
  gratuita en Render y el disco persistente es de pago (ver
  `TELEGRAM_BOT.md`); la web puede seguir en plan gratuito con Resend
  (SMTP bloqueado en gratuito).

### 4.5 Tests (criterio transversal)

- Se heredan y adaptan los 202 tests de la v1; objetivo: **≥ 202 tests
  en verde antes de cada fase**, más tests nuevos por fase (planificador
  con casos reales T05/T13, demanda por sentido, fusión RT+programado,
  shim v1). Ninguna fase se da por cerrada con tests en rojo.
- Tests de frontend: al menos un test por vista de «capas flotantes ≤ 1»
  (§0.2.6) — p. ej. comprobar en el DOM renderizado que no coexisten
  dos elementos flotantes.

---

## 5. Plan de fases con criterios de aceptación

| Fase | Qué se hace | Criterio de aceptación (todo verificable) |
|---|---|---|
| **F0 — Cimientos** | Copia de datos y docs; esqueleto `app/` + `static/` + `templates/base.html`; router de vistas con Inicio y Mapa vacíos; `GET /api/v2/estado` y `/api/v2/concesiones`; CI (tests en GitHub Actions, ya existente en `.github/workflows/tests.yml`) | La app arranca en local y en Render (servicio aparte); `/api/v2/concesiones` devuelve las 15 concesiones con operador/logo y los 5 disponibles correctos; 202 tests heredados en verde |
| **F1 — Mapa en vivo T05 (pieza central, primera)** | `GET /api/v2/concesiones/{codigo}/mapa`, `GET /api/v2/vehiculos`, vista Mapa T05 limpia (§2.2) + vista Bus (§2.2 P2b); polling 5 s; estado del feed inline | En móvil: mapa con las 3 líneas T05 y sus 36 paradas; buses en vivo visibles cuando el feed responde y `[]` + mensaje inline cuando no hay; pulsar parada → vista Parada (aunque sea básica); pulsar bus → vista Bus; **capas flotantes: 1 (la barra mínima)**; sin popups |
| **F2 — Horarios y parada** | `salidas` unificado + `horarios` + `llegadas`; vistas Parada (P3) y Línea/Recorrido (P4) completas con demanda por sentido, selector de fecha, vigencia y `proxima_fecha_disponible` | Paridad con la v1 verificada en casos reales: T05-01 16:46/18:31 → Fraga y 19:42 → Zaragoza; T13-08 Calatayud→Tierga–Purujosa a la demanda y vuelta no; T12-53 nota exacta; Zaragoza–Calatayud 22:00 LMXJV y vuelta 20:30; rojo solo en paradas exclusivamente a la demanda |
| **F3 — Planificador** | Índice + RAPTOR (§3.4) + `POST /api/v2/rutas/planificar` + vistas P5/P5b | Casos de aceptación escritos antes de programar (origen/destino reales, con y sin transbordo, con tramo a la demanda, fecha sin servicio, origen=destino): respuesta < 2 s; el itinerario coincide con los horarios oficiales de los PDF (T01/T12/T13/T14) o explica por qué no hay ruta |
| **F4 — Resto de pantallas** | Búsqueda (`GET /api/v2/paradas`), Favoritos/Alertas, Buzón, Inicio completa, tema, logos locales | Paridad F32–F38 y F51–F53; favoritos migran desde la v1 sin perder datos; alertas solo T05 y solo con la app abierta (texto inline que lo dice); buzón con cuotas y moderación verificadas por tests |
| **F5 — Avanza + bot** | Traslado sin cambios de lógica de `avanza/` y `bot/` a la vista P8 y al worker v2; shim `/api/v1` | Login/logout/urbanos responden igual que la v1 (mismos tests `test_avanza_urbanos.py`); el bot avisa una sola vez por servicio T05-01/20/50 con los mismos comandos; **ningún cambio visible para el usuario de Avanza salvo el contenedor** |
| **F6 — Cutover** | Sustitución de la v1 por la v2 en producción (renombre de servicio / cambio de ruta), retirada del shim v1, comprobación en vivo | Checklist en vivo: Inicio, Mapa T05 con buses, una parada con RT, un recorrido con demanda, una planificación, un favorito con aviso, un envío de buzón (prueba), login Avanza; 0 errores 5xx en 24 h; la v1 queda etiquetada/archivada, no borrada |

**Orden no negociable:** F1 (mapa T05) antes que F3 (planificador), como
acordó el usuario. Ninguna fase reescribe horarios ni toca Avanza.

**Orden de trabajo confirmado con el usuario (2026-12-09).** El usuario va
al 50% de su límite semanal gratuito (se resetea el 15 de diciembre), así
que se prioriza lo útil primero: 1) Diseño (pantallas limpias sin
apilamientos, cada vista con su URL) — hecho, este documento. 2) Núcleo
(datos corregidos + API nueva). 3) Mapa en vivo de la T05 y horarios.
4) Buscador y planificador de trayectos. 5) Línea/parada, demanda,
favoritos y alertas. 6) Auditoría de datos (ningún horario ni día cambia)
y tests. 7) Entrega con enlace de prueba. **Si el trabajo se interrumpe
por límite de uso, lo prioritario (fases 1–3) debe quedar terminado y
usable antes que lo demás.** Se informa al final de cada fase qué quedó
hecho.

---

## 6. Riesgos y decisiones abiertas

### 6.1 Riesgos

| # | Riesgo | Impacto / mitigación |
|---|---|---|
| R-1 | **El feed GTFS-RT no siempre da retraso exacto.** TripUpdates puede no traer `delay` o `stop_time_update` para un viaje, o traer un `trip_id` distinto al del GTFS estático (ya ocurre hoy: se empareja por `vehicle_id`/`coche` como fallback). | La v2 muestra «Sin datos» y usa el horario programado; nunca inventa un retraso. El planificador marca `tiempo_real:false` en ese tramo |
| R-2 | **Feed caído / proveedor caído.** Dos proveedores (GMV + Sintram) mitigan, pero ambos pueden fallar (hoy → 503 en `/api/buses`, `tiempo_real_disponible:false` en llegadas). | Degradación honesta: horarios programados + mensaje inline. El bot no interpreta la caída como fin de servicios |
| R-3 | **Vigencia GTFS corta.** Los servicios del GTFS 2026-12-03 tienen `start/end` de un solo día y la vigencia real viene de `calendar_dates` (excepciones); si el organismo no publica un GTFS nuevo, los horarios caducan y la API devuelve 400 fuera de vigencia. | Mostrar `vigencia_gtfs_hasta` siempre en Inicio y en Parada; avisar con antelación (decisión D-4: umbral de aviso). Reimportar al publicar el organismo un ZIP nuevo |
| R-4 | **Cuotas del buzón en memoria del proceso.** Hoy se pierden al reiniciar gunicorn; un atacante podría reenviar tras un redeploy. | Fase 4: persistir cuotas (SQLite o Redis si ya existe por Avanza). No es bloqueante para F0–F3 |
| R-5 | **Avanza: la fuente limita lo anunciado por poste.** Un coche ausente de la lista puede estar circulando; el barrido completo tarda minutos (un `fRefresca` por poste) y la flota caduca a los 90 s visibles. | No prometer exhaustividad en la UI («último barrido», hora explícita). No tocar la lógica |
| R-6 | **Logos de operador con URLs externas** (Wikimedia, Busbud, webs de operador) que pueden cambiar o bloquear hotlinking; hoy el fallback es texto. | Fase 4: descargar los logos a `static/logos/` con atribución y servirlos en local. Si un logo no se puede licenciar, texto |
| R-7 | **Sin `shapes.txt`: no hay trazado de línea.** El mapa muestra paradas y buses, no el recorrido dibujado. | Decisión D-9: no dibujar líneas rectas entre paradas (mentiría sobre el recorrido real) hasta tener geometría |
| R-8 | **El importador no soporta `frequencies.txt`** (servicios por frecuencia, sin viajes explícitos) ni calendarios sin `calendar.txt`/`calendar_dates.txt` utilizables. | Si una concesión futura usa frecuencias, el importador necesita una fase propia; hoy ninguna de las 15 revisadas lo exige |
| R-9 | **Regresión de paridad.** La v1 acumula 65 PRs de correcciones finas (sentido por destino, demanda por sentido, rojo exclusivo, auditoría de 442 expediciones T01/T12/T13). Reescribir sin los tests es perderlas. | F0–F2 exigen paridad verificada caso por caso (§5) antes de avanzar |

### 6.2 Decisiones abiertas (debe decidir el usuario)

| # | Decisión | Opciones / recomendación |
|---|---|---|
| D-1 | **Nombre y URL del cutover.** ¿La v2 sustituye a `mapa-tpa.onrender.com` con el mismo nombre de servicio, o convive como servicio nuevo? | Recomendado: mismo nombre en el cutover (F6), servicio aparte `mapa-tpa-v2` mientras tanto |
| D-2 | **Planificador: radio de transbordo a pie.** ¿400 m por defecto (recomendado) u 800 m? ¿Se muestra el tramo a pie con distancia en línea recta? | Recomendado 400 m / máx. 800 m, etiquetado como línea recta (§3.4) |
| D-3 | **Alertas de favoritos: ¿Service Worker / push?** Hoy requieren la app abierta. ¿Se quiere aviso real en segundo plano? | Requiere Service Worker + (para push real) backend de notificaciones; es una fase propia, no F4. Por defecto: mantener el comportamiento actual y decirlo inline |
| D-4 | **Aviso de caducidad GTFS.** ¿A partir de cuántos días antes de `vigencia_gtfs_hasta` se muestra el aviso en Inicio? | Propuesto: 14 días |
| D-5 | **¿Se mantiene el selector de plataforma TPA/CTAZ como nota al pie o se elimina del todo?** | Propuesto: una línea al pie de Inicio (§2.1); si el Consorcio publica datos, CTAZ se convierte en concesión más |
| D-6 | **Tema por defecto.** ¿Claro, oscuro o según el sistema? | Propuesto: según el sistema, con toggle persistente (como hoy) |
| D-7 | **Frontend: ¿vanilla ES modules (propuesto) o framework?** | Propuesto vanilla sin build en F0–F3; reevaluar solo si una vista lo exige por escrito |
| D-8 | **Leaflet: CDN o copia local.** Hoy CDN unpkg (si no hay conexión, el loader no oculta el error). | Hecho el 2026-12-10: copia local en `static/leaflet/` (JS/CSS 1.9.4 + `images/`); un fallo del CDN dejaba el mapa atascado en «Cargando…» en algunos móviles |
| D-9 | **Trazados de línea (shapes).** ¿Se intentan reconstruir desde el GTFS (`shapes.txt` del ZIP original, si existe) o se deja sin trazado? | Propuesto: si el ZIP trae `shapes.txt`, el importador lo incorpora en una fase posterior; mientras tanto, sin trazado y sin líneas rectas inventadas |
| D-10 | **Recarga de datos sin reinicio.** ¿Se necesita recargar datasets sin redeploy? | Propuesto: no en Fase 1; redeploy al reimportar |
| D-11 | **Parada de Enlaces (Zaragoza).** Falta en la plataforma; pendiente de que Daniel diga ubicación y líneas. | Bloqueado hasta que Daniel lo indique; la v2 no la inventa |
| D-12 | **¿Se conserva el shim `/api/v1` tras el cutover, y cuánto tiempo?** | Propuesto: 30 días tras el cutover, luego se retira |

### 6.3 Qué queda fuera de esta reconstrucción (no se hace)

- Venta de billetes, precios, reservas de plaza (la demanda solo se
  **informa** con teléfono/nota; no se reserva desde la app).
- Transbordos con Avanza urbanos, CTAZ, tren u otras redes.
- Cuentas de usuario, sincronización de favoritos entre dispositivos
  (favoritos locales por dispositivo) ni push en segundo plano (salvo
  que se decida D-3).
- Modo offline / PWA completa (solo se valora si se decide D-3).
- Reescritura de horarios o de `correcciones_gtfs.json` (se reutilizan).
- Cualquier cambio en Avanza (login, `secret_key`, flota, barrido) o en
  el bot más allá del traslado de módulo (F5).
- Nuevas concesiones revisadas: incorporar una concesión sigue el
  procedimiento de `docs/INCORPORAR_CONCESION.md` (importar GTFS +
  contrastar con PDF oficial + añadir a `CONCESIONES_REVISADAS`).

### 6.4 Qué no se puede saber con los datos actuales

- Retraso exacto de un bus si TripUpdates no lo publica para ese viaje
  (R-1); ocupación real si el feed no la trae (hoy: «Sin datos»);
  matrícula si el feed no la incluye (hoy: «No facilitada por el
  feed»).
- Si un bus Avanza existe pero ningún poste lo anuncia (R-5).
- El recorrido real por carretera sin `shapes.txt` (R-7).
- Si un servicio a la demanda tiene plaza libre: solo el teléfono del
  operador lo sabe.
- Horarios más allá de `vigencia_gtfs_hasta` (R-3).

---

## 7. Fuentes verificadas para este diseño

- `~/workspace/mapa-tpa/app.py` (5.054 líneas), `templates/index.html`
  (11.956 líneas), `gtfs_datasets.py`, `bot_worker.py`,
  `TELEGRAM_BOT.md`, `docs/CONFIGURACION_BUZON.md`,
  `docs/INCORPORAR_CONCESION.md`, `scripts/importar_gtfs.py`,
  `render.yaml`, `requirements.txt`, `data/correcciones_gtfs.json`
  (v1) y los 45 datasets `data/gtfs_tXX_*.json.gz.b64` (estructura y
  conteos verificados por lectura directa el 2026-12-09).
- Memoria del proyecto (PR #52–#65, 202 tests, reglas de demanda por
  concesión y parada de Enlaces pendiente).
- **No se ha modificado nada** de `~/workspace/mapa-tpa` ni de la copia
  de partida en `~/workspace/mapa-tpa-v2`: solo se ha creado este
  documento.

## 8. Identidad visual «Ruta viva» (rediseño 2026-12-09, solo aspecto)

El usuario vio el enlace de prueba y rechazó el aspecto (ultra básico, genérico de IA); el funcionamiento le gusta y NO se tocó. Rediseño solo visual de `templates/index.html` (CSS + marcado mínimo); misma lógica JS, mismas rutas, mismas llamadas API, mismos datos.

- **Paleta:** azul noche `#0d1330`/`#1a2350` (cabecera y héroe), coral energético `#ff4a2d` (acento, CTAs, en vivo), papel cálido `#f6f3ec` (fondo), verde vivo `#12a150`, ámbar demanda `#b45309`, azul info `#1d4ed8`. Eliminados el teal plano `#0f766e` y el gris `#f1f5f9`.
- **Tipografías:** Space Grotesk (display: títulos, horas, códigos) + Inter (texto). Cargadas desde Google Fonts (la CSP ya lo permitía). Favicon y logo de cabecera: `static/mapa-tpa-mark.svg` (marca propia existente).
- **Cabecera:** azul noche con franja inferior tricolor coral/ámbar/verde (motivo ruta) y logo propio. `theme-color` `#0d1330`.
- **Mapa:** teselas CARTO Voyager (claras, legibles) en lugar de OSM estándar.
- **Inicio:** héroe azul noche «¿Adónde quieres ir?» con buscador grande protagonista; debajo, tira «Cómo funciona» (En vivo solo T05 / Horarios oficiales / A demanda) que explica la app sin adivinar.
- **Mapa en vivo:** leyenda didáctica visible (punto verde pulsante = en vivo, reloj = horario oficial, etiqueta A DEMANDA) en la lista de buses y en paradas sin tiempo real; tarjetas con borde de color de línea, retraso en píldora (tarde/temprano/en hora/sin datos); recorrido como línea de tiempo con carril vertical y próxima parada destacada en coral.
- **Demanda:** bloques ámbar en flujo con teléfono como botón `tel:`; sin carteles flotantes.
- **Micro-animaciones:** pulso de en vivo, aparición suave de vistas, `:active` con escala; `prefers-reduced-motion` las desactiva.
- **Móvil primero:** táctil ≥ 44 px en todo, sin desbordes; se mantiene una sola vista a la vez, sin popups (0 `bindPopup`/`openPopup`/`L.popup`).
- **Verificación:** las 71 cadenas que exigen los tests siguen en el template; suite 332 passed con el reloj congelado a mediodía del 2026-12-09 (a las 22:05 reales, 3 tests del 22:00 de hoy fallan por el filtro de salidas pasadas, no por el rediseño — ver PROGRESS.md); gunicorn local: 200 en las 9 vistas y en toda la API v2 probada; planificador Delicias→Calatayud 22:00→23:30 T13-01 OK. **Listo para redesplegar el enlace de prueba** (el redespliegue lo hace el agente padre; no se publicó nada en la v1 ni en Render desde aquí).
