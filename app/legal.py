"""Privacidad y condiciones de araMobi/Mapa TPA (2026-12-28).

Página simple, sin rediseñar la web congelada. Mismo texto que la
pantalla «Privacidad y condiciones» de la app. Huecos [COMPLETAR]
pendientes del correo de contacto de Daniel.
"""
from flask import Blueprint, Response
import html as _html

bp_legal = Blueprint("legal", __name__)

_TEXTO = '# araMobi y Mapa TPA — Privacidad y condiciones\n\nÚltima actualización: 28 de diciembre de 2026.\n\nEstos textos explican, en lenguaje claro, cómo trata araMobi tus datos y qué puedes esperar de la aplicación. No sustituyen una revisión legal formal; si la aplicación crece, esa revisión sería el siguiente paso.\n\n## Política de privacidad\n\n### Quién es responsable\n\naraMobi y Mapa TPA son un proyecto independiente, no oficial, de Daniel Garrido Arnaiz. Para ejercer tus derechos o preguntar por esta política, escribe a: [COMPLETAR: correo de contacto].\n\n### Qué datos se tratan\n\n- Posición GPS, solo si tú decides compartirla pulsando «Voy en este autobús» y aceptando el aviso. Se envía la posición de tu móvil durante ese viaje para que otros usuarios vean dónde va el autobús en En vivo.\n- No necesitas cuenta para usar la aplicación ni para compartir posición. Solo si escribes al buzón puedes indicar voluntariamente tu nombre y un correo para que te respondan.\n- La sesión de compartir usa un código temporal aleatorio que no lleva tu nombre y no se muestra a otros usuarios. Aun así, compartir posición no es anónimo en sentido absoluto: la posición en tiempo real, junto con la dirección IP de tu conexión y los registros técnicos del servidor, podría en principio relacionarse con tu móvil o contigo.\n- Si usas el buzón, se tratan el asunto y el texto que escribas, y tu nombre y correo solo si decides indicarlos; el mensaje se envía al correo de destino del proyecto a través de Resend o del proveedor SMTP configurado.\n- Favoritos, viajes guardados e historial de viajes se guardan solo en tu móvil. No se envían al servidor.\n- El servidor guarda registros técnicos mínimos para funcionar y detectar errores, como la hora de las peticiones, la dirección IP y fallos de la aplicación. La dirección IP también se usa para limitar abusos: cuotas del buzón de sugerencias y límite de sesiones de compartir posición. No se usan para publicidad ni para perfilarte.\n- Si usas el buzón de sugerencias, se crea una cookie técnica anti-spam (mapatpa_buzon_id) con un identificador aleatorio, duración de 30 días, HttpOnly y SameSite=Lax, solo para aplicar las cuotas de envío (máximo 2 por navegador y 5 por IP cada 24 horas). No es una cookie publicitaria ni de seguimiento.\n- No hay publicidad ni venta de datos a terceros.\n\n### Para qué y con qué base\n\nLa posición compartida sirve para enseñar en En vivo dónde va un autobús que no tiene GPS oficial, rotulado como «Posición compartida por un viajero» y con horas estimadas. La base legal es tu consentimiento: solo se comparte si lo aceptas, y puedes pararlo cuando quieras con «Ya me he bajado», en la aplicación o en la notificación. Parar no tiene ninguna consecuencia para ti. El mensaje del buzón se trata para atender tu sugerencia o queja. La cookie anti-spam, el uso de tu dirección IP para las cuotas y los registros técnicos se basan en el interés legítimo de mantener el servicio seguro y libre de spam; la cookie es técnica y necesaria para esa función.\n\n### Cuánto se guarda\n\nSolo se guarda la última posición de cada sesión de compartir. Desaparece del servidor al bajar, al llegar a destino o tras 180 segundos sin señal, también en el servidor. No se guarda tu recorrido ni un historial de dónde has estado. Las marcas de hora del buzón se guardan en memoria solo para las cuotas de 24 horas; el mensaje queda en el correo de destino el tiempo necesario para atenderlo. Los recordatorios del reloj familiar guardan texto y fecha en Redis y el conjunto caduca a los 90 días del último guardado. Los registros técnicos se conservan el tiempo que los mantenga el proveedor de alojamiento según sus límites.\n\n### Quién ve tu posición\n\nMientras compartes, cualquier usuario que abra En vivo puede ver la posición del autobús, sin tu nombre. El servidor está alojado en Render, que actúa como proveedor técnico de alojamiento y genera registros técnicos de acceso y errores; el estado temporal (registro de pasos, sesiones de compartir y recordatorios) puede guardarse en Redis del mismo proveedor. Esos registros se conservan solo el tiempo necesario para operar y detectar errores. Los datos de trenes proceden de Renfe Operadora (CC BY 4.0) y el mapa de OpenStreetMap y sus colaboradores.\n\n### Tus derechos\n\nPuedes pedir acceso, rectificación, supresión, limitación, oposición y portabilidad de tus datos, y retirar tu consentimiento en cualquier momento, escribiendo a [COMPLETAR: correo de contacto]. Como compartir no usa cuenta, en la práctica tu posición se borra sola al terminar el viaje, al pulsar «Ya me he bajado» o a los 180 segundos sin señal; para localizar datos concretos puede hacer falta que aportes la fecha y hora aproximada. También puedes reclamar ante la Agencia Española de Protección de Datos.\n\n### Menores\n\nEn España, desde los 14 años puedes consentir por ti mismo el tratamiento de tus datos en servicios de internet. Si tienes menos de 14 años, compartir posición necesita el consentimiento de tu padre, madre o tutor. El texto del aviso de compartir está escrito para entenderse sin conocimientos legales.\n\n### Seguridad\n\nLa comunicación con el servidor va cifrada (HTTPS). La sesión de compartir usa un código temporal, la posición se valida contra el recorrido del autobús y caduca sola. Aun así, ningún sistema es perfecto: comparte solo si vas en ese autobús y para cuando te bajes.\n\n### Cambios\n\nSi esta política cambia, se actualizará esta página y la fecha de arriba. Los cambios importantes se avisarán en la aplicación.\n\n## Condiciones de uso y aviso legal\n\n### Proyecto independiente y no oficial\n\naraMobi y Mapa TPA son un proyecto independiente. No son la aplicación oficial del Gobierno de Aragón, de Renfe ni de ninguna empresa de autobuses. Los horarios y posiciones pueden contener errores o cambios sin aviso: comprueba siempre la información con la empresa o la administración antes de viajar.\n\n### Posición compartida por viajeros\n\nLa posición rotulada «Posición compartida por un viajero» viene del móvil de una persona que dice ir en ese autobús. Es estimada, no es el GPS oficial del autobús, y las horas que se calculan a partir de ella también son estimadas. Si el autobús ya tiene posición oficial, manda la oficial.\n\n### Uso correcto de compartir\n\nComparte tu posición solo si vas de verdad en ese autobús y en esa expedición. No compartas posiciones falsas, de otro vehículo ni de otra persona sin su permiso. Las posiciones que no encajen con el recorrido se rechazan o se retiran, y caducan solas a los pocos minutos sin señal.\n\n### Datos y atribución\n\nDatos de trenes: Renfe Operadora, CC BY 4.0. Mapa: © OpenStreetMap contributors. Horarios de autobús a partir de las concesiones oficiales del transporte público de Aragón.\n\n### Responsabilidad\n\nLa información se ofrece tal cual, sin garantía de que sea exacta o esté siempre disponible. En lo permitido por la ley, el responsable del proyecto no responde de pérdidas o daños derivados de usar esta información, como perder un autobús o un tren por un horario o una posición erróneos. Nada en estas condiciones limita los derechos que la ley te reconoce como consumidor.\n\n### Contacto\n\nPara avisos sobre errores, posiciones falsas o estos textos, escribe a: [COMPLETAR: correo de contacto].\n'


def _html_pagina():
    partes = []
    en_lista = False
    for linea in _TEXTO.splitlines():
        t = linea.strip()
        if t.startswith("- "):
            if not en_lista:
                partes.append("<ul>"); en_lista = True
            partes.append("<li>" + _html.escape(t[2:]) + "</li>")
            continue
        if en_lista:
            partes.append("</ul>"); en_lista = False
        if not t:
            continue
        if t.startswith("### "):
            partes.append("<h3>" + _html.escape(t[4:]) + "</h3>")
        elif t.startswith("## "):
            partes.append("<h2>" + _html.escape(t[3:]) + "</h2>")
        elif t.startswith("# "):
            partes.append("<h1>" + _html.escape(t[2:]) + "</h1>")
        else:
            partes.append("<p>" + _html.escape(t) + "</p>")
    if en_lista:
        partes.append("</ul>")
    cuerpo = "\n".join(partes)
    return ("<!DOCTYPE html><html lang=\"es\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<title>Privacidad y condiciones — Mapa TPA</title>"
            "<style>body{font-family:sans-serif;max-width:760px;margin:0 auto;"
            "padding:24px 20px 64px;line-height:1.55;color:#222629}"
            "h1{font-size:28px}h2{margin-top:36px}h3{margin-top:24px}"
            "a{color:#0050d8}</style></head><body>"
            + cuerpo +
            "<p><a href=\"/\">Volver a Mapa TPA</a></p>"
            "</body></html>")


@bp_legal.route("/privacidad-y-condiciones")
def privacidad_y_condiciones():
    return Response(_html_pagina(), mimetype="text/html",
                    headers={"Cache-Control": "no-cache"})
