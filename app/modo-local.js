/* Modo de prueba fuera de Claude (p. ej. Vercel).
 * Si la página se abre fuera de Claude no existe `claude`, así que aquí se crea uno
 * equivalente que guarda los datos en el navegador del visitante (localStorage).
 * Cada visitante tiene su propia copia con la demostración cargada; nada se comparte.
 * Dentro de Claude este archivo no hace nada. */
(function () {
  if (typeof window.claude !== 'undefined') return;

  const CLAVE = 'crm-modo-local-v1';
  const UID = 'visitante';
  const C = ['config', 'equipo', 'clientes', 'oportunidades', 'actividades', 'agenda', 'presupuestos', 'twin_decisiones', 'documentos'];

  let datos = null;          // {coleccion: {id: doc}}
  const oyentes = [];        // {col, id|null, fn}
  let tGuardar = null, tAvisar = null, avisoLleno = false;
  const cambiadas = new Set();

  const err = (code, message) => Object.assign(new Error(message || code), { code });
  const copia = o => JSON.parse(JSON.stringify(o));
  const nuevoId = () => Date.now().toString(36) + Math.random().toString(36).slice(2, 10);

  function guardar() {
    clearTimeout(tGuardar);
    tGuardar = setTimeout(() => {
      try { localStorage.setItem(CLAVE, JSON.stringify(datos)); }
      catch (e) { if (!avisoLleno) { avisoLleno = true; console.warn('No caben más datos en este navegador', e); } }
    }, 300);
  }
  function avisar(col) {
    cambiadas.add(col);
    clearTimeout(tAvisar);
    tAvisar = setTimeout(() => {
      const cols = [...cambiadas]; cambiadas.clear();
      for (const o of oyentes) if (cols.includes(o.col)) emitir(o);
    }, 30);
  }
  function emitir(o) {
    const col = datos[o.col] || {};
    if (o.id) {
      const d = col[o.id];
      o.fn({ exists: !!d, id: o.id, data: () => (d ? copia(d) : undefined) });
    } else {
      o.fn({ docs: Object.entries(col).map(([id, d]) => ({ id, exists: true, data: () => copia(d) })), size: Object.keys(col).length });
    }
  }

  function docRef(col, id) {
    return {
      id,
      async get() { const d = (datos[col] || {})[id]; return { exists: !!d, id, data: () => (d ? copia(d) : undefined) }; },
      async set(data) { (datos[col] = datos[col] || {})[id] = copia(data); guardar(); avisar(col); },
      async update(data) {
        const c = datos[col] = datos[col] || {};
        if (!c[id]) throw err('not_found', 'No existe el registro');
        c[id] = { ...c[id], ...copia(data) }; guardar(); avisar(col);
      },
      async delete() { if (datos[col]) delete datos[col][id]; guardar(); avisar(col); },
      onSnapshot(fn) { const o = { col, id, fn }; oyentes.push(o); setTimeout(() => emitir(o), 0); return () => oyentes.splice(oyentes.indexOf(o), 1); }
    };
  }
  function colRef(col) {
    return {
      doc: id => docRef(col, id || nuevoId()),
      async add(data) { const r = docRef(col, nuevoId()); await r.set(data); return r; },
      async get() { const c = datos[col] || {}; return { docs: Object.entries(c).map(([id, d]) => ({ id, exists: true, data: () => copia(d) })) }; },
      onSnapshot(fn) { const o = { col, id: null, fn }; oyentes.push(o); setTimeout(() => emitir(o), 0); return () => oyentes.splice(oyentes.indexOf(o), 1); }
    };
  }
  const db = {
    collection: colRef,
    doc(ruta) { const [col, id] = ruta.split('/'); return docRef(col, id); }
  };

  // ---------- datos de partida: equipo + demostración con fechas movidas a hoy ----------
  const pad = n => String(n).padStart(2, '0');
  const diaISO = d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const isoLocal = d => `${diaISO(d)}T${pad(d.getHours())}:${pad(d.getMinutes())}`;

  async function sembrar() {
    const base = {}; for (const c of C) base[c] = {};
    try {
      const ini = await (await fetch('datos-iniciales.json')).json();
      for (const x of ini) if (x.op === 'set') base[x.collection][x.doc_id] = x.data;
    } catch (e) { console.warn('Sin datos iniciales', e); }
    // El visitante entra como Director Comercial (puede cambiar a vista Comercial)
    if (base.equipo['director-comercial']) base.equipo['director-comercial'].uid = UID;
    const emp = base.config.empresa || (base.config.empresa = {});
    if (emp.marca && String(emp.marca.logo || '').startsWith('/_blob/')) emp.marca.logo = '';
    try {
      const demo = await (await fetch('demo.json')).json();
      const hoy = diaISO(new Date());
      const dias = 7 * Math.round((new Date(hoy + 'T12:00') - new Date(demo.d0 + 'T12:00')) / 864e5 / 7);
      const mueve = (v, local) => { if (!v) return v; const d = new Date(v.length <= 10 ? v + 'T12:00' : v); d.setDate(d.getDate() + dias); return v.length <= 10 ? diaISO(d) : (local ? isoLocal(d) : d.toISOString()); };
      for (const [id, c] of Object.entries(demo.clientes)) base.clientes[id] = { ...c, creado: mueve(c.creado), demo: true };
      for (const [id, o] of Object.entries(demo.oportunidades)) base.oportunidades[id] = { ...o, historial: (o.historial || []).map(([e, t]) => [e, mueve(t)]), cierre: mueve(o.cierre), creado: mueve(o.creado), demo: true };
      for (const [id, a] of Object.entries(demo.actividades)) base.actividades[id] = { ...a, ts: mueve(a.ts), demo: true };
      for (const [id, e] of Object.entries(demo.agenda)) base.agenda[id] = { ...e, inicio: mueve(e.inicio, true), demo: true };
      for (const [id, p] of Object.entries(demo.presupuestos)) base.presupuestos[id] = { ...p, creado: mueve(p.creado), enviado: mueve(p.enviado), demo: true };
      emp.catalogo = demo.catalogo; emp.demo = { cargada: new Date().toISOString(), d0: demo.d0 };
    } catch (e) { console.warn('Sin demostración', e); }
    return base;
  }

  let listo = null;
  function preparar() {
    if (!listo) listo = (async () => {
      try { const g = localStorage.getItem(CLAVE); if (g) datos = JSON.parse(g); } catch (e) { datos = null; }
      if (!datos) { datos = await sembrar(); guardar(); }
      for (const c of C) datos[c] = datos[c] || {};
    })();
    return listo;
  }

  const usuario = { id: async () => UID, isOwner: async () => true, name: async () => 'Visitante' };
  const descargas = {
    async save({ filename, data }) {
      const url = URL.createObjectURL(data instanceof Blob ? data : new Blob([data], { type: 'text/plain;charset=utf-8' }));
      const a = document.createElement('a'); a.href = url; a.download = filename || 'archivo.txt';
      document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    }
  };
  const recursos = {
    upload: f => new Promise((ok, ko) => {
      if (f.size > 300 * 1024) return ko(err('too_large', 'La imagen debe pesar menos de 300 KB'));
      const r = new FileReader(); r.onload = () => ok({ url: r.result }); r.onerror = () => ko(err('read_error')); r.readAsDataURL(f);
    })
  };

  window.claude = {
    async use(cap) {
      if (cap === 'db') { await preparar(); return db; }
      if (cap === 'user') return usuario;
      if (cap === 'downloads') return descargas;
      if (cap === 'assets') return recursos;
      return null; // 'sample' (asistente de IA) no está disponible fuera de Claude
    }
  };

  // Aviso discreto de versión de prueba, con opción de volver a empezar
  addEventListener('DOMContentLoaded', () => {
    const b = document.createElement('div');
    const movil = innerWidth < 800;
    b.style.cssText = 'position:fixed;left:8px;bottom:' + (movil ? '84px' : '8px') + ';z-index:9999;background:#010A1A;color:#fff;font:' + (movil ? '11px' : '12px') + ' Inter,system-ui,sans-serif;padding:5px 8px;border-radius:8px;opacity:.85;display:flex;gap:8px;align-items:center';
    b.innerHTML = (movil ? 'Versión de prueba' : 'Versión de prueba · los datos se guardan solo en este navegador') + ' <button style="font:inherit;background:#0275CC;color:#fff;border:0;border-radius:6px;padding:2px 8px;cursor:pointer">Empezar de nuevo</button>';
    b.querySelector('button').onclick = () => { if (confirm('¿Borrar los cambios y volver a la demostración original?')) { localStorage.removeItem(CLAVE); location.reload(); } };
    document.body.appendChild(b);
  });
})();
