"""Avisos por WhatsApp con Twilio (sin salir a internet)."""
import pytest

import db
import notificaciones
from models import Notificacion


class _Resp:
    def __init__(self, status):
        self.status_code, self.text = status, '{}'


@pytest.fixture
def enviados(monkeypatch):
    lista = []

    def falso_post(url, data=None, auth=None, timeout=None):
        lista.append({'url': url, 'data': data, 'auth': auth})
        return _Resp(201)
    monkeypatch.setattr(notificaciones.requests, 'post', falso_post)
    return lista


@pytest.fixture
def con_whatsapp(monkeypatch):
    monkeypatch.setenv('TWILIO_ACCOUNT_SID', 'AC123')
    monkeypatch.setenv('TWILIO_AUTH_TOKEN', 'tok')
    monkeypatch.setenv('TWILIO_WHATSAPP_DESDE', '+14155238886')
    monkeypatch.delenv('WHATSAPP_PREFIJO_MX', raising=False)


def test_formato_de_numero(con_whatsapp, monkeypatch):
    assert notificaciones._numero_whatsapp('55 1234 5678') == 'whatsapp:+525512345678'
    assert notificaciones._numero_whatsapp('+52 55 1234 5678') == 'whatsapp:+525512345678'
    assert notificaciones._numero_whatsapp('123') is None
    monkeypatch.setenv('WHATSAPP_PREFIJO_MX', '+521')
    assert notificaciones._numero_whatsapp('5512345678') == 'whatsapp:+5215512345678'


def test_sin_configuracion_no_envia(app, enviados):
    with app.app_context():
        assert notificaciones.whatsapp_activo() is False
        assert notificaciones._enviar_whatsapp('X', '5512345678', 'hola') is None
    assert enviados == []


def test_aviso_de_envio_llega_por_whatsapp(app, con_whatsapp, enviados):
    with app.app_context():
        guia = db.crear_envio(remitente={'nombre': 'Ana', 'ciudad': 'X', 'estado': 'Y'},
                              destinatario={'nombre': 'Luis Gómez', 'telefono': '5512345678'},
                              cotizacion={'total': 100, 'fecha_min': '2026-12-10', 'fecha_max': '2026-12-11', 'tipo_envio': 'eco'},
                              tipo_entrega='recolector', correo_destinatario=None)
        with app.test_request_context():
            notificaciones.notificar(guia, 'en_reparto')  # sin correo: aun así sale por WhatsApp
        registro = db.sa.session.query(Notificacion).filter_by(guia=guia).one()
        assert registro.para == 'whatsapp:+525512345678' and registro.estado == 'enviado'
        assert db.obtener_envio_modelo(guia).codigo_entrega in registro.cuerpo
    assert enviados[0]['url'].endswith('/Accounts/AC123/Messages.json')
    assert enviados[0]['data']['From'] == 'whatsapp:+14155238886'
    assert enviados[0]['data']['To'] == 'whatsapp:+525512345678'
    assert enviados[0]['auth'] == ('AC123', 'tok')


def test_error_de_twilio_se_registra(app, con_whatsapp, monkeypatch):
    monkeypatch.setattr(notificaciones.requests, 'post', lambda *a, **k: _Resp(400))
    with app.app_context():
        guia = db.crear_envio(remitente={'nombre': 'Ana', 'ciudad': 'X', 'estado': 'Y'},
                              destinatario={'nombre': 'Luis', 'telefono': '5512345678'},
                              cotizacion={'total': 100, 'fecha_min': '2026-12-10', 'fecha_max': '2026-12-11', 'tipo_envio': 'eco'},
                              tipo_entrega='recolector', correo_destinatario=None)
        assert notificaciones._enviar_whatsapp(guia, '5512345678', 'hola') == 'error'
