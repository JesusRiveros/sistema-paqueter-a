"""Lula conectada a la página: llena el cotizador y sabe qué guía se está viendo."""
import json
from urllib.parse import parse_qs, urlparse

import asistente
from test_asistente import claude, crear_envio, herramienta, respuesta, texto  # noqa: F401  (fixtures)

COTIZACION = {'origen': 'CDMX', 'destino': 'Monterrey', 'peso_kg': 3, 'largo_cm': 30, 'ancho_cm': 20,
              'alto_cm': 15, 'tipo_envio': 'eco'}


def mensaje(client, csrf, texto_, contexto=None, canal='web'):
    return client.post('/api/asistente/mensaje', json={'texto': texto_, 'canal': canal, 'contexto': contexto},
                       headers={'X-CSRF-Token': csrf}).get_json()


def test_cotizar_devuelve_accion_para_llenar_el_cotizador(client, csrf, claude, monkeypatch):  # noqa: F811
    monkeypatch.setattr(asistente.geo, 'distancia_km', lambda *a, **k: (900.0, 'osm'))
    claude(respuesta(herramienta('cotizar_envio', COTIZACION)), respuesta(texto('Te sale en tanto. Ya llené el cotizador.')))
    r = mensaje(client, csrf, 'cotiza 3 kg de cdmx a monterrey', {'pagina': 'cotizador'})
    accion = r['acciones'][0]
    assert accion['tipo'] == 'cotizador'
    assert accion['datos'] == {'origen': 'CDMX', 'destino': 'Monterrey', 'peso': 3, 'largo': 30, 'ancho': 20,
                               'alto': 15, 'tipo_envio': 'eco'}
    url = urlparse(accion['url'])
    assert url.path == '/app/' and parse_qs(url.query)['destino'] == ['Monterrey']


def test_sin_cotizar_no_hay_acciones(client, csrf, claude):  # noqa: F811
    claude(respuesta(texto('¡Hola!')))
    assert mensaje(client, csrf, 'hola')['acciones'] == []


def test_enlace_prellena_el_formulario_y_descarta_la_ruta_anterior(client):
    with client.session_transaction() as s:
        s['formulario'] = {'origen': 'Viejo origen', 'origen_lat': '19.4', 'distancia_ruta_km': '12.5'}
    html = client.get('/app/?origen=CDMX&destino=Monterrey&peso=3&largo=30&ancho=20&alto=15&tipo_envio=fast').get_data(as_text=True)
    assert 'value="Monterrey"' in html and 'value="CDMX"' in html and 'value="30"' in html
    assert 'value="12.5"' not in html and 'value="19.4"' not in html
    assert 'name="tipo_envio" value="fast" required checked' in html


def test_contexto_de_rastreo_llega_al_modelo_sin_guardarse(client, csrf, claude, app):  # noqa: F811
    guia = crear_envio(client, csrf)
    falso = claude(respuesta(texto('Llega el viernes.')))
    mensaje(client, csrf, '¿cuándo llega?', {'pagina': 'rastreo', 'guia': guia})
    contenido = falso.llamadas[0]['messages'][-1]['content']
    assert contenido[0] == {'type': 'text', 'text': '¿cuándo llega?'}
    assert guia in contenido[1]['text'] and 'Contexto del sitio' in contenido[1]['text']
    falso = claude(respuesta(texto('Ok.')))
    mensaje(client, csrf, 'gracias')
    historial = json.dumps(falso.llamadas[0]['messages'], ensure_ascii=False)
    assert 'Contexto del sitio' not in historial  # la nota no queda en el historial


def test_contexto_invalido_se_ignora(client, csrf, claude):  # noqa: F811
    falso = claude(respuesta(texto('Hola.')))
    mensaje(client, csrf, 'hola', {'pagina': 'rastreo', 'guia': '<script>alert(1)</script>'})
    assert falso.llamadas[0]['messages'][-1]['content'] == 'hola'


def test_widget_sabe_la_pagina(client, csrf):
    guia = crear_envio(client, csrf)
    html = client.get(f'/rastreo?guia={guia}').get_data(as_text=True)
    assert 'data-pagina="rastreo"' in html and f'data-guia="{guia}"' in html and '¿Cuándo llega?' in html
    html = client.get('/app/').get_data(as_text=True)
    assert 'data-pagina="cotizador"' in html and 'Ayúdame a cotizar' in html
    html = client.get('/rastreo?guia=BLL-00000000').get_data(as_text=True)  # guía inexistente: sin contexto
    assert 'data-pagina=""' in html
    html = client.get('/').get_data(as_text=True)
    assert 'data-pagina=""' in html and 'Rastrear mi paquete' in html
