"""Panel privado de escaneos de Tarjeta prueba (2026-12-29).

Daniel quiere ver en el navegador los escaneos que él mismo hace
con la app Tarjeta prueba y poder abrir/cerrar el lector (o cerrar
la app) a distancia. Solo para él: el panel vive tras una ruta
secreta de entorno (TARJETA_PANEL_RUTA, nunca en el repo) y la app
envía cada escaneo directamente a su panel privado. Lo enviado es
lo mínimo para identificar líneas y móvil: modelo/nombre del
dispositivo, código anónimo, tipo de tarjeta y movimientos
(fecha, línea, código interno, parada, sentido e importe). Nunca
el identificador de la tarjeta ni el saldo.

El control remoto solo funciona con la app abierta: Android no permite
abrir a distancia una app cerrada, así que «abrir» rearma el
lector en la app abierta y «cerrar app» la cierra.
"""
from __future__ import annotations

import hmac
import json
import os
import re
import threading
import time
from collections import deque
from datetime import datetime, timezone

from flask import Blueprint, Response, jsonify, request

_CLAVE_ESCANEOS = "tarjeta-prueba:escaneos"
_CLAVE_CONTROL = "tarjeta-prueba:control"
_MAX_ESCANEOS = 200
_TTL_ESCANEOS = 30 * 24 * 3600
_bloqueo = threading.Lock()
_memoria_escaneos = deque(maxlen=_MAX_ESCANEOS)
_memoria_control = {}
_limites = {}  # (ip, accion) -> deque de epochs
# La app real genera movil-<8 hex>; cualquier otro id es de verificación
# y no debe quedar en el panel de Daniel.
_RE_DISPOSITIVO_REAL = re.compile(r"movil-[0-9a-f]{8}")
# Correspondencias verificadas código interno -> línea pública.
# La app 1.5 no se cambia: el panel resuelve también escaneos viejos.
_LINEAS_POR_CODIGO = {0: "T05", 150: "211", 156: "410B", 157: "213",
                      159: "T11", 160: "T12", 165: "312",
                      175: "612B", 176: "613", 188: "N51",
                      241: "501", 243: "603", 245: "N63", 253: "604F"}


def _resolver_lineas(escaneos):
    for escaneo in escaneos or []:
        for m in escaneo.get("movimientos") or []:
            linea = _LINEAS_POR_CODIGO.get(m.get("codigo"))
            if linea:
                m["linea"] = linea
    return escaneos


def _es_dispositivo_real(dispositivo):
    return bool(_RE_DISPOSITIVO_REAL.fullmatch(str(dispositivo or "")))


def ruta_secreta():
    ruta = (os.environ.get("TARJETA_PANEL_RUTA") or "").strip().strip("/")
    return ruta or None


def _clave_app_ok():
    esperada = os.environ.get("TARJETA_APP_CLAVE", "")
    dada = request.headers.get("X-Clave-Tarjeta", "")
    return bool(esperada) and hmac.compare_digest(dada, esperada)


def _cliente_redis():
    try:
        from .gtfsrt import registro as registro_rt
        return registro_rt._obtener_cliente_redis()
    except Exception:
        return None


def _limitado(accion, maximo, ventana_s):
    ahora = time.time()
    clave = (request.remote_addr or "?", accion)
    with _bloqueo:
        cola = _limites.setdefault(clave, deque())
        while cola and cola[0] < ahora - ventana_s:
            cola.popleft()
        if len(cola) >= maximo:
            return True
        cola.append(ahora)
    return False


def _texto(valor, maximo):
    return str(valor or "")[:maximo]


def _entero(valor, minimo, maximo):
    try:
        return max(minimo, min(maximo, int(valor)))
    except (TypeError, ValueError):
        return minimo


def _limpiar_escaneo(datos):
    if not isinstance(datos, dict):
        return None
    dispositivo = _texto(datos.get("dispositivo"), 24)
    if not _es_dispositivo_real(dispositivo):
        return None
    movimientos = []
    for m in (datos.get("movimientos") or [])[:6]:
        if not isinstance(m, dict):
            continue
        movimientos.append({
            "fecha": _texto(m.get("fecha"), 20),
            "linea": _texto(m.get("linea"), 40),
            "codigo": _entero(m.get("codigo"), 0, 255),
            "parada": _entero(m.get("parada"), 0, 65535),
            "sentido": _entero(m.get("sentido"), 0, 255),
            "importe": _texto(m.get("importe"), 16),
            "detalle": _texto(m.get("detalle"), 80),
        })
    return {
        "dispositivo": dispositivo,
        "modelo": _texto(datos.get("modelo"), 80),
        "tipo": _texto(datos.get("tipo"), 80),
        "movimientos": movimientos,
        "recibido": datetime.now(timezone.utc).isoformat(),
    }


def _guardar_escaneo(escaneo):
    cliente = _cliente_redis()
    if cliente is not None:
        try:
            cliente.lpush(_CLAVE_ESCANEOS, json.dumps(escaneo))
            cliente.ltrim(_CLAVE_ESCANEOS, 0, _MAX_ESCANEOS - 1)
            cliente.expire(_CLAVE_ESCANEOS, _TTL_ESCANEOS)
            return
        except Exception:
            pass
    with _bloqueo:
        _memoria_escaneos.appendleft(escaneo)


def _leer_escaneos():
    cliente = _cliente_redis()
    if cliente is not None:
        try:
            crudos = cliente.lrange(_CLAVE_ESCANEOS, 0, _MAX_ESCANEOS - 1)
            if crudos:
                escaneos = [json.loads(c) for c in crudos]
                limpios = [e for e in escaneos
                           if _es_dispositivo_real(e.get("dispositivo"))]
                if len(limpios) != len(escaneos):
                    cliente.delete(_CLAVE_ESCANEOS)
                    for e in reversed(limpios):
                        cliente.lpush(_CLAVE_ESCANEOS, json.dumps(e))
                    if limpios:
                        cliente.expire(_CLAVE_ESCANEOS, _TTL_ESCANEOS)
                return _resolver_lineas(limpios)
        except Exception:
            pass
    with _bloqueo:
        limpios = [e for e in _memoria_escaneos
                   if _es_dispositivo_real(e.get("dispositivo"))]
        _memoria_escaneos.clear()
        _memoria_escaneos.extend(limpios)
        return _resolver_lineas(list(_memoria_escaneos))


def _borrar_escaneos():
    cliente = _cliente_redis()
    if cliente is not None:
        try:
            cliente.delete(_CLAVE_ESCANEOS)
        except Exception:
            pass
    with _bloqueo:
        _memoria_escaneos.clear()


def _leer_control():
    cliente = _cliente_redis()
    if cliente is not None:
        try:
            crudo = cliente.get(_CLAVE_CONTROL)
            if crudo:
                datos = json.loads(crudo)
                if isinstance(datos, dict):
                    limpios = {k: v for k, v in datos.items()
                               if _es_dispositivo_real(k)}
                    if len(limpios) != len(datos):
                        cliente.set(_CLAVE_CONTROL, json.dumps(limpios),
                                    ex=_TTL_ESCANEOS)
                    return limpios
        except Exception:
            pass
    with _bloqueo:
        for k in [k for k in _memoria_control
                  if not _es_dispositivo_real(k)]:
            del _memoria_control[k]
        return json.loads(json.dumps(_memoria_control))


def _guardar_control(control):
    with _bloqueo:
        _memoria_control.clear()
        _memoria_control.update(control)
    cliente = _cliente_redis()
    if cliente is not None:
        try:
            cliente.set(_CLAVE_CONTROL, json.dumps(control),
                        ex=_TTL_ESCANEOS)
        except Exception:
            pass


def _dispositivo_control(control, dispositivo):
    return control.setdefault(dispositivo, {
        "lector_activo": True, "cerrar_id": 0, "visto": None,
        "modelo": ""})


_PAGINA = """<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Tarjeta prueba · Panel</title>
<style>
body{font-family:sans-serif;margin:0;background:#101418;color:#fff;padding:20px}
h1{font-size:28px}h2{font-size:20px;margin-top:28px}
.tarjeta{background:#1e262e;border-radius:14px;padding:16px;margin:12px 0}
button{background:#2e7d5b;color:#fff;border:0;border-radius:10px;
padding:10px 16px;font-size:16px;margin:4px 6px 4px 0;cursor:pointer}
button.cerrar{background:#a33}button.neutro{background:#3a4652}
.tabla{overflow-x:auto;-webkit-overflow-scrolling:touch}table{border-collapse:collapse;width:100%;min-width:520px}td,th{padding:6px 6px;white-space:nowrap;
text-align:left;border-bottom:1px solid #33404c;font-size:15px}
.codigo{color:#ffcd6e;font-weight:bold}.suave{color:#aeb9c4}
</style></head><body>
<h1>Tarjeta prueba · Panel</h1>
<p class="suave">Escaneos enviados directamente desde tu móvil.
El control solo actúa con la app abierta; una app cerrada no se
puede abrir a distancia.</p>
<h2>Móviles</h2><div id="moviles">Cargando…</div>
<h2>Escaneos</h2>
<button class="neutro" onclick="accion(null,'borrar_escaneos')">
Borrar escaneos</button>
<div id="escaneos">Cargando…</div>
<script>
const base = location.pathname.replace(/\\/$/, "");
async function accion(dispositivo, accion) {
  await fetch(base + "/control", {method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({dispositivo, accion})});
  cargar();
}
function esc(s){const d=document.createElement("div");
  d.textContent=s==null?"":String(s);return d.innerHTML;}
function fechaClara(v){if(!v)return "—";const f=new Date(v);
  if(isNaN(f))return String(v);
  const ahora=new Date(),seg=Math.max(0,Math.round((ahora-f)/1000));
  const hace=seg<60?"ahora mismo":seg<3600?"hace "+Math.floor(seg/60)+" min":
    seg<86400?"hace "+Math.floor(seg/3600)+" h":"hace "+Math.floor(seg/86400)+" días";
  const dia=f.toLocaleDateString("es-ES",{timeZone:"Europe/Madrid",weekday:"long",day:"numeric",month:"long"});
  const hora=f.toLocaleTimeString("es-ES",{timeZone:"Europe/Madrid",hour:"2-digit",minute:"2-digit"});
  return dia+" a las "+hora+" ("+hace+")";}
async function cargar() {
  const r = await fetch(base + "/datos");
  const d = await r.json();
  const moviles = Object.entries(d.control || {});
  document.getElementById("moviles").innerHTML = moviles.length ?
    moviles.map(([id, c]) => `<div class="tarjeta">
      <b>${esc(c.modelo || "Móvil sin modelo")}</b> · ${esc(id)} · lector ${c.lector_activo ? "abierto" : "cerrado"}
      · última vez visto: ${esc(fechaClara(c.visto))}<br>
      <button onclick="accion('${esc(id)}','abrir_lector')">Abrir lector</button>
      <button class="neutro" onclick="accion('${esc(id)}','cerrar_lector')">Cerrar lector</button>
      <button class="cerrar" onclick="accion('${esc(id)}','cerrar_app')">Cerrar app</button>
      </div>`).join("")
    : "<p class='suave'>Ningún móvil ha activado el control todavía.</p>";
  const escaneos = d.escaneos || [];
  document.getElementById("escaneos").innerHTML = escaneos.length ?
    escaneos.map(e => `<div class="tarjeta">
      <b>${esc(e.tipo)}</b> · ${esc(e.modelo || "Móvil sin modelo")}
      (${esc(e.dispositivo)}) ·
      recibido el ${esc(fechaClara(e.recibido))}<div class="tabla"><table>
      <tr><th>Fecha</th><th>Línea</th><th>Código</th><th>Parada</th>
      <th>Sentido</th><th>Importe</th></tr>
      ${(e.movimientos || []).map(m => `<tr><td>${esc(m.fecha)}</td>
        <td>${esc(m.linea || "no identificada")}</td>
        <td class="codigo">${esc(m.codigo)}</td><td>${esc(m.parada)}</td>
        <td>${esc(m.sentido)}</td><td>${esc(m.importe)}</td></tr>`).join("")}
      </table></div></div>`).join("")
    : "<p class='suave'>Todavía no hay escaneos.</p>";
}
cargar(); setInterval(cargar, 3000);
</script></body></html>"""


def crear_blueprint():
    bp = Blueprint("tarjeta_panel", __name__)

    @bp.route("/api/v2/tarjeta-prueba/escaneo", methods=["POST"])
    def recibir_escaneo():
        if not _clave_app_ok():
            return jsonify({"error": "no autorizado"}), 401
        if _limitado("escaneo", 30, 3600):
            return jsonify({"error": "demasiados escaneos"}), 429
        escaneo = _limpiar_escaneo(request.get_json(silent=True))
        if escaneo is None:
            return jsonify({"error": "escaneo no válido"}), 400
        _guardar_escaneo(escaneo)
        respuesta = jsonify({"ok": True})
        respuesta.headers["Cache-Control"] = "no-store"
        return respuesta

    @bp.route("/api/v2/tarjeta-prueba/control", methods=["GET"])
    def control_para_app():
        if not _clave_app_ok():
            return jsonify({"error": "no autorizado"}), 401
        if _limitado("control", 600, 3600):
            return jsonify({"error": "demasiadas consultas"}), 429
        dispositivo = _texto(request.args.get("dispositivo"), 24)
        if not _es_dispositivo_real(dispositivo):
            return jsonify({"error": "dispositivo no válido"}), 400
        control = _leer_control()
        estado = _dispositivo_control(control, dispositivo)
        modelo = _texto(request.args.get("modelo"), 80)
        if modelo:
            estado["modelo"] = modelo
        estado["visto"] = datetime.now(timezone.utc).isoformat()
        _guardar_control(control)
        respuesta = jsonify({
            "lector_activo": bool(estado.get("lector_activo", True)),
            "cerrar_id": int(estado.get("cerrar_id") or 0),
        })
        respuesta.headers["Cache-Control"] = "no-store"
        return respuesta

    secreta = ruta_secreta()
    if secreta:
        base = "/" + secreta.strip("/")

        @bp.route(base + "/", methods=["GET"])
        @bp.route(base, methods=["GET"])
        def panel_pagina():
            return Response(_PAGINA, mimetype="text/html",
                            headers={"Cache-Control": "no-store",
                                     "X-Robots-Tag": "noindex"})

        @bp.route(base + "/datos", methods=["GET"])
        def panel_datos():
            respuesta = jsonify({"escaneos": _leer_escaneos(),
                                 "control": _leer_control()})
            respuesta.headers["Cache-Control"] = "no-store"
            return respuesta

        @bp.route(base + "/control", methods=["POST"])
        def panel_control():
            datos = request.get_json(silent=True) or {}
            accion = _texto(datos.get("accion"), 30)
            if accion == "borrar_escaneos":
                _borrar_escaneos()
                return jsonify({"ok": True})
            dispositivo = _texto(datos.get("dispositivo"), 24)
            if not _es_dispositivo_real(dispositivo):
                return jsonify({"error": "dispositivo no válido"}), 400
            control = _leer_control()
            estado = _dispositivo_control(control, dispositivo)
            if accion == "abrir_lector":
                estado["lector_activo"] = True
            elif accion == "cerrar_lector":
                estado["lector_activo"] = False
            elif accion == "cerrar_app":
                estado["cerrar_id"] = int(estado.get("cerrar_id") or 0) + 1
            else:
                return jsonify({"error": "acción no válida"}), 400
            _guardar_control(control)
            respuesta = jsonify({"ok": True, "control": control})
            respuesta.headers["Cache-Control"] = "no-store"
            return respuesta

    return bp
