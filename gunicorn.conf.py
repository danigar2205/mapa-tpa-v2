"""Configuración de gunicorn que Render carga sola.

El comando de arranque del servicio en Render es
``gunicorn app.wsgi:app --timeout 60`` (sin hilos): con el worker
síncrono por defecto, una petición lenta (avisos en frío, teselas,
planificador) encola todas las demás y a los 60 s gunicorn mata el
worker, reiniciando el proceso y el registrador de pasos (visto en
vivo el 2026-12-29: /api/v2/avisos en frío bloqueó >60 s y el hilo
registrador renació a las 17:36, con los pasos a salvo en Redis).

Gunicorn lee ``gunicorn.conf.py`` del directorio de trabajo sin que
haya que tocar el comando de Render; los argumentos de la línea de
comandos (``--timeout 60``) siguen mandando sobre este fichero.
Mismos valores que declara render.yaml: 1 worker (las cachés y el
registro viven en el proceso) y 16 hilos, porque casi todo el tiempo
de petición es espera de red, no CPU.
"""

workers = 1
threads = 16
worker_class = "gthread"
timeout = 60
keepalive = 5
