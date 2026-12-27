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
from collections import deque
from datetime import datetime

from flask import Blueprint, Response, jsonify, request

from . import config

_CLAVE_REDIS = "mapa-tpa:gestion"
_FICHERO_RESPALDO = "/tmp/mapa-tpa-gestion.json"
_DEFECTO = {
    "mantenimiento_web": False,
    "mantenimiento_app": False,
    "mensaje": "Cerrado temporalmente por tareas de mantenimiento.",
    "vuelta": "",
    "aviso": "",
    "actualizado": None,
}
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
        estado["actualizado"] = datos.get("actualizado")
    return estado


def leer_estado():
    """Estado de gestión, con caché corta para no golpear Redis."""
    global _cache
    ahora = time.time()
    with _bloqueo:
        if _cache and ahora - _cache[0] < 3:
            return dict(_cache[1])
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
    with _bloqueo:
        _cache = (ahora, estado)
    return dict(estado)


def guardar_estado(cambios):
    """Aplica cambios, persiste en Redis y respaldo, devuelve estado."""
    global _cache
    estado = leer_estado()
    for clave in ("mantenimiento_web", "mantenimiento_app",
                  "mensaje", "vuelta", "aviso"):
        if clave in cambios:
            estado[clave] = cambios[clave]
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
    return {
        "mantenimiento_web": e["mantenimiento_web"],
        "mantenimiento_app": e["mantenimiento_app"],
        "mensaje": e["mensaje"],
        "vuelta": e["vuelta"],
        "aviso": e["aviso"],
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
<button class="gris" id="guardar-aviso">Guardar aviso</button>
<button class="gris" id="quitar-aviso">Quitar aviso</button>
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
$('guardar-aviso').onclick=()=>guardar({aviso:$('aviso').value},'Aviso guardado.');
$('quitar-aviso').onclick=()=>guardar({aviso:''},'Aviso quitado.');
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
    puesta; sin ella responden 404 como cualquier ruta desconocida.
    """
    bp = Blueprint("gestion", __name__)

    @bp.route("/api/v2/gestion/estado", methods=["GET"])
    def gestion_estado_publico():
        respuesta = jsonify(estado_publico())
        respuesta.headers["Cache-Control"] = "no-store"
        return respuesta

    @bp.route("/<ruta>/", methods=["GET"])
    @bp.route("/<ruta>", methods=["GET"])
    def gestion_pagina(ruta):
        if not ruta_secreta() or ruta != ruta_secreta():
            return jsonify({"error": "No encontrado",
                            "codigo": "NO_ENCONTRADO"}), 404
        return Response(_PAGINA, mimetype="text/html",
                        headers={"Cache-Control": "no-store"})

    @bp.route("/<ruta>/datos", methods=["GET"])
    def gestion_datos(ruta):
        if not ruta_secreta() or ruta != ruta_secreta():
            return jsonify({"error": "No encontrado",
                            "codigo": "NO_ENCONTRADO"}), 404
        respuesta = jsonify({"estado": leer_estado(),
                             "servidor": _estado_servidor()})
        respuesta.headers["Cache-Control"] = "no-store"
        return respuesta

    @bp.route("/<ruta>/guardar", methods=["POST"])
    def gestion_guardar(ruta):
        if not ruta_secreta() or ruta != ruta_secreta():
            return jsonify({"error": "No encontrado",
                            "codigo": "NO_ENCONTRADO"}), 404
        datos = request.get_json(silent=True) or {}
        respuesta = jsonify({"estado": guardar_estado(datos)})
        respuesta.headers["Cache-Control"] = "no-store"
        return respuesta

    return bp
