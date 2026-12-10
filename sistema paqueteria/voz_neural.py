"""Voz natural para Lula en el sitio, con Google Cloud Text-to-Speech.

Solo se convierte a audio lo que Lula responde (nunca texto arbitrario del visitante), así el endpoint no
sirve como "texto a voz gratis" para terceros. Si no hay llave o Google falla, el navegador usa su propia voz.

Configuración (.env):
  GOOGLE_TTS_API_KEY   llave de Google Cloud con la API "Cloud Text-to-Speech" habilitada. Debe ser una llave
                       distinta a la de Maps: la de Maps está restringida al dominio y el servidor no la puede usar.
  GOOGLE_TTS_VOZ       nombre de la voz (por defecto es-US-Chirp3-HD-Aoede). Lista: flask --app app probar-voz
  GOOGLE_TTS_IDIOMA    idioma de la voz (por defecto es-US)
  GOOGLE_TTS_VELOCIDAD velocidad (0.25 a 2.0; por defecto 1.05)
"""
import base64
import functools
import logging
import os
import re

import requests

log = logging.getLogger(__name__)
URL_SINTESIS = 'https://texttospeech.googleapis.com/v1/text:synthesize'
URL_VOCES = 'https://texttospeech.googleapis.com/v1/voices'
MAX_CARACTERES = 1500


def _config():
    return {'llave': os.getenv('GOOGLE_TTS_API_KEY', ''),
            'voz': os.getenv('GOOGLE_TTS_VOZ') or 'es-US-Chirp3-HD-Aoede',
            'idioma': os.getenv('GOOGLE_TTS_IDIOMA') or 'es-US',
            'velocidad': float(os.getenv('GOOGLE_TTS_VELOCIDAD') or '1.05')}


def texto_para_hablar(t):
    """Lo que se ve bien en el chat pero suena mal en voz: negritas, enlaces y guías (se deletrean)."""
    t = t.replace('**', '')
    t = re.sub(r'/evidencia/[A-Za-z0-9_-]+', 'el enlace que te dejé en el chat', t)
    t = re.sub(r'https?://\S+', 'el enlace del chat', t)
    t = re.sub(r'\bBLL-([0-9A-F]{4})([0-9A-F]{4})\b',
               lambda m: 'B L L, ' + ' '.join(m.group(1)) + ', ' + ' '.join(m.group(2)), t)
    return re.sub(r'[•·#>_`*]', ' ', t)


def activa():
    return bool(_config()['llave'])


def _pedir(c, texto, con_nombre):
    voz = {'languageCode': c['idioma']}
    if con_nombre:
        voz['name'] = c['voz']
    return requests.post(URL_SINTESIS, headers={'X-Goog-Api-Key': c['llave']}, timeout=10, json={
        'input': {'text': texto[:MAX_CARACTERES]},
        'voice': voz,
        'audioConfig': {'audioEncoding': 'MP3', 'speakingRate': c['velocidad']},
    })


def sintetizar(texto, voz=None):
    """Devuelve el audio MP3 en Base64, o None si no se pudo (el navegador habla con su voz).

    voz: nombre de una voz en particular (para comparar voces); su idioma sale del nombre (es-MX-...).
    """
    c = _config()
    if voz:
        c = dict(c, voz=voz, idioma='-'.join(voz.split('-')[:2]))
    texto = texto_para_hablar(texto or '').strip()
    if not c['llave'] or not texto:
        return None
    try:
        r = _pedir(c, texto, con_nombre=True)
        if r.status_code == 400 and not voz:  # voz inexistente: que Google elija una del mismo idioma
            log.warning('Google TTS rechazó la voz %s: %s', c['voz'], r.text[:200])
            r = _pedir(c, texto, con_nombre=False)
        if r.status_code != 200:
            log.error('Google TTS respondió %s: %s', r.status_code, r.text[:300])
            return None
        return r.json().get('audioContent')
    except (requests.RequestException, ValueError) as e:
        log.error('No se pudo generar la voz: %s', e)
        return None


@functools.lru_cache(maxsize=32)
def _frase_fija(texto, _clave_config):
    return sintetizar(texto)


def frase_fija(texto):
    """Frases que siempre son iguales (saludo): se generan una vez y se reutilizan."""
    c = _config()
    audio = _frase_fija(texto, (c['llave'][-6:], c['voz'], c['idioma'], c['velocidad']))
    if audio is None:
        _frase_fija.cache_clear()  # no guardar fallas
    return audio


def voces_disponibles(idioma):
    c = _config()
    r = requests.get(URL_VOCES, params={'languageCode': idioma}, headers={'X-Goog-Api-Key': c['llave']}, timeout=10)
    r.raise_for_status()
    return r.json().get('voices', [])


def a_bytes(audio_b64):
    return base64.b64decode(audio_b64)
