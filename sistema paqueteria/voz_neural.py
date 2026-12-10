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
import secrets
import threading
import time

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


# ---------------------------------------------------------------- frases de una respuesta en vivo
# El servidor registra cada frase que dice Lula y le da al navegador un enlace de un solo uso para su
# audio. Así el audio de la primera frase se genera mientras Lula todavía escribe la segunda, y nadie
# puede usar el sitio para convertir a voz un texto propio.
_frases = {}
_candado = threading.Lock()
VIDA_FRASE_SEG = 600
MAX_FRASES = 3000


def registrar_frase(texto, audio_b64=None):
    """Guarda una frase de Lula y devuelve su token (o None si no hay voz natural).

    audio_b64: audio ya generado (frases fijas en caché), para que suene al instante."""
    if not activa() or not (texto or '').strip():
        return None
    token = secrets.token_urlsafe(16)
    ahora = time.time()
    with _candado:
        if len(_frases) >= MAX_FRASES:
            for t in [t for t, f in _frases.items() if ahora - f['creada'] > VIDA_FRASE_SEG] or list(_frases)[:500]:
                _frases.pop(t, None)
        _frases[token] = {'texto': texto, 'creada': ahora, 'audio': a_bytes(audio_b64) if audio_b64 else None}
    return token


def audio_de_frase(token):
    """MP3 de una frase registrada (se genera la primera vez que se pide). None si no existe o falló."""
    with _candado:
        frase = _frases.get(token)
    if not frase or time.time() - frase['creada'] > VIDA_FRASE_SEG:
        return None
    if frase['audio'] is None:
        b64 = sintetizar(frase['texto'])
        if not b64:
            return None
        frase['audio'] = a_bytes(b64)
    return frase['audio']


RE_FIN_FRASE = re.compile(r'[.!?…:](?=\s)|\n')
RE_PAUSA = re.compile(r'[.!?…:,;](?=\s)|\n')


def separar_frases(buffer, final=False, primera=False):
    """Corta el texto que va llegando en frases completas. Devuelve (frases, lo que sobra).

    primera: también corta en coma, para que la primera frase suene lo antes posible."""
    frases = []
    while True:
        m = (RE_PAUSA if primera and not frases else RE_FIN_FRASE).search(buffer)
        if not m:
            break
        corte = m.end()
        if len(buffer[:corte].strip()) < 12 and not final:  # "Va." sola se junta con lo que sigue
            siguiente = RE_FIN_FRASE.search(buffer, corte)
            if not siguiente:
                break
            corte = siguiente.end()
        frases.append(buffer[:corte].strip())
        buffer = buffer[corte:]
    if final and buffer.strip():
        frases.append(buffer.strip())
        buffer = ''
    return [f for f in frases if f], buffer


def voces_disponibles(idioma):
    c = _config()
    r = requests.get(URL_VOCES, params={'languageCode': idioma}, headers={'X-Goog-Api-Key': c['llave']}, timeout=10)
    r.raise_for_status()
    return r.json().get('voices', [])


def a_bytes(audio_b64):
    return base64.b64decode(audio_b64)
