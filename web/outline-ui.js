// Trace outline, the Job card's buttons: "Trace outline" opens a dialog with the outer edge of everything the
// loaded job cuts, drawn from above, and loads a short program into TNG that follows that edge in X and Y only,
// spindle off, at the height the machine is at when it's started (the operator sets that height); it shows where
// the job will cut on the stock. While that program is
// loaded, "Back to <job>" loads the job again (the server remembers which: observatory/outline.py).
//
// By default the bit's centre runs on the edge of the cut: the program's path plus the bit's radius, with the
// diameter from the CAM program's tool comments (Settings → Tool in the 3D view), so the whole cut lies inside
// the trace. "Edge" puts the bit's outer edge there instead, as the job's own outer pass with the same bit.

import { MAX_MARGIN_MM, analyseCut, outlineGcode, outlineLoops } from './outline.js';
import { tell } from './dialog.js';
import { log } from './log.js';
import { fetchJson, sentence } from './msg.js';

const $ = (id) => document.getElementById(id);
const PREFS_KEY = 'cncOutline';
// Lengths kept in mm (shown in the program's units): this browser's last choices
const DEFAULTS = { shape: 'outline', follow: 'centre', marginMm: 0, feedMm: 3000 };
const FIELDS = {   // input id -> [pref, smallest, largest] in mm
  outlineMargin: ['marginMm', 0, MAX_MARGIN_MM],
  outlineFeed: ['feedMm', 10, 20000],
};

let ctx = null;
let state = {};
let prefs = { ...DEFAULTS };
let cut = null;        // what analyseCut found in the program
let cutId = null;      // ... of which program (its id)
let trace = null;      // the loops for the current choices
let traceKey = null;   // the choices that gave `trace`: the loops are only found again when they change
let marginTimer = 0;   // a margin keystroke waiting to be drawn
let areaPic = null;    // the cut area as a picture, made once per program
let worker = null;
let pending = null;    // {seq, done} of the reading in progress
let seq = 0;
let busy = false;      // loading the trace, or the job again
let msg = { text: '', kind: '' };
let rangeMsg = '';     // the out-of-range message of the fields, when that is what msg shows

const dlg = () => $('outlineDlg');
const mmPer = () => (cut?.inches ? 25.4 : 1);           // mm in one program unit
const unitName = () => (cut?.inches ? 'in' : 'mm');
const fmt = (v, dec) => String(Number(v.toFixed(dec ?? (cut?.inches ? 3 : 1)))).replace('-', '−');

/**
 * @param c {{programId: () => any, programText: () => string, programName: () => string,
 *            previewing: () => boolean, toolDiameterMm: () => number, cam: () => string}}
 */
export function initOutline(c) {
  ctx = c;
  try { prefs = { ...DEFAULTS, ...JSON.parse(localStorage.getItem(PREFS_KEY) || '{}') }; } catch { /* ignore */ }
  $('outlineBtn').addEventListener('click', openDialog);
  $('outlineBackBtn').addEventListener('click', goBack);
  $('outlineLoad').addEventListener('click', load);
  $('outlineCancel').addEventListener('click', () => dlg().close());
  for (const [id, key] of [['outlineShape', 'shape'], ['outlineFollow', 'follow']]) {
    $(id).addEventListener('click', (e) => {
      const b = e.target.closest('button[data-v]');
      if (!b) return;
      prefs[key] = b.dataset.v;
      savePrefs();
      render();
    });
  }
  $('outlineFeed').addEventListener('input', () => { readFields(); render(true); });   // only the time depends on it
  $('outlineMargin').addEventListener('input', () => {
    readFields();
    clearTimeout(marginTimer);
    marginTimer = setTimeout(() => { marginTimer = 0; render(); }, 150);   // not on every keystroke
  });
  new ResizeObserver(() => draw()).observe($('outlineCanvas'));
  // The theme changed (also by itself, with the system): the cut area picture and the trace colour are redone
  document.addEventListener('themechange', () => { areaPic = null; if (dlg().open) draw(); });
}

function savePrefs() {
  try { localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)); } catch { /* ignore */ }
}

/** Why nothing can be loaded into TNG now ('' = it can). */
function whyNot(s) {
  return !s.bridge_online ? 'TNG is not connected' : s.running ? 'The machine is running: wait until it has stopped' : '';
}

/** Set a title only when it changes (tooltip.js moves it to data-tip while hovered, and watches it). */
function setTip(el, text) {
  if (el.title !== text && el.getAttribute('data-tip') !== text) el.title = text;
}

/** Set a boolean property only when it changes: this runs with every state update. */
function set(el, prop, value) { if (el[prop] !== value) el[prop] = value; }

/** Every state update: which button the Job card shows, and whether it can be used. */
export function outlineSync(s) {
  state = s;
  const loaded = s.outline;   // {name, of} while the trace is TNG's program
  const why = whyNot(s);
  const btn = $('outlineBtn'), back = $('outlineBackBtn');
  set(btn, 'hidden', !!loaded || !s.program_id || ctx.previewing());
  set(btn, 'disabled', !!why || busy);
  const tip = 'Follow the outer edge of this job in X and Y at the current height, spindle off, to see where it will cut on the stock';
  setTip(btn, tip);
  // The reason a button is dead is text on the card, visible without hovering
  const note = $('outlineWhy');
  const shownWhy = !btn.hidden || loaded ? why : '';
  if (note.textContent !== shownWhy) { note.textContent = shownWhy; note.hidden = !shownWhy; }
  set(back, 'hidden', !loaded);
  if (loaded) {
    const label = `Back to ${loaded.of}`;
    const span = back.querySelector('span');
    if (span.textContent !== label) span.textContent = label;
    set(back, 'disabled', !!why || busy);
    const backTip = `Load ${loaded.of} into the machine again (it does not start it)`;
    setTip(back, backTip);
  }
  if (dlg().open) syncLoad();
}

function syncLoad() {
  const why = whyNot(state) || (state.outline ? 'The outline is loaded: go back to the job first' : '');
  $('outlineLoad').disabled = !!why || busy || !trace?.loops.length;
  setTip($('outlineLoad'), 'Load the trace into TNG (it does not start it)');
  const m = why && !busy ? { text: why, kind: 'err' } : msg;
  const text = m.text ? sentence(m.text) : '';
  const cls = 'outline-msg' + (m.kind ? ' ' + m.kind : '');
  if ($('outlineMsg').textContent !== text) $('outlineMsg').textContent = text;
  if ($('outlineMsg').className !== cls) $('outlineMsg').className = cls;
}

function message(text, kind = '') {
  msg = { text, kind };
  if (kind === 'err' && text) log.warn('outline:', text);
  syncLoad();
}

// ---------------------------------------------------------------- reading the program

function openDialog() {
  const id = ctx.programId();
  $('outlineTitle').textContent = ctx.programName() || 'the job';
  msg = { text: '', kind: '' };
  if (!dlg().open) dlg().showModal();
  if (cut && cutId === id) {
    fillFields();
    render();
    return;
  }
  cut = null;
  trace = null;
  traceKey = null;
  areaPic = null;
  render();
  const text = ctx.programText();
  if (!text) {
    wait('The program is still loading: try again in a moment.');
    return;
  }
  read(id, text);
}

function wait(text) {
  $('outlineWait').textContent = text;
  $('outlineWait').hidden = !text;
}

function read(id, text) {
  const my = ++seq;
  const started = performance.now();
  const opts = { cam: ctx.cam() || 'fusion', fallbackDMm: ctx.toolDiameterMm() || 0 };
  wait('Reading the program…');
  const done = (res) => {
    if (my !== seq) return;
    pending = null;
    if (res.error) {
      wait(`Could not read it: ${res.error}`);
      log.error('outline: reading failed:', res.error);
      return;
    }
    if (!res.cut) {
      wait('This program has no cutting moves: nothing to trace.');
      return;
    }
    cut = res.cut;
    cutId = id;
    log.info(`outline: read in ${Math.round(performance.now() - started)} ms, ${cut.W}×${cut.H} cells of ` +
      `${+cut.cell.toPrecision(2)} ${cut.inches ? 'in' : 'mm'}, bits ${cut.tools.map((t) => `T${t.t ?? '?'} Ø${t.d}`).join(', ')}`);
    wait('');
    fillFields();
    render();
  };
  const here = () => setTimeout(() => {
    if (my !== seq) return;
    try { done({ cut: analyseCut(text, opts) }); } catch (e) { done({ error: e.message || String(e) }); }
  });
  if (!worker) {
    try {
      worker = new Worker(new URL('./outline-worker.js', import.meta.url), { type: 'module' });
      worker.onmessage = (e) => { if (pending && e.data.seq === pending.seq) pending.done(e.data); };
      worker.onerror = (e) => {
        // The worker couldn't start (old browser): read it here instead.
        log.warn(`outline worker failed (${e.message || 'no details'}), reading on the main thread`);
        worker.terminate();
        worker = null;
        if (pending) here();
      };
    } catch (e) {
      log.warn('no module worker for the outline:', e);
      worker = null;
    }
  }
  pending = { seq: my, done };
  if (worker) worker.postMessage({ seq: my, text, opts });
  else here();
}

// ---------------------------------------------------------------- the choices

function fillFields() {
  const u = mmPer();
  for (const [id, [key]] of Object.entries(FIELDS)) {
    const v = prefs[key] / u;
    $(id).value = String(Number(v.toFixed(key === 'feedMm' ? 0 : cut?.inches ? 3 : 1)));
    $(id).classList.remove('bad');
    $(id).setAttribute('aria-invalid', 'false');
  }
  $('outlineMarginU').textContent = unitName();
  $('outlineFeedU').textContent = unitName() + '/min';
}

function readFields() {
  const u = mmPer();
  let bad = '';
  for (const [id, [key, lo, hi]] of Object.entries(FIELDS)) {
    const v = parseFloat($(id).value) * u;
    const ok = Number.isFinite(v) && v >= lo && v <= hi;
    $(id).classList.toggle('bad', !ok);
    $(id).setAttribute('aria-invalid', ok ? 'false' : 'true');
    if (ok) prefs[key] = v;
    else bad = `${key === 'feedMm' ? 'Feed' : 'Margin'}: from ${fmt(lo / u)} to ${fmt(hi / u)} ${key === 'feedMm' ? unitName() + '/min' : unitName()}.`;
  }
  // The range shows as text in the dialog's message line (syncLoad, from render), not only on hover
  if (bad || rangeMsg) { rangeMsg = bad; msg = { text: bad, kind: bad ? 'err' : '' }; }
  savePrefs();
}

/** @param {boolean} [factsOnly] only the facts changed (the feed): leave the loops and the picture as they are */
function render(factsOnly = false) {
  if (!factsOnly) renderTrace();
  $('outlineFacts').innerHTML = cut ? factsHtml() : '';
  $('outlineFollowNote').textContent = cut ? followNote() : '';
  if (!factsOnly) draw();
  syncLoad();
}

function renderTrace() {
  for (const [id, key] of [['outlineShape', 'shape'], ['outlineFollow', 'follow']]) {
    for (const b of $(id).children) b.classList.toggle('active', b.dataset.v === prefs[key]);
  }
  const key = cut ? `${cutId}|${prefs.follow}|${prefs.marginMm}|${prefs.shape}` : null;
  if (key !== traceKey || (cut && !trace)) {
    trace = cut ? outlineLoops(cut, {
      traceD: prefs.follow === 'edge' ? cut.edgeD : 0, margin: prefs.marginMm / mmPer(), shape: prefs.shape,
    }) : null;
    traceKey = key;
  }
}

function bitText(t) {
  return `${t.t != null ? 'T' + t.t + ' ' : ''}Ø${fmt(t.d, cut.inches ? 4 : 2)}${t.known ? '' : ' (assumed)'}`;
}

function followNote() {
  const d = fmt(cut.edgeD, cut.inches ? 4 : 2), u = unitName();
  return prefs.follow === 'edge'
    ? `The bit's outer edge runs on the edge of the cut, as the job's outer pass with the Ø${d} ${u} bit.`
    : `The bit's centre runs on the edge of the cut: the program's path plus the bit's radius (Ø${d} ${u}). The whole cut lies inside the trace.`;
}

function factsHtml() {
  const u = unitName();
  const kv = (label, value, cls = '') => `<div class="kv ${cls}"><span>${label}</span><b>${value}</b></div>`;
  const rows = [];
  if (!trace.loops.length) {
    return '<p class="gdet-note warn">Nothing left to trace with these choices.</p>';
  }
  const b = trace.bounds;
  rows.push(kv('Trace size', `${fmt(b.max[0] - b.min[0])} × ${fmt(b.max[1] - b.min[1])} ${u}`));
  rows.push(kv('From', `X${fmt(b.min[0])} Y${fmt(b.min[1])} to X${fmt(b.max[0])} Y${fmt(b.max[1])}`));
  rows.push(kv('Parts', trace.parts === 1 ? '1' : prefs.shape === 'outline' ? `${trace.parts}, one after the other`
    : `${trace.parts}, one loop around them`));
  const unknown = cut.tools.some((t) => !t.known);
  rows.push(kv('Bits', cut.tools.map(bitText).join(' · '), unknown ? 'warn' : ''));
  rows.push(kv('Height', 'Where the machine is: no Z moves'));
  // Around the loops, and from each loop's start to the next one's (all at the trace's feed)
  let travel = 0;
  for (let i = 1; i < trace.loops.length; i++) {
    const a = trace.loops[i - 1][0], c = trace.loops[i][0];
    travel += Math.hypot(c[0] - a[0], c[1] - a[1]);
  }
  const sec = ((trace.length + travel) / (prefs.feedMm / mmPer())) * 60;
  rows.push(kv('Time', sec < 60 ? `≈ ${Math.max(1, Math.round(sec))} s` : `≈ ${Math.round(sec / 60)} min`));
  let html = rows.join('');
  if (unknown) {
    html += `<p class="gdet-note warn">The program doesn't give every bit's diameter: Ø${fmt(cut.tools.find((t) => !t.known).d, 2)} ${u} `
      + 'is assumed for those (the tool in TNG, or 6 mm). The trace may be off by the difference.</p>';
  }
  html += `<p class="gdet-note">Accurate to about ${fmt(cut.cell, cut.inches ? 3 : 2)} ${u}. The trace uses the job's `
    + `coordinates${cut.wcs ? ' (' + cut.wcs + ')' : ''}: set the work zero as for the job before you start it.</p>`;
  return html;
}

// ---------------------------------------------------------------- the picture

function cssColour(name, fallback) {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
  const c = document.createElement('canvas').getContext('2d');
  c.fillStyle = v;
  const hex = c.fillStyle;   // #rrggbb for an opaque colour
  return /^#[0-9a-f]{6}$/i.test(hex) ? [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)) : [128, 128, 128];
}

/** The cut area as a small picture: swept cells strong, what they enclose faint. */
function makeAreaPic() {
  const k = Math.max(1, Math.ceil(Math.max(cut.W, cut.H) / 900));
  const w = Math.ceil(cut.W / k), h = Math.ceil(cut.H / k);
  const cv = document.createElement('canvas');
  cv.width = w;
  cv.height = h;
  const c = cv.getContext('2d');
  const img = c.createImageData(w, h);
  const [r, g, b] = cssColour('--path-deep', '#3a6cf0');
  for (let pj = 0; pj < h; pj++) {
    for (let pi = 0; pi < w; pi++) {
      let a = 0;   // the strongest of the block
      for (let j = pj * k; j < Math.min(cut.H, pj * k + k) && a < 2; j++) {
        for (let i = pi * k; i < Math.min(cut.W, pi * k + k); i++) a = Math.max(a, cut.area[j * cut.W + i]);
      }
      if (!a) continue;
      const o = (pj * w + pi) * 4;
      img.data[o] = r; img.data[o + 1] = g; img.data[o + 2] = b;
      img.data[o + 3] = a === 2 ? 200 : 70;
    }
  }
  c.putImageData(img, 0, 0);
  return { cv, k };
}

function draw() {
  const cv = $('outlineCanvas');
  const dpr = window.devicePixelRatio || 1;
  const cw = cv.clientWidth, ch = cv.clientHeight;
  if (!cw || !ch) return;
  cv.width = Math.round(cw * dpr);
  cv.height = Math.round(ch * dpr);
  const c = cv.getContext('2d');
  c.setTransform(dpr, 0, 0, dpr, 0, 0);
  c.clearRect(0, 0, cw, ch);
  if (!cut) return;
  if (!areaPic) areaPic = makeAreaPic();

  // Fit the cut and the trace, with a little room
  const min = [cut.bounds.min[0], cut.bounds.min[1]], max = [cut.bounds.max[0], cut.bounds.max[1]];
  if (trace?.bounds) {
    for (let k = 0; k < 2; k++) { min[k] = Math.min(min[k], trace.bounds.min[k]); max[k] = Math.max(max[k], trace.bounds.max[k]); }
  }
  const pad = 14;
  const s = Math.min((cw - 2 * pad) / Math.max(max[0] - min[0], 1e-6), (ch - 2 * pad) / Math.max(max[1] - min[1], 1e-6));
  const ox = (cw - (max[0] - min[0]) * s) / 2 - min[0] * s;
  const oy = (ch + (max[1] - min[1]) * s) / 2 + min[1] * s;
  const X = (x) => ox + x * s, Y = (y) => oy - y * s;

  // The cut area (rows go up: y grows upwards in the program)
  c.save();
  c.translate(X(cut.x0 - cut.cell / 2), Y(cut.y0 - cut.cell / 2));
  c.scale(1, -1);
  c.imageSmoothingEnabled = true;
  c.drawImage(areaPic.cv, 0, 0, areaPic.cv.width * areaPic.k * cut.cell * s, areaPic.cv.height * areaPic.k * cut.cell * s);
  c.restore();

  // The work zero, when it's in view
  const zx = X(0), zy = Y(0);
  if (zx > 0 && zx < cw && zy > 0 && zy < ch) {
    c.strokeStyle = getComputedStyle(document.documentElement).getPropertyValue('--md-on-surface-variant').trim() || '#888';
    c.lineWidth = 1;
    c.beginPath();
    c.moveTo(zx - 7, zy); c.lineTo(zx + 7, zy); c.moveTo(zx, zy - 7); c.lineTo(zx, zy + 7);
    c.stroke();
  }

  if (!trace?.loops.length) return;
  const [r, g, b] = cssColour('--trace', '#f5e663');
  c.strokeStyle = `rgb(${r}, ${g}, ${b})`;
  c.fillStyle = c.strokeStyle;
  c.lineWidth = 2;
  c.lineJoin = 'round';
  for (const l of trace.loops) {
    c.beginPath();
    l.forEach(([x, y], i) => (i ? c.lineTo(X(x), Y(y)) : c.moveTo(X(x), Y(y))));
    c.closePath();
    c.stroke();
  }
  // Where it starts, and which way it goes
  const l = trace.loops[0];
  const [sx, sy] = [X(l[0][0]), Y(l[0][1])];
  c.beginPath();
  c.arc(sx, sy, 4.5, 0, 2 * Math.PI);
  c.fill();
  const [nx, ny] = [X(l[1][0]), Y(l[1][1])];
  const len = Math.hypot(nx - sx, ny - sy);
  if (len > 1) {
    const ux = (nx - sx) / len, uy = (ny - sy) / len;
    const tx = sx + ux * Math.min(len, 22), ty = sy + uy * Math.min(len, 22);
    c.beginPath();
    c.moveTo(tx, ty);
    c.lineTo(tx - ux * 8 - uy * 5, ty - uy * 8 + ux * 5);
    c.lineTo(tx - ux * 8 + uy * 5, ty - uy * 8 - ux * 5);
    c.closePath();
    c.fill();
  }
}

// ---------------------------------------------------------------- loading

async function post(url, body) {
  return fetchJson(url, {
    method: 'POST', headers: { 'X-CNC-Control': '1', 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  });
}

async function load() {
  if (marginTimer) { clearTimeout(marginTimer); marginTimer = 0; render(); }   // the trace must match the margin shown
  if (!trace?.loops.length || busy) return;
  const name = ctx.programName() || 'the job';
  const u = unitName();
  const text = outlineGcode(trace, {
    name, feed: prefs.feedMm / mmPer(), inches: cut.inches, wcs: cut.wcs,
    about: [
      `Made by Observatory on ${new Date().toLocaleString()}`,
      `${{ outline: 'Each part', hull: 'One hull around everything', box: 'A box around everything' }[prefs.shape]}; `
        + `bit ${prefs.follow === 'edge' ? 'edge' : 'centre'} on the edge of the cut (bit Ø${fmt(cut.edgeD, 3)} ${u})`
        + (prefs.marginMm ? `, ${fmt(prefs.marginMm / mmPer())} ${u} margin` : ''),
    ],
  });
  busy = true;
  outlineSync(state);
  message('Loading the outline into the machine…');
  const res = await post('/api/outline/load', { text });
  busy = false;
  if (res.ok && res.loaded) {
    msg = { text: '', kind: '' };
    dlg().close();
  } else {
    message(res.ok ? `${res.message}: check TNG` : `Could not load the outline: ${res.message || 'failed'}`, 'err');
  }
  outlineSync(state);
}

async function goBack() {
  if (busy) return;
  busy = true;
  outlineSync(state);
  const res = await post('/api/outline/back');
  busy = false;
  outlineSync(state);
  if (!res.ok || !res.loaded) {
    await tell({
      title: 'The job was not loaded again', danger: true,
      text: sentence(res.ok ? `${res.message}: check TNG` : res.message || 'failed'),
    });
  }
}
