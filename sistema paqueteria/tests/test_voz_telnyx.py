"""Llamadas por Telnyx (TeXML), simuladas: firma Ed25519 generada aquí, sin red ni cuenta real."""
import base64
import time
from urllib.parse import urlencode

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

import asistente
import voz_twilio
from models import Conversacion, sa
from test_asistente import herramienta, respuesta, texto
from test_voz import claude  # noqa: F401  (fixture)

URL_BASE = 'https://balula.example.com'
CALL = 'v2:DPNqxVjTNtQYaKdcKbU0QgRFrQ3YzuAQrVYC4Ggcuq7zTpDkUB7A4w'
PRIVADA = Ed25519PrivateKey.generate()
PUBLICA_B64 = base64.b64encode(PRIVADA.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()


@pytest.fixture
def telnyx(app, monkeypatch):
    monkeypatch.setenv('TELNYX_PUBLIC_KEY', PUBLICA_B64)
    monkeypatch.setenv('VOZ_NUMERO_HUMANO', '+525500000000')
    app.config['PUBLIC_BASE_URL'] = URL_BASE
    yield
    app.config['PUBLIC_BASE_URL'] = ''


def firmar(cuerpo, ts=None, llave=PRIVADA):
    ts = str(int(ts or time.time()))
    return {'telnyx-timestamp': ts,
            'telnyx-signature-ed25519': base64.b64encode(llave.sign(f'{ts}|'.encode() + cuerpo)).decode()}


def llamar(client, ruta, datos, cabeceras=None):
    cuerpo = urlencode({'CallSid': CALL, 'From': '+525511112222', 'To': '+525599990000'} | datos).encode()
    return client.post(ruta, data=cuerpo, content_type='application/x-www-form-urlencoded',
                       headers=cabeceras if cabeceras is not None else firmar(cuerpo))


def test_firma_valida_e_invalida():
    cuerpo, ahora = b'CallSid=abc', time.time()
    h = firmar(cuerpo, ahora)
    ok = voz_twilio.telnyx_firma_valida
    assert ok(cuerpo, h['telnyx-timestamp'], h['telnyx-signature-ed25519'], PUBLICA_B64)
    assert not ok(b'CallSid=otro', h['telnyx-timestamp'], h['telnyx-signature-ed25519'], PUBLICA_B64)  # cuerpo alterado
    otra = firmar(cuerpo, ahora, Ed25519PrivateKey.generate())
    assert not ok(cuerpo, otra['telnyx-timestamp'], otra['telnyx-signature-ed25519'], PUBLICA_B64)  # otra llave
    vieja = firmar(cuerpo, ahora - 3600)
    assert not ok(cuerpo, vieja['telnyx-timestamp'], vieja['telnyx-signature-ed25519'], PUBLICA_B64)  # repetida/antigua
    assert not ok(cuerpo, 'x', 'no-es-base64', PUBLICA_B64)


def test_rechaza_sin_firma_o_sin_llave(client, telnyx, monkeypatch):
    assert llamar(client, '/voz/telnyx/entrante', {}, cabeceras={}).status_code == 403
    monkeypatch.delenv('TELNYX_PUBLIC_KEY')
    assert llamar(client, '/voz/telnyx/entrante', {}).status_code == 403


def test_entrante_saluda_y_escucha_con_urls_absolutas(client, telnyx, app):
    r = llamar(client, '/voz/telnyx/entrante', {})
    xml = r.get_data(as_text=True)
    assert r.status_code == 200 and r.mimetype == 'text/xml' and 'Soy Lula' in xml
    assert '<Gather input="speech" language="es-MX" transcriptionEngine="Google"' in xml
    assert f'action="{URL_BASE}/voz/telnyx/turno?silencios=0"' in xml
    assert f'<Redirect method="POST">{URL_BASE}/voz/telnyx/turno?silencios=0&amp;vacio=1</Redirect>' in xml
    with app.app_context():
        assert sa.session.query(Conversacion).filter(Conversacion.id.like('tx%')).one().canal == 'telefono'


def test_turno_responde_y_misma_conversacion(client, telnyx, claude, app):  # noqa: F811
    falso = claude(respuesta(texto('Claro, dime tu guía.')), respuesta(texto('Va en camino.')))
    llamar(client, '/voz/telnyx/entrante', {})
    xml = llamar(client, '/voz/telnyx/turno', {'SpeechResult': 'quiero rastrear', 'Confidence': '0.9'}).get_data(as_text=True)
    assert 'dime tu guía' in xml and '<Gather' in xml
    llamar(client, '/voz/telnyx/turno', {'SpeechResult': 'BLL-12345678'})
    assert len(falso.llamadas[1]['messages']) == 3  # recuerda el turno anterior de la misma llamada
    with app.app_context():
        assert sa.session.query(Conversacion).filter(Conversacion.id.like('tx%')).count() == 1


def test_silencio_por_redirect_reintenta_y_luego_cuelga(client, telnyx):
    xml = llamar(client, '/voz/telnyx/turno?silencios=0&vacio=1', {}).get_data(as_text=True)
    assert 'no te escuché' in xml and 'silencios=1' in xml
    xml = llamar(client, '/voz/telnyx/turno?silencios=2&vacio=1', {}).get_data(as_text=True)
    assert '<Hangup/>' in xml


def test_escalamiento_transfiere_con_number(client, telnyx, claude):  # noqa: F811
    claude(respuesta(herramienta('transferir_a_humano', {'motivo': 'cliente_pide_humano', 'resumen': 'Pide persona',
                                                         'telefono_contacto': '5511112222'})),
           respuesta(texto('Entiendo.')))
    xml = llamar(client, '/voz/telnyx/turno', {'SpeechResult': 'quiero hablar con una persona'}).get_data(as_text=True)
    assert '<Dial><Number>+525500000000</Number></Dial>' in xml


def test_sin_claude_transfiere(client, telnyx, monkeypatch):
    monkeypatch.setenv('ANTHROPIC_API_KEY', '')
    asistente.asignar_cliente(None)
    xml = llamar(client, '/voz/telnyx/turno', {'SpeechResult': 'hola'}).get_data(as_text=True)
    assert 'no puedo atenderte' in xml and '<Number>' in xml


def test_salud_reporta_telnyx(client, telnyx):
    assert client.get('/salud').get_json()['telnyx'] is True
