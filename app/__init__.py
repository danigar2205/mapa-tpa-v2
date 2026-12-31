"""Mapa TPA v2 — factoría de la app Flask y compatibilidad con la v1.

La app se crea con :func:`create_app` (patrón factoría): carga los datasets,
registra los blueprints (API v2, buzón y shim de compatibilidad con
las rutas v1 que usa la interfaz del mapa en vivo) y sirve la shell SPA
(``templates/index.html``) tanto en ``/`` como en las rutas profundas de
cliente (catch-all), para que recargar o abrir un enlace compartido
(``/linea/...``, ``/parada/...``, ``/mapa/...``) llegue a la vista.

Compatibilidad: este paquete reexporta los nombres públicos del antiguo
``app.py`` monolítico (funciones, constantes y estado) para que los tests
heredados de la v1 y ``bot_worker.py`` (``import app as mapa``) sigan
funcionando sin cambios.
"""
from __future__ import annotations

import os
import secrets
# Desactivar extension C de Protobuf para compatibilidad con
# Python 3.11+ (como hacia app.py en la v1, antes de importar
# nada que use gtfs_realtime_pb2).
os.environ["PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION"] = "python"
import requests
import smtplib
import time
from datetime import timedelta
from pathlib import Path

from flask import Flask, Response, jsonify, render_template, request
from werkzeug.middleware.proxy_fix import ProxyFix

from . import config as _config  # noqa: F401  (configuracion por entorno)
from . import state as _state  # noqa: F401  (datasets y estado runtime)

# ---------------------------------------------------------------- reexports v1
# (mismos nombres y mismos objetos que el antiguo app.py)
from .state import (  # noqa: F401  (compatibilidad con tests y bot_worker)
    BUZON_CUOTAS,
    BUZON_ULTIMO_ENVIO,
    CACHE_RESPUESTAS_GTFSRT,
    GTFS_DATASETS,
    GTFS_T05_LOOKUP,
    GTFS_T05_MAP,
    GTFS_T05_SCHEDULE,
    T05_ROUTE_NAMES,
    obtener_dataset_gtfs,
)
from .config import (  # noqa: F401
    FUENTES_GTFSRT_POR_CONCESION,
    TRIPUPDATES_ENDPOINTS,
    VEHICLES_ENDPOINTS,
    BUZON_VENTANA_SEGUNDOS,
    ZONA_HORARIA,
)
from .data.datasets import (  # noqa: F401
    CATALOGO_CONCESIONES,
    CONCESIONES_CON_TIEMPO_REAL,
    CONCESIONES_REVISADAS,
)
from .gtfsrt.cliente import (  # noqa: F401
    convertir_velocidad_kmh,
    formatear_retraso_gtfs,
    leer_campo_protobuf_opcional,
    obtener_respuesta_cacheada,
    procesar_ocupacion,
    resolver_destino_y_parada,
    resolver_evento_horario_gtfs,
    validar_coordenadas,
)
from .gtfsrt.llegadas import (  # noqa: F401
    obtener_estimaciones_tripupdates,
    obtener_llegadas_en_tiempo_real,
)
from .dominio.demanda import (  # noqa: F401
    _acortar_lista_paradas,
    _detalle_parada,
    nombre_corto_localidad,
    parada_a_la_demanda,
    tramos_a_demanda_recorrido,
)
from .dominio.recorrido import (  # noqa: F401
    sentidos_recorrido_linea,
)
from .data.indice import (  # noqa: F401
    construir_indice_viajes_gtfs,
)
from .dominio.horarios import (  # noqa: F401
    es_ultima_parada_viaje_gtfs,
    normalizar_nombre_parada_gtfs,
    obtener_destino_final_viaje_gtfs,
    obtener_ultima_parada_id_viaje_gtfs,
    resolver_destino_horario_gtfs,
    resolver_sentido_llegada_gtfs,
    segundos_horario_gtfs,
    servicio_activo_gtfs,
)
from .api.buzon import (  # noqa: F401
    comprobar_cuota_buzon,
    contenido_inadecuado_buzon,
    normalizar_texto_buzon,
    obtener_configuracion_buzon,
)
# Rutas de cliente (SPA): primer segmento de las vistas con URL propia
# (DESIGN.md §2.9 + navegacion instantanea con History API). El router SPA
# de la interfaz las resuelve sin recargar; el servidor sirve la shell.
RUTAS_CLIENTE = frozenset({
    "mapa", "parada", "linea", "bus", "planificar", "favoritos", "buzon",
    "inicio", "paradas", "en-vivo", "datos",
})


def _cookie_sesion_segura_por_defecto():
    if os.environ.get("FLASK_ENV", "").strip().lower() in {"development", "dev"}:
        return False
    if os.environ.get("FLASK_DEBUG", "").strip().lower() in {
            "1", "true", "yes", "si"}:
        return False
    return True


def create_app():
    """Crea y configura la app Flask (datasets ya cargados en app.state)."""
    raiz = Path(__file__).resolve().parent.parent
    app = Flask(
        __name__,
        template_folder=str(raiz / "templates"),
        static_folder=str(raiz / "static"),
    )
    # Clave de sesión Flask (en Render llega por FLASK_SECRET_KEY).
    _clave = os.environ.get("FLASK_SECRET_KEY", "")
    _produccion = (os.environ.get("RENDER", "").lower() == "true"
                   or os.environ.get("FLASK_ENV", "").lower()
                   in {"production", "prod"})
    if _produccion and len(_clave) < 32:
        raise RuntimeError(
            "FLASK_SECRET_KEY falta o es débil en producción")
    app.secret_key = _clave or secrets.token_hex(32)
    app.config.update({
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": "Lax",
        "SESSION_COOKIE_SECURE": (
            os.environ.get(
                "SESSION_COOKIE_SECURE",
                "1" if _cookie_sesion_segura_por_defecto() else "0")
            .strip().lower() in {"1", "true", "yes", "si"}
        ),
    })
    app.permanent_session_lifetime = timedelta(hours=12)
    # Render (y cualquier proxy) termina TLS y reenvia X-Forwarded-*.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
    # Estáticos de texto precomprimidos (ruta+ETag -> gzip): Flask los
    # sirve en direct_passthrough y el gzip genérico de abajo fallaba
    # al leerlos, así que Leaflet viajaba entero (148 KB en vez de
    # ~42 KB) en cada primera carga del mapa. Se comprime una vez
    # por proceso; el fichero no cambia sin redespliegue.
    _estatico_gz = {}

    @app.after_request
    def _anadir_cabeceras_seguridad(respuesta):
        """Cabeceras de seguridad para todas las respuestas (como la v1).

        La CSP es aplicada y no rompe la interfaz actual: el JS/CSS inline
        exige 'unsafe-inline'. Leaflet está autoalojado en /static/leaflet
        desde diciembre de 2026 (antes venía de unpkg y un fallo del CDN
        dejaba el mapa atascado en «Cargando…» en algunos móviles).
        """
        csp = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; "
            "img-src 'self' data: https:; "
            "connect-src 'self'; "
            "object-src 'none'; base-uri 'self'; form-action 'self'; "
            "frame-ancestors 'none'; upgrade-insecure-requests"
        )
        respuesta.headers.setdefault("Content-Security-Policy", csp)
        respuesta.headers.setdefault(
            "Strict-Transport-Security", "max-age=63072000; includeSubDomains")
        respuesta.headers.setdefault("X-Frame-Options", "DENY")
        respuesta.headers.setdefault("X-Content-Type-Options", "nosniff")
        respuesta.headers.setdefault(
            "Referrer-Policy", "strict-origin-when-cross-origin")
        # Leaflet vendorizado en /static/leaflet no cambia sin
        # redespliegue y pesa 148 KB: con el no-cache por defecto
        # cada visita revalidaba (y en la cola del único hilo eso
        # era espera). Un día de caché; el resto de estáticos
        # (logos, router.js) sigue revalidando con ETag para que
        # tras publicar se vea lo nuevo al momento.
        if request.path.startswith("/static/leaflet/") \
                and respuesta.status_code == 200:
            respuesta.headers["Cache-Control"] = \
                "public, max-age=86400"
        # Gzip de texto/JSON: la shell pesa ~360 KB sin comprimir y
        # las salidas agrupadas de la Intermodal ~72 KB; en el móvil
        # eso era espera pura (auditoría de carga 2026-12-13). Solo
        # si el navegador lo acepta y la respuesta es grande.
        try:
            if (respuesta.status_code == 200
                    and "gzip" in (request.headers.get(
                        "Accept-Encoding") or "")
                    and not respuesta.headers.get("Content-Encoding")
                    and not request.headers.get("Range")
                    and ((respuesta.mimetype or "").split("/")[0]
                         in ("text", "application")
                         or respuesta.mimetype == "image/svg+xml")
                    and respuesta.content_length is not None
                    and respuesta.content_length > 1024):
                import gzip as _gzip
                es_estatico = request.path.startswith("/static/") \
                    or request.path == "/sw.js"
                clave = (request.path,
                         respuesta.headers.get("ETag") or "")
                datos = _estatico_gz.get(clave) if es_estatico else None
                if datos is None:
                    if respuesta.direct_passthrough:
                        respuesta.direct_passthrough = False
                    # Nivel 1 en caliente: comprimir 360 KB a nivel 6
                    # costaba ~16 ms de CPU local por petición
                    # (segundos en la CPU gratuita); a nivel 1 casi
                    # igual de pequeño. El estático se cachea, así
                    # que ahí sí compensa el nivel 6 una sola vez.
                    datos = _gzip.compress(
                        respuesta.get_data(),
                        compresslevel=6 if es_estatico else 1)
                    if es_estatico and len(_estatico_gz) < 32:
                        _estatico_gz[clave] = datos
                respuesta.set_data(datos)
                respuesta.headers["Content-Encoding"] = "gzip"
                respuesta.headers["Content-Length"] = str(len(datos))
                respuesta.headers.add("Vary", "Accept-Encoding")
        except Exception:
            pass
        return respuesta

    # Blueprints: API v2, buzon y shim v1.
    from .api.v2 import bp as bp_v2
    from .api.paradas import bp_paradas
    from .api.planificador_api import bp_planificador
    from .api.buzon import bp_buzon
    from .api.compat_v1 import crear_blueprint_compat
    from .cercanias import (arrancar_registro_pasos, bp_cercanias,
                            bp_trenes)

    app.register_blueprint(bp_v2)
    app.register_blueprint(bp_paradas)
    app.register_blueprint(bp_cercanias)
    app.register_blueprint(bp_trenes)
    app.register_blueprint(bp_planificador)
    app.register_blueprint(bp_buzon)
    app.register_blueprint(crear_blueprint_compat("/api"))
    app.register_blueprint(crear_blueprint_compat("/api/v1"))
    # Centro de gestión de Daniel (2026-12-28): mantenimiento web/app,
    # aviso y estado del servidor tras una ruta secreta de entorno.
    from . import gestion as _gestion
    app.register_blueprint(_gestion.crear_blueprint())
    # Panel privado de escaneos de Tarjeta prueba (2026-12-29):
    # ruta secreta de entorno, solo escaneos que Daniel envía
    # tocando el botón en su móvil.
    from . import tarjeta_panel as _tarjeta_panel
    app.register_blueprint(_tarjeta_panel.crear_blueprint())
    from .legal import bp_legal
    app.register_blueprint(bp_legal)
    # Asistente IA (Groq) con herramientas sobre la API real
    # (2026-12-29). Sin GROQ_API_KEY en el servidor responde 503
    # limpio y la app cae al asistente de reglas.
    from .asistente_ia import crear_blueprint as _bp_asistente

    def _llamar_api_interna(metodo, ruta, params=None, json_body=None):
        with app.test_client() as cliente:
            resp = cliente.open(ruta, method=metodo,
                                query_string=params or {},
                                json=json_body)
            datos = resp.get_json(silent=True)
            if datos is None:
                return {"error": f"respuesta no JSON ({resp.status_code})"}
            if resp.status_code >= 400:
                return {"error": datos.get("error", f"HTTP {resp.status_code}"),
                        "detalle": datos}
            return datos

    app.register_blueprint(_bp_asistente(_llamar_api_interna))
    _gestion.instalar_captura_errores(app)

    # Errores de la API en JSON, no la página HTML de Flask: la app
    # y la web esperan {error, codigo} y un 405/500 en HTML se
    # leía como «sin conexión» sin decir qué pasó. Fuera de /api/
    # se deja la respuesta de siempre.
    def _error_api(error):
        if not (request.path or "").startswith("/api/"):
            return error.get_response()
        codigo = getattr(error, "code", 500) or 500
        mensajes = {
            404: ("No encontrado", "NO_ENCONTRADO"),
            405: ("Método no permitido", "METODO_NO_PERMITIDO"),
            500: ("Error interno del servidor", "ERROR_INTERNO"),
        }
        mensaje, clave = mensajes.get(
            codigo, ("Error", "ERROR"))
        respuesta = jsonify({"error": mensaje, "codigo": clave})
        respuesta.status_code = codigo
        respuesta.headers["Cache-Control"] = "no-store"
        return respuesta

    for _codigo_error in (404, 405, 500):
        app.register_error_handler(_codigo_error, _error_api)

    # Presupuesto de hilos pesados: planificador/cerca-de/avisos/
    # asistente no pueden ocupar todos los hilos y dejar sin
    # respuesta buscador, raíz y registro (2026-12-31: «nuez»
    # sin salir porque producción no contestaba ni a la raíz).
    # Máximo 4 pesados a la vez; el resto espera 2 s y si no,
    # 503 claro para que la app reintente.
    import threading as _th_pesados
    _semaforo_pesados = _th_pesados.BoundedSemaphore(4)
    _RUTAS_PESADAS = ("/api/v2/rutas/planificar",
                      "/api/v2/cerca-de", "/api/v2/avisos",
                      "/api/v2/asistente", "/api/v2/vehiculos")

    @app.before_request
    def _limitar_pesados():
        if request.path not in _RUTAS_PESADAS:
            return None
        if not _semaforo_pesados.acquire(timeout=2.0):
            respuesta = jsonify({
                "error": "El servidor está ocupado un momento; "
                         "inténtalo otra vez.",
                "codigo": "OCUPADO", "parcial": True})
            respuesta.status_code = 503
            respuesta.headers["Cache-Control"] = "no-store"
            return respuesta
        request.environ["aramobi_pesado"] = True
        return None

    @app.teardown_request
    def _liberar_pesados(exc=None):
        if request.environ.pop("aramobi_pesado", None):
            try:
                _semaforo_pesados.release()
            except ValueError:
                pass

    @app.before_request
    def _mantenimiento_web():
        # Si Daniel cierra la web, se sirve la página de
        # mantenimiento. Nunca se cierra la API (la app decide por
        # su interruptor), ni el centro de gestión, ni los
        # recordatorios del reloj (van bajo /api/).
        ruta = request.path or "/"
        if ruta.startswith(("/api/", "/static/", "/teselas")) \
                or ruta in ("/sw.js", "/privacidad-y-condiciones",
                        "/tranvia-zaragoza.webp"):
            return None
        secreta = _gestion.ruta_secreta()
        if secreta and (ruta == "/" + secreta
                        or ruta.startswith("/" + secreta + "/")):
            return None
        # El panel de Tarjeta prueba tampoco se cierra por
        # mantenimiento web, igual que gestión y reloj.
        from . import tarjeta_panel as _tp
        secreta_tp = _tp.ruta_secreta()
        if secreta_tp and (ruta == "/" + secreta_tp
                           or ruta.startswith("/" + secreta_tp + "/")):
            return None
        estado = _gestion.leer_estado()
        if estado["mantenimiento_web"]:
            return _gestion.pagina_mantenimiento(estado)
        return None
    # Registro de pasos de tren desde el arranque del servidor,
    # no solo cuando alguien abre En vivo (2026-12-20).
    if os.environ.get("ARAMOBI_SIN_HILO_PASOS", "") != "1":
        arrancar_registro_pasos()
        # Precalentar indices del planificador (nodos, viajes de
        # hoy/manana, vigencia): en frio la primera busqueda
        # pagaba segundos de construccion y en Render gratuito
        # cortaba por timeout en el movil (2026-12-30).
        def _precalentar_planificador():
            # Secuencial y diferido: índice de cercanía y fuentes
            # municipales primero (Cerca de ti), planificador
            # después. Todo a la vez en la CPU gratuita dejaba
            # cerca-de sin cargar y encolaba los hilos (2026-12-30).
            try:
                from datetime import date as _date, timedelta as _td
                import time as _time
                from .api.paradas import precalentar_indice_cercania
                precalentar_indice_cercania()
                from . import urbanos_zaragoza as _urbanos
                _urbanos.precalentar_municipal()
                _time.sleep(90)
                from .dominio import planificador as _plan
                _plan.obtener_nodos()
                _time.sleep(5)
                _plan.obtener_viajes(_date.today())
                _time.sleep(5)
                _plan.obtener_viajes(_date.today() + _td(days=1))
                _plan._rango_vigencia()
            except Exception:
                pass
        import threading as _threading
        _threading.Thread(target=_precalentar_planificador,
                          daemon=True).start()

    # Shell pre-renderizada y pre-comprimida por vista: renderizar
    # la plantilla de ~360 KB y comprimirla en cada visita era el
    # mayor coste fijo por petición. La plantilla no cambia sin
    # redespliegue (proceso nuevo), y el no-store se mantiene.
    _shell_cache = {}

    def _servir_shell(vista):
        entrada = _shell_cache.get(vista)
        if entrada is None:
            import gzip as _gzip
            html = render_template(
                "index.html", shell_vista=vista).encode("utf-8")
            import hashlib as _hashlib
            etag = '"' + _hashlib.sha256(html).hexdigest()[:32] + '"'
            entrada = (html, _gzip.compress(html, compresslevel=6), etag)
            _shell_cache[vista] = entrada
        html, html_gz, etag = entrada
        # Aviso del centro de gestión: banda arriba sin cerrar la
        # web. Con aviso se sirve sin ETag ni gzip cacheado.
        try:
            from . import gestion as _gestion_aviso
            aviso, aviso_id, aviso_restantes = \
                _gestion_aviso.aviso_vigente()
        except Exception:
            aviso, aviso_id, aviso_restantes = "", "", 0
        if aviso:
            import html as _html
            # En flujo como primer hijo del body: la banda reserva
            # su sitio y no tapa la cabecera. Cerrable con ✕ y
            # autoexpira: sale y se va, no se queda permanente.
            clave = _html.escape(aviso_id or aviso, quote=True)
            banda = (
                '<div id="banda-aviso-gestion" role="status" '
                'style="flex:0 0 auto;position:relative;z-index:99999;'
                'background:#f6b500;color:#222629;'
                'font-family:sans-serif;font-size:16px;font-weight:600;'
                'text-align:center;padding:10px 52px 10px 14px">'
                + _html.escape(aviso)
                + '<button type="button" aria-label="Cerrar aviso" '
                'style="position:absolute;right:6px;top:50%;'
                'transform:translateY(-50%);width:44px;height:44px;'
                'border:0;background:transparent;font-size:20px;'
                'color:#222629;cursor:pointer" '
                'onclick="try{sessionStorage.setItem('
                "'aviso-cerrado','" + clave + "')}catch(e){};"
                'this.parentNode.remove()">✕</button></div>'
                '<script>(function(){var b=document.getElementById('
                '"banda-aviso-gestion");if(!b)return;try{if('
                'sessionStorage.getItem("aviso-cerrado")==="'
                + clave + '"){b.remove();return;}}catch(e){}'
                'setTimeout(function(){b.remove();},'
                + str(max(1, aviso_restantes) * 1000)
                + ');})();</script>').encode("utf-8")
            inicio_body = html.find(b"<body")
            fin_body = html.find(b">", inicio_body) if inicio_body >= 0 else -1
            if fin_body >= 0:
                con_banda = html[:fin_body + 1] + banda + html[fin_body + 1:]
            else:
                con_banda = html.replace(b"</body>", banda + b"</body>", 1)
            return Response(con_banda, mimetype="text/html",
                            headers={"Cache-Control": "no-store"})
        # Revalidar con ETag: tras cada publicación cambia el hash
        # y se descarga la shell nueva; sin cambio, 304 sin cuerpo
        # en vez de 110 KB gzip en cada recarga.
        if request.headers.get("If-None-Match") == etag:
            return Response(status=304, headers={
                "Cache-Control": "no-cache", "ETag": etag})
        cabeceras = {"Cache-Control": "no-cache", "ETag": etag}
        if "gzip" in (request.headers.get("Accept-Encoding") or ""):
            cabeceras["Content-Encoding"] = "gzip"
            cabeceras["Vary"] = "Accept-Encoding"
            return Response(html_gz, mimetype="text/html",
                            headers=cabeceras)
        return Response(html, mimetype="text/html", headers=cabeceras)

    @app.route("/tranvia-zaragoza.webp")
    def tranvia_zaragoza_imagen():
        # Imagen del tranvía elegida por Daniel (2026-12-29), la
        # misma que la cabecera de araMobi. Va en base64 en el
        # código porque la publicación al repo solo admite UTF-8.
        from .tranvia_imagen import TRANVIA_ZARAGOZA_WEBP
        respuesta = Response(TRANVIA_ZARAGOZA_WEBP,
                             mimetype="image/webp")
        respuesta.headers["Cache-Control"] = \
            "public, max-age=604800, immutable"
        return respuesta

    @app.route("/sw.js")
    def service_worker():
        # Web instalable (2026-12-19): el service worker vive en la
        # raíz para poder controlar toda la web; no cachea nada, los
        # datos en vivo van siempre a la red (ver static/sw.js).
        respuesta = app.send_static_file("sw.js")
        respuesta.headers["Service-Worker-Allowed"] = "/"
        respuesta.headers["Cache-Control"] = "no-cache"
        return respuesta

    # Teselas del mapa servidas por este servidor (2026-12-19): en
    # el móvil de Daniel los servidores externos de teselas no
    # cargaron y el mapa salía beige sin calles. El móvil solo
    # habla con este servidor. Fuente: tile.openstreetmap.org, el
    # estilo OSM estándar de siempre con rótulos locales en
    # español («Zaragoza»), con User-Agent identificado y
    # Referer, como exige su política de uso, caché en servidor
    # y de 7 días en el navegador, y un reintento si tarda.
    # OpenStreetMap France se retiró el mismo día: rotula en
    # francés («Saragosse») y al hacer zoom se quedaba en gris
    # (Daniel, 16:46). CARTO también fuera: sin clave devuelve
    # teselas blancas con marca de agua «API KEY REQUIRED».
    # Solo se cachea PNG válido y no blanco: un PNG en blanco
    # (paleta toda blanca, típico de un error disfrazado de 200)
    # no se sirve ni se cachea, o el blanco quedaba 7 días en
    # el navegador. La ruta v4 salta las blancas ya cacheadas
    # en los móviles; v3 y la sin versión siguen vivas para
    # clientes antiguos.
    _cache_teselas = {}
    _orden_teselas = []
    # Sesión compartida con pool: antes cada tesela sin caché abría
    # conexión+TLS nuevos contra OSM (requests.get suelto), y un
    # mapa pide 9-16 teselas de golpe sobre 4 hilos de gunicorn.
    _sesion_teselas = requests.Session()
    try:
        from requests.adapters import HTTPAdapter as _HTTPAdapter
        _sesion_teselas.mount(
            "https://",
            _HTTPAdapter(pool_connections=2, pool_maxsize=8,
                         max_retries=0))
    except Exception:
        pass
    import threading as _threading
    _bloqueo_teselas = _threading.Lock()
    _candados_teselas = {}

    def _tesela_en_blanco(datos):
        """PNG con la paleta toda blanca (o casi): tesela vacía.

        Las teselas OSM son PNG con paleta (color type 3): si
        todos los colores de la paleta son blancos, la imagen
        es un rectángulo blanco aunque sea un PNG válido.
        """
        try:
            i = 8
            while i + 8 <= len(datos):
                longitud = int.from_bytes(datos[i:i + 4], "big")
                tipo = datos[i + 4:i + 8]
                if tipo == b"PLTE":
                    paleta = datos[i + 8:i + 8 + longitud]
                    if not paleta:
                        return True
                    return all(
                        paleta[j] >= 248 and paleta[j + 1] >= 248
                        and paleta[j + 2] >= 248
                        for j in range(0, len(paleta) - 2, 3))
                if tipo in (b"IDAT", b"IEND"):
                    return False
                i += 12 + longitud
        except Exception:
            return False
        return False

    @app.route("/teselas/v4/<int:z>/<int:x>/<int:y>.png")
    @app.route("/teselas/v3/<int:z>/<int:x>/<int:y>.png")
    @app.route("/teselas/<int:z>/<int:x>/<int:y>.png")
    def tesela_mapa(z, x, y):
        if z < 7 or z > 19:
            return jsonify({"error": "No encontrado",
                            "codigo": "NO_ENCONTRADO"}), 404
        limite = 2 ** z
        if x < 0 or y < 0 or x >= limite or y >= limite:
            return jsonify({"error": "No encontrado",
                            "codigo": "NO_ENCONTRADO"}), 404
        clave = (z, x, y)
        datos = _cache_teselas.get(clave)
        if datos is None:
            # Single-flight por tesela: la misma tesela pedida por
            # varios mapas a la vez se descarga una sola vez.
            with _bloqueo_teselas:
                candado = _candados_teselas.setdefault(
                    clave, _threading.Lock())
            with candado:
                datos = _cache_teselas.get(clave)
                if datos is None:
                    url = ("https://tile.openstreetmap.org/"
                           "%d/%d/%d.png" % clave)
                    for _intento in range(2):
                        try:
                            r = _sesion_teselas.get(
                                url, timeout=(2, 4),
                                headers={
                                    "User-Agent": "MapaTPA/2.0 "
                                    "(+https://mapa-tpa-v2.onrender.com)",
                                    "Referer":
                                        "https://mapa-tpa-v2.onrender.com/",
                                })
                            if (r.status_code == 200 and r.content
                                    and r.content[:8]
                                    == b"\x89PNG\r\n\x1a\n"
                                    and not _tesela_en_blanco(
                                        r.content)):
                                datos = r.content
                                break
                        except Exception:
                            continue
                    if datos is not None:
                        with _bloqueo_teselas:
                            _cache_teselas[clave] = datos
                            _orden_teselas.append(clave)
                            while len(_orden_teselas) > 1500:
                                _cache_teselas.pop(
                                    _orden_teselas.pop(0), None)
                            _candados_teselas.pop(clave, None)
            if datos is None:
                return jsonify({"error": "Tesela no disponible",
                                "codigo": "TESELA_NO_DISPONIBLE"}), 502
        respuesta = Response(datos, mimetype="image/png")
        respuesta.headers["Cache-Control"] = "public, max-age=604800"
        return respuesta

    @app.route("/")
    def index():
        # Sin caché: tras cada publicación el móvil recibe la
        # versión nueva (ver shell_cliente).
        return _servir_shell("inicio")

    @app.route("/<path:ruta>",
               methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def shell_cliente(ruta):
        """Catch-all SPA: sirve la shell para las rutas de cliente.

        Asi recargar u abrir un enlace profundo (/linea/T13/T13-01,
        /parada/T05/<id>, /mapa/T05, ...) llega a la vista sin 404; el
        router SPA de la interfaz resuelve la vista sin recargar la pagina.
        Las rutas /api/* y /static/* que no existen siguen siendo 404.
        Cualquier otra ruta desconocida (/noexiste, /foo/bar, ...)
        también sirve la shell (I14): el router muestra «En
        preparación» o Inicio con replaceState a / (parte del
        frontend); antes devolvía un JSON 404 crudo y el fallback a
        «En preparación» era inalcanzable.

        La shell ya nace con la vista que toca (``shell_vista``): en
        / la primera pintura es el menú de Inicio, no el mapa de la
        T05 con «Conectando con el mapa en vivo de la T05» (el
        arranque cargaba el mapa antes de resolver la ruta; diciembre
        2026). Solo las vistas con mapa (mapa, parada, bus) nacen
        con el mapa visible; la vista Línea es a pantalla completa
        y las rutas desconocidas caen en Inicio.
        """
        primer = ruta.split("/", 1)[0]
        if primer in {"api", "static"} or request.method != "GET":
            # Sin esto, un POST a una ruta /api/* inexistente (p. ej.
            # un endpoint retirado) caía en 405 por el catch-all GET
            # en vez del 404 que promete el docstring.
            return jsonify({"error": "No encontrado",
                            "codigo": "NO_ENCONTRADO"}), 404
        # La shell no se guarda en caché: tras cada publicación el
        # móvil debe recibir la versión nueva, no la vieja guardada
        # (el icono del autobús se veía mal por una versión antigua
        # en caché, 2026-12-10).
        if primer in {"mapa", "parada", "bus"}:
            vista = "mapa"
        elif primer in {"linea", "planificar", "favoritos", "buzon",
                        "localidad", "paradas", "en-vivo", "datos",
                        "mas"}:
            vista = "otra"
        else:
            vista = "inicio"
        return _servir_shell(vista)

    return app


# Instancia perezosa para tests y `import app as mapa`:
# `from app import app` sigue funcionando, pero importar el paquete
# ya no crea la app Flask. Antes app.wsgi importaba create_app y
# eso disparaba un primer create_app() aquí y un segundo en wsgi:
# dos registros de blueprints, dos shell y doble arranque en cada
# reinicio del worker (y bot_worker, que solo usa funciones, pagaba
# crear la web entera). La instancia se crea una vez, al pedirla.
_instancia_app = None


def __getattr__(nombre):
    global _instancia_app
    if nombre == "app":
        if _instancia_app is None:
            _instancia_app = create_app()
        return _instancia_app
    raise AttributeError(
        "module %r has no attribute %r" % (__name__, nombre))
