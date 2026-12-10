// The dashboard's Rotate bar: turn the program shown in the 3D view about Z (rotate.js), see the result
// there, and load it into the machine (/api/tng/send: TNG opens it, nothing starts). The part keeps its
// place next to the work zero, so the zero is set as for the original. The original file isn't changed.

import { runRotateJob, normAngle } from './rotate.js';
import { fetchJson, sentence } from './msg.js';
import { log } from './log.js';

const $ = (id) => document.getElementById(id);
const RENDER_DEBOUNCE_MS = 80;   // after the last angle change, before the program is turned
const DONE_MS = 8000;           // how long the bar stays after loading, to read the result
const BTN_TITLE = 'Turn the program on the stock (about Z) and send it to the machine';
const HINT = 'Turn it with the buttons, the slider or an angle (+ turns left). The part keeps its place next to '
  + 'the work zero: set the zero as for the original.';

let hooks = null;
let src = null;          // the program being turned: {name, text, preview, file}
let analysis = null;     // what the worker read: {problem, header}, null until it has
let current = null;      // the rotated program for the angle shown (rotateProgram), null at 0°
let shownText = null;    // what this bar put in the 3D view, to notice another preview taking over
let angle = 0;
let renderTimer = null;
let doneTimer = null;
let sending = false;
let turning = false;     // a rotation is being worked out (rotate-worker.js)
let changed = false;     // TNG loaded another program since the bar opened
let prevView = null;
let session = 0;         // changes when the bar opens or closes: older answers are dropped
let renderSeq = 0;       // changes at every render: only the newest answer counts

// The reading and turning run in a worker (like the outline), the page keeps the answers only.
let worker = null;
let workerFailed = false;
let reqId = 0;
const waiting = new Map();   // id -> {job, resolve}
const local = {};            // the same work on the page, when no worker can start

/**
 * hooks: hasProgram() a program is shown; source() -> {name, text, preview, file} | null; shown() the text
 * the 3D view shows as a preview; show(name, text) show a program as a preview; restore(src) back to `src`
 * (src.preview false: TNG's program); fit(extents, units) -> {ok, lines} against the machine's travel;
 * loadBlocked() why nothing can be loaded now ('' = it can).
 */
export function initRotate(h) {
  hooks = h;
  $('rotateBtn').addEventListener('click', openRotate);
  $('rotCancel').addEventListener('click', () => close(true));
  $('rotSend').addEventListener('click', send);
  for (const b of document.querySelectorAll('#rotateBar [data-rot]')) {
    b.addEventListener('click', () => setAngle(angle + Number(b.dataset.rot)));
  }
  $('rotSlider').addEventListener('input', (e) => setAngle(Number(e.target.value), 'slider'));
  $('rotAngle').addEventListener('input', (e) => { if (e.target.value.trim() !== '') setAngle(Number(e.target.value), 'field'); });
  $('rotAngle').addEventListener('change', (e) => setAngle(Number(e.target.value) || 0));
}

let sendTip = null;      // the title the Send button was last given
let btnTip = null;       // the title the Rotate button was last given

/** Every state update: the button, and whether the rotated program can be sent. */
export function rotateSync(s) {
  const btn = $('rotateBtn');
  const why = s.running ? 'The machine is running' : !hooks.hasProgram() ? 'No program loaded' : '';
  if (btn.disabled !== !!why) btn.disabled = !!why;
  // Why it is off: visible text (a phone shows no title), and only while the button itself is shown
  const reason = why && !btn.hidden ? `${why}: nothing to rotate` : '';
  const note = $('rotWhy');
  if (note.textContent !== reason) { note.textContent = reason; note.hidden = !reason; }
  const tip = why ? '' : BTN_TITLE;
  if (tip !== btnTip) { btnTip = tip; btn.title = tip; }   // not read back: tooltip.js moves a hovered title aside
  if (src) {
    // Another preview took the 3D view (Files, Feeds & steps, Open file): this rotation is over
    if (shownText !== null && hooks.shown() !== shownText) { reset(); return; }
    changed = !src.preview && (s.file || '') !== (src.file || '');
  }
  syncSend();
}

let lastMsg = ['', ''];     // what message() last said, back after a blocking reason goes
let reasonShown = false;    // the message line shows why Send is blocked

function paint(text, kind) {
  const el = $('rotMsg');
  const cls = 'rot-msg' + (kind ? ' ' + kind : '');
  if (el.textContent !== text) el.textContent = text;
  if (el.className !== cls) el.className = cls;
}

function message(text, kind = '') {
  lastMsg = [text, kind];
  reasonShown = false;
  paint(text, kind);
}

function syncSend() {
  const b = $('rotSend');
  const why = sending ? 'Loading…'
    : !src ? '' : !analysis ? 'Reading the program…' : turning ? 'Turning…' : !current ? 'Choose an angle first'
    : changed ? 'TNG loaded another program meanwhile: Cancel and start again'
    : hooks.loadBlocked();
  if (b.disabled !== (!!why || !src)) b.disabled = !!why || !src;
  // Why it can't be sent is also in the message line: a phone shows no tooltips
  const blocked = !!(src && analysis && current && !sending && !turning && why);
  if (blocked) { paint(why, 'err'); reasonShown = true; }
  else if (reasonShown) { reasonShown = false; paint(...lastMsg); }
  const tip = why || 'Load the rotated program into the machine (TNG; it does not start it)';
  if (tip !== sendTip) { sendTip = tip; b.title = tip; }   // not read back: tooltip.js moves a hovered title aside
}

/** Opens the bar (the button does; app.js calls it for the first click, which loads this file). */
export async function openRotate() {
  const s = hooks.source();
  if (!s) return;
  clearTimeout(doneTimer);
  const mine = ++session;
  renderSeq++;
  src = s;
  analysis = null;
  current = null;
  shownText = null;
  turning = false;
  angle = 0;
  changed = false;
  const bar = $('rotateBar');
  bar.classList.remove('done');
  bar.hidden = false;
  $('rotateBtn').hidden = true;
  $('rotName').textContent = s.name;
  $('rotAngle').value = '0';
  $('rotSlider').value = '0';
  $('rotCancel').textContent = 'Cancel';
  $('rotSend').hidden = false;
  // Seen from above, the turn is plain
  prevView = document.querySelector('.vbtn[data-view].active')?.dataset.view || null;
  document.querySelector('.vbtn[data-view="top"]')?.click();
  setControls(true);
  message('Reading the program…');
  log.info(`rotate: opened for ${s.name}`);
  syncSend();
  const res = await request({ op: 'analyse', text: s.text, name: s.name });
  if (mine !== session) return;   // closed meanwhile
  if (res.fail) {
    log.error('rotate: reading the program failed:', res.fail);
    message(`This program can't be read: ${sentence(res.fail)}`, 'err');
    return;
  }
  analysis = res;
  setControls(!!res.problem);
  if (res.problem) {
    message(`This program can't be rotated: ${res.problem}`, 'err');
  } else if (res.header) {
    message(`Already turned ${Math.abs(res.header.angle)}° from ${res.header.from || 'the original'}: this turns it further. ${HINT}`);
  } else {
    message(HINT);
  }
  syncSend();
}

function setControls(disabled) {
  for (const el of document.querySelectorAll('#rotateBar [data-rot], #rotAngle, #rotSlider')) el.disabled = disabled;
}

/** One job for the worker (or for the page, when no worker can start) -> its answer: the result, or {fail}. */
function request(job) {
  return new Promise((resolve) => {
    const id = ++reqId;
    waiting.set(id, { job, resolve });
    if (!worker && !workerFailed) startWorker();
    if (worker) worker.postMessage({ id, job });
    else runHere(id);
  });
}

function startWorker() {
  try {
    worker = new Worker(new URL('./rotate-worker.js', import.meta.url), { type: 'module' });
    worker.onmessage = (e) => {
      const { id, res, fail } = e.data;
      const w = waiting.get(id);
      if (!w) return;
      waiting.delete(id);
      w.resolve(fail ? { fail } : res);
    };
    worker.onerror = (e) => {
      // The worker couldn't start (old browser): work on the page instead
      log.warn(`rotate worker failed (${e.message || 'no details'}), turning on the main thread`);
      worker.terminate();
      worker = null;
      workerFailed = true;
      for (const id of [...waiting.keys()]) runHere(id);
    };
  } catch (e) {
    log.warn('no module worker for rotate:', e);
    worker = null;
    workerFailed = true;
  }
}

function runHere(id) {
  setTimeout(() => {
    const w = waiting.get(id);
    if (!w) return;
    waiting.delete(id);
    try {
      // A worker that died took the analysis with it: read the program again here
      if (w.job.op === 'rotate' && !local.a && src) runRotateJob(local, { op: 'analyse', text: src.text, name: src.name });
      w.resolve(runRotateJob(local, w.job));
    } catch (e) {
      w.resolve({ fail: String(e?.message || e) });
    }
  });
}

function setAngle(v, from = '') {
  if (!analysis || !Number.isFinite(v)) return;
  angle = normAngle(v);
  if (from !== 'field') $('rotAngle').value = String(angle);
  if (from !== 'slider') $('rotSlider').value = String(Math.round(angle));
  clearTimeout(renderTimer);
  renderTimer = setTimeout(render, from ? RENDER_DEBOUNCE_MS : 0);
}

function fmtLen(v, units) {
  return String(Number(v.toFixed(units === 'in' ? 3 : 1))).replace('-', '−');
}

async function render() {
  if (!analysis) return;
  const mine = ++renderSeq;
  if (angle === 0) {
    turning = false;
    current = null;
    show(src.name, src.text);
    message(HINT);
    syncSend();
    return;
  }
  turning = true;
  // Only said when it takes a while, so a quick turn doesn't flicker
  const slow = setTimeout(() => { if (mine === renderSeq) message('Turning…'); }, 250);
  syncSend();
  const r = await request({ op: 'rotate', angle, name: src.name });
  clearTimeout(slow);
  if (mine !== renderSeq) return;   // a newer angle, or closed
  turning = false;
  if (r.fail || r.error) {
    current = null;
    if (r.fail) log.error('rotate: turning failed:', r.fail);
    message(r.error || `Could not turn the program: ${sentence(r.fail)}`, 'err');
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
  if (!current || sending || turning) return;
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
    doneTimer = setTimeout(() => close(false), DONE_MS);
    return;
  }
  log.warn('rotate: loading failed:', res.message);
  message(res.ok ? `${sentence(res.message)} Check TNG.` : `Could not load ${name}: ${sentence(res.message || 'failed')}`, 'err');
  syncSend();
}

/** Forget the rotation; the 3D view is left as it is. */
function reset(hideBar = true) {
  clearTimeout(renderTimer);
  session++;
  renderSeq++;
  src = analysis = current = shownText = null;
  turning = false;
  angle = 0;
  // Let the program go (the worker keeps what it read until told)
  if (worker) worker.postMessage({ id: 0, job: { op: 'free' } });
  local.a = null;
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
