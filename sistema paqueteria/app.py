"""Balula Express: sitio web, cotizador y rastreo de envíos."""
import json
import os
import re
import secrets
from datetime import date, datetime
import time
from functools import wraps

import click
from dotenv import load_dotenv
from flask import (Flask, abort, flash, jsonify, redirect, render_template, request,
                   Response, session, stream_with_context, url_for)

import admin
import asistente
import auth
import clientes
import db
import demo
import empresas
import geo
import notificaciones
import reembolsos
import repartidor
import tarifas
import voz_neural
from formularios import RE_CORREO, RE_CP, RE_TELEFONO, leer_persona as _leer_persona  # noqa: F401
import voz_twilio
from guia_pdf import generar_guia_pdf

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, '..', '.env'))

import pagos  # noqa: E402
pagos.validar_llaves()  # con llaves sk_live_ el servidor se niega a arrancar

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.getenv('SECRET_KEY') or secrets.token_hex(32),
    SQLALCHEMY_DATABASE_URI=os.getenv('DATABASE_URL') or 'sqlite:///' + os.path.join(BASE_DIR, 'instance', 'balula.sqlite3'),
    SQLALCHEMY_ENGINE_OPTIONS={'pool_pre_ping': True},
    UPLOAD_FOLDER=os.getenv('UPLOAD_FOLDER') or os.path.join(BASE_DIR, 'instance', 'archivos'),
    MAX_CONTENT_LENGTH=8 * 1024 * 1024,
    GOOGLE_MAPS_API_KEY=os.getenv('GOOGLE_MAPS_API_KEY', ''),
    PUBLIC_BASE_URL=os.getenv('PUBLIC_BASE_URL', '').rstrip('/'),
    PAGOS_SIMULADOS=os.getenv('PAGOS_SIMULADOS', '1') == '1',
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    PERMANENT_SESSION_LIFETIME=auth.DURACION_SESION,
    SESSION_COOKIE_SECURE=os.getenv('SESSION_COOKIE_SECURE', '0') == '1',
)
os.makedirs(os.path.join(BASE_DIR, 'instance'), exist_ok=True)
db.init_app(app)

# Detrás de Cloudflare Tunnel: confiar en X-Forwarded-For/Proto/Host del proxy (un solo salto)
if os.getenv('TRUST_PROXY', '0') == '1':
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

CONTACTO = {
    'empresa': 'Balula Express S.A. de C.V.',
    'direccion': 'Av. Industria #742, Bodega 5, Col. Industrial Vallejo, Alcaldía Azcapotzalco, C.P. 02300, Ciudad de México',
    'correo': 'contacto@baluladata.com',
    'telefono': '55 7066 5793',
    'telefono_href': '+525570665793',
    'horario': 'Todos los días de 9:00 a 19:00',
}

app.config['CONTACTO'] = CONTACTO
app.register_blueprint(auth.bp)
app.register_blueprint(repartidor.bp)
app.register_blueprint(admin.bp)
app.register_blueprint(clientes.bp)
app.register_blueprint(empresas.bp)
app.register_blueprint(voz_twilio.bp)
app.register_blueprint(voz_twilio.bp_telnyx)
app.register_blueprint(pagos.bp)
demo.registrar_comando(app)

RE_GUIA = re.compile(r'^[A-Za-z0-9-]{4,20}$')


# ---------------------------------------------------------------------------
# Utilidades de plantilla
# ---------------------------------------------------------------------------

DIAS = ['lun', 'mar', 'mié', 'jue', 'vie', 'sáb', 'dom']
MESES = ['ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sep', 'oct', 'nov', 'dic']


@app.template_filter('fecha')
def filtro_fecha(iso, con_dia=True):
    if not iso:
        return ''
    d = date.fromisoformat(str(iso)[:10])
    texto = f'{d.day} {MESES[d.month - 1]}'
    return f'{DIAS[d.weekday()]} {texto}' if con_dia else f'{texto} {d.year}'


@app.template_filter('fecha_hora')
def filtro_fecha_hora(iso):
    return f'{filtro_fecha(iso, con_dia=False)}, {str(iso)[11:16]}'


@app.template_filter('moneda')
def filtro_moneda(valor):
    try:
        return f'${float(valor):,.2f}'
    except (TypeError, ValueError):
        return '—'


@app.url_defaults
def version_estaticos(endpoint, valores):
    """Agrega ?v=<fecha de modificación> a cada archivo estático (CSS/JS).

    Cloudflare y el navegador guardan los .js/.css por horas; con esto, al cambiar un archivo cambia su
    URL y todos reciben la versión nueva al instante (sin pedirle a nadie Ctrl+F5).
    """
    if endpoint == 'static' and 'filename' in valores and 'v' not in valores:
        try:
            valores['v'] = int(os.path.getmtime(os.path.join(app.static_folder, valores['filename'])))
        except OSError:
            pass


@app.context_processor
def contexto_global():
    return {
        'google_maps_api_key': app.config['GOOGLE_MAPS_API_KEY'],
        'pagos_simulados': app.config['PAGOS_SIMULADOS'],
        'csrf_token': csrf_token,
        'contacto': CONTACTO,
        'tarifas': tarifas,
        'anio_actual': date.today().year,
        'nombres_estado': db.NOMBRE_ESTADO,
        'modo_pago': pagos.modo(),
    }


# ---------------------------------------------------------------------------
# Seguridad: token CSRF para formularios y la API
# ---------------------------------------------------------------------------

def csrf_token():
    if '_csrf' not in session:
        session['_csrf'] = secrets.token_urlsafe(32)
    return session['_csrf']


@app.before_request
def verificar_csrf():
    if request.method != 'POST':
        return
    if request.blueprint in voz_twilio.BLUEPRINTS or request.endpoint == 'pagos.webhook':
        return  # Twilio y Stripe no envían token CSRF; esas rutas validan la firma del servicio
    enviado = request.form.get('_csrf') or request.headers.get('X-CSRF-Token')
    if not enviado or not secrets.compare_digest(enviado, session.get('_csrf', '')):
        if request.is_json:
            return jsonify(ok=False, error='La sesión expiró. Recarga la página.'), 400
        flash('Tu sesión expiró. Intenta de nuevo.', 'warning')
        return redirect(request.referrer or url_for('home'))


@app.before_request
def dominio_canonico():
    """www.balulaexpress.com → balulaexpress.com (301), para que sesiones y enlaces usen un solo dominio."""
    publica = app.config['PUBLIC_BASE_URL']
    if publica and request.host.startswith('www.') and request.host[4:] == publica.split('://', 1)[-1].split('/')[0]:
        return redirect(publica + request.full_path.rstrip('?'), 301)


@app.route('/salud')
def salud():
    """Estado del sistema para la lista de verificación (no expone secretos)."""
    try:
        db.sa.session.execute(db.sa.text('SELECT 1'))
        base_ok = True
    except Exception:
        base_ok = False
    return jsonify(
        ok=base_ok,
        base_de_datos='ok' if base_ok else 'error',
        pagos=pagos.modo(),
        stripe_webhook=bool(os.getenv('STRIPE_WEBHOOK_SECRET')),
        asistente=asistente.esta_configurado(),
        google_maps=bool(app.config['GOOGLE_MAPS_API_KEY']),
        telnyx=voz_twilio.configurado()['telnyx'],
        twilio=voz_twilio.configurado()['twilio'],
        voz_natural=voz_neural.activa(),
        whatsapp=notificaciones.whatsapp_activo(),
        correo_smtp=bool(os.getenv('SMTP_HOST')),
        url_publica=app.config['PUBLIC_BASE_URL'] or None,
        https=request.scheme == 'https',
    ), 200 if base_ok else 503


@app.after_request
def cabeceras_seguridad(resp):
    resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
    resp.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
    resp.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    return resp


# ---------------------------------------------------------------------------
# Mapas: Google con respaldo en OpenStreetMap (ver geo.py)
# ---------------------------------------------------------------------------

def ubicar_direccion(direccion, lat=None, lng=None):
    """Partes de la dirección (para prellenar el paso 3) y coordenadas (para rutas y mapa)."""
    r = geo.geocodificar(direccion, app.config['GOOGLE_MAPS_API_KEY'])
    partes = r['partes'] if r else {'calle': '', 'colonia': '', 'ciudad': '', 'estado': '', 'cp': ''}
    if lat is None and r:
        lat, lng = r['lat'], r['lng']
    return partes, ({'lat': lat, 'lng': lng} if lat is not None and lng is not None else None)


def calcular_distancia_km(origen, destino, coords=None, distancia_cliente=None):
    """Distancia por carretera en km, o None si ningún proveedor pudo calcularla."""
    try:
        km, fuente = geo.distancia_km(origen, destino, app.config['GOOGLE_MAPS_API_KEY'], coords, distancia_cliente)
    except geo.SinProveedores as e:
        app.logger.warning('Sin distancia para "%s" → "%s": %s', origen, destino, e)
        return None
    app.logger.info('Distancia %s km (fuente: %s)', km, fuente)
    return km


# ---------------------------------------------------------------------------
# Flujo del cotizador: protección de pasos
# ---------------------------------------------------------------------------

def requiere(*claves):
    """Redirige al paso 1 si faltan datos de pasos anteriores en la sesión."""
    def decorador(vista):
        @wraps(vista)
        def envoltura(*args, **kwargs):
            if 'cotizacion' not in session:
                flash('Primero cotiza tu envío.', 'info')
                return redirect(url_for('index'))
            if 'contactos' in claves and 'contactos' not in session:
                flash('Completa los datos de remitente y destinatario.', 'info')
                return redirect(url_for('completar'))
            return vista(*args, **kwargs)
        return envoltura
    return decorador


def paso_desde_sesion():
    return 3 if 'contactos' in session else 2 if 'cotizacion' in session else 1


# ---------------------------------------------------------------------------
# Sitio web
# ---------------------------------------------------------------------------

@app.route('/')
def home():
    return render_template('sitio/inicio.html')


@app.route('/inicio')
def inicio():
    return redirect(url_for('home'), 301)


@app.route('/contacto', methods=['POST'])
def contacto():
    nombre = request.form.get('nombre', '').strip()[:120]
    correo = request.form.get('correo', '').strip()[:160]
    mensaje = request.form.get('mensaje', '').strip()[:3000]
    if not nombre or not RE_CORREO.match(correo) or len(mensaje) < 10:
        flash('Revisa tu nombre, un correo válido y un mensaje de al menos 10 caracteres.', 'danger')
        return redirect(url_for('home', _anchor='contacto'))
    db.guardar_mensaje(nombre, correo, mensaje)
    flash('¡Gracias! Recibimos tu mensaje y te responderemos pronto.', 'success')
    return redirect(url_for('home', _anchor='contacto'))


@app.route('/formulario')
def formulario():
    return redirect(url_for('auth.login'), 301)


@app.route('/rastreo')
def rastreo():
    guia = (request.args.get('guia') or request.args.get('tracking') or '').strip().upper()
    envio = error = None
    if guia:
        if not RE_GUIA.match(guia):
            error = 'El número de guía solo puede contener letras, números y guiones.'
        else:
            envio = db.obtener_envio(guia)
            if not envio:
                error = f'No encontramos la guía {guia}. Verifica que esté escrita correctamente.'
    extra = clientes.contexto_rastreo(guia) if envio else {}
    return render_template('sitio/rastreo.html', guia=guia, envio=envio, error=error,
                           estados=db.ESTADOS, estados_idx=db.ESTADOS_IDX, **extra)


# ---------------------------------------------------------------------------
# Cotizador
# ---------------------------------------------------------------------------

PEDIDO_CLAVES = ('cotizacion', 'contactos', 'formulario', 'cupon')
PEDIDO_VIGENCIA_SEG = 2 * 60  # pedido abandonado: se olvida 2 minutos después de salir del cotizador
# Mientras el cliente tiene abierta una página del cotizador, el navegador avisa cada 45 s que sigue ahí.


def olvidar_pedido():
    for clave in PEDIDO_CLAVES + ('pedido_ts',):
        session.pop(clave, None)


@app.before_request
def vigencia_del_pedido():
    """Si el cliente dejó un pedido a medias hace rato, el cotizador empieza de cero (otro pedido)."""
    if not request.path.startswith('/app/') or 'formulario' not in session:
        return
    if time.time() - session.get('pedido_ts', 0) > PEDIDO_VIGENCIA_SEG:
        olvidar_pedido()
    else:
        session['pedido_ts'] = time.time()


@app.route('/app/sigo-aqui')
def sigo_aqui():
    """Aviso del navegador de que el cliente sigue en el cotizador (vigencia_del_pedido renueva el tiempo)."""
    return '', 204


@app.route('/app/')
def index():
    datos = dict(session.get('formulario', {}))
    # Prellenado por enlace (p. ej. el botón de Lula "Abrir el cotizador con estos datos")
    for campo in ('origen', 'destino', 'peso', 'largo', 'ancho', 'alto', 'tipo_envio', 'tipo_entrega'):
        if request.args.get(campo):
            datos[campo] = request.args[campo][:200]
    if request.args.get('origen') or request.args.get('destino'):
        for campo in ('origen_lat', 'origen_lng', 'destino_lat', 'destino_lng', 'distancia_ruta_km'):
            datos.pop(campo, None)  # la ruta guardada era de otras direcciones
    return render_template('cotizador/cotizar.html', paso_actual=1, datos=datos, errores={})


@app.route('/app/api/cotizar', methods=['POST'])
def api_cotizar():
    """Cotización en vivo para el formulario. Usa exactamente la misma lógica que el cálculo final."""
    d = request.get_json(silent=True) or {}
    try:
        cot = tarifas.cotizar(
            distancia_km=d.get('distancia_km') or 0,
            peso=d.get('peso'), largo=d.get('largo'), ancho=d.get('ancho'), alto=d.get('alto'),
            caja=d.get('caja') or 'propia', tipo_envio=d.get('tipo_envio') or 'eco',
            compensar_co2=bool(d.get('compensar')),
        )
    except tarifas.ErrorCotizacion as e:
        return jsonify(ok=False, error=str(e)), 422
    return jsonify(ok=True, cotizacion=cot.to_dict(), distancia_estimada=bool(d.get('distancia_km')),
                   cajas_disponibles=tarifas.cajas_disponibles(cot.largo, cot.ancho, cot.alto, cot.peso_real))


@app.route('/app/calculate', methods=['POST'], endpoint='calculate')
def calcular_envio():
    f = request.form
    datos = {k: f.get(k, '').strip() for k in (
        'origen', 'destino', 'peso', 'largo', 'ancho', 'alto', 'caja', 'tipo_entrega', 'tipo_envio',
        'origen_lat', 'origen_lng', 'destino_lat', 'destino_lng', 'distancia_ruta_km')}
    datos['compensar'] = f.get('compensar') == 'si'
    errores = {}

    if len(datos['origen']) < 5:
        errores['origen'] = 'Escribe la dirección de origen y elígela de la lista.'
    if len(datos['destino']) < 5:
        errores['destino'] = 'Escribe la dirección de destino y elígela de la lista.'
    if datos['tipo_entrega'] not in tarifas.TIPOS_ENTREGA:
        errores['tipo_entrega'] = 'Elige cómo nos entregarás el paquete.'

    distancia = None
    if not errores:
        coords = [geo.float_o_none(datos[k]) for k in ('origen_lat', 'origen_lng', 'destino_lat', 'destino_lng')]
        distancia = calcular_distancia_km(datos['origen'], datos['destino'], coords, datos['distancia_ruta_km'])
        if distancia is None:
            errores['destino'] = ('No pudimos calcular la distancia entre esas direcciones. Intenta de nuevo en unos '
                                  'minutos o contáctanos para cotizar por teléfono.')

    cot = None
    if not errores:
        try:
            cot = tarifas.cotizar(distancia_km=distancia, peso=datos['peso'], largo=datos['largo'],
                                  ancho=datos['ancho'], alto=datos['alto'], caja=datos['caja'] or 'propia',
                                  tipo_envio=datos['tipo_envio'], compensar_co2=datos['compensar'])
        except tarifas.ErrorCotizacion as e:
            errores['general'] = str(e)

    if errores:
        return render_template('cotizador/cotizar.html', paso_actual=1, datos=datos, errores=errores), 400

    origen_partes, origen_geo = ubicar_direccion(datos['origen'], coords[0], coords[1])
    destino_partes, destino_geo = ubicar_direccion(datos['destino'], coords[2], coords[3])
    session['formulario'] = datos
    session['pedido_ts'] = time.time()
    session['cotizacion'] = {
        'origen': datos['origen'],
        'destino': datos['destino'],
        'tipo_entrega': datos['tipo_entrega'],
        'origen_partes': origen_partes,
        'destino_partes': destino_partes,
        'origen_geo': origen_geo,
        'destino_geo': destino_geo,
        'detalle': cot.to_dict(),
    }
    session.pop('contactos', None)
    return redirect(url_for('resultado'))


@app.route('/app/cotizacion')
@requiere('cotizacion')
def resultado():
    return render_template('cotizador/resultado.html', paso_actual=2, c=session['cotizacion'])


@app.route('/app/completar', methods=['GET', 'POST'])
@requiere('cotizacion')
def completar():
    c = session['cotizacion']
    if request.method == 'POST':
        errores = {}
        remitente = _leer_persona('remitente', request.form, errores)
        destinatario = _leer_persona('destinatario', request.form, errores, con_referencias=True)
        if errores:
            return render_template('cotizador/completar.html', paso_actual=3, c=c, errores=errores,
                                   remitente=remitente, destinatario=destinatario), 400
        session['contactos'] = {'remitente': remitente, 'destinatario': destinatario}
        return redirect(url_for('pago'))

    previos = session.get('contactos', {})
    return render_template('cotizador/completar.html', paso_actual=3, c=c, errores={},
                           remitente=previos.get('remitente', c['origen_partes']),
                           destinatario=previos.get('destinatario', c['destino_partes']))


@app.route('/app/pago')
@requiere('cotizacion', 'contactos')
def pago():
    return render_template('cotizador/pago.html', paso_actual=4, c=cotizacion_con_cupon(),
                           contactos=session['contactos'], cupon=session.get('cupon'))


def cotizacion_con_cupon():
    """La cotización de la sesión, con el cupón aplicado si hay uno válido."""
    c = dict(session['cotizacion'])
    codigo = session.get('cupon')
    if codigo:
        cupon, error = reembolsos.validar_cupon(codigo)
        if cupon:
            c['detalle'] = reembolsos.aplicar_cupon_a_cotizacion(c['detalle'], cupon)
        else:
            session.pop('cupon', None)
    return c


@app.route('/app/cupon', methods=['POST'])
@requiere('cotizacion', 'contactos')
def aplicar_cupon():
    if request.form.get('quitar'):
        session.pop('cupon', None)
        return redirect(url_for('pago'))
    cupon, error = reembolsos.validar_cupon(request.form.get('codigo', ''))
    if error:
        flash(error, 'danger')
    else:
        session['cupon'] = cupon.codigo
        flash(f'Cupón aplicado: {cupon.porcentaje}% de descuento.', 'success')
    return redirect(url_for('pago'))


@app.route('/app/procesar_pago', methods=['POST'])
@requiere('cotizacion', 'contactos')
def procesar_pago():
    modo = pagos.modo()
    if modo == 'stripe':
        c, contactos = cotizacion_con_cupon(), session['contactos']
        try:
            url = pagos.iniciar_checkout(
                tipo='envio', datos={'cotizacion': c, 'contactos': contactos, 'cupon': session.get('cupon')},
                total=c['detalle']['total'], correo=contactos['remitente'].get('correo'),
                descripcion=f"Envío Balula: {contactos['remitente'].get('ciudad', '')} → {contactos['destinatario'].get('ciudad', '')}",
                url_cancelar=url_for('pago_cancelado'))
        except pagos.stripe.StripeError as e:
            app.logger.error('No se pudo crear la sesión de Stripe: %s', e)
            flash('No pudimos conectar con la pasarela de pago. Intenta de nuevo en un momento.', 'danger')
            return redirect(url_for('pago'))
        return redirect(url, 303)
    if modo == 'no_disponible':
        flash('El pago en línea aún no está disponible. Contáctanos para completar tu envío.', 'warning')
        return redirect(url_for('pago'))
    return redirect(url_for('fake_checkout'))


@app.route('/app/pago/cancelado')
def pago_cancelado():
    flash('Cancelaste el pago. Tu cotización sigue guardada; puedes intentarlo de nuevo.', 'info')
    return redirect(url_for('pago') if 'contactos' in session else url_for('index'))


@app.route('/app/checkout', methods=['GET', 'POST'], endpoint='fake_checkout')
@requiere('cotizacion', 'contactos')
def checkout_simulado():
    if not app.config['PAGOS_SIMULADOS']:
        abort(404)
    c = cotizacion_con_cupon()
    if request.method == 'POST':
        resultado_pago = request.form.get('resultado')
        if resultado_pago == 'failure':
            return redirect(url_for('pago_fallido'))
        if resultado_pago != 'success':
            return redirect(url_for('pago_pendiente'))

        contactos = session['contactos']
        guia = db.crear_envio(
            remitente=contactos['remitente'], destinatario=contactos['destinatario'],
            cotizacion=c['detalle'], tipo_entrega=c['tipo_entrega'],
            correo_destinatario=contactos['destinatario'].get('correo'),
            origen=c.get('origen_geo'), destino=c.get('destino_geo'),
        )
        db.obtener_envio_modelo(guia).metodo_pago = 'simulado'
        db.sa.session.commit()
        if session.get('cupon'):
            cupon, _ = reembolsos.validar_cupon(session.pop('cupon'))
            if cupon:
                cupon.usado, cupon.usado_en_guia = datetime.now(), guia
                db.sa.session.commit()
        notificaciones.notificar(guia, 'creado')
        session['mis_guias'] = (session.get('mis_guias', []) + [guia])[-20:]
        for clave in ('cotizacion', 'contactos', 'formulario'):
            session.pop(clave, None)
        return redirect(url_for('confirmado', guia=guia))

    return render_template('cotizador/checkout_simulado.html', c=c, contactos=session['contactos'])


@app.route('/app/pago_fallido')
def pago_fallido():
    return render_template('cotizador/estado_pago.html', estado='fallido')


@app.route('/app/pago_pendiente')
def pago_pendiente():
    return render_template('cotizador/estado_pago.html', estado='pendiente')


def _guia_propia(guia):
    guia = guia.upper()
    if guia not in session.get('mis_guias', []):
        abort(404)
    envio = db.obtener_envio(guia)
    if not envio:
        abort(404)
    return envio


def url_rastreo_publica(guia):
    base = app.config['PUBLIC_BASE_URL'] or request.url_root.rstrip('/')
    return f"{base}{url_for('rastreo', guia=guia)}"


@app.route('/app/envio/<guia>')
def confirmado(guia):
    envio = _guia_propia(guia)
    return render_template('cotizador/confirmado.html', envio=envio, url_rastreo=url_rastreo_publica(envio['guia']))


@app.route('/app/guia/<guia>.pdf')
def descargar_guia(guia):
    envio = _guia_propia(guia)
    pdf = generar_guia_pdf(envio, url_rastreo_publica(envio['guia']))
    return Response(pdf, mimetype='application/pdf', headers={
        'Content-Disposition': f'attachment; filename=guia_{envio["guia"]}.pdf'})


@app.route('/app/download/guia')
def download_guia():
    guias = session.get('mis_guias', [])
    if not guias:
        abort(404)
    return redirect(url_for('descargar_guia', guia=guias[-1]))


@app.route('/app/nueva')
def nueva_cotizacion():
    olvidar_pedido()
    return redirect(url_for('index'))


# ---------------------------------------------------------------------------
# Asistente de atención al cliente (chat)
# ---------------------------------------------------------------------------

ASISTENTE_LIMITE_MENSAJES = 40      # por sesión (una conversación por voz de principio a fin usa ~20)...
ASISTENTE_VENTANA_SEG = 5 * 60      # ...cada 5 minutos


def _conversacion_de_sesion(canal='web', crear=True):
    cid = session.get('asistente_conv')
    if cid and db.obtener_conversacion(cid):
        return cid
    if not crear:
        return None
    cid = asistente.nueva_conversacion(canal)
    session['asistente_conv'] = cid
    return cid


@app.route('/api/asistente/estado')
def asistente_estado():
    return jsonify(configurado=asistente.esta_configurado())


@app.route('/api/asistente/historial')
def asistente_historial():
    cid = _conversacion_de_sesion(crear=False)
    mensajes = db.chat_mensajes(cid) if cid else []
    return jsonify(mensajes=[{'rol': m['rol'], 'texto': m['texto']} for m in mensajes])


@app.route('/api/asistente/reiniciar', methods=['POST'])
def asistente_reiniciar():
    session.pop('asistente_conv', None)
    olvidar_pedido()  # conversación nueva = pedido nuevo
    return jsonify(ok=True)


PAGINAS_LULA = ('cotizador', 'resultado', 'completar', 'pago')


def _leer_mensaje_asistente():
    """Valida el mensaje y el límite de la sesión. Devuelve (datos, texto, error_response)."""
    datos = request.get_json(silent=True) or {}
    texto = str(datos.get('texto', '')).strip()
    if not texto:
        return datos, texto, (jsonify(ok=False, error='Escribe un mensaje.'), 400)
    if len(texto) > 1000:
        return datos, texto, (jsonify(ok=False, error='Tu mensaje es muy largo; resúmelo en menos de 1000 caracteres.'), 400)
    ahora = time.time()
    recientes = [t for t in session.get('asistente_ts', []) if ahora - t < ASISTENTE_VENTANA_SEG]
    if len(recientes) >= ASISTENTE_LIMITE_MENSAJES:
        return datos, texto, (jsonify(ok=False, error='Enviaste muchos mensajes seguidos. Espera un par de minutos.'), 429)
    session['asistente_ts'] = recientes + [ahora]
    return datos, texto, None


def _contexto_asistente(datos):
    c = datos.get('contexto') if isinstance(datos.get('contexto'), dict) else {}
    contexto = {}
    if c.get('pagina') in PAGINAS_LULA:
        contexto['pagina'] = c['pagina']
    elif c.get('pagina') == 'rastreo' and RE_GUIA.match(str(c.get('guia') or '')):
        contexto = {'pagina': 'rastreo', 'guia': str(c['guia']).upper()}
    if c.get('interrumpido') is True:
        contexto['interrumpido'] = True
    if contexto.get('pagina') == 'cotizador' and isinstance(c.get('formulario'), dict):
        contexto['formulario'] = {k: str(c['formulario'].get(k) or '')[:120] for k in CAMPOS_FORMULARIO_LULA}
    elif contexto.get('pagina') in ('resultado', 'completar', 'pago'):
        contexto['pedido'] = _resumen_pedido()
    return contexto or None


CAMPOS_FORMULARIO_LULA = ('origen', 'destino', 'peso', 'largo', 'ancho', 'alto', 'caja', 'tipo_envio',
                          'tipo_entrega', 'compensar')


def _resumen_pedido():
    """Lo que el cliente ya tiene en su pedido (de la sesión, no de lo que mande el navegador)."""
    c = session.get('cotizacion')
    if not c:
        return None
    d = c.get('detalle', {})
    r = {'origen': c['origen'], 'destino': c['destino'], 'total_mxn': d.get('total'),
         'envio': tarifas.TIPOS_ENVIO.get(d.get('tipo_envio'), {}).get('nombre', ''),
         'entrega': tarifas.TIPOS_ENTREGA.get(c.get('tipo_entrega'), {}).get('nombre', ''),
         'empaque': tarifas.CAJAS.get(d.get('caja'), {}).get('nombre', '')}
    contactos = session.get('contactos')
    if contactos:
        r['remitente'] = contactos['remitente'].get('nombre', '')
        r['destinatario'] = contactos['destinatario'].get('nombre', '')
    return r


def _sin_asistente():
    return jsonify(ok=False, error='El asistente no está disponible en este momento. '
                                   f"Llámanos al {CONTACTO['telefono']} o escríbenos a {CONTACTO['correo']}."), 503


@app.route('/api/asistente/mensaje', methods=['POST'])
def asistente_mensaje():
    datos, texto, error = _leer_mensaje_asistente()
    if error:
        return error
    canal = datos.get('canal') if datos.get('canal') in ('web', 'voz') else 'web'
    cid = _conversacion_de_sesion(canal)
    db.cambiar_canal(cid, canal)  # el cliente puede alternar entre escribir y hablar
    contexto = _contexto_asistente(datos)
    try:
        r = asistente.responder(cid, texto, contexto)
    except asistente.AsistenteNoConfigurado:
        return _sin_asistente()
    audio = voz_neural.sintetizar(r['texto']) if canal == 'voz' else None
    return jsonify(ok=True, texto=r['texto'], escalado=r['escalado'], audio=audio, acciones=r.get('acciones', []))


# Lo que dice Lula si va directo a una herramienta sin hablar antes (audio en caché: suena al instante).
FRASES_RELLENO = ('Va, dame un segundo.', 'Claro, déjame ver.', 'Ok, ya casi.')


@app.route('/api/asistente/en-vivo', methods=['POST'])
def asistente_en_vivo():
    """Conversación por voz en tiempo real (Server-Sent Events).

    Envía, conforme Lula responde: 'texto' (fragmentos para mostrar), 'frase' (cada frase completa con
    el enlace a su audio, para empezar a hablar sin esperar el resto), 'accion' (pasos del cotizador que
    el sitio debe dar) y 'fin'.
    """
    datos, texto, error = _leer_mensaje_asistente()
    if error:
        return error
    if not asistente.esta_configurado():
        return _sin_asistente()
    cid = _conversacion_de_sesion('voz')
    db.cambiar_canal(cid, 'voz')
    contexto = _contexto_asistente(datos)

    def evento(d):
        return f'data: {json.dumps(d, ensure_ascii=False)}\n\n'

    estado = {'hablo': False, 'relleno': 0}

    def frases(lista, audio_b64=None, relleno=False):
        for f in lista:
            estado['hablo'] = True
            token = voz_neural.registrar_frase(f, audio_b64)
            yield evento({'tipo': 'frase', 'texto': f, 'relleno': relleno,
                          'audio': url_for('asistente_frase', token=token) if token else None})

    def generar():
        pendiente = ''
        try:
            for e in asistente.responder_en_vivo(cid, texto, contexto):
                if e['tipo'] == 'texto':
                    yield evento(e)
                    listas, pendiente = voz_neural.separar_frases(pendiente + e['texto'], primera=not estado['hablo'])
                    yield from frases(listas)
                    continue
                listas, pendiente = voz_neural.separar_frases(pendiente, final=True)
                yield from frases(listas)
                if e['tipo'] == 'corte':
                    continue
                if e['tipo'] == 'pausa':
                    if not estado['hablo']:  # fue directo a la herramienta: que no haya silencio
                        relleno = FRASES_RELLENO[estado['relleno'] % len(FRASES_RELLENO)]
                        estado['relleno'] += 1
                        yield from frases([relleno], voz_neural.frase_fija(relleno), relleno=True)
                    estado['hablo'] = False
                    continue
                yield evento(e)
        except Exception:  # noqa: BLE001 - el navegador debe recibir un cierre aunque algo falle
            app.logger.exception('Falló la respuesta en vivo de Lula')
            yield evento({'tipo': 'fin', 'texto': '', 'escalado': False, 'error': True})

    return Response(stream_with_context(generar()), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


# Frases fijas que el navegador tiene listas de antemano: el saludo y lo que dice si Lula tarda en contestar.
FRASES_FIJAS = {'espera0': 'Mmm, déjame ver.', 'espera1': 'A ver, un segundito.',
                'espera2': 'Va, ya te digo.'}


@app.route('/api/asistente/voz/fija/<clave>.mp3')
def asistente_voz_fija(clave):
    """MP3 de una frase fija (se genera una vez y se reutiliza). El saludo suena en el mismo toque del
    micrófono: los celulares solo dejan sonar audio que empieza con un toque del usuario."""
    texto = SALUDO_VOZ if clave == 'saludo' else FRASES_FIJAS.get(clave)
    audio = voz_neural.frase_fija(texto) if texto else None
    if not audio:
        return '', 404
    return Response(voz_neural.a_bytes(audio), mimetype='audio/mpeg', headers={'Cache-Control': 'public, max-age=3600'})


@app.route('/api/asistente/voz/frase/<token>')
def asistente_frase(token):
    """Audio MP3 de una frase de la respuesta en vivo (enlace de un solo uso, caduca en 10 minutos)."""
    audio = voz_neural.audio_de_frase(token)
    if audio is None:
        return '', 404
    return Response(audio, mimetype='audio/mpeg', headers={'Cache-Control': 'private, max-age=600'})


SALUDO_VOZ = 'Hola, soy Lula. Te escucho, ¿en qué te ayudo?'


@app.route('/api/asistente/voz/saludo')
def asistente_voz_saludo():
    """Audio del saludo con voz natural (siempre la misma frase; se genera una vez)."""
    return jsonify(texto=SALUDO_VOZ, audio=voz_neural.frase_fija(SALUDO_VOZ))


FRASE_PRUEBA_VOZ = ('Hola, soy Lula de Balula Express. Tu paquete va en camino y llega mañana entre las diez '
                    'y las dos de la tarde. ¿Te ayudo con algo más?')


@app.cli.command('probar-voz')
@click.option('--idioma', default='es', help='Prefijo de idioma para listar voces (es, es-US, es-MX...).')
@click.option('--voz', default=None, help='Genera la muestra solo de esta voz (nombre exacto de la lista).')
@click.option('--todas', is_flag=True, help='Genera una muestra de cada voz natural para compararlas.')
def probar_voz(idioma, voz, todas):
    """Comprueba GOOGLE_TTS_API_KEY, lista las voces en español y genera muestras para escucharlas."""
    if not voz_neural.activa():
        click.echo('Falta GOOGLE_TTS_API_KEY en .env')
        return
    try:
        voces = voz_neural.voces_disponibles(idioma)
    except Exception as e:  # noqa: BLE001 - mostrar el motivo tal cual al usuario
        click.echo(f'Google rechazó la llave o la API no está habilitada: {e}')
        return
    naturales = sorted(v['name'] for v in voces if 'Chirp3' in v['name'] or 'Neural2' in v['name'])
    click.echo(f'Voces naturales disponibles ({len(naturales)}):')
    for nombre in naturales:
        click.echo(f'  {nombre}')

    carpeta = os.path.join(app.instance_path, 'voces')
    os.makedirs(carpeta, exist_ok=True)
    elegidas = naturales if todas else [voz or None]
    click.echo('')
    for nombre in elegidas:
        audio = voz_neural.sintetizar(FRASE_PRUEBA_VOZ, voz=nombre)
        archivo = f"{nombre or 'configurada'}.mp3"
        if not audio:
            click.echo(f'  ✗ {archivo}: Google no la generó (revisa el nombre)')
            continue
        with open(os.path.join(carpeta, archivo), 'wb') as f:
            f.write(voz_neural.a_bytes(audio))
        click.echo(f'  ✓ {archivo}')
    click.echo('')
    click.echo(f'Escucha las muestras en: {carpeta}')
    click.echo('La que te guste, ponla en .env como GOOGLE_TTS_VOZ=<nombre> y reinicia la app.')


@app.cli.command('asistente-costos')
def asistente_costos():
    """Muestra tokens y costo estimado del asistente (total y promedio por conversación)."""
    r = db.resumen_costos_asistente()
    n = r['conversaciones'] or 1
    click.echo(f"Conversaciones: {r['conversaciones']}  ·  turnos: {r['turnos']}  ·  llamadas a la API: {r['llamadas']}")
    click.echo(f"Tokens entrada: {r['entrada']:,}  ·  salida: {r['salida']:,}  ·  caché leída: {r['cache_lectura']:,}  ·  caché escrita: {r['cache_escritura']:,}")
    click.echo(f"Costo estimado total: US${r['costo']:.4f}  ·  promedio por conversación: US${r['costo'] / n:.4f}")


# ---------------------------------------------------------------------------
# Errores
# ---------------------------------------------------------------------------

@app.errorhandler(404)
def no_encontrado(_e):
    return render_template('sitio/error.html', codigo=404, titulo='Página no encontrada',
                           mensaje='La página que buscas no existe o fue movida.'), 404


@app.errorhandler(403)
def prohibido(_e):
    return render_template('sitio/error.html', codigo=403, titulo='Acceso restringido',
                           mensaje='Tu usuario no tiene permiso para ver esta sección.'), 403


@app.errorhandler(500)
def error_interno(_e):
    return render_template('sitio/error.html', codigo=500, titulo='Algo salió mal',
                           mensaje='Tuvimos un problema al procesar tu solicitud. Intenta de nuevo en unos minutos.'), 500


# ---------------------------------------------------------------------------
# Comandos de operación
# ---------------------------------------------------------------------------

@app.cli.command('avanzar-envio')
@click.argument('guia')
@click.argument('estado', type=click.Choice([e[0] for e in db.ESTADOS]))
@click.option('--ubicacion', default=None, help='Ej. "CEDIS Vallejo, CDMX"')
@click.option('--descripcion', default=None, help='Texto que verá el cliente.')
def avanzar_envio(guia, estado, ubicacion, descripcion):
    """Registra un nuevo estado de rastreo para una guía."""
    try:
        db.registrar_evento(guia.upper(), estado, descripcion, ubicacion)
    except ValueError as e:
        raise click.ClickException(str(e))
    click.echo(f'{guia.upper()} → {estado}')


@app.cli.command('cambiar-password')
@click.argument('correo')
@click.password_option('--password', prompt='Nueva contraseña', confirmation_prompt='Repítela',
                       help='Mínimo 10 caracteres, con letras y números.')
def cambiar_password_cli(correo, password):
    """Pone una contraseña nueva a un usuario (admin o repartidor) y lo desbloquea."""
    db.preparar_base(app)
    u = db.usuario_por_correo(correo)
    if not u:
        raise click.ClickException(f'No existe un usuario con el correo {correo}.')
    if len(password) < 10 or not any(c.isdigit() for c in password) or not any(c.isalpha() for c in password):
        raise click.ClickException('La contraseña debe tener al menos 10 caracteres, con letras y números.')
    u.fijar_password(password)
    u.intentos_fallidos, u.bloqueado_hasta, u.activo, u.debe_cambiar_password = 0, None, True, False
    db.sa.session.commit()
    click.echo(f'Listo: {u.correo} ({u.rol}) ya puede entrar con su nueva contraseña.')


@app.cli.command('respaldar-base')
def respaldar_base():
    """Copia la base SQLite (en caliente, de forma segura) a la carpeta respaldos/ junto a la base."""
    import sqlite3
    from datetime import datetime as _dt
    url = db.sa.engine.url
    if url.get_backend_name() != 'sqlite':
        raise click.ClickException('Este comando es para SQLite. Con PostgreSQL usa pg_dump.')
    from contextlib import closing
    carpeta = os.path.join(os.path.dirname(os.path.abspath(url.database)), 'respaldos')
    os.makedirs(carpeta, exist_ok=True)
    destino = os.path.join(carpeta, f'balula-{_dt.now():%Y%m%d-%H%M%S}.sqlite3')
    with closing(sqlite3.connect(url.database)) as origen, closing(sqlite3.connect(destino)) as copia:
        origen.backup(copia)  # copia consistente aunque la app esté en uso
    click.echo(f'Respaldo creado: {destino}')


if __name__ == '__main__':
    db.preparar_base(app)
    app.run(debug=os.getenv('FLASK_DEBUG') == '1', port=5001)
