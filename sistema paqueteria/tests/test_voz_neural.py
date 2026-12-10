"""Voz natural de Lula (Google Text-to-Speech), sin salir a internet."""
import pytest

import voz_neural
from test_asistente import respuesta, texto
from test_voz import claude  # noqa: F401  (fixture)


class _Resp:
    def __init__(self, status, datos=None):
        self.status_code, self._datos, self.text = status, datos or {}, str(datos)

    def json(self):
        return self._datos


@pytest.fixture
def google(monkeypatch):
    pedidos = []

    def falso_post(url, headers=None, json=None, timeout=None):
        pedidos.append({'url': url, 'headers': headers, 'json': json})
        return _Resp(200, {'audioContent': 'QVVESU8='})
    monkeypatch.setenv('GOOGLE_TTS_API_KEY', 'llave-prueba')
    monkeypatch.setattr(voz_neural.requests, 'post', falso_post)
    voz_neural._frase_fija.cache_clear()
    return pedidos


def test_texto_para_hablar_limpia_y_deletrea():
    t = voz_neural.texto_para_hablar('Tu guía **BLL-1A2B3C4D** va bien: https://x.com/a y /evidencia/abcdefghijkl')
    assert 'B L L, 1 A 2 B, 3 C 4 D' in t and '**' not in t and 'https' not in t and 'el enlace' in t


def test_sin_llave_no_genera_audio(monkeypatch):
    monkeypatch.setenv('GOOGLE_TTS_API_KEY', '')
    assert voz_neural.sintetizar('hola') is None


def test_pide_mp3_con_la_voz_configurada(google):
    assert voz_neural.sintetizar('Hola **amigo**') == 'QVVESU8='
    p = google[0]
    assert p['headers'] == {'X-Goog-Api-Key': 'llave-prueba'}
    assert p['json']['voice'] == {'languageCode': 'es-US', 'name': 'es-US-Chirp3-HD-Aoede'}
    assert p['json']['audioConfig']['audioEncoding'] == 'MP3' and p['json']['input']['text'] == 'Hola amigo'


def test_si_la_voz_no_existe_usa_una_del_idioma(google, monkeypatch):
    respuestas = [_Resp(400, {'error': 'voice not found'}), _Resp(200, {'audioContent': 'T0s='})]
    monkeypatch.setattr(voz_neural.requests, 'post', lambda *a, **k: (google.append(k), respuestas.pop(0))[1])
    assert voz_neural.sintetizar('hola') == 'T0s='
    assert 'name' not in google[-1]['json']['voice']


def test_falla_de_google_regresa_none(google, monkeypatch):
    monkeypatch.setattr(voz_neural.requests, 'post', lambda *a, **k: _Resp(403, {'error': 'denied'}))
    assert voz_neural.sintetizar('hola') is None


def test_mensaje_por_voz_trae_audio_y_por_texto_no(client, csrf, claude, google):  # noqa: F811
    claude(respuesta(texto('Claro, dime tu guía.')), respuesta(texto('Perfecto.')))
    d = client.post('/api/asistente/mensaje', json={'texto': 'hola', 'canal': 'voz'}, headers={'X-CSRF-Token': csrf}).get_json()
    assert d['ok'] and d['audio'] == 'QVVESU8='
    d = client.post('/api/asistente/mensaje', json={'texto': 'hola', 'canal': 'web'}, headers={'X-CSRF-Token': csrf}).get_json()
    assert d['audio'] is None and len(google) == 1


def test_saludo_se_genera_una_sola_vez(client, google):
    a = client.get('/api/asistente/voz/saludo').get_json()
    b = client.get('/api/asistente/voz/saludo').get_json()
    assert a['audio'] == b['audio'] == 'QVVESU8=' and 'Lula' in a['texto'] and len(google) == 1


def test_horario_y_salud(client, google):
    assert 'Todos los días de 9:00 a 19:00' in client.get('/').get_data(as_text=True)
    assert client.get('/salud').get_json()['voz_natural'] is True


def test_voz_especifica_usa_su_idioma_y_no_cambia_de_voz(google, monkeypatch):
    assert voz_neural.sintetizar('hola', voz='es-MX-Chirp3-HD-Leda') == 'QVVESU8='
    assert google[0]['json']['voice'] == {'languageCode': 'es-MX', 'name': 'es-MX-Chirp3-HD-Leda'}
    monkeypatch.setattr(voz_neural.requests, 'post', lambda *a, **k: _Resp(400, {'error': 'no existe'}))
    assert voz_neural.sintetizar('hola', voz='es-MX-NoExiste') is None


def test_comando_probar_voz_genera_todas(app, google, monkeypatch, tmp_path):
    monkeypatch.setattr(voz_neural, 'voces_disponibles', lambda idioma: [
        {'name': 'es-US-Chirp3-HD-Aoede'}, {'name': 'es-MX-Neural2-A'}, {'name': 'es-US-Standard-A'}])
    monkeypatch.setattr(app, 'instance_path', str(tmp_path))
    salida = app.test_cli_runner().invoke(args=['probar-voz', '--todas']).output
    assert '✓ es-US-Chirp3-HD-Aoede.mp3' in salida and '✓ es-MX-Neural2-A.mp3' in salida
    assert 'es-US-Standard-A' not in salida  # las voces "Standard" (robóticas) no se listan ni se generan
    assert sorted(p.name for p in (tmp_path / 'voces').iterdir()) == ['es-MX-Neural2-A.mp3', 'es-US-Chirp3-HD-Aoede.mp3']
