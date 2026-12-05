// The dashboard's Rotate bar: turn the program shown in the 3D view about Z (rotate.js), see the result
// there, and load it into the machine (/api/tng/send: TNG opens it, nothing starts). The part keeps its
// place next to the work zero, so the zero is set as for the original. The original file isn't changed.

import { analyseProgram, rotateProgram, normAngle } from './rotate.js';
import { fetchJson, sentence } from './msg.js';
import { log } from './log.js';

const $ = (id) => document.getElementById(id);
const BTN_TITLE = 'Turn the program on the stock (about Z) and send it to the machine';
const HINT = 'Turn it with the buttons, the slider or an angle (+ turns left). The part keeps its place next to '
  + 'the work zero: set the zero as for the original.';

let hooks = null;
let src = null;          // the program being turned: {name, text, preview, file}
let analysis = null;
let current = null;      // the rotated program for the angle shown (rotateProgram), null at 0°
let shownText = null;    // what this bar put in the 3D view, to notice another preview taking over
let angle = 0;
let renderTimer = null;
let doneTimer = null;
let sending = false;
let changed = false;     // TNG loaded another program since the bar opened
let prevView = null;

/**
 * hooks: hasProgram() a program is shown; source() -> {name, text, preview, file} | null; shown() the text
 * the 3D view shows as a preview; show(name, text) show a program as a preview; restore(src) back to `src`
 * (src.preview false: TNG's program); fit(extents, units) -> {ok, lines} against the machine's travel;
 * loadBlocked() why nothing can be loaded now ('' = it can).
 */
export function initRotate(h) {
  hooks = h;
  $('rotateBtn').addEventListener('click', open);
  $('rotCancel').addEventListener('click', () => close(true));
  $('rotSend').addEventListener('click', send);
  for (const b of document.querySelectorAll('#rotateBar [data-rot]')) {
    b.addEventListener('click', () => setAngle(angle + Number(b.dataset.rot)));
  }
  $('rotSlider').addEventListener('input', (e) => setAngle(Number(e.target.value), 'slider'));
  $('rotAngle').addEventListener('input', (e) => { if (e.target.value.trim() !== '') setAngle(Number(e.target.value), 'field'); });
  $('rotAngle').addEventListener('change', (e) => setAngle(Number(e.target.value) || 0));
}

/** Every state update: the button, and whether the rotated program can be sent. */
export function rotateSync(s) {
  const btn = $('rotateBtn');
  const why = s.running ? 'The machine is running' : !hooks.hasProgram() ? 'No program loaded' : '';
  btn.disabled = !!why;
  btn.title = why ? `${why}: nothing to rotate` : BTN_TITLE;
  if (src) {
    // Another preview took the 3D view (Files, Feeds & steps, Open file): this rotation is over
    if (shownText !== null && hooks.shown() !== shownText) { reset(); return; }
    changed = !src.preview && (s.file || '') !== (src.file || '');
  }
  syncSend();
}

function message(text, kind = '') {
  const el = $('rotMsg');
  el.textContent = text;
  el.className = 'rot-msg' + (kind ? ' ' + kind : '');
}

function syncSend() {
  const b = $('rotSend');
  const why = sending ? 'Loading…'
    : !src ? '' : !current ? 'Choose an angle first'
    : changed ? 'TNG loaded another program meanwhile: Cancel and start again'
    : hooks.loadBlocked();
  b.disabled = !!why || !src;
  b.title = why || 'Load the rotated program into the machine (TNG; it does not start it)';
}

function open() {
  const s = hooks.source();
  if (!s) return;
  clearTimeout(doneTimer);
  let a;
  try {
    a = analyseProgram(s.text);
  } catch (e) {
    log.error('rotate: reading the program failed:', e);
    return;
  }
  src = s;
  analysis = a;
  current = null;
  shownText = null;
  angle = 0;
  changed = false;
  const bar = $('rotateBar');
  bar.classList.remove('done');
  bar.hidden = false;
  $('rotateBtn').hidden = true;
  $('rotName').textContent = s.name;
  $('rotName').title = s.name;
  $('rotAngle').value = '0';
  $('rotSlider').value = '0';
  $('rotCancel').textContent = 'Cancel';
  $('rotSend').hidden = false;
  // Seen from above, the turn is plain
  prevView = document.querySelector('.vbtn[data-view].active')?.dataset.view || null;
  document.querySelector('.vbtn[data-view="top"]')?.click();
  const problem = a.problems.length ? rotateProgram(a, 90, s.name).error : '';
  for (const el of document.querySelectorAll('#rotateBar [data-rot], #rotAngle, #rotSlider')) el.disabled = !!problem;
  if (problem) {
    message(`This program can't be rotated: ${problem}`, 'err');
  } else if (a.header) {
    message(`Already turned ${Math.abs(a.header.angle)}° from ${a.header.from || 'the original'}: this turns it further. ${HINT}`);
  } else {
    message(HINT);
  }
  log.info(`rotate: opened for ${s.name}`);
  syncSend();
}

function setAngle(v, from = '') {
  if (!analysis || !Number.isFinite(v)) return;
  angle = normAngle(v);
  if (from !== 'field') $('rotAngle').value = String(angle);
  if (from !== 'slider') $('rotSlider').value = String(Math.round(angle));
  clearTimeout(renderTimer);
  renderTimer = setTimeout(render, from ? 80 : 0);
}

function fmtLen(v, units) {
  return String(Number(v.toFixed(units === 'in' ? 3 : 1))).replace('-', '−');
}

function render() {
  if (!analysis) return;
  if (angle === 0) {
    current = null;
    show(src.name, src.text);
    message(HINT);
    syncSend();
    return;
  }
  const r = rotateProgram(analysis, angle, src.name);
  if (r.error) {
    current = null;
    message(r.error, 'err');
    syncSend();
    return;
  }
  current = r;
  show(r.name, r.text);
  const u = r.units;
  const b = r.after;
  const area = `Cut area ${fmtLen(b.maxX - b.minX, u)} × ${fmtLen(b.maxY - b.minY, u)} ${u}, `
    + `X${fmtLen(b.minX, u)} to ${fmtLen(b.maxX, u)}, Y${fmtLen(b.minY, u)} to ${fmtLen(b.maxY, u)}.`;
  const fit = r.extents ? hooks.fit(r.extents, u) : { ok: null, lines: [] };
  message(`${r.name}: ${area} ${fit.lines.join(' ')}`, fit.ok === false ? 'err' : '');
  syncSend();
}

function show(name, text) {
  shownText = text;
  hooks.show(name, text);
}

async function send() {
  if (!current || sending) return;
  const { name, text, angle: total } = current;
  sending = true;
  syncSend();
  message(`Loading ${name} into the machine…`);
  const res = await fetchJson('/api/tng/send', {
    method: 'POST',
    headers: { 'X-CNC-Control': '1', 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, text }),
  });
  sending = false;
  if (!src) return;   // closed meanwhile
  if (res.ok && res.loaded) {
    log.info(`rotate: loaded ${name} into TNG (${total}° from the original)`);
    // The 3D view goes back to TNG's program, which is now the rotated one
    hooks.restore({ preview: false });
    reset(false);
    $('rotateBar').hidden = false;
    $('rotateBar').classList.add('done');
    $('rotSend').hidden = true;
    $('rotCancel').textContent = 'Close';
    $('rotateBtn').hidden = true;
    message(`Loaded ${name} into the machine: check it in the 3D view, then start it there.`, 'ok');
    doneTimer = setTimeout(() => close(false), 8000);
    return;
  }
  log.warn('rotate: loading failed:', res.message);
  message(res.ok ? `${sentence(res.message)} Check TNG.` : `Could not load ${name}: ${sentence(res.message || 'failed')}`, 'err');
  syncSend();
}

/** Forget the rotation; the 3D view is left as it is. */
function reset(hideBar = true) {
  clearTimeout(renderTimer);
  src = analysis = current = shownText = null;
  angle = 0;
  if (hideBar) {
    $('rotateBar').hidden = true;
    $('rotateBtn').hidden = false;
  }
  if (prevView) document.querySelector(`.vbtn[data-view="${prevView}"]`)?.click();
  prevView = null;
  syncSend();
}

/** Close the bar; `restore`: show again what was shown before (TNG's program, or the file previewed). */
function close(restore) {
  clearTimeout(doneTimer);
  if (src && restore) hooks.restore(src);
  reset();
}
