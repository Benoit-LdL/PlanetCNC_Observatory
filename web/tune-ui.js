// "Feeds & steps" window (change feeds, spindle speed, peck depth and step height of a program on
// the Pi, saved as a new file) and the Feeds tab (what was changed, and what worked).
// Nothing here talks to TNG: the new file is loaded in TNG at the machine.
// Reading the program and building the new one run in a worker (tune-worker.js), which keeps the
// heavy analysis (every line of the program) while the window is open and is ended when it closes.
import { fmtNum, splitPlan, defaultTop, summarize, session } from './tune.js';
import { ask } from './dialog.js';
import { log } from './log.js';
import { GCODE_RE, stripGcodeExt } from './gcode-name.js';
import { sentence, fetchJson, UNREACHABLE } from './msg.js';

const $ = (id) => document.getElementById(id);
const esc = (t) => String(t ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const writeHeaders = { 'X-CNC-Control': '1', 'Content-Type': 'application/json' };
const STEPS = [-20, -10, 10, 20];

let hooks = {};
let cur = null;      // {path, name, folder, a, edits, stoppedLine}; a: lightAnalysis() (the rest stays in the worker)
let openSeq = 0;     // counts openTune calls and window closings: an answer that comes after either is dropped

export function initTune(h) {
  hooks = h;
  $('tuneClose').addEventListener('click', () => $('tuneDlg').close());
  // Closed (Close, Preview or Esc): let go of the program and its analysis
  $('tuneDlg').addEventListener('close', () => { openSeq++; cur = null; stopWorker(); });
  $('tuneSave').addEventListener('click', save);
  // Enter in the name saves, as in every other form
  $('tuneName').addEventListener('keydown', (e) => { if (e.key === 'Enter' && !$('tuneSave').disabled) save(); });
  $('tunePreview').addEventListener('click', preview);
  $('tuneOps').addEventListener('input', onInput);
  $('tuneOps').addEventListener('click', onClick);
  $('tuneList').addEventListener('click', onLogClick);
  $('tuneList').addEventListener('change', onLogChange);
}

// ---------------------------------------------------------------- the worker

let worker = null;   // module worker with the analysis of the open program (tune-worker.js)
let local = null;    // the same on this thread, when no worker can be started
const waiting = new Map();   // call id -> {cmd, args, resolve, reject}
let callSeq = 0;

function startWorker() {
  if (worker || local) return;
  try {
    worker = new Worker(new URL('./tune-worker.js', import.meta.url), { type: 'module' });
  } catch (e) {
    log.warn('feeds: no module worker, reading the program on the main thread:', e);
    local = session();
    return;
  }
  worker.onmessage = (e) => {
    const w = waiting.get(e.data.id);
    if (!w) return;
    waiting.delete(e.data.id);
    if (e.data.error) w.reject(new Error(e.data.error)); else w.resolve(e.data.result);
  };
  worker.onerror = (e) => {
    // The worker couldn't start (old browser): do what it was asked here instead.
    log.warn(`feeds: the worker failed (${e.message || 'no details'}), reading the program on the main thread`);
    worker.terminate();
    worker = null;
    local = session();
    for (const w of [...waiting.values()]) runLocal(w);
    waiting.clear();
  };
}

/** Ends the worker (and with it the analysis it holds); calls still waiting for it fail. */
function stopWorker() {
  worker?.terminate();
  worker = null;
  local = null;
  for (const w of waiting.values()) w.reject(new Error('closed'));
  waiting.clear();
}

function runLocal(w) {
  setTimeout(() => {   // after the window has been painted
    try { w.resolve(local[w.cmd](...w.args)); } catch (e) { w.reject(e); }
  });
}

/** Run 'analyze' (text) or 'apply' (edits, info) of tune.js session() in the worker. */
function call(cmd, ...args) {
  startWorker();
  return new Promise((resolve, reject) => {
    const w = { cmd, args, resolve, reject };
    if (!worker) { runLocal(w); return; }
    const id = ++callSeq;
    waiting.set(id, w);
    worker.postMessage({ id, cmd, args });
  });
}

// ---------------------------------------------------------------- the window

/** Open the window for a file in the Files folder (path relative to it). */
export async function openTune(path, stoppedLine = 0) {
  const my = ++openSeq;
  const name = path.split('/').pop();
  const folder = path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : '';
  cur = null;
  $('tuneTitle').textContent = name;
  $('tuneOps').innerHTML = '<p class="muted">Reading the program…</p>';
  $('tuneMsg').textContent = '';
  $('tuneMsg').className = 'tune-msg';
  $('tuneSave').disabled = true;
  $('tunePreview').disabled = true;
  if (!$('tuneDlg').open) $('tuneDlg').showModal();
  // The dashboard already holds the program TNG has loaded: no second download of it
  let text = hooks.programText?.(path) || '';
  try {
    if (!text) {
      const r = await fetch('/api/files/download?inline=1&path=' + encodeURIComponent(path), { cache: 'no-store' });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      text = await r.text();
    }
  } catch (e) {
    if (my !== openSeq) return;
    $('tuneOps').innerHTML = `<p class="tune-err">Cannot read ${esc(name)}: ${esc(e.message)}</p>`;
    return;
  }
  if (my !== openSeq) return;
  let a;
  try {
    a = await call('analyze', text);
  } catch (e) {
    if (my !== openSeq) return;
    log.error('feeds: cannot read the program:', e);
    stopWorker();
    $('tuneOps').innerHTML = `<p class="tune-err">Cannot read this program: ${esc(e.message)}</p>`;
    return;
  }
  if (my !== openSeq) return;
  if (!a.ops.length) {
    stopWorker();
    $('tuneOps').innerHTML = '<p class="tune-err">No feed moves found in this file.</p>';
    return;
  }
  const edits = a.ops.map((op) => ({ feeds: new Map(), speeds: new Map(), pecks: new Map(), maxStep: null,
                                     top: defaultTop(op) }));
  cur = { path, name, folder, a, edits, stoppedLine };
  render();
  const free = await freeName(folder, name);
  if (my !== openSeq) return;
  $('tuneName').value = free;
  $('tuneSave').disabled = false;
  $('tunePreview').disabled = false;
}

const tone = (op) => {
  const t = cur.a.tools[op.tool];
  if (!t) return op.tool !== null ? `T${op.tool}` : '';
  return `T${t.num} · Ø${fmtNum(t.d)} ${cur.a.units} ${t.kind}`.trim();
};

function stoppedOp(c = cur) {
  if (!c.stoppedLine) return -1;
  const i = c.stoppedLine - 1;   // 1-based line -> index
  return c.a.ops.findIndex((op) => i >= op.start && i <= op.end);
}

function render() {
  const { a, edits } = cur;
  const fu = a.units === 'in' ? 'in/min' : 'mm/min';
  const stopped = stoppedOp();
  let html = '';
  if (a.header) {
    html += `<p class="tune-note">This file was already adjusted here${a.base ? ` (from ${esc(a.base)})` : ''}. ` +
      'The Fusion column shows the values from the original program.</p>';
  }
  if (stopped >= 0) {
    html += `<p class="tune-note warn">The job stopped at line ${cur.stoppedLine}, in Op ${stopped + 1} · ${esc(a.ops[stopped].name)}.</p>`;
  }
  a.ops.forEach((op, k) => {
    const e = edits[k];
    const rows = [];
    const row = (kind, key, label, before, val, unit, fusion) => {
      const changed = !sameVal(val, before);
      rows.push(`<tr class="${changed ? 'changed' : ''}"><th>${esc(label)}</th>
        <td class="num">${fmtNum(before, 4)}</td>
        <td><input type="number" inputmode="decimal" min="0" step="any" data-op="${k}" data-kind="${kind}" data-key="${key}"
             value="${fmtNum(val, 4)}" aria-label="${esc(label)}, new value"></td>
        <td class="unit">${unit}</td>
        <td class="num fusion">${fusion !== undefined && !sameVal(fusion, before) ? fmtNum(fusion, 4) : ''}</td></tr>`);
    };
    const fusionOf = (letter, v) => (op.fusion?.[letter] || []).find(([, now]) => sameVal(now, v))?.[0];
    for (const f of op.feedList) {
      row('feeds', f.value, f.role, f.value, e.feeds.get(f.value) ?? f.value, fu, fusionOf('F', f.value));
    }
    for (const s of op.speeds.keys()) row('speeds', s, 'Spindle speed', s, e.speeds.get(s) ?? s, 'rpm', fusionOf('S', s));
    for (const q of op.pecks.keys()) row('pecks', q, 'Peck depth', q, e.pecks.get(q) ?? q, a.units, fusionOf('Q', q));

    const off = !!e.skip;
    html += `<section class="tune-op${k === stopped ? ' stopped' : ''}${off ? ' off' : ''}" data-op="${k}">
      <header><label class="tune-incl" title="Untick to leave this operation out of the new file">
          <input type="checkbox" data-op="${k}" data-kind="skip" ${off ? '' : 'checked'}> Include</label>
        <b>Op ${k + 1} · ${esc(op.name)}</b><span class="muted">${esc(tone(op))}</span>
        ${off ? '<span class="tune-off-tag">left out</span>' : ''}</header>
      <fieldset class="tune-body" ${off ? 'disabled' : ''}>
      <div class="tune-quick"><span class="muted">All feeds</span>
        ${STEPS.map((p) => `<button type="button" class="vbtn" data-op="${k}" data-pct="${p}">${p > 0 ? '+' : '−'}${Math.abs(p)} %</button>`).join('')}
        <button type="button" class="vbtn" data-op="${k}" data-reset="1" title="Back to the values in the file">Reset</button></div>
      <table class="tune-table"><thead><tr><th></th><th class="num">In file</th><th>New</th><th></th>
        <th class="num fusion">${op.fusion ? 'Fusion' : ''}</th></tr></thead><tbody>${rows.join('')}</tbody></table>
      ${stepHtml(op, k)}
      </fieldset>
    </section>`;
  });
  $('tuneOps').innerHTML = html;
}

function stepHtml(op, k) {
  const { a, edits } = cur;
  const e = edits[k];
  if (!op.passes.runs) {
    return `<p class="tune-step muted">Step height: ${esc(op.passes.problem)}</p>`;
  }
  const plan = splitPlan(op, e.top, e.maxStep);
  const before = Math.max(...plan.map((p) => p.step));
  const passes = plan.reduce((s, p) => s + p.n, 0);
  const now = Math.max(...plan.map((p) => p.step / p.n));
  const levels = op.passes.runs.map((r) => fmtNum(r.z, 3)).join(', ');
  const fusionD = op.fusion?.D && sameVal(op.fusion.D[1], before) && !sameVal(op.fusion.D[0], before) ? op.fusion.D[0] : null;
  return `<div class="tune-step">
    <div class="muted">${plan.length} pass${plan.length === 1 ? '' : 'es'} at Z ${levels} ${a.units}; biggest step ${fmtNum(before, 3)} ${a.units}${
      fusionD !== null ? ` (Fusion: ${fmtNum(fusionD, 3)})` : ''}</div>
    <div class="tune-step-row">
      <label>Max. stepdown
        <input type="number" inputmode="decimal" min="0" step="any" data-op="${k}" data-kind="maxStep"
        value="${e.maxStep ? fmtNum(e.maxStep, 4) : fmtNum(before, 4)}"> ${a.units}</label>
      <label>Top of material Z <input type="number" inputmode="decimal" step="any" data-op="${k}" data-kind="top"
        value="${e.top === null ? '' : fmtNum(e.top, 4)}" placeholder="?"> ${a.units}</label>
    </div>
    <div class="muted">Max. stepdown is Fusion's Passes → Multiple depths → Maximum roughing stepdown.</div>
    <div class="tune-step-res ${passes > plan.length ? 'changed' : ''}">${passes > plan.length
      ? `Becomes ${passes} passes of at most ${fmtNum(now, 3)} ${a.units}: extra passes are added above the original ones.`
      : e.top === null ? 'Enter the top of the material to change the step.' : 'Only smaller steps are possible here.'}</div>
  </div>`;
}

const sameVal = (a, b) => Math.abs(a - b) < 1e-9 * Math.max(1, Math.abs(a));

function onInput(ev) {
  const t = ev.target;
  if (!t.dataset.kind || !cur) return;
  const k = +t.dataset.op;
  const e = cur.edits[k];
  const v = t.value === '' ? null : parseFloat(t.value);
  const kind = t.dataset.kind;
  if (kind === 'skip') { e.skip = !t.checked; render(); return; }
  if (kind === 'maxStep') e.maxStep = v > 0 ? v : null;
  else if (kind === 'top') e.top = v;
  else {
    const key = parseFloat(t.dataset.key);
    if (v > 0 && !sameVal(v, key)) e[kind].set(key, v); else e[kind].delete(key);
    t.closest('tr').classList.toggle('changed', e[kind].has(key));
    return;
  }
  // Step inputs: redraw the step part only, keeping the focus in the field being typed in.
  const sec = t.closest('.tune-op');
  const old = sec.querySelector('.tune-step');
  const tmp = document.createElement('div');
  tmp.innerHTML = stepHtml(cur.a.ops[k], k);
  old.querySelector('.tune-step-res').replaceWith(tmp.querySelector('.tune-step-res'));
  old.querySelector('.muted').replaceWith(tmp.querySelector('.muted'));   // the biggest step depends on the top
  const ms = old.querySelector('input[data-kind="maxStep"]');
  if (e.maxStep === null && ms && ms !== t) ms.value = tmp.querySelector('input[data-kind="maxStep"]').value;
}

function onClick(ev) {
  const b = ev.target.closest('button');
  if (!b || !cur) return;
  const k = +b.dataset.op;
  const op = cur.a.ops[k];
  const e = cur.edits[k];
  if (b.dataset.reset) {
    cur.edits[k] = { feeds: new Map(), speeds: new Map(), pecks: new Map(), maxStep: null, top: defaultTop(op) };
  } else if (b.dataset.pct) {
    const f = 1 + b.dataset.pct / 100;
    for (const fe of op.feedList) {
      const v = Math.round((e.feeds.get(fe.value) ?? fe.value) * f);
      if (sameVal(v, fe.value)) e.feeds.delete(fe.value); else e.feeds.set(fe.value, v);
    }
  } else return;
  render();
}

/**
 * The new program for the window `c`, built in the worker: {blob, summary, opLines}. null when it
 * couldn't be built (the window says why) or when the window was closed meanwhile.
 */
async function build(c) {
  $('tuneSave').disabled = true;
  $('tunePreview').disabled = true;
  message('Building the new program…');
  try {
    const result = await call('apply', c.edits, { source: c.name, date: new Date() });
    if (cur !== c) return null;
    message('');
    return result;
  } catch (e) {
    if (cur !== c) return null;
    log.error('feeds: building the new program failed:', e);
    message(`Could not build the new program: ${esc(e.message)}`, 'err');
    return null;
  } finally {
    if (cur === c) {
      $('tuneSave').disabled = false;
      $('tunePreview').disabled = false;
    }
  }
}

async function preview() {
  const c = cur;
  if (!c) return;
  const name = $('tuneName').value || c.name;
  const result = await build(c);
  if (!result) return;
  const text = await result.blob.text();
  if (cur !== c) return;
  hooks.openPreview(name, text);
  $('tuneDlg').close();
}

/** name.nc -> name_adj1.nc, or the next number not in the folder yet. */
async function freeName(folder, name) {
  let names = new Set();
  try {
    const d = await (await fetch('/api/files?path=' + encodeURIComponent(folder), { cache: 'no-store' })).json();
    names = new Set((d.entries || []).map((e) => e.name.toLowerCase()));
  } catch { /* guess */ }
  const ext = GCODE_RE.exec(name)?.[0] || '.nc';
  const stem = stripGcodeExt(name).replace(/_adj\d+$/i, '');
  for (let n = 1; ; n++) {
    const c = `${stem}_adj${n}${ext}`;
    if (!names.has(c.toLowerCase())) return c;
  }
}

function message(text, kind = '') {
  $('tuneMsg').innerHTML = sentence(text);
  $('tuneMsg').className = 'tune-msg' + (kind ? ' ' + kind : '');
}

async function save() {
  const c = cur;   // the window can be closed (cur = null) while this waits for the worker or the Pi
  if (!c) return;
  const name = $('tuneName').value.trim();
  if (!name || /[\\/<>:"|?*]/.test(name) || name.startsWith('.')) { message('Enter a valid file name.', 'err'); return; }
  if (name.toLowerCase() === c.name.toLowerCase()) { message('Choose a new name: the original file is kept as it is.', 'err'); return; }
  if (c.edits.every((e) => e.skip)) { message('Every operation is left out: include at least one.', 'err'); return; }
  const sum = summarize(c.a, c.edits);
  const changes = sum.some((s) => s.skipped || s.values.some((v) => !sameVal(v.before, v.now)));
  if (!changes && !await ask({ title: 'Nothing was changed', text: 'Save a copy anyway?', ok: 'Save a copy' })) return;
  if (cur !== c) return;
  const result = await build(c);
  if (!result) return;
  $('tuneSave').disabled = true;
  message('Saving…');
  try {
    const upload = (overwrite) => fetchJson(`/api/files/upload?path=${encodeURIComponent(c.folder)}&name=${encodeURIComponent(name)}`
      + (overwrite ? '&overwrite=1' : ''),
      { method: 'POST', headers: { 'X-CNC-Control': '1', 'Content-Type': 'application/octet-stream' }, body: result.blob });
    let res = await upload(false);
    if (!res.ok && res.exists) {
      if (!await ask({ title: 'Replace the file?', text: `${name} already exists in this folder.`, ok: 'Replace', danger: true })) {
        message('');
        return;
      }
      res = await upload(true);
    }
    if (!res.ok) throw new Error(res.message || 'failed');
    const path = (c.folder ? c.folder + '/' : '') + name;
    // Only what the Feeds log shows (the server keeps nothing else)
    const ops = result.summary.map((s) => ({ op: s.op, name: s.name, tool: s.tool, skipped: s.skipped,
      values: s.values.map((v) => ({ what: v.what, unit: v.unit, fusion: v.fusion, now: v.now })) }));
    const r2 = await fetch('/api/tuning', { method: 'POST', headers: writeHeaders, body: JSON.stringify({
      action: 'add', path, source: c.name, base: c.a.base || c.name, units: c.a.units, ops }) });
    const res2 = await r2.json().catch(() => ({ ok: false }));
    const stopped = stoppedOp(c);
    const startHint = stopped >= 0 && !c.edits[stopped].skip && result.opLines[stopped]
      ? ` Op ${stopped + 1} starts at line ${result.opLines[stopped]} of the new file.` : '';
    message(`Saved <b>${esc(name)}</b>. Load it into the machine to run it.${startHint}` +
      (res2.ok ? '' : ' (It could not be added to the Feeds log.)'), 'ok');
    log.info(`feeds: saved ${path} from ${c.name}`);
    hooks.filesReload?.();
    const free = await freeName(c.folder, c.name);
    if (cur === c) $('tuneName').value = free;
  } catch (e) {
    message(`Could not save: ${esc(e.message)}`, 'err');
  } finally {
    if (cur === c) $('tuneSave').disabled = false;
  }
}

// ---------------------------------------------------------------- Feeds tab (the log)

let logEntries = [];
let logSeq = -1;
let logReq = 0;          // counts the log requests: only the newest answer is used
let logRunning = false;  // a request is on its way (every state update would start another one)

export async function tuneLogLoad(force = false, seq = null) {
  if (!force && ((seq !== null && seq === logSeq) || logRunning)) return;
  const my = ++logReq;
  logRunning = true;
  let d;
  try {
    d = await (await fetch('/api/tuning', { cache: 'no-store' })).json();
  } catch {
    if (my === logReq) $('tuneList').innerHTML = `<p class="tune-err">${UNREACHABLE}</p>`;
    return;
  } finally {
    if (my === logReq) logRunning = false;
  }
  if (my !== logReq) return;
  logEntries = d.entries || [];
  logSeq = d.seq;
  renderLog();
}

const BIN = '<svg viewBox="0 0 24 24"><path d="M4 7h16M10 11v6m4-6v6M6 7l1 13h10l1-13M9 7V4h6v3"/></svg>';
const fmtWhen = (t) => new Date(t * 1000).toLocaleString([], { dateStyle: 'short', timeStyle: 'short' });
const fmtDur = (s) => {
  s = Math.round(s);
  const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60;
  return (h ? `${h}:${String(m).padStart(2, '0')}` : m) + ':' + String(s % 60).padStart(2, '0');
};

function changedValues(op) {
  return (Array.isArray(op.values) ? op.values : []).filter((v) => v && !sameVal(v.fusion, v.now));
}

function valueText(v) {
  return `${esc(v.what)}: <b>${fmtNum(v.now, 4)}</b> ${esc(v.unit)} <span class="muted">(Fusion ${fmtNum(v.fusion, 4)})</span>`;
}

function renderLog() {
  const loaded = hooks.loadedFile?.() || '';
  if (!logEntries.length) {
    $('tuneList').innerHTML = `<p class="muted tune-empty">Nothing adjusted yet. In the Files tab, open a program's
      <b>Feeds &amp; steps</b> window (the sliders button) to change its feeds or step height.</p>`;
    return;
  }
  // What worked, per tool: the newest entry marked "worked" for each tool and operation.
  const best = new Map();
  for (const e of logEntries) {
    if (e.status !== 'good') continue;
    for (const op of e.ops || []) {
      if (op.skipped || !changedValues(op).length) continue;
      best.set(`${op.tool}|${op.name}`, { e, op });
    }
  }
  let html = '';
  if (best.size) {
    html += '<h3>Worked – copy these into Fusion</h3><div class="tune-best">';
    for (const { e, op } of best.values()) {
      html += `<div class="tune-card good"><div><b>${esc(op.tool || 'Tool ?')}</b></div>
        <div class="muted">${esc(op.name)} · ${esc(e.base || e.source)} · ${fmtWhen(e.time)}</div>
        <ul>${changedValues(op).map((v) => `<li>${valueText(v)}</li>`).join('')}</ul></div>`;
    }
    html += '</div>';
  }
  html += '<h3>Adjusted files</h3>';
  for (const e of [...logEntries].reverse()) {
    const isLoaded = loaded && loaded === e.path;
    const runs = (e.runs || []).map((r) => r.done
      ? `<li class="ok">Ran to the end ${fmtWhen(r.end)} (${fmtDur(r.end - r.start)})</li>`
      : `<li class="warn">Stopped at line ${r.line} of ${r.lines} ${fmtWhen(r.end)} (${fmtDur(r.end - r.start)})</li>`).join('');
    const ops = (e.ops || []).map((op) => {
      if (op.skipped) return `<li class="muted">Op ${esc(op.op)} · ${esc(op.name)}: left out</li>`;
      const ch = changedValues(op);
      if (!ch.length) return '';
      return `<li><b>Op ${esc(op.op)} · ${esc(op.name)}</b> <span class="muted">${esc(op.tool)}</span>
        <ul>${ch.map((v) => `<li>${valueText(v)}</li>`).join('')}</ul></li>`;
    }).join('');
    html += `<div class="tune-card ${e.status}${isLoaded ? ' loaded' : ''}" data-id="${esc(e.id)}">
      <div class="tune-card-head"><b>${esc(e.name)}</b>${isLoaded ? '<span class="tag">loaded in TNG</span>' : ''}
        <button type="button" class="ficon del" data-del="${esc(e.id)}" title="Remove from the log (the file stays)">${BIN}</button></div>
      <div class="muted">${fmtWhen(e.time)} · from ${esc(e.source)}${e.base && e.base !== e.source ? ` (Fusion file ${esc(e.base)})` : ''}</div>
      <ul class="tune-ops">${ops || '<li class="muted">No values changed</li>'}</ul>
      ${runs ? `<ul class="tune-runs">${runs}</ul>` : '<div class="muted">Not run yet</div>'}
      <div class="tune-status" role="group" aria-label="How did it go?">
        <button type="button" class="vbtn${e.status === 'good' ? ' active' : ''}" data-status="good">Worked</button>
        <button type="button" class="vbtn${e.status === 'bad' ? ' active bad' : ''}" data-status="bad">Still too much</button>
        <button type="button" class="vbtn${!e.status ? ' active' : ''}" data-status="">Not sure yet</button>
      </div>
      <input class="tune-note-in" data-note="1" maxlength="1000" placeholder="Note (sound, chips, finish…)" value="${esc(e.note)}">
      <p class="tune-card-msg" aria-live="polite"></p>
    </div>`;
  }
  $('tuneList').innerHTML = html;
}

const post = (body) => fetchJson('/api/tuning', { method: 'POST', headers: writeHeaders, body: JSON.stringify(body) });

/** What a change to a log entry did, at the bottom of its card (an OK goes away after a while). */
function cardMessage(id, text, kind) {
  const el = $('tuneList').querySelector(`.tune-card[data-id="${CSS.escape(id)}"] .tune-card-msg`);
  if (!el) return;
  el.textContent = sentence(text);
  el.className = 'tune-card-msg ' + kind;
  if (kind === 'ok') setTimeout(() => { if (el.textContent === sentence(text)) el.textContent = ''; }, 4000);
}

async function onLogClick(ev) {
  const b = ev.target.closest('button');
  if (!b) return;
  const card = b.closest('.tune-card');
  if (b.dataset.del) {
    if (!await ask({ title: 'Remove the entry?', text: 'It is removed from the Feeds log; this cannot be undone. The file itself stays on the Pi.',
      ok: 'Remove', danger: true })) return;
    const res = await post({ action: 'delete', id: b.dataset.del });
    if (!res.ok) { cardMessage(b.dataset.del, `Could not remove it: ${res.message || 'failed'}`, 'err'); return; }
    tuneLogLoad(true);
  } else if (b.dataset.status !== undefined && card) {
    const id = card.dataset.id;
    const res = await post({ action: 'update', id, status: b.dataset.status });
    if (res.ok) await tuneLogLoad(true);
    cardMessage(id, res.ok ? 'Saved.' : `Could not save: ${res.message || 'failed'}`, res.ok ? 'ok' : 'err');
  }
}

async function onLogChange(ev) {
  const t = ev.target;
  if (!t.dataset.note) return;
  const id = t.closest('.tune-card').dataset.id;
  const res = await post({ action: 'update', id, note: t.value });
  if (!res.ok) log.warn('feeds: note not saved:', res.message);
  cardMessage(id, res.ok ? 'Note saved.' : `Could not save the note: ${res.message || 'failed'}`, res.ok ? 'ok' : 'err');
}
