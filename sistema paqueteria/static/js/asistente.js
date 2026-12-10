/* Balula Express — widget del asistente Lula (chat de texto y conversación por voz en tiempo real) */
(function () {
  'use strict';
  var raiz = document.getElementById('lula');
  if (!raiz) return;

  var $ = function (id) { return document.getElementById(id); };
  var panel = $('lula-panel'), lista = $('lula-mensajes'), form = $('lula-form'), entrada = $('lula-texto');
  var abrirBtn = $('lula-abrir');
  var cargado = false, ocupado = false;
  var pagina = raiz.dataset.pagina || '', guiaPagina = raiz.dataset.guia || '';
  var SALUDO = pagina === 'rastreo' && guiaPagina
    ? '¡Hola! Soy Lula 👋 Veo que estás revisando la guía ' + guiaPagina + '. ¿Te ayudo con algo de este envío?'
    : pagina === 'cotizador'
      ? '¡Hola! Soy Lula 👋 Dime qué quieres enviar, de dónde a dónde, y yo lleno el cotizador por ti.'
      : '¡Hola! Soy Lula, de Balula Express 👋 ¿En qué te puedo ayudar hoy? Puedo rastrear tu paquete, cotizar y hacer tu envío, o ayudarte con cualquier problema.';
  var CLAVE_REABRIR = 'lula-reabrir';

  function escapar(t) {
    var d = document.createElement('div');
    d.textContent = t;
    return d.innerHTML;
  }

  // Formato mínimo y seguro: **negritas**, saltos de línea y guías BLL- como enlace al rastreo.
  function formatear(t) {
    return escapar(t)
      .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
      .replace(/\b(BLL-[0-9A-F]{8})\b/g, '<a href="/rastreo?guia=$1">$1</a>')
      .replace(/(^|\s|\()(\/evidencia\/[A-Za-z0-9_-]{10,})/g, '$1<a href="$2" target="_blank" rel="noopener">Subir foto aquí</a>')
      .replace(/\n/g, '<br>');
  }

  function burbuja(rol, texto, extra) {
    var div = document.createElement('div');
    div.className = 'lula-msg ' + (rol === 'cliente' ? 'yo' : 'ella') + (extra ? ' ' + extra : '');
    div.innerHTML = formatear(texto);
    lista.appendChild(div);
    lista.scrollTop = lista.scrollHeight;
    return div;
  }

  function escribiendo(mostrar) {
    var el = $('lula-escribiendo');
    if (mostrar && !el) {
      el = document.createElement('div');
      el.id = 'lula-escribiendo';
      el.className = 'lula-msg ella lula-typing';
      el.setAttribute('aria-label', 'Lula está escribiendo');
      el.innerHTML = '<span></span><span></span><span></span>';
      lista.appendChild(el);
      lista.scrollTop = lista.scrollHeight;
    } else if (!mostrar && el) {
      el.remove();
    }
  }

  function cargarHistorial() {
    if (cargado) return Promise.resolve();
    cargado = true;
    return fetch(raiz.dataset.historial, { credentials: 'same-origin' })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        lista.innerHTML = '';
        burbuja('asistente', SALUDO);
        (d.mensajes || []).forEach(function (m) { burbuja(m.rol, m.texto); });
        $('lula-sugerencias').hidden = (d.mensajes || []).length > 0;
      })
      .catch(function () { burbuja('asistente', SALUDO); });
  }

  function abrir() {
    panel.hidden = false;
    raiz.classList.add('abierto');
    abrirBtn.setAttribute('aria-expanded', 'true');
    cargarHistorial().then(function () { entrada.focus(); });
  }

  function cerrar() {
    panel.hidden = true;
    raiz.classList.remove('abierto');
    abrirBtn.setAttribute('aria-expanded', 'false');
    abrirBtn.focus();
  }

  // En el cotizador, Lula recibe lo que ya está escrito en el formulario para no volver a preguntarlo.
  function formularioCotizador() {
    var f = document.getElementById('form-cotizar');
    if (!f) return null;
    var valor = function (nombre) {
      var el = f.querySelector('[name="' + nombre + '"]:checked') || f.querySelector('[name="' + nombre + '"]:not([type=radio]):not([type=checkbox])');
      return el ? el.value : '';
    };
    var d = {};
    ['origen', 'destino', 'peso', 'largo', 'ancho', 'alto', 'caja', 'tipo_envio', 'tipo_entrega'].forEach(function (k) { d[k] = valor(k); });
    var co2 = f.querySelector('[name="compensar"]');
    d.compensar = co2 && co2.checked ? 'sí' : '';
    return d;
  }

  function contextoPagina(extra) {
    var c = { pagina: pagina, guia: guiaPagina };
    if (pagina === 'cotizador') c.formulario = formularioCotizador();
    for (var k in (extra || {})) c[k] = extra[k];
    return c;
  }

  // Chat de texto: una respuesta completa por mensaje.
  function enviar(texto) {
    texto = (texto || '').trim();
    if (!texto || ocupado) return;
    if (conversacion) { enviarEnVivo(texto); entrada.value = ''; ajustarAltura(); return; }
    ocupado = true;
    $('lula-sugerencias').hidden = true;
    burbuja('cliente', texto);
    entrada.value = '';
    ajustarAltura();
    escribiendo(true);
    fetch(raiz.dataset.api, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': raiz.dataset.csrf },
      body: JSON.stringify({ texto: texto, canal: 'web', contexto: contextoPagina() })
    })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        escribiendo(false);
        if (!d.ok) { burbuja('asistente', d.error || 'No pude responder. Intenta de nuevo.', 'error'); return; }
        burbuja('asistente', d.texto);
        if (d.escalado) burbuja('asistente', 'Tu caso ya está con una persona del equipo.', 'nota');
        (d.acciones || []).forEach(aplicarAccion);
      })
      .catch(function () {
        escribiendo(false);
        burbuja('asistente', 'Parece que se perdió la conexión. Revisa tu internet e intenta de nuevo.', 'error');
      })
      .finally(function () { ocupado = false; entrada.focus(); });
  }

  // ------------------------------------------------------------------ Acciones de Lula en el sitio
  // Lula puede llenar el cotizador, pasar a la cotización final y llenar los datos de envío. Lo hace
  // enviando los mismos formularios que llenaría el cliente (el servidor valida todo igual) y cambiando
  // solo el contenido de la página, para que la conversación por voz no se corte. Nunca paga: el pago
  // lo hace el cliente con su propio toque en «Pagar».
  var colaAcciones = Promise.resolve();

  function aplicarAccion(a) {
    if (!a) return;
    if (a.tipo === 'resultado') { colaAcciones = colaAcciones.then(function () { return enviarFormulario(raiz.dataset.calcular, a.campos); }); return; }
    if (a.tipo === 'contactos') { colaAcciones = colaAcciones.then(function () { return enviarFormulario(raiz.dataset.completar, a.campos); }); return; }
    if (a.tipo !== 'cotizador') return;
    if (window.balulaCotizador && document.getElementById('form-cotizar')) {  // ya está en el cotizador
      window.balulaCotizador.llenar(a.datos || {});
      burbuja('asistente', 'Listo, llené el cotizador con estos datos.', 'nota');
      return;
    }
    if (!/^\/app\/\?/.test(a.url || '')) return;  // solo enlaces internos al cotizador
    var div = document.createElement('div');
    div.className = 'lula-msg ella lula-accion';
    var enlace = document.createElement('a');
    enlace.href = a.url;
    enlace.className = 'btn btn-primary btn-sm';
    enlace.innerHTML = '<i class="fa-solid fa-calculator me-1"></i> Abrir el cotizador con estos datos';
    enlace.addEventListener('click', function () { try { sessionStorage.setItem(CLAVE_REABRIR, '1'); } catch (e) { /* privado */ } });
    div.appendChild(enlace);
    lista.appendChild(div);
    lista.scrollTop = lista.scrollHeight;
  }

  function enviarFormulario(url, campos) {
    if (!url || !campos) return Promise.resolve();
    var datos = new FormData();
    datos.append('_csrf', raiz.dataset.csrf);
    Object.keys(campos).forEach(function (k) { datos.append(k, campos[k] == null ? '' : String(campos[k])); });
    return fetch(url, { method: 'POST', body: datos, credentials: 'same-origin' })
      .then(function (r) { return r.text().then(function (html) { cambiarPagina(html, r.url); }); })
      .catch(function () { burbuja('asistente', 'No pude abrir el siguiente paso. Revisa tu conexión.', 'error'); });
  }

  function cambiarPagina(html, url) {
    var doc = new DOMParser().parseFromString(html, 'text/html');
    var nuevo = doc.getElementById('contenido'), actual = document.getElementById('contenido');
    if (!nuevo || !actual) { window.location.href = url; return; }
    actual.innerHTML = nuevo.innerHTML;
    document.title = doc.title;
    document.body.className = doc.body.className;
    var pieNuevo = doc.querySelector('body > footer'), pieActual = document.querySelector('body > footer');
    if (pieNuevo && pieActual) pieActual.replaceWith(document.importNode(pieNuevo, true));
    var lulaNueva = doc.getElementById('lula');
    if (lulaNueva) {
      pagina = lulaNueva.dataset.pagina || '';
      guiaPagina = lulaNueva.dataset.guia || '';
      raiz.dataset.csrf = lulaNueva.dataset.csrf || raiz.dataset.csrf;
    }
    try { if (url && url !== location.href) history.pushState({ lula: true }, '', url); } catch (e) { /* nada */ }
    window.scrollTo({ top: 0, behavior: 'smooth' });
    correrScripts(doc);
  }

  // Los <script> de la página nueva (p. ej. el mapa de la cotización) no corren solos al cambiar el contenido.
  function correrScripts(doc) {
    var cargados = Array.prototype.map.call(document.scripts, function (s) { return s.getAttribute('src'); });
    Array.prototype.forEach.call(doc.body.querySelectorAll('script'), function (viejo) {
      if (viejo.closest('#lula')) return;
      var src = viejo.getAttribute('src');
      if (src && cargados.indexOf(src) >= 0) return;
      if (src && /maps\.googleapis\.com/.test(src) && window.google && window.google.maps) {
        var cb = (src.match(/[?&]callback=([\w.]+)/) || [])[1];  // Maps ya está cargado: solo llamar al callback
        setTimeout(function () { if (cb && typeof window[cb] === 'function') window[cb](); }, 0);
        return;
      }
      var s = document.createElement('script');
      if (src) { s.src = src; s.async = true; } else { s.textContent = viejo.textContent; }
      document.body.appendChild(s);
    });
  }

  // Mientras el cliente esté en el cotizador, avisar que sigue ahí: un pedido solo se borra si lo abandona.
  setInterval(function () {
    if (location.pathname.indexOf('/app/') === 0 && document.visibilityState === 'visible') {
      fetch('/app/sigo-aqui', { credentials: 'same-origin' }).catch(function () { /* sin conexión */ });
    }
  }, 45000);

  window.addEventListener('popstate', function (e) { if (e.state && e.state.lula) location.reload(); });

  function ajustarAltura() {
    entrada.style.height = 'auto';
    entrada.style.height = Math.min(entrada.scrollHeight, 120) + 'px';
  }

  abrirBtn.addEventListener('click', function () { panel.hidden ? abrir() : cerrar(); });
  $('lula-cerrar').addEventListener('click', cerrar);
  $('lula-nueva').addEventListener('click', function () {
    fetch(raiz.dataset.reiniciar, { method: 'POST', credentials: 'same-origin', headers: { 'X-CSRF-Token': raiz.dataset.csrf } })
      .finally(function () { cargado = false; $('lula-sugerencias').hidden = false; try { sessionStorage.removeItem('lula-saludo'); } catch (e) { /* nada */ } cargarHistorial(); });
  });
  form.addEventListener('submit', function (e) { e.preventDefault(); enviar(entrada.value); });
  entrada.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); enviar(entrada.value); }
  });
  entrada.addEventListener('input', ajustarAltura);
  panel.addEventListener('keydown', function (e) { if (e.key === 'Escape') cerrar(); });
  $('lula-sugerencias').addEventListener('click', function (e) {
    var b = e.target.closest('button[data-texto]');
    if (b) enviar(b.dataset.texto);
  });

  // ------------------------------------------------------------------ Voz
  // Dos formas de hablar con Lula (se cambia con el botón de audífonos):
  //  'nota'    (predeterminada): como nota de voz. Se mantiene presionado el micrófono mientras se habla
  //            (o se toca, se habla y se vuelve a tocar). Solo cuenta lo dicho con el botón presionado, así
  //            que no le afecta el ruido de la sala ni su propia voz saliendo por una bocina. Presionarlo
  //            mientras Lula habla la interrumpe.
  //  'llamada' (manos libres): el micrófono se abre solo cuando Lula termina de hablar. Para lugares sin
  //            ruido y con audífonos.
  // En las dos, Lula responde en tiempo real: habla con la primera frase mientras escribe el resto y dice
  // algo corto mientras hace tareas. Voz a texto: Web Speech API del navegador. Texto a voz: audio natural
  // del servidor (Google), frase por frase; si no está configurado, la mejor voz en español del navegador.
  var Reconocimiento = window.SpeechRecognition || window.webkitSpeechRecognition;
  var sintesis = window.speechSynthesis;
  var micBtn = $('lula-mic'), vozBtn = $('lula-voz');
  var conversacion = false, estado = 'inactivo';
  var reconocedor = null, escuchandoMic = false, reinicios = 0;
  var dichoFinal = '', dichoParcial = '', temporizadorSilencio = null;
  var SILENCIO_MS = 800;
  var ESPERA_MS = 1300;                // si Lula no ha dicho nada en este tiempo, el celular dice "déjame ver"
  var CLAVE_SALUDO = 'lula-saludo';
  var esperas = [], siguienteEspera = 0;
  var reproductor = new Audio();       // un solo reproductor: los celulares lo "desbloquean" con el primer toque
  var cola = [], sonando = false, vigilante = null, recienDicho = '', finDeHabla = 0;
  var turnoActual = null, cadenaTurnos = Promise.resolve(), fueInterrumpida = false;
  var modo = 'nota', grabando = false, presionado = false, presionInicio = 0, porToque = false;
  var enviada = true, finGrabacion = null, sinVozTimer = null, desbloqueado = false;
  try { if (localStorage.getItem('lula-modo') === 'llamada') modo = 'llamada'; } catch (e) { /* privado */ }
  var voces = [];

  function cargarVoces() { if (sintesis) voces = sintesis.getVoices(); }
  if (sintesis) { cargarVoces(); if ('onvoiceschanged' in sintesis) sintesis.onvoiceschanged = cargarVoces; }

  function vozPreferida() {
    var es = voces.filter(function (v) { return /^es(-|_)/i.test(v.lang); });
    var puntaje = function (v) {
      var p = 0;
      if (/natural|neural|online/i.test(v.name)) p += 20;  // voces neuronales (p. ej. "Dalia Online (Natural)" en Edge)
      if (/es(-|_)MX/i.test(v.lang)) p += 10;
      if (/es(-|_)US/i.test(v.lang)) p += 5;
      if (/dalia|paulina|google/i.test(v.name)) p += 3;
      return p;
    };
    return es.sort(function (a, b) { return puntaje(b) - puntaje(a); })[0] || null;
  }

  function textoParaHablar(t) {
    return t.replace(/\*\*/g, '')
      .replace(/\/evidencia\/[A-Za-z0-9_-]+/g, 'el enlace que te dejé en el chat')
      .replace(/https?:\/\/\S+/g, 'el enlace del chat')
      .replace(/\bBLL-([0-9A-F]{4})([0-9A-F]{4})\b/g, function (_, a, b) { return 'B L L, ' + a.split('').join(' ') + ', ' + b.split('').join(' '); })
      .replace(/[•·#>_`*]/g, ' ');
  }

  function enReposo() { return modo === 'llamada' ? 'escuchando' : 'listo'; }

  // Lula terminó de trabajar y de hablar: en modo llamada se vuelve a encender el micrófono.
  function reposo() {
    ponerEstado(grabando ? 'escuchando' : enReposo());
    if (modo === 'llamada' && conversacion) setTimeout(abrirMicrofono, 350);  // deja que se apague el eco de la bocina
  }

  // En modo llamada el micrófono se apaga en cuanto el cliente termina de pedir algo y no se vuelve a
  // encender hasta que Lula termina: así no oye su propia voz ni el ruido de la sala mientras trabaja.
  function silenciarMicrofono() {
    clearTimeout(temporizadorSilencio);
    if (reconocedor && escuchandoMic) { reconocedor.onend = null; try { reconocedor.abort(); } catch (e) { /* nada */ } }
    escuchandoMic = false;
  }

  function ponerEstado(nuevo) {
    estado = nuevo;
    var textos = modo === 'llamada'
      ? { escuchando: 'Te escucho…', pensando: 'Trabajando en ello… (micrófono en silencio)',
          hablando: 'Hablando… (micrófono en silencio · tócalo para interrumpir)' }
      : { escuchando: 'Te escucho… suelta para enviar', pensando: 'Trabajando en ello…',
          hablando: 'Hablando… (presiona el micrófono para interrumpir)', listo: 'Mantén presionado el micrófono para hablar' };
    $('lula-estado').textContent = conversacion ? (textos[nuevo] || 'Voz activa') : 'Atención a clientes · en línea';
    raiz.classList.toggle('en-llamada', conversacion);
    var activo = modo === 'llamada' ? conversacion : grabando;
    micBtn.classList.toggle('activo', activo);
    micBtn.setAttribute('aria-pressed', activo ? 'true' : 'false');
    micBtn.title = modo === 'llamada'
      ? (conversacion ? 'Terminar la llamada con Lula' : 'Llamar a Lula (manos libres)')
      : 'Mantén presionado para hablar con Lula';
    $('lula-escuchando').hidden = !(conversacion && nuevo === 'escuchando');
    var mudo = modo === 'llamada' && conversacion && (nuevo === 'pensando' || nuevo === 'hablando');
    var icono = micBtn.querySelector('i');
    if (icono) icono.className = 'fa-solid ' + (mudo ? 'fa-microphone-slash' : 'fa-microphone');
  }

  // ----- Reproducción frase por frase
  function encolarFrase(texto, url) {
    var item = { texto: texto, audio: null };
    if (url) {  // se descarga ya, mientras suena la frase anterior
      item.audio = fetch(url, { credentials: 'same-origin' })
        .then(function (r) { if (!r.ok) throw new Error('audio'); return r.blob(); })
        .then(function (b) { return URL.createObjectURL(b); })
        .catch(function () { return null; });
    }
    cola.push(item);
    siguienteFrase();
  }

  function siguienteFrase() {
    if (sonando || !conversacion) return;
    var item = cola.shift();
    if (!item) {
      if (!turnoActual || turnoActual.terminado) reposo();
      else ponerEstado('pensando');
      return;
    }
    sonando = true;
    ponerEstado('hablando');
    recienDicho = (recienDicho + ' ' + item.texto).slice(-600);
    var listo = function () { clearTimeout(vigilante); sonando = false; finDeHabla = Date.now(); siguienteFrase(); };
    (item.audio || Promise.resolve(null)).then(function (blobUrl) {
      if (!sonando) return;  // la interrumpieron mientras se descargaba
      if (!blobUrl) { hablarConNavegador(item.texto, listo); return; }
      reproductor.onended = function () { if (!item.fija) URL.revokeObjectURL(blobUrl); listo(); };
      reproductor.onerror = function () { hablarConNavegador(item.texto, listo); };
      reproductor.src = blobUrl;
      var p = reproductor.play();
      if (p && p.catch) p.catch(function () { hablarConNavegador(item.texto, listo); });
      vigilante = setTimeout(listo, 4000 + item.texto.length * 120);  // por si el audio nunca avisa que terminó
    });
  }

  function hablarConNavegador(texto, alTerminar) {
    if (!sintesis) { alTerminar(); return; }
    var u = new SpeechSynthesisUtterance(textoParaHablar(texto));
    var v = vozPreferida();
    if (v) u.voice = v;
    u.lang = v ? v.lang : 'es-MX';
    u.rate = 1.05;
    u.onend = u.onerror = alTerminar;
    sintesis.speak(u);
    clearTimeout(vigilante);
    vigilante = setTimeout(alTerminar, 4000 + texto.length * 120);
  }

  function callar() {
    clearTimeout(vigilante);
    cola = [];
    sonando = false;
    reproductor.onended = reproductor.onerror = null;
    try { reproductor.pause(); } catch (e) { /* nada */ }
    if (sintesis) sintesis.cancel();
  }

  function nuevoReconocedor() {
    var r = new Reconocimiento();
    r.lang = 'es-MX';
    r.interimResults = true;
    r.continuous = true;
    r.onerror = function (e) {
      if (e.error === 'not-allowed' || e.error === 'service-not-allowed') {
        terminarConversacion();
        burbuja('asistente', 'No tengo permiso para usar el micrófono. Actívalo en el candado de la barra de direcciones o escríbeme.', 'error');
      }
    };
    return r;
  }

  function leerResultados(e) {
    var finales = '', parcial = '';
    for (var i = e.resultIndex; i < e.results.length; i++) {
      if (e.results[i].isFinal) finales += e.results[i][0].transcript + ' ';
      else parcial += e.results[i][0].transcript;
    }
    return [finales, parcial];
  }

  // Primer toque: deja listo el sonido en el celular (solo suena lo que empieza con un toque del usuario).
  function activarVoz() {
    if (!conversacion) { conversacion = true; precargarEsperas(); }
    if (desbloqueado) return;
    desbloqueado = true;
    reproductor.onended = reproductor.onerror = null;
    reproductor.src = silencio();
    var q = reproductor.play();
    if (q && q.catch) q.catch(function () { /* nada */ });
  }

  // ----- Modo nota de voz
  function empezarAGrabar() {
    if (grabando) return;
    if (sonando || (turnoActual && !turnoActual.terminado)) interrumpir();
    grabando = true;
    enviada = false;
    porToque = false;
    dichoFinal = dichoParcial = '';
    $('lula-parcial').textContent = 'Te escucho…';
    ponerEstado('escuchando');
    reconocedor = nuevoReconocedor();
    reconocedor.onresult = function (e) {
      var r = leerResultados(e);
      dichoFinal += r[0];
      dichoParcial = r[1];
      var todo = (dichoFinal + dichoParcial).trim();
      $('lula-parcial').textContent = todo || 'Te escucho…';
      if (porToque && todo) {  // modo toque: termina solo cuando deja de hablar
        clearTimeout(temporizadorSilencio);
        temporizadorSilencio = setTimeout(dejarDeGrabar, 1200);
      }
    };
    reconocedor.onend = function () {
      if (grabando) {  // el navegador cortó mientras sigue presionado: seguir escuchando
        try { reconocedor.start(); return; } catch (err) { grabando = false; }
      }
      enviarGrabacion();
    };
    try { reconocedor.start(); } catch (err) { grabando = false; ponerEstado(enReposo()); }
  }

  function dejarDeGrabar() {
    if (!grabando) return;
    grabando = false;
    clearTimeout(temporizadorSilencio);
    clearTimeout(sinVozTimer);
    ponerEstado('pensando');
    try { reconocedor.stop(); } catch (e) { /* ya detenido */ }
    clearTimeout(finGrabacion);
    finGrabacion = setTimeout(enviarGrabacion, 1500);  // por si el navegador no avisa que terminó
  }

  function enviarGrabacion() {
    clearTimeout(finGrabacion);
    if (enviada) return;
    enviada = true;
    grabando = false;
    var dicho = (dichoFinal + ' ' + dichoParcial).trim();
    dichoFinal = dichoParcial = '';
    $('lula-parcial').textContent = 'Te escucho…';
    if (dicho.length < 2) { ponerEstado(enReposo()); return; }
    enviarEnVivo(dicho);
  }

  function presionar(e) {
    if (modo !== 'nota') return;
    e.preventDefault();
    activarVoz();
    if (grabando && porToque) { dejarDeGrabar(); return; }  // segundo toque: enviar
    try { micBtn.setPointerCapture(e.pointerId); } catch (err) { /* nada */ }  // que no se suelte si el dedo se mueve un poco
    presionado = true;
    presionInicio = Date.now();
    empezarAGrabar();
  }

  function soltar() {
    if (modo !== 'nota' || !presionado) return;
    presionado = false;
    if (Date.now() - presionInicio < 400) {  // fue un toque: escucha hasta otro toque o hasta que se calle
      porToque = true;
      clearTimeout(sinVozTimer);
      sinVozTimer = setTimeout(function () { if (grabando && !(dichoFinal + dichoParcial).trim()) dejarDeGrabar(); }, 8000);
      return;
    }
    dejarDeGrabar();
  }

  // ----- Modo llamada (manos libres): escucha solo cuando Lula no está hablando ni trabajando
  function abrirMicrofono() {
    if (!Reconocimiento || !conversacion || modo !== 'llamada' || escuchandoMic) return;
    if (estado === 'pensando' || estado === 'hablando') return;  // sigue en silencio hasta que Lula termine
    reconocedor = nuevoReconocedor();
    reconocedor.onresult = function (e) {
      var r = leerResultados(e);
      reinicios = 0;
      // Mientras Lula habla o trabaja no se escucha: así no se responde a sí misma ni al ruido de la sala.
      if (estado === 'hablando' || estado === 'pensando' || Date.now() - finDeHabla < 700) { dichoFinal = dichoParcial = ''; return; }
      dichoFinal += r[0];
      dichoParcial = r[1];
      var todo = (dichoFinal + dichoParcial).trim();
      if (!todo) return;
      $('lula-parcial').textContent = todo;
      clearTimeout(temporizadorSilencio);
      temporizadorSilencio = setTimeout(terminoDeHablar, SILENCIO_MS);
    };
    reconocedor.onend = function () {
      escuchandoMic = false;
      if (!conversacion || modo !== 'llamada') return;
      // El navegador corta la escucha cada tanto (sobre todo en Android): se vuelve a abrir sola.
      if (++reinicios <= 60) setTimeout(abrirMicrofono, 150);
      else { terminarConversacion(); burbuja('asistente', 'Pausé la llamada por falta de actividad. Toca el micrófono cuando quieras seguir.', 'nota'); }
    };
    try { reconocedor.start(); escuchandoMic = true; } catch (err) { setTimeout(abrirMicrofono, 400); }
  }

  function terminoDeHablar() {
    var dicho = (dichoFinal + ' ' + dichoParcial).trim();
    dichoFinal = dichoParcial = '';
    $('lula-parcial').textContent = 'Te escucho…';
    if (dicho.length < 2) return;
    silenciarMicrofono();
    ponerEstado('pensando');
    enviarEnVivo(dicho);
  }

  function interrumpir() {
    if (turnoActual && !turnoActual.terminado) fueInterrumpida = true;
    if (sonando) fueInterrumpida = true;
    if (turnoActual) turnoActual.silenciado = true;
    callar();
    reposo();
  }

  // ----- Un turno en tiempo real (la respuesta llega por partes)
  function enviarEnVivo(texto) {
    $('lula-sugerencias').hidden = true;
    burbuja('cliente', texto);
    if (turnoActual && !turnoActual.terminado) {  // habló antes de que Lula terminara: se calla y atiende lo nuevo
      turnoActual.silenciado = true;
      fueInterrumpida = true;
      callar();
      ponerEstado('pensando');
    }
    cadenaTurnos = cadenaTurnos.then(function () { return turno(texto); });
  }

  function turno(texto) {
    var t = { silenciado: false, terminado: false, globo: null, texto: '', hablo: false, relleno: false };
    turnoActual = t;
    if (!sonando) ponerEstado('pensando');
    // Si el modelo tarda, Lula dice algo corto ya grabado para que no haya silencio.
    var esperaTimer = setTimeout(function () {
      if (t.hablo || t.silenciado || t.terminado || !conversacion || sonando || !esperas.length) return;
      t.relleno = true;
      t.hablo = true;
      var e = esperas[siguienteEspera++ % esperas.length];
      cola.push({ texto: e.texto, audio: Promise.resolve(e.url) , fija: true });
      siguienteFrase();
    }, ESPERA_MS);
    escribiendo(true);
    var extra = fueInterrumpida ? { interrumpido: true } : {};
    fueInterrumpida = false;

    function procesar(ev) {
      if (ev.tipo === 'texto') {
        escribiendo(false);
        t.texto += ev.texto;
        if (!t.globo) t.globo = burbuja('asistente', '');
        t.globo.innerHTML = formatear(t.texto.trim());
        lista.scrollTop = lista.scrollHeight;
      } else if (ev.tipo === 'frase') {
        if (ev.relleno && t.relleno) return;  // ya dijo una frase de espera
        t.hablo = true;
        if (!t.silenciado && conversacion) encolarFrase(ev.texto, ev.audio);
      } else if (ev.tipo === 'accion') {
        aplicarAccion(ev.accion);
      } else if (ev.tipo === 'fin') {
        if (ev.escalado) burbuja('asistente', 'Tu caso ya está con una persona del equipo.', 'nota');
        if (ev.error && !t.texto) falla('Tuve un problema para responder, ¿me lo repites?');
      }
    }

    function falla(msg) {
      escribiendo(false);
      burbuja('asistente', msg, 'error');
      if (!t.silenciado && conversacion) encolarFrase(msg, null);
    }

    return fetch(raiz.dataset.enVivo, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': raiz.dataset.csrf },
      body: JSON.stringify({ texto: texto, contexto: contextoPagina(extra) })
    }).then(function (r) {
      if (!r.ok || !r.body || !/event-stream/.test(r.headers.get('Content-Type') || '')) {
        return r.json().then(function (d) { falla(d.error || 'No pude responder. Intenta de nuevo.'); },
                             function () { falla('No pude responder. Intenta de nuevo.'); });
      }
      var lector = r.body.getReader(), decodificador = new TextDecoder(), resto = '';
      function leer() {
        return lector.read().then(function (paso) {
          resto += decodificador.decode(paso.value || new Uint8Array(), { stream: !paso.done });
          var partes = resto.split('\n\n');
          resto = partes.pop();
          partes.forEach(function (p) {
            var linea = p.split('\n').filter(function (l) { return l.indexOf('data: ') === 0; }).map(function (l) { return l.slice(6); }).join('');
            if (!linea) return;
            try { procesar(JSON.parse(linea)); } catch (e) { /* evento incompleto */ }
          });
          if (!paso.done) return leer();
        });
      }
      return leer();
    }).catch(function () {
      falla('Se perdió la conexión, ¿me lo repites?');
    }).then(function () {
      clearTimeout(esperaTimer);
      escribiendo(false);
      t.terminado = true;
      if (!sonando && cola.length === 0 && conversacion && !grabando) reposo();
      return colaAcciones;
    });
  }

  // ----- Inicio y fin de la llamada
  function urlFija(clave) { return (raiz.dataset.fijas || '').replace('CLAVE', clave); }

  // Descarga una vez las frases de espera para que suenen al instante.
  function precargarEsperas() {
    if (esperas.length) return;
    var textos = ['Mmm, déjame ver.', 'A ver, un segundito.', 'Va, ya te digo.'];
    textos.forEach(function (texto, i) {
      fetch(urlFija('espera' + i), { credentials: 'same-origin' })
        .then(function (r) { if (!r.ok) throw new Error('sin audio'); return r.blob(); })
        .then(function (b) { esperas.push({ texto: texto, url: URL.createObjectURL(b) }); })
        .catch(function () { /* sin voz natural: no hay frases de espera */ });
    });
  }

  // Audio en silencio de un instante: desbloquea el sonido en el celular sin volver a saludar.
  function silencio() {
    var n = 800, b = new ArrayBuffer(44 + n), v = new DataView(b);
    var esc = function (o, t) { for (var i = 0; i < t.length; i++) v.setUint8(o + i, t.charCodeAt(i)); };
    esc(0, 'RIFF'); v.setUint32(4, 36 + n, true); esc(8, 'WAVEfmt '); v.setUint32(16, 16, true);
    v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, 8000, true); v.setUint32(28, 8000, true);
    v.setUint16(32, 1, true); v.setUint16(34, 8, true); esc(36, 'data'); v.setUint32(40, n, true);
    for (var i = 0; i < n; i++) v.setUint8(44 + i, 128);
    return URL.createObjectURL(new Blob([b], { type: 'audio/wav' }));
  }

  function iniciarConversacion() {
    conversacion = true;
    desbloqueado = true;
    reinicios = 0;
    if (panel.hidden) abrir();
    precargarEsperas();
    var yaSaludo = false;
    try { yaSaludo = !!sessionStorage.getItem(CLAVE_SALUDO); sessionStorage.setItem(CLAVE_SALUDO, '1'); } catch (e) { /* privado */ }
    if (yaSaludo) {
      // Segunda vez en adelante: sin saludo, directo a escuchar (el audio mudo deja listo el sonido).
      reproductor.onended = reproductor.onerror = null;
      reproductor.src = silencio();
      var q = reproductor.play();
      if (q && q.catch) q.catch(function () { /* nada */ });
      abrirMicrofono();
      ponerEstado('escuchando');
      return;
    }
    recienDicho = 'Hola, soy Lula. Te escucho, ¿en qué te ayudo?';
    // El saludo suena en este mismo toque: así el celular permite que Lula hable durante toda la llamada.
    sonando = true;
    ponerEstado('hablando');
    var listo = function () { clearTimeout(vigilante); sonando = false; finDeHabla = Date.now(); abrirMicrofono(); siguienteFrase(); };
    reproductor.onended = listo;
    reproductor.onerror = function () { hablarConNavegador(recienDicho, listo); };
    reproductor.src = urlFija('saludo');
    var p = reproductor.play();
    if (p && p.catch) p.catch(function () { if (sonando) hablarConNavegador(recienDicho, listo); });
    vigilante = setTimeout(listo, 8000);
  }

  function terminarConversacion() {
    conversacion = false;
    grabando = presionado = false;
    enviada = true;
    clearTimeout(temporizadorSilencio);
    clearTimeout(sinVozTimer);
    dichoFinal = dichoParcial = '';
    if (turnoActual) turnoActual.silenciado = true;
    if (reconocedor) { reconocedor.onend = null; try { reconocedor.abort(); } catch (e) { /* nada */ } }
    escuchandoMic = false;
    callar();
    ponerEstado('inactivo');
  }

  function mostrarModo() {
    vozBtn.classList.toggle('activo', modo === 'llamada');
    vozBtn.setAttribute('aria-pressed', modo === 'llamada' ? 'true' : 'false');
    vozBtn.title = modo === 'llamada' ? 'Modo llamada activo (toca para volver a nota de voz)' : 'Cambiar a modo llamada (manos libres)';
    entrada.placeholder = modo === 'llamada' ? 'Escribe o toca el micrófono…' : 'Escribe o mantén presionado el micrófono…';
    ponerEstado(conversacion ? enReposo() : 'inactivo');
  }

  if (Reconocimiento) {
    micBtn.hidden = false;
    vozBtn.hidden = false;
    micBtn.addEventListener('pointerdown', presionar);
    micBtn.addEventListener('pointerup', soltar);
    micBtn.addEventListener('pointercancel', soltar);
    micBtn.addEventListener('pointerleave', soltar);
    micBtn.addEventListener('contextmenu', function (e) { e.preventDefault(); });
    micBtn.addEventListener('click', function (e) {
      if (modo === 'nota') {  // con teclado (Enter/espacio) funciona como toque: empieza y termina
        if (e.detail === 0) { activarVoz(); grabando ? dejarDeGrabar() : (empezarAGrabar(), porToque = true); }
        return;
      }
      if (!conversacion) { iniciarConversacion(); return; }
      if (estado === 'hablando' || estado === 'pensando') { interrumpir(); return; }  // tocarla la interrumpe
      terminarConversacion();
    });
    vozBtn.addEventListener('click', function () {
      terminarConversacion();
      modo = modo === 'llamada' ? 'nota' : 'llamada';
      try { localStorage.setItem('lula-modo', modo); } catch (e) { /* privado */ }
      mostrarModo();
      burbuja('asistente', modo === 'llamada'
        ? 'Modo llamada: toca el micrófono y habla sin presionar nada. Funciona mejor con audífonos y en un lugar sin ruido.'
        : 'Modo nota de voz: mantén presionado el micrófono mientras hablas y suéltalo para enviar (o tócalo, habla y tócalo otra vez).', 'nota');
    });
    mostrarModo();
  }
  $('lula-cerrar').addEventListener('click', terminarConversacion);
  // Al llegar al cotizador desde el botón de Lula, el chat sigue abierto donde se quedó.
  try {
    if (sessionStorage.getItem(CLAVE_REABRIR)) { sessionStorage.removeItem(CLAVE_REABRIR); abrir(); }
  } catch (e) { /* almacenamiento no disponible */ }
  document.querySelectorAll('[data-abrir-lula]').forEach(function (el) {
    el.addEventListener('click', function (e) { e.preventDefault(); abrir(); });
  });
})();
