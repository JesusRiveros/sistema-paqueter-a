/* Balula Express — widget del asistente Lula (chat de texto y conversación por voz) */
(function () {
  'use strict';
  var raiz = document.getElementById('lula');
  if (!raiz) return;

  var $ = function (id) { return document.getElementById(id); };
  var panel = $('lula-panel'), lista = $('lula-mensajes'), form = $('lula-form'), entrada = $('lula-texto');
  var abrirBtn = $('lula-abrir');
  var cargado = false, ocupado = false;
  var hablarRespuesta = function () {};  // se reemplaza en la sección de voz
  var pagina = raiz.dataset.pagina || '', guiaPagina = raiz.dataset.guia || '';
  var SALUDO = pagina === 'rastreo' && guiaPagina
    ? '¡Hola! Soy Lula 👋 Veo que estás revisando la guía ' + guiaPagina + '. ¿Te ayudo con algo de este envío?'
    : pagina === 'cotizador'
      ? '¡Hola! Soy Lula 👋 Dime qué quieres enviar, de dónde a dónde, y yo lleno el cotizador por ti.'
      : '¡Hola! Soy Lula, de Balula Express 👋 ¿En qué te puedo ayudar hoy? Puedo rastrear tu paquete, cotizar un envío o ayudarte con cualquier problema.';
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

  function enviar(texto, canal) {
    canal = canal || 'web';
    texto = (texto || '').trim();
    if (!texto || ocupado) return;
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
      body: JSON.stringify({ texto: texto, canal: canal, contexto: { pagina: pagina, guia: guiaPagina } })
    })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        escribiendo(false);
        if (!d.ok) {
          var err = d.error || 'No pude responder. Intenta de nuevo.';
          burbuja('asistente', err, 'error');
          if (canal === 'voz') hablarRespuesta(err, null);
          return;
        }
        burbuja('asistente', d.texto);
        if (d.escalado) burbuja('asistente', 'Tu caso ya está con una persona del equipo.', 'nota');
        (d.acciones || []).forEach(aplicarAccion);
        if (canal === 'voz') hablarRespuesta(d.texto, d.audio);
      })
      .catch(function () {
        escribiendo(false);
        burbuja('asistente', 'Parece que se perdió la conexión. Revisa tu internet e intenta de nuevo.', 'error');
        if (canal === 'voz') hablarRespuesta('Se perdió la conexión, ¿me lo repites?', null);
      })
      .finally(function () { ocupado = false; if (canal !== 'voz') entrada.focus(); });
  }

  // Acciones que pide Lula al sitio (p. ej. llenar el cotizador con lo que se cotizó en el chat).
  function aplicarAccion(a) {
    if (!a || a.tipo !== 'cotizador') return;
    if (window.balulaCotizador) {           // ya está en el cotizador: se llena en vivo
      window.balulaCotizador.llenar(a.datos || {});
      burbuja('asistente', 'Listo, llené el cotizador con estos datos. Elige el empaque y cómo nos entregas el paquete.', 'nota');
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

  function ajustarAltura() {
    entrada.style.height = 'auto';
    entrada.style.height = Math.min(entrada.scrollHeight, 120) + 'px';
  }

  abrirBtn.addEventListener('click', function () { panel.hidden ? abrir() : cerrar(); });
  $('lula-cerrar').addEventListener('click', cerrar);
  $('lula-nueva').addEventListener('click', function () {
    fetch(raiz.dataset.reiniciar, { method: 'POST', credentials: 'same-origin', headers: { 'X-CSRF-Token': raiz.dataset.csrf } })
      .finally(function () { cargado = false; $('lula-sugerencias').hidden = false; cargarHistorial(); });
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

  // ------------------------------------------------------------------ Voz: conversación continua
  // Un clic al micrófono inicia la conversación: Lula escucha, responde en voz alta y vuelve a escuchar
  // sola, hasta que se vuelve a tocar el micrófono o se cierra el chat. Tocarlo mientras Lula habla la
  // interrumpe. Voz a texto: Web Speech API del navegador. Texto a voz: audio natural del servidor
  // (Google) si está configurado; si no, la mejor voz en español del navegador.
  var Reconocimiento = window.SpeechRecognition || window.webkitSpeechRecognition;
  var sintesis = window.speechSynthesis;
  var micBtn = $('lula-mic'), vozBtn = $('lula-voz');
  var reconocedor = null, conversacion = false, estado = 'inactivo', saludoDado = false;
  var audioActual = null, vigilante = null, temporizadorSilencio = null, reintentos = 0;
  var SILENCIO_MS = 1400;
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

  function ponerEstado(nuevo) {
    estado = nuevo;
    var textos = { escuchando: 'Te escucho…', pensando: 'Pensando…', hablando: 'Hablando… (toca el micrófono para interrumpir)' };
    $('lula-estado').textContent = textos[nuevo] || (conversacion ? 'Conversación por voz activa' : 'Atención a clientes · en línea');
    micBtn.classList.toggle('activo', conversacion);
    micBtn.setAttribute('aria-pressed', conversacion ? 'true' : 'false');
    micBtn.title = !conversacion ? 'Hablar con Lula' : (nuevo === 'hablando' ? 'Interrumpir a Lula' : 'Terminar conversación por voz');
    vozBtn.classList.toggle('activo', conversacion);
    $('lula-escuchando').hidden = nuevo !== 'escuchando';
  }

  function callar() {
    clearTimeout(vigilante);
    if (audioActual) { audioActual.onended = audioActual.onerror = null; audioActual.pause(); audioActual = null; }
    if (sintesis) sintesis.cancel();
  }

  // Cuando Lula termina de hablar, si la conversación sigue, vuelve a escuchar.
  function alTerminarDeHablar() {
    clearTimeout(vigilante);
    audioActual = null;
    if (conversacion) setTimeout(escuchar, 250); else ponerEstado('inactivo');
  }

  function hablarConNavegador(texto) {
    if (!sintesis) { alTerminarDeHablar(); return; }
    sintesis.cancel();
    // Por frases: Chrome deja de hablar a media oración en textos largos y nunca avisa que terminó.
    var frases = textoParaHablar(texto).match(/[^.!?¿¡]+[.!?]*|[¿¡][^?!]+[?!]/g) || [texto];
    var v = vozPreferida();
    frases.forEach(function (f, i) {
      var u = new SpeechSynthesisUtterance(f.trim());
      if (v) u.voice = v;
      u.lang = v ? v.lang : 'es-MX';
      u.rate = 1.05;
      if (i === frases.length - 1) u.onend = u.onerror = alTerminarDeHablar;
      sintesis.speak(u);
    });
    vigilante = setTimeout(alTerminarDeHablar, 4000 + texto.length * 90);  // por si el navegador no avisa
  }

  function hablar(texto, audioB64) {
    callar();
    ponerEstado('hablando');
    if (!audioB64) { hablarConNavegador(texto); return; }
    audioActual = new Audio('data:audio/mpeg;base64,' + audioB64);
    audioActual.onended = alTerminarDeHablar;
    audioActual.onerror = function () { audioActual = null; hablarConNavegador(texto); };
    var p = audioActual.play();
    if (p && p.catch) p.catch(function () { if (audioActual) { audioActual = null; hablarConNavegador(texto); } });
  }

  function escuchar() {
    if (!Reconocimiento || !conversacion || estado === 'escuchando') return;
    callar();
    var final = '', parcial = '', enviado = false;
    reconocedor = new Reconocimiento();
    reconocedor.lang = 'es-MX';
    reconocedor.interimResults = true;
    reconocedor.continuous = true;   // no se corta en la primera pausa
    ponerEstado('escuchando');
    $('lula-parcial').textContent = 'Te escucho…';

    function enviarLoDicho() {
      var dicho = (final + ' ' + parcial).trim();
      if (!dicho || enviado) return;
      enviado = true;
      try { reconocedor.stop(); } catch (e) { /* ya detenido */ }
      ponerEstado('pensando');
      enviar(dicho, 'voz');
    }

    reconocedor.onresult = function (e) {
      parcial = '';
      for (var i = e.resultIndex; i < e.results.length; i++) {
        if (e.results[i].isFinal) final += e.results[i][0].transcript + ' ';
        else parcial += e.results[i][0].transcript;
      }
      reintentos = 0;
      $('lula-parcial').textContent = (final + parcial).trim() || 'Te escucho…';
      clearTimeout(temporizadorSilencio);
      temporizadorSilencio = setTimeout(enviarLoDicho, SILENCIO_MS);  // terminó de hablar
    };
    reconocedor.onerror = function (e) {
      if (e.error === 'not-allowed' || e.error === 'service-not-allowed') {
        terminarConversacion();
        burbuja('asistente', 'No tengo permiso para usar el micrófono. Actívalo en el candado de la barra de direcciones o escríbeme.', 'error');
      }
    };
    reconocedor.onend = function () {
      clearTimeout(temporizadorSilencio);
      if (enviado || !conversacion) return;
      if ((final + parcial).trim()) { enviarLoDicho(); return; }
      // Silencio o corte del navegador: volver a escuchar (con freno para no ciclar sin fin).
      estado = 'inactivo';
      if (++reintentos <= 20) setTimeout(escuchar, 300);
      else { terminarConversacion(); burbuja('asistente', 'Pausé la conversación por voz. Toca el micrófono cuando quieras seguir.', 'nota'); }
    };
    try { reconocedor.start(); } catch (err) { estado = 'inactivo'; setTimeout(escuchar, 500); }
  }

  function iniciarConversacion() {
    conversacion = true;
    reintentos = 0;
    if (saludoDado) { escuchar(); return; }
    saludoDado = true;
    ponerEstado('pensando');
    fetch(raiz.dataset.saludoVoz, { credentials: 'same-origin' })
      .then(function (r) { return r.json(); })
      .then(function (d) { if (conversacion) hablar(d.texto, d.audio); })
      .catch(function () { if (conversacion) hablar('Hola, soy Lula. Te escucho, ¿en qué te ayudo?', null); });
  }

  function terminarConversacion() {
    conversacion = false;
    clearTimeout(temporizadorSilencio);
    if (reconocedor) { reconocedor.onend = null; try { reconocedor.abort(); } catch (e) { /* nada */ } }
    callar();
    ponerEstado('inactivo');
  }
  var detenerTodo = terminarConversacion;

  // Respuesta de Lula a algo dicho por voz (la llama enviar()).
  hablarRespuesta = function (texto, audio) {
    if (conversacion) hablar(texto, audio); else ponerEstado('inactivo');
  };

  if (Reconocimiento) {
    micBtn.hidden = false;
    micBtn.addEventListener('click', function () {
      if (!conversacion) { iniciarConversacion(); return; }
      if (estado === 'hablando') { callar(); escuchar(); return; }  // interrumpir a Lula
      terminarConversacion();
    });
    vozBtn.addEventListener('click', function () { conversacion ? terminarConversacion() : iniciarConversacion(); });
  }
  $('lula-cerrar').addEventListener('click', detenerTodo);
  // Al llegar al cotizador desde el botón de Lula, el chat sigue abierto donde se quedó.
  try {
    if (sessionStorage.getItem(CLAVE_REABRIR)) { sessionStorage.removeItem(CLAVE_REABRIR); abrir(); }
  } catch (e) { /* almacenamiento no disponible */ }
  document.querySelectorAll('[data-abrir-lula]').forEach(function (el) {
    el.addEventListener('click', function (e) { e.preventDefault(); abrir(); });
  });
})();
