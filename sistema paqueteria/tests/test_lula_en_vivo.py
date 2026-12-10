"""Lula en tiempo real: respuesta por partes, audio por frase y el cotizador de principio a fin (sin pagar)."""
import json

import pytest

import app as app_mod
import asistente
import voz_neural
from test_asistente import claude, herramienta, respuesta, texto  # noqa: F401  (fixtures)

ENVIO = {'origen': 'Av. Reforma 100, CDMX', 'destino': 'Av. Juárez 50, Guadalajara', 'peso_kg': 2,
         'largo_cm': 30, 'ancho_cm': 20, 'alto_cm': 15, 'tipo_envio': 'fast', 'empaque': 'shoes',
         'entrega': 'recolector', 'compensar_co2': True}


def persona(nombre, correo='ana@ejemplo.com', referencias=None):
    p = {'nombre': nombre, 'telefono': '55 1234 5678', 'correo': correo, 'calle': 'Calle 1', 'colonia': 'Centro',
         'ciudad': 'Guadalajara', 'estado': 'Jalisco', 'cp': '44100'}
    if referencias is not None:
        p['referencias'] = referencias
    return p


def en_vivo(client, csrf, texto_, contexto=None):
    r = client.post('/api/asistente/en-vivo', json={'texto': texto_, 'contexto': contexto},
                    headers={'X-CSRF-Token': csrf})
    if r.mimetype != 'text/event-stream':
        return r, []
    eventos = [json.loads(b[6:]) for b in r.get_data(as_text=True).split('\n\n') if b.startswith('data: ')]
    return r, eventos


@pytest.fixture
def distancia(monkeypatch):
    monkeypatch.setattr(asistente.geo, 'distancia_km', lambda *a, **k: (540.0, 'osm'))


def test_separar_frases():
    assert voz_neural.separar_frases('Va. Lo calculo ahora mismo. Te sale en') == (['Va. Lo calculo ahora mismo.'], ' Te sale en')
    assert voz_neural.separar_frases('Te sale en 250.50 pesos', final=True) == (['Te sale en 250.50 pesos'], '')
    # la primera frase también se corta en coma, para empezar a hablar antes
    assert voz_neural.separar_frases('Claro que sí, con gusto te ayudo. Dime', primera=True) == (
        ['Claro que sí,', 'con gusto te ayudo.'], ' Dime')


def test_respuesta_por_partes_con_frases_y_fin(client, csrf, claude, app):  # noqa: F811
    claude(respuesta(texto('¡Claro que sí! Con gusto te ayudo con tu envío. ¿De dónde a dónde va?')))
    r, eventos = en_vivo(client, csrf, 'quiero enviar un paquete')
    assert r.status_code == 200
    tipos = [e['tipo'] for e in eventos]
    assert tipos.count('texto') > 3 and tipos[-1] == 'fin'
    frases = [e['texto'] for e in eventos if e['tipo'] == 'frase']
    assert frases == ['¡Claro que sí!', 'Con gusto te ayudo con tu envío.', '¿De dónde a dónde va?']
    assert all(e['audio'] is None for e in eventos if e['tipo'] == 'frase')  # sin Google TTS: voz del navegador
    assert eventos[-1]['texto'].startswith('¡Claro que sí!')


def test_frase_antes_de_la_herramienta_sale_antes_de_la_accion(client, csrf, claude, distancia):  # noqa: F811
    claude(respuesta(texto('Va, dame un segundo'), herramienta('preparar_envio', ENVIO)),
           respuesta(texto('Listo, te sale en lo que ves. Ahora dime quién envía.')))
    _, eventos = en_vivo(client, csrf, 'sí, hazlo', {'pagina': 'cotizador'})
    orden = [(e['tipo'], e.get('texto')) for e in eventos if e['tipo'] in ('frase', 'accion')]
    assert orden[0] == ('frase', 'Va, dame un segundo')  # se dice mientras se calcula
    assert orden[1][0] == 'accion'


def test_cotizador_de_principio_a_fin_hasta_el_pago(client, csrf, claude, distancia):  # noqa: F811
    claude(respuesta(herramienta('preparar_envio', ENVIO)), respuesta(texto('Listo.')),
           respuesta(herramienta('llenar_datos_de_envio', {'remitente': persona('Ana Pérez'),
                                                            'destinatario': persona('Luis Gómez', '', 'Portón azul')})),
           respuesta(texto('Ya estás en el pago. Por seguridad, el pago lo haces tú.')))
    _, eventos = en_vivo(client, csrf, 'hazme el envío')
    resultado = next(e['accion'] for e in eventos if e['tipo'] == 'accion')
    assert resultado['tipo'] == 'resultado'
    # El navegador manda estos campos al mismo formulario del cotizador: el servidor valida igual que siempre.
    r = client.post('/app/calculate', data={'_csrf': csrf, **resultado['campos']})
    assert r.status_code == 302 and r.location.endswith('/app/cotizacion')

    _, eventos = en_vivo(client, csrf, 'los datos son estos', {'pagina': 'resultado'})
    contactos = next(e['accion'] for e in eventos if e['tipo'] == 'accion')
    assert contactos['tipo'] == 'contactos'
    r = client.post('/app/completar', data={'_csrf': csrf, **contactos['campos']})
    assert r.location.endswith('/app/pago')
    pago = client.get('/app/pago').get_data(as_text=True)
    assert 'Luis Gómez' in pago and 'data-pagina="pago"' in pago


def test_datos_invalidos_no_avanzan(client, csrf, claude):  # noqa: F811
    falso = claude(respuesta(herramienta('llenar_datos_de_envio', {'remitente': persona('Ana', correo='no-es-correo'),
                                                                   'destinatario': persona('Luis', '', '')})),
                   respuesta(texto('Me falta tu correo.')))
    _, eventos = en_vivo(client, csrf, 'mis datos')
    assert not [e for e in eventos if e['tipo'] == 'accion']
    resultado = json.loads(falso.llamadas[1]['messages'][-1]['content'][0]['content'])
    assert resultado['listo'] is False and 'remitente de correo' in resultado['errores']


def test_lula_no_tiene_herramienta_para_pagar():
    nombres = {h['name'] for h in asistente.HERRAMIENTAS}
    assert not [n for n in nombres if 'pag' in n or 'cobr' in n or 'tarjeta' in n]
    assert 'el pago lo hace siempre el cliente' in asistente.SISTEMA.lower()


def test_sin_frase_previa_lula_dice_un_relleno(client, csrf, claude, distancia):  # noqa: F811
    claude(respuesta(herramienta('preparar_envio', ENVIO)), respuesta(texto('Listo.')))
    _, eventos = en_vivo(client, csrf, 'hazlo')
    orden = [(e['tipo'], e.get('texto')) for e in eventos if e['tipo'] in ('frase', 'accion')]
    assert orden[0] == ('frase', 'Va, dame un segundo.') and orden[1][0] == 'accion'
    assert 'dame un segundo' not in eventos[-1]['texto']  # el relleno no se guarda en la conversación


def test_interrupcion_llega_al_modelo(client, csrf, claude):  # noqa: F811
    falso = claude(respuesta(texto('Ok.')))
    en_vivo(client, csrf, 'espera, mejor a Monterrey', {'pagina': 'resultado', 'interrumpido': True})
    nota = falso.llamadas[0]['messages'][-1]['content'][1]['text']
    assert 'interrumpió' in nota and 'cotización final' in nota


def test_error_de_api_cierra_el_flujo(client, csrf, claude, app):  # noqa: F811
    import anthropic
    import httpx2 as httpx
    claude(anthropic.APIConnectionError(request=httpx.Request('POST', 'https://api.anthropic.com')))
    _, eventos = en_vivo(client, csrf, 'hola')
    with app.app_context():
        assert eventos[-1]['tipo'] == 'fin' and eventos[-1]['texto'] == asistente._mensaje_falla()


def test_audio_por_frase(client, monkeypatch):
    monkeypatch.setattr(voz_neural, 'activa', lambda: True)
    monkeypatch.setattr(voz_neural, 'sintetizar', lambda t, voz=None: 'SUQz')  # "ID3"
    token = voz_neural.registrar_frase('Hola, soy Lula.')
    r = client.get(f'/api/asistente/voz/frase/{token}')
    assert r.status_code == 200 and r.mimetype == 'audio/mpeg' and r.data == b'ID3'
    assert client.get('/api/asistente/voz/frase/inventado').status_code == 404


def test_sin_voz_natural_no_hay_saludo_mp3(client):
    assert client.get('/api/asistente/voz/fija/saludo.mp3').status_code == 404
    assert client.get('/api/asistente/voz/fija/inventada.mp3').status_code == 404


def test_en_vivo_sin_api_key_y_sin_csrf(client, csrf, monkeypatch):
    monkeypatch.setattr(asistente, 'esta_configurado', lambda: False)
    r, _ = en_vivo(client, csrf, 'hola')
    assert r.status_code == 503
    assert client.post('/api/asistente/en-vivo', json={'texto': 'hola'}).status_code == 400


def test_lula_sabe_lo_que_tiene_el_formulario(client, csrf, claude):  # noqa: F811
    falso = claude(respuesta(texto('Ok.')))
    en_vivo(client, csrf, '¿qué me falta?', {'pagina': 'cotizador',
                                             'formulario': {'origen': 'Polanco, CDMX', 'peso': '2', 'inventado': 'x'}})
    nota = falso.llamadas[0]['messages'][-1]['content'][1]['text']
    assert 'paso 1 de 4' in nota and 'origen: Polanco, CDMX' in nota and 'le falta destino' in nota
    assert 'inventado' not in nota


def test_lula_sabe_en_que_paso_va_el_pedido(client, csrf, claude):  # noqa: F811
    from test_flujo import hasta_pago
    hasta_pago(client, csrf)
    falso = claude(respuesta(texto('Ok.')))
    en_vivo(client, csrf, '¿y ahora?', {'pagina': 'pago'})
    nota = falso.llamadas[0]['messages'][-1]['content'][1]['text']
    assert 'paso 4 de 4' in nota and 'Guadalajara' in nota and 'Luis Gómez' in nota and 'total_mxn' in nota


def test_pedido_a_medias_se_olvida(client, csrf, monkeypatch):
    from test_flujo import FORM_PASO1
    client.post('/app/calculate', data={'_csrf': csrf, **FORM_PASO1})
    assert 'Guadalajara' in client.get('/app/').get_data(as_text=True)  # recién hecho: se conserva
    with client.session_transaction() as s:
        s['pedido_ts'] -= app_mod.PEDIDO_VIGENCIA_SEG + 1
    html = client.get('/app/').get_data(as_text=True)
    assert 'Av. Juárez 50' not in html
    assert client.get('/app/cotizacion').status_code == 302


def test_aviso_de_que_sigue_ahi_mantiene_el_pedido(client, csrf):
    from test_flujo import FORM_PASO1
    client.post('/app/calculate', data={'_csrf': csrf, **FORM_PASO1})
    with client.session_transaction() as s:
        s['pedido_ts'] -= app_mod.PEDIDO_VIGENCIA_SEG - 10  # casi vencido...
    assert client.get('/app/sigo-aqui').status_code == 204  # ...pero sigue en la página
    with client.session_transaction() as s:
        s['pedido_ts'] -= 30
    assert client.get('/app/cotizacion').status_code == 200


def test_conversacion_nueva_empieza_pedido_nuevo(client, csrf):
    from test_flujo import FORM_PASO1
    client.post('/app/calculate', data={'_csrf': csrf, **FORM_PASO1})
    client.post('/api/asistente/reiniciar', headers={'X-CSRF-Token': csrf})
    assert client.get('/app/cotizacion').status_code == 302
