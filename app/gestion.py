"""Centro de gestión de Daniel (2026-12-28).

Página privada con ruta secreta (llega por la variable de entorno
CENTRO_GESTION_RUTA, nunca escrita en el repo) desde la que Daniel
puede cerrar la web y/o la app araMobi por mantenimiento, poner un
aviso sin cerrar y ver el estado del servidor. El estado vive en
Redis con clave propia y respaldo en memoria y fichero temporal,
para que el interruptor no se pierda si Redis cae o el proceso
reinicia. La ruta de gestión y la del reloj de la abuela nunca se
cierran.
"""
from __future__ import annotations

import html
import json
import logging
import os
import threading
import time
import uuid
from collections import deque
from datetime import datetime

from flask import Blueprint, Response, jsonify, request

from . import config

_CLAVE_REDIS = "mapa-tpa:gestion"
_FICHERO_RESPALDO = "/tmp/mapa-tpa-gestion.json"
# Ajustes remotos de la app (0.32.0): Daniel los cambia desde el
# centro de gestión y la app los descarga sin actualizar APK.
# Cada ajuste lleva rango seguro; fuera de rango se recorta.
_AJUSTES_DEFECTO = {
    "tema_navidad": True,
    "saludo_navidad": "Feliz Navidad",
    # Pequeños cambios sin APK (2027-01-02): textos y piezas de
    # Inicio, copos independientes del saludo y ritmo visual.
    "saludo_inicio": "",
    "subtitulo_inicio": "Todo el transporte de Aragón",
    "texto_buscador_inicio": "Busca dirección, lugar o parada",
    "mostrar_avisos_inicio": True,
    "mostrar_modos_inicio": True,
    "copos_activos": True,
    "copos_cantidad": 42,
    "copos_velocidad_pct": 100,
    "animaciones_activas": True,
    "refresco_pantallas_s": 30,
    "calendario_activo": True,
    "cache_vehiculos_s": 15,
    "cache_salidas_s": 45,
    "gestion_intervalo_s": 30,
}
_AJUSTES_RANGOS = {
    "copos_cantidad": (0, 100),
    "copos_velocidad_pct": (10, 200),
    "refresco_pantallas_s": (15, 300),
    "cache_vehiculos_s": (5, 120),
    "cache_salidas_s": (10, 600),
    "gestion_intervalo_s": (15, 300),
}
_AJUSTES_TEXTO = {
    "saludo_navidad": 60,
    "saludo_inicio": 60,
    "subtitulo_inicio": 90,
    "texto_buscador_inicio": 70,
}
_AJUSTES_BOOLEANOS = (
    "tema_navidad", "calendario_activo", "mostrar_avisos_inicio",
    "mostrar_modos_inicio", "copos_activos", "animaciones_activas",
)
_DEFECTO = {
    "mantenimiento_web": False,
    "mantenimiento_app": False,
    "mensaje": "Cerrado temporalmente por tareas de mantenimiento.",
    "vuelta": "",
    "aviso": "",
    # Banda remota efímera (2026-12-31): cada aviso lleva id propio
    # y caducidad; sale, se puede cerrar y se va solo. Nunca permanente.
    "aviso_id": "",
    "aviso_hasta": None,
    "ajustes": dict(_AJUSTES_DEFECTO),
    "actualizado": None,
}


def _limpiar_ajustes(datos):
    ajustes = dict(_AJUSTES_DEFECTO)
    if isinstance(datos, dict):
        for clave in _AJUSTES_BOOLEANOS:
            if clave in datos:
                ajustes[clave] = bool(datos[clave])
        for clave, maximo in _AJUSTES_TEXTO.items():
            if clave in datos:
                ajustes[clave] = str(datos[clave] or "")[:maximo]
        for clave, (minimo, maximo) in _AJUSTES_RANGOS.items():
            if clave in datos:
                try:
                    valor = int(datos[clave])
                except (TypeError, ValueError):
                    continue
                ajustes[clave] = max(minimo, min(maximo, valor))
    return ajustes
_bloqueo = threading.Lock()
_cache = None          # (epoch, estado)
_errores = deque(maxlen=20)


def ruta_secreta():
    """Ruta del centro de gestión, o None si no está configurada."""
    ruta = (os.environ.get("CENTRO_GESTION_RUTA") or "").strip().strip("/")
    return ruta or None


def _cliente_redis():
    try:
        from .gtfsrt import registro as registro_rt
        return registro_rt._obtener_cliente_redis()
    except Exception:
        return None


def _limpiar(datos):
    estado = dict(_DEFECTO)
    if isinstance(datos, dict):
        estado["mantenimiento_web"] = bool(datos.get("mantenimiento_web"))
        estado["mantenimiento_app"] = bool(datos.get("mantenimiento_app"))
        estado["mensaje"] = str(datos.get("mensaje") or _DEFECTO["mensaje"])[:300]
        estado["vuelta"] = str(datos.get("vuelta") or "")[:80]
        estado["aviso"] = str(datos.get("aviso") or "")[:300]
        estado["aviso_id"] = str(datos.get("aviso_id") or "")[:64]
        try:
            hasta = float(datos.get("aviso_hasta"))
            estado["aviso_hasta"] = hasta if hasta > 0 else None
        except (TypeError, ValueError):
            estado["aviso_hasta"] = None
        estado["ajustes"] = _limpiar_ajustes(datos.get("ajustes"))
        estado["actualizado"] = datos.get("actualizado")
    return estado


_refrescando_estado = False


def _leer_estado_de_fuente():
    estado = None
    cliente = _cliente_redis()
    if cliente is not None:
        try:
            crudo = cliente.get(_CLAVE_REDIS)
            if crudo:
                estado = _limpiar(json.loads(crudo))
        except Exception:
            estado = None
    if estado is None:
        try:
            with open(_FICHERO_RESPALDO, encoding="utf-8") as f:
                estado = _limpiar(json.load(f))
        except Exception:
            estado = dict(_DEFECTO)
    return estado


def leer_estado():
    """Estado de gestión, stale-while-revalidate.

    Fresco 3 s; obsoleto hasta 120 s se sirve al instante y se
    refresca en segundo plano (single-flight). Antes, cada ventana
    de 3 s una petición pagaba el GET a Redis (y si Redis tardaba,
    todas las que llegaran en esa ventana lo pagaban a la vez,
    porque el bloqueo solo protegía la comprobación). El
    interruptor no se retrasa: guardar_estado actualiza esta misma
    caché en el acto, en este proceso."""
    global _cache, _refrescando_estado
    ahora = time.time()
    with _bloqueo:
        if _cache and ahora - _cache[0] < 3:
            return dict(_cache[1])
        if _cache and ahora - _cache[0] < 120:
            if not _refrescando_estado:
                _refrescando_estado = True
                threading.Thread(
                    target=_refrescar_estado, daemon=True,
                    name="gestion-estado").start()
            return dict(_cache[1])
    estado = _leer_estado_de_fuente()
    with _bloqueo:
        _cache = (time.time(), estado)
    return dict(estado)


def _refrescar_estado():
    global _cache, _refrescando_estado
    try:
        estado = _leer_estado_de_fuente()
        with _bloqueo:
            _cache = (time.time(), estado)
    except Exception:
        pass
    finally:
        with _bloqueo:
            _refrescando_estado = False


AVISO_SEGUNDOS_DEFECTO = 60
AVISO_SEGUNDOS_MAX = 24 * 3600


def aviso_vigente(estado=None):
    """(texto, id, segundos_restantes) del aviso si aún no caducó.

    Sin caducidad guardada (aviso anterior a este cambio) se le da
    el plazo por defecto para que tampoco se quede permanente; la
    app además lo cierra por id y no lo resucita al sondear."""
    e = estado if estado is not None else leer_estado()
    texto = str(e.get("aviso") or "").strip()
    if not texto:
        return "", "", 0
    hasta = e.get("aviso_hasta")
    if hasta:
        restantes = int(hasta - time.time())
        if restantes <= 0:
            return "", "", 0
        return texto, str(e.get("aviso_id") or ""), restantes
    return texto, str(e.get("aviso_id") or ""), AVISO_SEGUNDOS_DEFECTO


def guardar_estado(cambios):
    """Aplica cambios, persiste en Redis y respaldo, devuelve estado."""
    global _cache
    estado = leer_estado()
    for clave in ("mantenimiento_web", "mantenimiento_app",
                  "mensaje", "vuelta", "aviso"):
        if clave in cambios:
            estado[clave] = cambios[clave]
    if "aviso" in cambios:
        # Cada aviso guardado es una notificación nueva: id nuevo
        # (aunque el texto se repita) y caducidad obligatoria.
        if str(cambios.get("aviso") or "").strip():
            try:
                segundos = int(cambios.get(
                    "aviso_segundos", AVISO_SEGUNDOS_DEFECTO))
            except (TypeError, ValueError):
                segundos = AVISO_SEGUNDOS_DEFECTO
            segundos = max(5, min(AVISO_SEGUNDOS_MAX, segundos))
            estado["aviso_id"] = uuid.uuid4().hex
            estado["aviso_hasta"] = time.time() + segundos
        else:
            estado["aviso_id"] = ""
            estado["aviso_hasta"] = None
    if isinstance(cambios.get("ajustes"), dict):
        fusion = dict(estado.get("ajustes") or {})
        fusion.update(cambios["ajustes"])
        estado["ajustes"] = fusion
    estado = _limpiar(estado)
    estado["actualizado"] = datetime.now(config.ZONA_HORARIA).isoformat()
    crudo = json.dumps(estado, ensure_ascii=False)
    cliente = _cliente_redis()
    if cliente is not None:
        try:
            cliente.set(_CLAVE_REDIS, crudo)
        except Exception:
            pass
    try:
        with open(_FICHERO_RESPALDO, "w", encoding="utf-8") as f:
            f.write(crudo)
    except Exception:
        pass
    with _bloqueo:
        _cache = (time.time(), estado)
    return dict(estado)


def estado_publico():
    """Lo que la app y la web pueden saber sin la ruta secreta."""
    e = leer_estado()
    texto, aviso_id, restantes = aviso_vigente(e)
    return {
        "mantenimiento_web": e["mantenimiento_web"],
        "mantenimiento_app": e["mantenimiento_app"],
        "mensaje": e["mensaje"],
        "vuelta": e["vuelta"],
        "aviso": texto,
        "aviso_id": aviso_id,
        "aviso_hasta": e.get("aviso_hasta") if texto else None,
        "aviso_segundos_restantes": restantes,
        "ajustes": e["ajustes"],
    }


class _ManejadorErrores(logging.Handler):
    def emit(self, record):
        try:
            _errores.appendleft({
                "hora": datetime.now(config.ZONA_HORARIA)
                        .strftime("%H:%M:%S"),
                "nivel": record.levelname,
                "texto": record.getMessage()[:300],
            })
        except Exception:
            pass


def instalar_captura_errores(app):
    manejador = _ManejadorErrores(level=logging.ERROR)
    app.logger.addHandler(manejador)
    logging.getLogger("werkzeug").addHandler(manejador)


def _estado_servidor():
    """Resumen para el centro de gestión; nunca lanza."""
    resumen = {}
    try:
        from .gtfsrt import registro as registro_rt
        r = registro_rt.estado_registrador()
        resumen["registro"] = {
            "activo": bool(r.get("activo")),
            "pasos_hoy": r.get("pasos_registrados", 0),
            "ultimo_tick": r.get("ultimo_tick"),
            "feed_ok": r.get("ultimo_tick_feed_ok"),
            "redis_ok": r.get("redis_ok"),
        }
    except Exception:
        resumen["registro"] = {"activo": False}
    try:
        from .gtfsrt import vehiculos as vehiculos_rt
        codigo, payload = vehiculos_rt.obtener_vehiculos()
        resumen["autobuses"] = {
            "feed_responde": codigo == 200,
            "en_vivo": len(payload) if isinstance(payload, list) else 0,
        }
    except Exception:
        resumen["autobuses"] = {"feed_responde": False, "en_vivo": 0}
    try:
        from . import cercanias
        trenes, estado_trenes, _msg = cercanias.vehiculos()
        resumen["trenes"] = {
            "feed_responde": bool((estado_trenes or {}).get("disponible")),
            "en_vivo": len(trenes or []),
        }
        resumen["gtfs_renfe"] = {
            "cercanias_hasta": cercanias.vigencia_cercanias().get("hasta"),
            "larga_distancia_hasta": cercanias.vigencia_ld().get("hasta"),
        }
    except Exception:
        resumen["trenes"] = {"feed_responde": False, "en_vivo": 0}
        resumen["gtfs_renfe"] = {}
    resumen["errores"] = list(_errores)
    return resumen


_PAGINA = """<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Centro de gestión · Mapa TPA</title>
<style>
body{font-family:sans-serif;margin:20px;background:#111;color:#fff;max-width:640px}
h1{font-size:26px}h2{font-size:20px;margin-top:28px}
button{font-size:18px;padding:14px;margin:6px 0;width:100%;border:0;border-radius:12px;cursor:pointer}
.rojo{background:#c8102e;color:#fff}.verde{background:#15803d;color:#fff}
.gris{background:#333;color:#fff}
input,textarea{font-size:18px;padding:12px;margin:6px 0;width:100%;box-sizing:border-box;border-radius:10px;border:1px solid #555;background:#1c1c1c;color:#fff}
label{display:block;margin-top:10px;color:#ccc}
.estado{background:#1c1c1c;border-radius:12px;padding:14px;line-height:1.7}
.si{color:#4ade80}.no{color:#f87171}
#mensaje-estado{color:#f6b500;min-height:24px}
</style></head><body>
<h1>Centro de gestión</h1>
<p id="mensaje-estado"></p>
<h2>Mantenimiento</h2>
<div class="estado" id="resumen-cierre">Cargando…</div>
<button class="rojo" id="cerrar-todo">Cerrar web y aplicación</button>
<button class="gris" id="cerrar-web">Cerrar solo la web</button>
<button class="gris" id="cerrar-app">Cerrar solo la aplicación</button>
<button class="verde" id="abrir-todo">Abrir todo</button>
<label>Mensaje que se muestra al cerrar
<textarea id="mensaje" rows="2"></textarea></label>
<label>Hora prevista de vuelta (opcional)
<input id="vuelta" placeholder="Ej.: hoy a las 18:00"></label>
<button class="gris" id="guardar-mensaje">Guardar mensaje</button>
<h2>Aviso sin cerrar</h2>
<label>Texto del aviso (vacío = sin aviso)
<input id="aviso" placeholder="Ej.: Hoy los tiempos en vivo pueden fallar"></label>
<label>Cuánto se queda (sale, se puede cerrar con ✕ y se va solo)
<select id="aviso-segundos" style="font-size:18px;padding:12px;margin:6px 0;width:100%;box-sizing:border-box;border-radius:10px;border:1px solid #555;background:#1c1c1c;color:#fff">
<option value="20">20 segundos</option>
<option value="60" selected>1 minuto</option>
<option value="300">5 minutos</option>
<option value="3600">1 hora</option>
<option value="86400">24 horas</option>
</select></label>
<button class="gris" id="guardar-aviso">Enviar aviso</button>
<button class="gris" id="quitar-aviso">Quitar aviso</button>
<h2>Ajustes de la aplicación (sin actualizar APK)</h2>
<div class="estado">
<label><input type="checkbox" id="aj-tema-navidad" style="width:auto"> Tema navideño (saludo extra en Inicio)</label>
<label>Saludo extra / navideño<input id="aj-saludo-navidad"></label>
<label>Saludo principal de Inicio (vacío = Buenos días/tardes/noches)<input id="aj-saludo-inicio"></label>
<label>Subtítulo de Inicio<input id="aj-subtitulo-inicio"></label>
<label>Texto del buscador de Inicio<input id="aj-texto-buscador-inicio"></label>
<label><input type="checkbox" id="aj-mostrar-avisos-inicio" style="width:auto"> Mostrar avisos en Inicio</label>
<label><input type="checkbox" id="aj-mostrar-modos-inicio" style="width:auto"> Mostrar banda de modos en Inicio</label>
<label><input type="checkbox" id="aj-copos-activos" style="width:auto"> Copos de nieve en Inicio</label>
<label>Cantidad de copos (0-100)<input id="aj-copos-cantidad" type="number" min="0" max="100"></label>
<label>Velocidad de copos % (10-200)<input id="aj-copos-velocidad" type="number" min="10" max="200"></label>
<label><input type="checkbox" id="aj-animaciones" style="width:auto"> Animaciones de la aplicación</label>
<label>Refrescar pantallas en vivo cada (segundos, 15-300)<input id="aj-refresco-pantallas" type="number" min="15" max="300"></label>
<label><input type="checkbox" id="aj-calendario" style="width:auto"> Calendario de festivos</label>
<label>Caché vehículos en vivo (segundos, 5-120)<input id="aj-cache-vehiculos" type="number" min="5" max="120"></label>
<label>Caché salidas de parada (segundos, 10-600)<input id="aj-cache-salidas" type="number" min="10" max="600"></label>
<label>Comprobar mantenimiento/aviso cada (segundos, 15-300)<input id="aj-gestion-intervalo" type="number" min="15" max="300"></label>
</div>
<button class="gris" id="guardar-ajustes">Guardar ajustes de la aplicación</button>
<h2>Estado del servidor</h2>
<div class="estado" id="servidor">Cargando…</div>
<button class="gris" id="refrescar">Actualizar estado</button>
<script>
const base=location.pathname.replace(/\\/$/,'');
const $=id=>document.getElementById(id);
let estado={};
function pintar(){
  const w=estado.mantenimiento_web,a=estado.mantenimiento_app;
  $('resumen-cierre').innerHTML=
    'Web: '+(w?'<b class="no">cerrada</b>':'<b class="si">abierta</b>')+'<br>'+
    'Aplicación: '+(a?'<b class="no">cerrada</b>':'<b class="si">abierta</b>');
  if(document.activeElement!==$('mensaje'))$('mensaje').value=estado.mensaje||'';
  if(document.activeElement!==$('vuelta'))$('vuelta').value=estado.vuelta||'';
  if(document.activeElement!==$('aviso'))$('aviso').value=estado.aviso||'';
  const aj=estado.ajustes||{};
  const poner=(id,v)=>{const el=$(id);if(el&&document.activeElement!==el)el.value=v??'';};
  const marcar=(id,v)=>{const el=$(id);if(el)el.checked=!!v;};
  marcar('aj-tema-navidad',aj.tema_navidad);
  poner('aj-saludo-navidad',aj.saludo_navidad);
  poner('aj-saludo-inicio',aj.saludo_inicio);
  poner('aj-subtitulo-inicio',aj.subtitulo_inicio);
  poner('aj-texto-buscador-inicio',aj.texto_buscador_inicio);
  marcar('aj-mostrar-avisos-inicio',aj.mostrar_avisos_inicio);
  marcar('aj-mostrar-modos-inicio',aj.mostrar_modos_inicio);
  marcar('aj-copos-activos',aj.copos_activos);
  poner('aj-copos-cantidad',aj.copos_cantidad);
  poner('aj-copos-velocidad',aj.copos_velocidad_pct);
  marcar('aj-animaciones',aj.animaciones_activas);
  poner('aj-refresco-pantallas',aj.refresco_pantallas_s);
  marcar('aj-calendario',aj.calendario_activo);
  poner('aj-cache-vehiculos',aj.cache_vehiculos_s);
  poner('aj-cache-salidas',aj.cache_salidas_s);
  poner('aj-gestion-intervalo',aj.gestion_intervalo_s);
}
async function pedir(ruta,metodo,cuerpo){
  const r=await fetch(base+ruta,{method:metodo||'GET',
    headers:{'Content-Type':'application/json'},
    body:cuerpo?JSON.stringify(cuerpo):undefined});
  if(!r.ok)throw new Error('Error '+r.status);
  return r.json();
}
async function cargar(){
  try{const d=await pedir('/datos');estado=d.estado;pintar();pintarServidor(d.servidor);}
  catch(e){$('mensaje-estado').textContent='No se pudo cargar: '+e.message;}
}
function pintarServidor(s){
  if(!s)return;
  const r=s.registro||{},b=s.autobuses||{},t=s.trenes||{},g=s.gtfs_renfe||{};
  let h='Registro de pasos: '+(r.activo?'<b class="si">guardando</b>':'<b class="no">parado</b>')
    +' · '+ (r.pasos_hoy??0) +' pasos hoy<br>'
    +'Feed de autobuses (GMV): '+(b.feed_responde?'<b class="si">responde</b>':'<b class="no">sin respuesta</b>')
    +' · '+(b.en_vivo??0)+' autobuses en vivo<br>'
    +'Feeds de trenes (Renfe): '+(t.feed_responde?'<b class="si">responden</b>':'<b class="no">sin respuesta</b>')
    +' · '+(t.en_vivo??0)+' trenes en vivo en Aragón<br>'
    +'Horarios Renfe: Cercanías hasta '+(g.cercanias_hasta||'—')
    +', larga distancia hasta '+(g.larga_distancia_hasta||'—');
  if(s.errores&&s.errores.length){
    h+='<br><br>Errores recientes:<br>'+s.errores.map(e=>e.hora+' · '+e.texto).join('<br>');
  }
  $('servidor').innerHTML=h;
}
async function guardar(cambios,texto){
  try{const d=await pedir('/guardar','POST',cambios);estado=d.estado;pintar();
    $('mensaje-estado').textContent=texto;}
  catch(e){$('mensaje-estado').textContent='No se pudo: '+e.message;}
}
$('cerrar-todo').onclick=()=>guardar({mantenimiento_web:true,mantenimiento_app:true,
  mensaje:$('mensaje').value,vuelta:$('vuelta').value},'Web y aplicación cerradas por mantenimiento.');
$('cerrar-web').onclick=()=>guardar({mantenimiento_web:true,
  mensaje:$('mensaje').value,vuelta:$('vuelta').value},'Web cerrada por mantenimiento.');
$('cerrar-app').onclick=()=>guardar({mantenimiento_app:true,
  mensaje:$('mensaje').value,vuelta:$('vuelta').value},'Aplicación cerrada por mantenimiento.');
$('abrir-todo').onclick=()=>guardar({mantenimiento_web:false,mantenimiento_app:false},'Todo abierto otra vez.');
$('guardar-mensaje').onclick=()=>guardar({mensaje:$('mensaje').value,vuelta:$('vuelta').value},'Mensaje guardado.');
$('guardar-aviso').onclick=()=>guardar({aviso:$('aviso').value,aviso_segundos:Number($('aviso-segundos').value)},'Aviso enviado: sale, se puede cerrar y se va solo.');
$('quitar-aviso').onclick=()=>guardar({aviso:''},'Aviso quitado.');
$('guardar-ajustes').onclick=()=>guardar({ajustes:{
  tema_navidad:$('aj-tema-navidad').checked,
  saludo_navidad:$('aj-saludo-navidad').value,
  saludo_inicio:$('aj-saludo-inicio').value,
  subtitulo_inicio:$('aj-subtitulo-inicio').value,
  texto_buscador_inicio:$('aj-texto-buscador-inicio').value,
  mostrar_avisos_inicio:$('aj-mostrar-avisos-inicio').checked,
  mostrar_modos_inicio:$('aj-mostrar-modos-inicio').checked,
  copos_activos:$('aj-copos-activos').checked,
  copos_cantidad:Number($('aj-copos-cantidad').value),
  copos_velocidad_pct:Number($('aj-copos-velocidad').value),
  animaciones_activas:$('aj-animaciones').checked,
  refresco_pantallas_s:Number($('aj-refresco-pantallas').value),
  calendario_activo:$('aj-calendario').checked,
  cache_vehiculos_s:Number($('aj-cache-vehiculos').value),
  cache_salidas_s:Number($('aj-cache-salidas').value),
  gestion_intervalo_s:Number($('aj-gestion-intervalo').value)}},
  'Ajustes guardados. La aplicación los coge al abrir o en unos minutos, sin actualizar APK.');
$('refrescar').onclick=cargar;
cargar();
</script></body></html>"""


def pagina_mantenimiento(estado):
    mensaje = html.escape(estado["mensaje"])
    vuelta = html.escape(estado["vuelta"])
    extra = ("<p>Volvemos " + vuelta + ".</p>") if vuelta else ""
    return Response(
        "<!doctype html><html lang=\"es\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, "
        "initial-scale=1\"><title>Mapa TPA · Mantenimiento</title>"
        "<style>body{font-family:sans-serif;margin:0;background:#111;"
        "color:#fff;display:flex;min-height:100vh;align-items:center;"
        "justify-content:center;text-align:center;padding:24px;"
        "box-sizing:border-box}h1{font-size:34px}p{font-size:20px;"
        "color:#ddd}</style></head><body><main>"
        "<h1>Mapa TPA</h1><p>" + mensaje + "</p>" + extra +
        "</main></body></html>",
        status=503, mimetype="text/html",
        headers={"Cache-Control": "no-store", "Retry-After": "300"})


def crear_blueprint():
    """Blueprint del centro de gestión y del estado público.

    Las rutas secretas solo existen si CENTRO_GESTION_RUTA está
    puesta y se registran como rutas literales. Antes eran
    ``/<ruta>`` y ese patrón interceptaba cualquier ruta SPA de un
    segmento (/paradas, /en-vivo, /planificar, /datos, /favoritos
    y /buzon devolvían un JSON 404 al recargar o abrir el enlace).
    """
    bp = Blueprint("gestion", __name__)

    @bp.route("/api/v2/gestion/estado", methods=["GET"])
    def gestion_estado_publico():
        respuesta = jsonify(estado_publico())
        respuesta.headers["Cache-Control"] = "no-store"
        return respuesta

    @bp.route("/api/v2/configuracion", methods=["GET"])
    def configuracion_publica():
        respuesta = jsonify({"ajustes": leer_estado()["ajustes"]})
        respuesta.headers["Cache-Control"] = "no-store"
        return respuesta

    secreta = ruta_secreta()
    if secreta:
        base = "/" + secreta.strip("/")

        @bp.route(base + "/", methods=["GET"])
        @bp.route(base, methods=["GET"])
        def gestion_pagina():
            return Response(_PAGINA, mimetype="text/html",
                            headers={"Cache-Control": "no-store"})

        @bp.route(base + "/datos", methods=["GET"])
        def gestion_datos():
            respuesta = jsonify({"estado": leer_estado(),
                                 "servidor": _estado_servidor()})
            respuesta.headers["Cache-Control"] = "no-store"
            return respuesta

        @bp.route(base + "/guardar", methods=["POST"])
        def gestion_guardar():
            datos = request.get_json(silent=True) or {}
            respuesta = jsonify({"estado": guardar_estado(datos)})
            respuesta.headers["Cache-Control"] = "no-store"
            return respuesta

    return bp
