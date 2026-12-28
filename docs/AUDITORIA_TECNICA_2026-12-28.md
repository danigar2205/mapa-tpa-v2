# Revisión técnica de Mapa TPA v2 — 28 de diciembre de 2026

## Alcance

Revisión estática del repositorio `danigar2205/mapa-tpa-v2`, rama `audit/fixes-2026-12-28`, comparando el código actual con los hallazgos del informe técnico anterior. Se han preparado cambios en una rama separada para que puedan revisarse antes de incorporarlos a `main`.

No se ha tenido acceso al panel de Render ni se ha podido confirmar qué commit está desplegado, qué variables existen en producción o si Redis y los proveedores externos están operativos. Tampoco se ha ejecutado localmente la suite completa en este entorno. El workflow de GitHub Actions se ha añadido para que las pruebas se ejecuten automáticamente.

## Problemas del informe anterior: estado

| Hallazgo anterior | Situación observada |
|---|---|
| Posiciones de viajeros mezcladas entre concesiones | Corregido en `main`: filtrado por concesión y clave de deduplicación `(concesion, trip_id)`. |
| Posiciones de viajero duplicadas cuando existe GPS oficial | Corregido en `main`: el GPS oficial prevalece para la misma concesión y expedición. |
| Caducidad de sesión no aplicada de forma uniforme | Parcialmente corregido en `main`: TTL en memoria y enumeración Redis. Se refuerza en esta rama para validar también al leer directamente de Redis, restringir el token al formato UUID hexadecimal emitido por el servidor y limpiar claves caducadas o corruptas. |
| Límite de altas de viajeros por IP | Añadido en `main`: máximo de inicios por IP y hora. En esta rama se acota también la tabla de IPs guardadas y se podan entradas antiguas. |
| Cupo global de sesiones con posibles altas concurrentes | Reforzado en esta rama con un cerrojo para serializar el recuento final y el alta dentro del proceso. Con más de un worker/instancia se necesitaría un límite atómico en Redis. |
| Ruta de reloj hardcodeada en código público | Corregido en `main`: pasa a depender de `RELOJ_RUTA_SECRETA`. En esta rama además se rechazan secretos que no tengan entre 32 y 128 caracteres URL-safe. |
| Clave de Flask débil o ausente en producción | Corregido en `main`: el arranque falla si falta o mide menos de 32 caracteres cuando se identifica el entorno de producción. Hay tests adicionales en esta rama. |
| Ruta privada del centro de gestión | Se endurece en esta rama: exige token URL-safe de 32–128 caracteres y comparación en tiempo constante. |
| Falta de pruebas específicas de viajeros/seguridad | Añadidas y ampliadas en `tests/test_reloj_viajero_seguridad.py`, incluyendo Redis vencido/corrupto, token malformado, filtro/dedupe, cuota y poda de IPs, cupo concurrente lógico y secretos débiles. |
| Ausencia de CI | Añadido `.github/workflows/tests.yml` para ejecutar `pytest` con Python 3.11 en push y pull request. El resultado debe verificarse en Actions para el commit de esta rama. |
| README contradicho por el repositorio y la eliminación de Avanza | Actualizado el README para reflejar que este repositorio contiene la v2, que la integración urbana Avanza fue retirada, y que Render no se declara desplegado sin verificación del panel. |
| Comentarios antiguos del blueprint de Render | Actualizados para eliminar la afirmación de que el repositorio de v2 no existe. |

## Riesgos pendientes

1. **Credenciales en URLs:** los tokens secretos siguen siendo parte de la ruta para el reloj y el centro de gestión. Aunque no estén en el código y se validen con comparación segura, una URL puede quedar en historial, capturas, analítica o logs del proxy. Recomendación: migrar a sesión autenticada con cookie `HttpOnly; Secure; SameSite` o a una cabecera de autorización, y rotar cualquier secreto potencialmente expuesto.
2. **Límite de sesiones de viajeros distribuido:** el lock añadido protege los hilos de un único proceso, que es lo que declara el blueprint actual. Si Render se escala a varios workers o instancias, el límite debe implementarse con operación atómica en Redis (por ejemplo, Lua o transacción).
3. **Política de privacidad incompleta:** el texto legal todavía contiene marcadores para el correo de contacto. No debe considerarse lista para publicar hasta completar los datos reales del responsable y revisar el contenido jurídico.
4. **Despliegue externo:** verificar en Render la clave `FLASK_SECRET_KEY`, `RELOJ_RUTA_SECRETA`, `CENTRO_GESTION_RUTA`, Redis y la configuración del buzón. El YAML solo declara variables; no acredita que estén configuradas.
5. **Fuentes externas y datos GTFS:** revisar periódicamente vigencia y disponibilidad. La ausencia de vehículos en un feed no demuestra por sí sola que el servicio no circule.

## Pruebas y validación

El workflow nuevo ejecuta `python -m pytest -q`. No se da por hecho que la suite esté verde hasta que GitHub Actions devuelva una conclusión `success` para el commit correspondiente. Esta revisión no ejecutó la aplicación contra feeds externos ni comprobó el despliegue real.

## Archivos modificados en esta mejora

- `app/api/v2.py`: validación defensiva del TTL tanto en memoria como en Redis; limpieza de registros corruptos; validación del formato del token al leer y borrar; limitador por IP acotado en memoria; revalidación del cupo de sesiones antes de guardar.
- `app/gestion.py`: tokens robustos y comparación segura para el centro de gestión.
- `tests/test_reloj_viajero_seguridad.py`: pruebas adicionales para los casos anteriores.
- `.github/workflows/tests.yml`: ejecución automática de pytest.
- `README.md` y `render.yaml`: documentación sincronizada con el estado del repositorio.

Esta auditoría es una revisión de ingeniería, no una certificación de seguridad ni una auditoría legal.
