# Auditoría de paridad v1 ↔ v2 — Mapa TPA (fase 6)

Comparación expediente por expediente entre la app actual (v1, `~/workspace/mapa-tpa`, solo lectura) y la app nueva (v2, `~/workspace/mapa-tpa-v2`), con el código de carga y los endpoints de cada una. Método: volcado canónico por app (`scripts/volcar_canonico.py --app v1|v2`) + comparación de ficheros de datos decodificados.

## Resultado

**0 discrepancias.** La v2 sirve exactamente los mismos horarios, días, paradas, demanda, notas, renombres y menú que la v1 en las concesiones auditadas.

La T02, la T03 y la T04 solo existen reconstruidas en la v2 (decisiones 2026-12-10 y 2026-12-12): no se comparan con la v1 y se verifican solo en la v2 con los casos nombrados (PDF oficial).

Mejoras deliberadas de la v2 sobre la v1 (mismo servicio, mejor presentado; no son discrepancias): el orden de los recorridos (ver «Recorridos con el orden corregido en la v2»).

## Totales auditados por concesión

| Concesión | Rutas | Expediciones | Filas de horario | Servicios | Excepciones |
|---|---:|---:|---:|---:|---:|
| T01 | 55 | 706 | 8216 | 7 | 23 |
| T02 | 45 | 247 | 2962 | 7 | 23 |
| T03 | 33 | 670 | 7327 | 11 | 19 |
| T04 | 19 | 303 | 3405 | 11 | 19 |
| T05 | 3 | 24 | 322 | 4 | 26 |
| T06 | 24 | 667 | 6834 | 13 | 47 |
| T07 | 20 | 112 | 1453 | 12 | 57 |
| T08 | 13 | 50 | 510 | 5 | 13 |
| T09 | 15 | 158 | 1315 | 10 | 16 |
| T10 | 16 | 233 | 1633 | 10 | 13 |
| T11 | 33 | 506 | 4855 | 9 | 21 |
| T12 | 7 | 253 | 2791 | 11 | 19 |
| T13 | 34 | 517 | 5041 | 8 | 22 |
| T14 | 16 | 209 | 2213 | 7 | 23 |
| T15 | 19 | 366 | 2830 | 11 | 19 |
| **Total** | **352** | **5021** | **51707** | **136** | **360** |

Ficheros de datos brutos comparados (decodificados): 46 (idénticos).

## Casos que ya dieron problemas

- ✅ **T13-01 22:00:00 Calatayud LMXJV (v1)**: 6 instancias; activa miercoles 2026-12-09, no sabado 2026-12-12; dias de semana [0, 1, 2, 3, 4] en 18 fechas
- ✅ **T13-01 22:00:00 Calatayud LMXJV (v2)**: 6 instancias; activa miercoles 2026-12-09, no sabado 2026-12-12; dias de semana [0, 1, 2, 3, 4] en 18 fechas
- ✅ **T13-01 20:30:00 Zaragoza LMXJV (v1)**: 6 instancias; activa miercoles 2026-12-09, no sabado 2026-12-12; dias de semana [0, 1, 2, 3, 4] en 18 fechas
- ✅ **T13-01 20:30:00 Zaragoza LMXJV (v2)**: 6 instancias; activa miercoles 2026-12-09, no sabado 2026-12-12; dias de semana [0, 1, 2, 3, 4] en 18 fechas
- ✅ **T14-04 ida 7:15 LXV+S (v1)**: dias de semana: [0, 2, 4, 5]
- ✅ **T14-04 vuelta 15:30 LX (v1)**: dias de semana: [0, 2]
- ✅ **T14-04 vuelta 18:30 solo viernes (v1)**: dias de semana: [4]
- ✅ **T14-04 vuelta 18:00 solo sabado (v1)**: dias de semana: [5]
- ✅ **T14-04 ida 7:15 LXV+S (v2)**: dias de semana: [0, 2, 4, 5]
- ✅ **T14-04 vuelta 15:30 LX (v2)**: dias de semana: [0, 2]
- ✅ **T14-04 vuelta 18:30 solo viernes (v2)**: dias de semana: [4]
- ✅ **T14-04 vuelta 18:00 solo sabado (v2)**: dias de semana: [5]
- ✅ **T01-12 13:30 solo-domingo/festivo (v1)**: activa domingo 2026-12-06, no sabado 05 ni miercoles 09; 9 fechas (DF: tambien festivos)
- ✅ **T01-12 08:20 solo sabado (v1)**: dias de semana: [5]
- ✅ **T01-12 13:30 solo-domingo/festivo (v2)**: activa domingo 2026-12-06, no sabado 05 ni miercoles 09; 9 fechas (DF: tambien festivos)
- ✅ **T01-12 08:20 solo sabado (v2)**: dias de semana: [5]
- ✅ **T13-08 tramo por sentido (v1)**: dir 0 (a Calatayud): tramo Purujosa–Tierga; dir 1 (a Purujosa): tramo Tierga–Purujosa
- ✅ **T13-08 tramo por sentido (v2)**: dir 0 (a Calatayud): tramo Purujosa–Tierga; dir 1 (a Purujosa): tramo Tierga–Purujosa
- ✅ **Via Hispanidad renombre y coords (v1)**: nombre='Zaragoza. Vía Hispanidad (NII - CEIP Hispanidad)' coords=(41.646449, -0.92294)
- ✅ **Via Hispanidad renombre y coords (v2)**: nombre='Zaragoza. Vía Hispanidad (NII - CEIP Hispanidad)' coords=(41.646449, -0.92294)
- ✅ **Demanda por linea T01: 28 lineas**: v1=28 v2=28
- ✅ **Demanda por linea T02: 32 lineas**: v2=32
- ✅ **Demanda por linea T03: 2 lineas**: v2=2
- ✅ **Demanda por linea T04: 3 lineas**: v2=3
- ✅ **Demanda por linea T06: 2 lineas**: v2=2
- ✅ **Demanda por linea T07: 10 lineas**: v2=10
- ✅ **Demanda por linea T08: 6 lineas**: v2=6
- ✅ **Demanda por linea T09: 7 lineas**: v2=7
- ✅ **Demanda por linea T10: 4 lineas**: v2=4
- ✅ **Demanda por linea T11: 6 lineas**: v2=6
- ✅ **Demanda por linea T14: 5 lineas**: v1=5 v2=5
- ✅ **Demanda por linea T15: 4 lineas**: v2=4
- ✅ **Demanda por parada T13: 21 lineas, 80 pares**: v1=80 pares/21 lineas, v2=80 pares
- ✅ **Demanda por parada T12: solo Blesa (T12-53)**: lineas con paradas a la demanda: ['T12-53']
- ✅ **Demanda por parada T04: 8 lineas, 17 pares**: v2=17 pares/8 lineas
- ✅ **Demanda por parada T02: 8 lineas, 16 pares**: v2=16 pares/8 lineas
- ✅ **Demanda por parada T03: 7 lineas, 10 pares**: v2=10 pares/7 lineas
- ✅ **Telefono de demanda T01: 607.361.730**: telefonos servidos: ['607.361.730']
- ✅ **Telefono de demanda T13: 976 21 93 20**: telefonos servidos: ['976 21 93 20']
- ✅ **Telefono de demanda T12: 976 43 43 04**: telefonos servidos: ['976 43 43 04']
- ✅ **Telefono de demanda T14: 976 909 147**: telefonos servidos: ['976 909 147']
- ✅ **Telefono de demanda T04: 976 225 723**: telefonos servidos: ['976 225 723']
- ✅ **Telefono de demanda T02: 619 35 85 17**: telefonos servidos: ['619 35 85 17']
- ✅ **Telefono de demanda T03: 607.361.730**: telefonos servidos: ['607.361.730']
- ✅ **Nota de reserva T12-53**: nota='Reserva hasta las 13:00 h del miércoles anterior · Tels. 976 43 43 04 / 976 43 4'
- ✅ **Nota de reserva T14-53**: nota='La expedición con salida a las 6:23 desde Añón de Moncayo es un servicio a la de'
- ✅ **Nota de reserva T14-60**: nota='Las reservas de plaza del transporte a la demanda de Domingos y Festivos deben h'
- ✅ **Nota de reserva T02-51**: nota='Servicio a la demanda (reserva con 24h de antelación) · Telf: 619 35 85 17, Aten'
- ✅ **T04-21 06:50 lectiva 16 paradas, 08:35 (v2)**: variantes lectivas: [(True, 16, '08:35:00'), (True, 16, '08:35:00'), (True, 16, '08:35:00'), (True, 16, '08:35:00'), (True, 16, '08:35:00')]
- ✅ **T04-21 06:50 no lectiva 14 paradas, 08:12 (v2)**: variantes no lectivas: [(False, 14, '08:12:00'), (False, 14, '08:12:00'), (False, 14, '08:12:00'), (False, 14, '08:12:00')]
- ✅ **T04-25 07:25 desde Orillena (v2)**: segunda expedicion dir. 0 del PDF, ausente en el GTFS
- ✅ **T04-25 Vicien 15:36 no lectiva (v2)**: Vicien: 15:36:00
- ✅ **T02-22 Parzan a la demanda solo en la ida (v2)**: a_demanda por sentido: {0: True, 1: False}
- ✅ **T02-83 nueva desde el PDF, entera a la demanda (v2)**: ruta='La Fueva - Aínsa' a_demanda=True
- ✅ **T02-20 sin sabados en invierno (Julio y Agosto) (v2)**: dias de semana con servicio: [0, 1, 2, 3, 4, 6]
- ✅ **T03-66 solo lectiva (v2)**: 12 fechas, 20261203..20261222
- ✅ **T03-59 solo no lectiva (v2)**: 6 fechas, 20261223..20261231
- ✅ **T03-11 eliminada en la v2 (no esta en el PDF)**: rutas T03 v2: 33
- ✅ **Menu: las 15 concesiones seleccionables**: v2=['T01', 'T02', 'T03', 'T04', 'T05', 'T06', 'T07', 'T08', 'T09', 'T10', 'T11', 'T12', 'T13', 'T14', 'T15']
- ✅ **Menu: resto bloqueado «En preparación»**: bloqueadas: []
- ✅ **Tiempo real: v1 solo T05, v2 cualquier concesión**: v1=['T05'] v2=['T01', 'T02', 'T03', 'T04', 'T05', 'T06', 'T07', 'T08', 'T09', 'T10', 'T11', 'T12', 'T13', 'T14', 'T15']
- ✅ **Renombres y coordenadas solo-v2 (278 nombres, 2 coordenadas)**: 278/278 paradas renombradas en v2 y originales en v1; 2/2 coordenadas corregidas en v2 y originales en v1

## Caso Delicias (T01)

La parada T01 `77159a86-d1bd-4527-9c6b-272795da770b` y la Delicias fusionada de la T13 (`0b291231…`) son la misma parada física:

- Mismo nombre en el GTFS: «Zaragoza. Estación Intermodal».
- Mismas coordenadas exactas (41.6597844, -0.911852) que dos miembros ya fusionados del grupo (T06 `321af1c6…` y T12 `33c439d3…`): distancia 0,0 m al miembro más cercano.
- A 101 m del punto canónico del grupo (41.659593, -0.910664), dentro de su dispersión: el grupo ya reúne paradas a hasta 205 m entre sí.
- Sirve 10 líneas T01 (T01-01 a T01-07, T01-20, T01-21 y T01-29).

**Decisión: corregida la fusión en la v2** (`app/data/correcciones_runtime.json`, grupo `zaragoza-delicias`, ahora 14 ids). Es una mejora deliberada sobre la v1, no un cambio de horarios: mismas horas, mismos días, mejor agrupación. La parada T01 se sirve ahora con las coordenadas canónicas del grupo (41.659593, -0.910664), las mismas que la Delicias de la T13, así que el planificador ya no añade el tramo a pie de 1 min (101 m) en trayectos T01 → Zaragoza: Tiermas → Delicias llega a las 11:30, no a las 11:31 (el tramo a pie resultante es de 0 m y se descarta en el resumen, como ya pasaba con la Delicias de la T05). La v1 no se toca: su grupo sigue sin la parada T01, y esta es la única diferencia en las paradas servidas en el mapa.

> La parada Zaragoza. Estación Intermodal (77159a86…) de T01 forma parte del grupo fusionado «Zaragoza. Estación Intermodal» y se sirve con sus coordenadas canónicas (41.659593, -0.910664). Mismo nombre, mismas líneas (T01-01, T01-02, T01-03, T01-04, T01-05, T01-06, T01-07, T01-20, T01-21, T01-29), mismas horas y mismos días: solo cambia la agrupación en el mapa.

## Recorridos con el orden corregido en la v2

Los stop_times de la T05 no traen stop_sequence (todos valen 0): la v1 ordenaba las paradas de cada viaje por tuplas (secuencia, stop_id), lo que degeneraba en orden alfabetico por el codigo interno de la parada y dejaba el destino mal en ambos sentidos (p. ej. «La Puebla Alfindén» en la T05-20, cuyo viaje real es Castejón de Monegros 08:00 → Zaragoza Intermodal 09:59). La v2 ordena por la secuencia real del lookup y las horas de paso de cada sentido pertenecen a una sola expedicion (la proxima); las paradas que esa expedicion no sirve quedan sin hora en vez de tomar la de otra expedicion (p. ej. Plenas ya no muestra las 18:28 dentro de la expedicion de las 10:00 de la T12-20, que va por Moneva). En el resto de lineas (I10) la v1 sirve el orden de la linea (viaje mas largo) y la v2 el de la proxima expedicion, que puede ordenar sus paradas distinto (p. ej. la T13-01 dir. 1 sirve María Agustín 07:00 antes que Intermodal 07:05; la T12-02 dir. 1 sirve Codo antes que Belchite). Mismos horarios y dias: solo cambia el orden, el destino y la coherencia de las horas, verificados contra el volcado canonico.

> Recorrido T05 T05-01: la v1 lo servia ordenado por el codigo interno de la parada (sentido 0: La Puebla Alfindén, sentido 1: La Puebla Alfindén) y la v2 lo sirve en el orden de la ruta (sentido 0: Zaragoza.  Estación Intermodal, sentido 1: Fraga. Estación). Mismos horarios y dias: solo cambia el orden y el destino, verificados contra el volcado canonico.

> Recorrido T05 T05-20: la v1 lo servia ordenado por el codigo interno de la parada (sentido 0: La Puebla Alfindén, sentido 1: La Puebla Alfindén) y la v2 lo sirve en el orden de la ruta (sentido 0: Zaragoza.  Estación Intermodal, sentido 1: Castejón de Monegros.). Mismos horarios y dias: solo cambia el orden y el destino, verificados contra el volcado canonico.

> Recorrido T05 T05-50: la v1 lo servia ordenado por el codigo interno de la parada (sentido 0: Bujaraloz. Rte español (original), sentido 1: Bujaraloz. Rte español (original)) y la v2 lo sirve en el orden de la ruta (sentido 0: Bujaraloz. Rte español, sentido 1: Valfarta). Mismos horarios y dias: solo cambia el orden y el destino, verificados contra el volcado canonico.

> Recorrido T12 T12-02: la v1 lo servia en el orden de la linea (viaje mas largo; sentido 0: Zaragoza.  Estación Intermodal, sentido 1: Lécera) y la v2 en el orden de la proxima expedicion (sentido 0: Zaragoza.  Estación Intermodal, sentido 1: Lécera), sin repetir seguidas dos paradas del PDF mapeadas al mismo stop_id. Mismas paradas, mismo destino, mismos horarios y dias: solo cambia el orden (el de una variante real de la linea) o el duplicado consecutivo, verificado contra el volcado canonico.

> Recorrido T12 T12-51: la v1 lo servia en el orden de la linea (viaje mas largo; sentido 0: Zaragoza.  Estación Intermodal, sentido 1: Fuendetodos) y la v2 en el orden de la proxima expedicion (sentido 0: Zaragoza.  Estación Intermodal, sentido 1: Fuendetodos), sin repetir seguidas dos paradas del PDF mapeadas al mismo stop_id. Mismas paradas, mismo destino, mismos horarios y dias: solo cambia el orden (el de una variante real de la linea) o el duplicado consecutivo, verificado contra el volcado canonico.

> Recorrido T13 T13-01: la v1 lo servia en el orden de la linea (viaje mas largo; sentido 0: Zaragoza.  Estación Intermodal, sentido 1: Calatayud. Estación de autobuses) y la v2 en el orden de la proxima expedicion (sentido 0: Zaragoza.  Estación Intermodal, sentido 1: Calatayud. Estación de autobuses), sin repetir seguidas dos paradas del PDF mapeadas al mismo stop_id. Mismas paradas, mismo destino, mismos horarios y dias: solo cambia el orden (el de una variante real de la linea) o el duplicado consecutivo, verificado contra el volcado canonico.

## Fusiones de paradas en la v2

Paradas que son el mismo punto fisico con dos registros GTFS y que la v2 sirve como un solo marcador con las coordenadas canonicas del grupo (ver «Caso Delicias (T01)» para la de Delicias).

> La parada Figueruelas. Casa Beltrán (23e01865…) de T13 forma parte del grupo fusionado «Figueruelas. Casa Beltrán» y se sirve con sus coordenadas canónicas (41.7593788, -1.1561176). Mismo nombre, mismas líneas (T13-09, T13-58), mismas horas y mismos días: solo cambia la agrupación en el mapa.

> La parada Figueruelas. Casa Beltrán (796c53fa…) de T14 forma parte del grupo fusionado «Figueruelas. Casa Beltrán» y se sirve con sus coordenadas canónicas (41.7593788, -1.1561176). Mismo nombre, mismas líneas (T14-03, T14-04), mismas horas y mismos días: solo cambia la agrupación en el mapa.


## Demanda, renombres, eliminadas, menú y tiempo real

- Demanda por línea: T01, 28 líneas (tel. 607.361.730); T14, 5 líneas enteras (T14-50, T14-51, T14-58, T14-59, T14-60; tel. 976 909 147) + T14-53 solo la expedición de las 6:23 desde Añón de Moncayo y T14-60 con reserva de domingos/festivos antes del jueves a las 20:00; T02, 32 líneas enteras (tel. 619 35 85 17) y T03, 2 (T03-57 y T03-58; tel. 607.361.730), solo en la v2.
- Demanda por parada: T13, 21 líneas y 80 pares (línea, parada), tel. 976 21 93 20; T12, solo Blesa en la T12-53, tel. 976 43 43 04; T02, 8 líneas y 16 pares (Parzán solo en la ida de la T02-22), tel. 619 35 85 17; T03, 7 líneas y 10 pares, tel. 607.361.730; T04, 8 líneas y 17 pares, tel. 976 225 723.
- Notas exactas verificadas: T12-53 («Reserva hasta las 13:00 h del miércoles anterior · Tels. 976 43 43 04 / 976 43 43 91 · tad@autobusescampodebelchite.es · Atención: L–V 09:00–13:00 y 15:30–19:30»), T14-53, T14-60 y la nota de la T02 (reserva con 24h, reservas@autocaresbergua.com).
- Renombre Vía Hispanidad: «Zaragoza. Vía Hispanidad (NII - CEIP Hispanidad)», 41.646449, -0.922940, igual en v1 y v2.
- Renombres y coordenadas solo en la v2 (2026-12-12, orden de Daniel y auditoría, y auditoría de nombres 2026-12-13): 20 paradas que el GTFS nombraba solo con la calle, sin pueblo (p. ej. «Av. Zaragoza, 21» en Zuera, «Avda Jurançon» en Borja), llevan ahora la localidad delante en la v2; 4 erratas de nombre corregidas (Loarre/Linás de Broto «(vuelta)», Villanúa N-330, Sabiñánigo con tilde); y 134 stop_id con nombre sucio corregidos el 2026-12-13 (doble espacio, tildes inequívocas, localidad mal separada o ausente y erratas de escritura; «Zaragoza.  Estación Intermodal» a un solo espacio sin forzar la fusión de sus dos clusters a unos 198 m) (RENOMBRES_SOLO_V2); y 2 coordenadas alineadas entre concesiones para la misma parada física (Opel T13 con la de la T14, Asín de Broto T02 con la de la T01) (COORDENADAS_SOLO_V2). La v1 no se toca. Mismos horarios y días: solo cambian el nombre visible y esas coordenadas, y es la única diferencia de nombres/coordenadas.
- Rutas eliminadas ausentes en ambas apps (datos y HTTP 404 en el recorrido): T13-25, T13-59, T12-04, T12-21, T12-22, T12-52, T12-54, T12-55. La T03-11 no está en el PDF oficial T03 y está eliminada solo en la v2 (la v1 no se tocó); la T02-83 solo está en el PDF y existe solo en la v2.
- Menú: las 15 concesiones seleccionables en la v2 (todas revisadas contra su PDF oficial).
- Tiempo real: la v1 solo T05; la v2 preparada para cualquier concesión del feed único de GMV (constantes, fuentes GTFS-RT y `/api/v2/estado`), mejora deliberada pedida por Daniel el 2026-12-13.

## Correcciones aplicadas en la v2 durante la auditoría

- Fusión de Delicias T01 en el grupo `zaragoza-delicias` (ver arriba): única corrección; no es una discrepancia de horarios.
- Fusión de Figueruelas. Casa Beltrán en el grupo `figueruelas-casa-beltran` (un registro en T13 y otro en T14, servidos con las coordenadas canónicas del grupo): misma parada física, no es una discrepancia de horarios.
- Orden de los recorridos de la T05 por la secuencia real del lookup y horas de una sola expedición por sentido (ver arriba): corrección, no discrepancia.
- Orden de los recorridos por la próxima expedición (I10: T13-01 dir. 1 y T12-02 dir. 1 sirven sus paradas en el orden de la variante, no en el de la línea): corrección, no discrepancia.

## Notas

- Limitación heredada de la v1 (sin cambios): los servicios solo-domingo (D) de la T01-12 van en el servicio DF del GTFS, así que también aparecen en festivos.
- La parada de Enlaces (Zaragoza) sigue faltando en la plataforma; pendiente de que Daniel diga dónde está y qué líneas paran ahí.
- Coordenadas de «Pradilla de Ebro. Marquesina C/Costa» sin confirmar (podrían ser las de C/ San Sebastián, a unos 90 m).
