"""Llamadas telefónicas: el cliente llama y Lula contesta por voz. Funciona con Telnyx (TeXML) o Twilio (TwiML).

Flujo: el proveedor recibe la llamada → POST /voz/<proveedor>/entrante → respondemos XML con un saludo y un
<Gather input="speech"> → el proveedor transcribe lo que dice el cliente → POST /voz/<proveedor>/turno con
SpeechResult → Lula responde (misma lógica y herramientas que el chat) → <Say> + nuevo <Gather>.

Configuración (.env):
  Telnyx  TELNYX_PUBLIC_KEY      llave pública (Base64) del portal, para validar la firma Ed25519 de cada petición
          TELNYX_VOZ             voz para <Say> (por defecto Polly.Mia-Neural, español de México)
          TELNYX_MOTOR_VOZ       motor de reconocimiento de voz de <Gather> (por defecto Google)
          En el portal: TeXML Application con "Send a TeXML Webhook to the URL" = {PUBLIC_BASE_URL}/voz/telnyx/entrante
          y "Voice Method" = POST.
  Twilio  TWILIO_AUTH_TOKEN      token de la cuenta (para validar la firma X-Twilio-Signature)
          TWILIO_VOZ             voz para <Say> (por defecto Polly.Mia-Neural)
          En la consola: el número apunta ("A call comes in") a {PUBLIC_BASE_URL}/voz/twilio/entrante (POST).
  Ambos   VOZ_NUMERO_HUMANO      número +52... al que se transfiere si hay que pasar con una persona
                                 (también se acepta TWILIO_NUMERO_HUMANO)
          PUBLIC_BASE_URL        URL pública del sitio
"""
import base64
import binascii
import hashlib
import hmac
import logging
import os
import time
from xml.sax.saxutils import escape

from flask import Blueprint, Response, current_app, request, url_for

import asistente
import db

log = logging.getLogger(__name__)
bp = Blueprint('voz_twilio', __name__, url_prefix='/voz/twilio')
bp_telnyx = Blueprint('voz_telnyx', __name__, url_prefix='/voz/telnyx')
BLUEPRINTS = ('voz_twilio', 'voz_telnyx')

SALUDO = 'Hola, gracias por llamar a Balula Express. Soy Lula. ¿En qué te puedo ayudar?'
MAX_SILENCIOS = 2
TOLERANCIA_FIRMA_TELNYX = 300  # segundos de diferencia aceptados en telnyx-timestamp


def _humano():
    return os.getenv('VOZ_NUMERO_HUMANO') or os.getenv('TWILIO_NUMERO_HUMANO', '')


def _voz(proveedor):
    return os.getenv('TELNYX_VOZ' if proveedor == 'telnyx' else 'TWILIO_VOZ') or 'Polly.Mia-Neural'


# ---------------------------------------------------------------- firmas

def firma_esperada(url, parametros, token):
    """Algoritmo de Twilio: HMAC-SHA1 de la URL + parámetros POST ordenados, en Base64."""
    datos = url + ''.join(f'{k}{parametros[k]}' for k in sorted(parametros))
    return base64.b64encode(hmac.new(token.encode(), datos.encode('utf-8'), hashlib.sha1).digest()).decode()


def _url_solicitada():
    base = current_app.config['PUBLIC_BASE_URL'] or request.url_root.rstrip('/')
    return base + request.full_path.rstrip('?')


def _twilio_valida():
    token = os.getenv('TWILIO_AUTH_TOKEN', '')
    if not token:
        return False
    firma = request.headers.get('X-Twilio-Signature', '')
    esperada = firma_esperada(_url_solicitada(), request.form.to_dict(), token)
    return hmac.compare_digest(firma, esperada)


def telnyx_firma_valida(cuerpo, timestamp, firma_b64, llave_publica_b64, ahora=None):
    """Telnyx firma con Ed25519 el texto "<telnyx-timestamp>|<cuerpo crudo>" (cabecera telnyx-signature-ed25519)."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    try:
        if abs((ahora or time.time()) - int(timestamp)) > TOLERANCIA_FIRMA_TELNYX:
            return False
        llave = Ed25519PublicKey.from_public_bytes(base64.b64decode(llave_publica_b64))
        llave.verify(base64.b64decode(firma_b64), f'{timestamp}|'.encode() + cuerpo)
        return True
    except (InvalidSignature, ValueError, TypeError, binascii.Error):
        return False


def _telnyx_valida():
    llave = os.getenv('TELNYX_PUBLIC_KEY', '')
    if not llave:
        return False
    cuerpo = request.get_data(cache=True)  # antes de leer request.form, para conservar el cuerpo crudo
    return telnyx_firma_valida(cuerpo, request.headers.get('telnyx-timestamp', ''),
                               request.headers.get('telnyx-signature-ed25519', ''), llave)


def _peticion_valida(proveedor):
    return _telnyx_valida() if proveedor == 'telnyx' else _twilio_valida()


def configurado():
    """Qué proveedor de llamadas está listo (para /salud)."""
    return {'telnyx': bool(os.getenv('TELNYX_PUBLIC_KEY')), 'twilio': bool(os.getenv('TWILIO_AUTH_TOKEN'))}


# ---------------------------------------------------------------- XML

def _xml(*partes):
    return Response('<?xml version="1.0" encoding="UTF-8"?><Response>' + ''.join(partes) + '</Response>',
                    mimetype='text/xml')


def _decir(proveedor, texto):
    return f'<Say voice="{escape(_voz(proveedor))}" language="es-MX">{escape(texto)}</Say>'


def _url_absoluta(endpoint, **valores):
    base = current_app.config['PUBLIC_BASE_URL']
    return base + url_for(endpoint, **valores) if base else url_for(endpoint, _external=True, **valores)


def _escuchar(proveedor, silencios=0):
    if proveedor == 'twilio':
        accion = escape(url_for('voz_twilio.turno', silencios=silencios))
        return (f'<Gather input="speech" language="es-MX" speechTimeout="auto" actionOnEmptyResult="true" '
                f'method="POST" action="{accion}"/>')
    # Telnyx: URLs absolutas; si el cliente no dice nada, el <Redirect> lleva al mismo turno como silencio.
    motor = escape(os.getenv('TELNYX_MOTOR_VOZ') or 'Google')
    accion = escape(_url_absoluta('voz_telnyx.turno', silencios=silencios))
    sin_respuesta = escape(_url_absoluta('voz_telnyx.turno', silencios=silencios, vacio=1))
    return (f'<Gather input="speech" language="es-MX" transcriptionEngine="{motor}" speechTimeout="2" timeout="8" '
            f'action="{accion}"/><Redirect method="POST">{sin_respuesta}</Redirect>')


def _transferir(proveedor, mensaje):
    humano = _humano()
    if humano:
        return _xml(_decir(proveedor, mensaje + ' Te comunico con una persona del equipo, un momento por favor.'),
                    f'<Dial><Number>{escape(humano)}</Number></Dial>' if proveedor == 'telnyx'
                    else f'<Dial>{escape(humano)}</Dial>')
    contacto = current_app.config['CONTACTO']
    return _xml(_decir(proveedor, f"{mensaje} Una persona del equipo te contactará. También puedes llamar al "
                                  f"{contacto['telefono']}, {contacto['horario']}. Gracias por llamar."), '<Hangup/>')


# ---------------------------------------------------------------- conversación

def _conversacion(proveedor, call_sid):
    """Una conversación por llamada. Twilio: CallSid = 'CA' + 32 caracteres. Telnyx: 'v2:...' (largo)."""
    if proveedor == 'telnyx':
        cid = 'tx' + hashlib.sha256(call_sid.encode()).hexdigest()[:30]
    else:
        cid = 'tw' + ''.join(ch for ch in call_sid if ch.isalnum())[2:32]
    if not db.obtener_conversacion(cid):
        db.crear_conversacion(cid, 'telefono')
    return cid


def _entrante(proveedor):
    if not _peticion_valida(proveedor):
        return Response('Firma inválida', status=403)
    _conversacion(proveedor, request.form.get('CallSid', ''))
    return _xml(_decir(proveedor, SALUDO), _escuchar(proveedor))


def _turno(proveedor):
    if not _peticion_valida(proveedor):
        return Response('Firma inválida', status=403)
    cid = _conversacion(proveedor, request.form.get('CallSid', ''))
    dicho = (request.form.get('SpeechResult') or '').strip()
    silencios = request.args.get('silencios', 0, type=int)
    if not dicho:
        if silencios >= MAX_SILENCIOS:
            return _xml(_decir(proveedor, 'No te escucho bien. Puedes volver a llamar cuando gustes. ¡Hasta luego!'),
                        '<Hangup/>')
        return _xml(_decir(proveedor, 'Perdón, no te escuché. ¿Me lo repites?'), _escuchar(proveedor, silencios + 1))
    try:
        r = asistente.responder(cid, dicho[:1000])
    except asistente.AsistenteNoConfigurado:
        return _transferir(proveedor, 'En este momento no puedo atenderte.')
    if r['escalado']:
        return _transferir(proveedor, r['texto'])
    return _xml(_decir(proveedor, r['texto']), _escuchar(proveedor))


@bp.route('/entrante', methods=['POST'])
def entrante():
    return _entrante('twilio')


@bp.route('/turno', methods=['POST'])
def turno():
    return _turno('twilio')


@bp_telnyx.route('/entrante', methods=['POST'], endpoint='entrante')
def entrante_telnyx():
    return _entrante('telnyx')


@bp_telnyx.route('/turno', methods=['POST'], endpoint='turno')
def turno_telnyx():
    return _turno('telnyx')
