"""Validaciones compartidas del cotizador: las usan el formulario web y Lula antes de llenarlo."""
import re

RE_TELEFONO = re.compile(r'^\d{10}$')
RE_CP = re.compile(r'^\d{5}$')
RE_CORREO = re.compile(r'^[^\s@]+@[^\s@]+\.[^\s@]+$')


def leer_persona(prefijo, f, errores, con_referencias=False):
    """Lee y valida remitente o destinatario de un formulario (dict con claves '<prefijo>_<campo>')."""
    p = {k: f.get(f'{prefijo}_{k}', '').strip()[:200] for k in
         ('nombre', 'telefono', 'calle', 'colonia', 'ciudad', 'estado', 'cp')}
    p['telefono'] = re.sub(r'\D', '', p['telefono'])
    for campo in ('nombre', 'calle', 'colonia', 'ciudad', 'estado'):
        if len(p[campo]) < 2:
            errores[f'{prefijo}_{campo}'] = 'Este campo es obligatorio.'
    if not RE_TELEFONO.match(p['telefono']):
        errores[f'{prefijo}_telefono'] = 'Escribe un teléfono de 10 dígitos.'
    if not RE_CP.match(p['cp']):
        errores[f'{prefijo}_cp'] = 'El código postal debe tener 5 dígitos.'
    p['correo'] = f.get(f'{prefijo}_correo', '').strip()[:160]
    if con_referencias:
        p['referencias'] = f.get(f'{prefijo}_referencias', '').strip()[:300]
        if p['correo'] and not RE_CORREO.match(p['correo']):
            errores[f'{prefijo}_correo'] = 'Escribe un correo válido o déjalo vacío.'
    elif not RE_CORREO.match(p['correo']):
        # El correo de quien paga es obligatorio: ahí llegan el comprobante y los códigos de seguridad
        errores[f'{prefijo}_correo'] = 'Escribe un correo válido.'
    return p
