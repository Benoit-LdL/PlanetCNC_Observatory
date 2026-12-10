// The /surfacing page: enter the rough stock, the bit and the cutting values, see the stock and the
// toolpath on the machine's bed, simulate the cut, and save the program in the Files folder.
// This file is the wiring; the parts are in modules:
//   surfacing-gcode.js    the program itself (and migrateParams: the form's old names)
//   stock-sim.js          the stock as a height map and the simulation of the cut (DOM-free)
//   surfacing-form.js     reading / filling the form, what the browser remembers, the Pi's "More settings"
//   surfacing-library.js  the saved stocks and bits (select, Save as..., Delete, "Changed")
//   surfacing-more.js     the Surface more dialog
// Names: sizeX is the stock's "Width (X)", sizeY its "Length (Y)"; zMode is 'top' or 'spoilboard'; `stock` is the
// stock picked for the cutting values; `travel` is the machine's travel (the box drawn on the bed).
// Nothing here talks to TNG except sending the program to load: it is saved or loaded; running it happens at the machine.

import { Viewer } from './viewer.js';
import { buildToolpath } from './gcode.js';
import { planSurfacing, DEFAULTS, fmt } from './surfacing-gcode.js';
import { log } from './log.js';
import { withGcodeExt } from './gcode-name.js';
import { initHelp } from './help.js';
import { followState } from './nav.js';
import { initSystem, systemOnState } from './system-ui.js';
import { sentence, fetchJson, UNREACHABLE, WRITE_HEADERS as writeHeaders } from './msg.js';
import { loadBlockReason } from './load-reason.js';
import { ask } from './dialog.js';
import { STOCK_KEYS } from './presets.js';
import { createSimulation, duration } from './stock-sim.js';
import { FIELDS, TEXT_FIELDS, CHECK_FIELDS, SHARED_FIELDS, readForm, fillForm, remember, recall, loadShared, saveSharedSoon, sharedPending } from './surfacing-form.js';
import { library } from './surfacing-library.js';
import { initMore, lastRecord } from './surfacing-more.js';
import { setText, setTip } from './surfacing-util.js';
import { $, esc } from './util.js';

const PRESET_KEYS = STOCK_KEYS.map(([k]) => k);   // what a stock stores (its cutting values)

const REBUILD_MS = 150;          // the program is built again this long after the last edit
const TOOL_LEN_MIN = 10, TOOL_LEN_MAX = 25, TOOL_LEN_PER_D = 0.4;   // mm: the bit's drawn length, from its diameter

// The page's state, all in one place
const state = {
  plan: null,         // the program planned from the form now (planSurfacing's result)
  lastParams: null,   // the form's values it was planned from
  timer: null,        // a rebuild waiting for typing to stop
  travel: null,       // the machine's travel from the current work zero: {min, max}, or null when TNG doesn't say
  travelOffset: null, // work zero minus machine zero, as last seen at rest
  filesEnabled: false,
  nameEdited: false,  // the file name was typed: it stops following the form
  busy: false,        // saving or loading
  lastRun: null,      // the last program loaded, {name, time, params, top, finalTop, zOffset, tool, first, more}
  lastNow: null,      // {zOffset, tool}: TNG's Z zero and tool now (onState)
  tngLoad: 'TNG is not connected',   // why the program can't be loaded in TNG now ('' = it can)
};

// ---------------------------------------------------------------- the 3D view

const viewer = new Viewer($('viewport'));
let firstPath = true;

const setPressed = (b, on) => { b.classList.toggle('active', on); b.setAttribute('aria-pressed', String(on)); };
document.querySelectorAll('[data-view]').forEach((b) => b.setAttribute('aria-pressed', String(b.classList.contains('active'))));
document.querySelectorAll('[data-view]').forEach((b) => b.addEventListener('click', () => {
  document.querySelectorAll('[data-view]').forEach((x) => setPressed(x, x === b));
  viewer.setView(b.dataset.view);
}));
$('fitBtn').addEventListener('click', () => viewer.fit());
viewer.machineButton($('machineBtn'));
$('machineBtn').setAttribute('aria-pressed', String($('machineBtn').classList.contains('active')));
$('machineBtn').addEventListener('click', () => $('machineBtn').setAttribute('aria-pressed', String($('machineBtn').classList.contains('active'))));
$('pathBtn').setAttribute('aria-pressed', 'true');
$('pathBtn').addEventListener('click', () => {
  const on = !$('pathBtn').classList.contains('active');
  setPressed($('pathBtn'), on);
  if (viewer.path) viewer.path.visible = on;
  viewer.dirty = true;
});

function showProgram(result, p) {
  const path = buildToolpath(result.text);
  viewer.setProgram(path, !firstPath);
  if (firstPath && path) firstPath = false;
  if (viewer.path) viewer.path.visible = $('pathBtn').classList.contains('active');
  viewer.setToolShape({ d: p.toolD, cr: 0, tipAngle: 0, kind: 'flat end mill',
                        length: Math.min(Math.max(TOOL_LEN_MIN, p.toolD * TOOL_LEN_PER_D), TOOL_LEN_MAX) });
}

// ---------------------------------------------------------------- simulation

const simulation = createSimulation(viewer, {
  time: (label, permille) => {
    $('simTime').textContent = label;
    if (document.activeElement !== $('simSlider')) $('simSlider').value = permille;
  },
  playing: (on) => { $('simPlay').innerHTML = on ? '<span aria-hidden="true">⏸</span> Pause' : '<span aria-hidden="true">▶</span> Play'; },
  speed: () => Number($('simSpeed').value),
});

$('simPlay').addEventListener('click', () => simulation.toggle());
$('simReset').addEventListener('click', () => { simulation.stop(); simulation.seek(0); });
$('simEnd').addEventListener('click', () => { simulation.stop(); simulation.seekEnd(); });
$('simSlider').addEventListener('input', () => { simulation.stop(); simulation.seekFraction($('simSlider').value / 1000); });

// ---------------------------------------------------------------- the form

function update() {
  const p = readForm();
  state.lastParams = p;
  remember(p);
  const result = planSurfacing(p, { travel: state.travel });   // the end position stays inside the travel
  state.plan = result;

  // Each Z zero asks for its own numbers (the other mode's stay in the form for switching back)
  const spoil = p.zMode === 'spoilboard';   // Z zero on the spoilboard
  document.querySelectorAll('#form [data-mode]').forEach((el) => { el.hidden = el.dataset.mode !== p.zMode; });
  for (const f of FIELDS) $(f).classList.toggle('bad', !TEXT_FIELDS.has(f) && !CHECK_FIELDS.has(f) && !(Number.isFinite(p[f]) && p[f] >= 0));
  $('stepoverMm').textContent = Number.isFinite(p.toolD * p.stepover) ? `% of Ø = ${fmt(p.toolD * p.stepover / 100)} mm` : '% of Ø';
  $('zHint').textContent = spoil
    ? 'To bring stock that is already flat to a thickness. Touch off Z on the spoilboard and measure the stock\'s current thickness at its highest point. The program starts by going up to the safe height (above the stock top) wherever the bit is, then sideways to the start point, then down. Keep clamps lower than the safe height.'
    : 'To surface the rough top of the stock. Touch off Z on its highest point; the program removes the depth from there. The program starts by going up to the safe height wherever the bit is, then sideways to the start point, then down. Keep clamps lower than the safe height.';
  const ax = p.direction === 'y' ? 'Y' : 'X';
  $('cutWay').options[1].textContent = `+${ax} only`;
  $('cutWay').options[2].textContent = `−${ax} only`;
  stocks.showChanged(p);
  bits.showChanged(p);

  const notes = result.errors.map((e) => `<li class="err">${esc(e)}</li>`);
  if (result.errors.length) {
    $('summary').innerHTML = '';
    $('notes').innerHTML = notes.join('');
    syncButtons();
    return;
  }
  const { info } = result;
  notes.push(...result.warnings.map((w) => `<li>${esc(w)}</li>`), ...travelNotes(info).map((w) => `<li>${esc(w)}</li>`));
  $('notes').innerHTML = notes.join('');
  const rows = [
    ['Passes', `${info.passes} × ${fmt(info.passDepth)} mm`],
    ...(p.startAbove > 0 ? [['First pass from', `Z${fmt(info.startZ)}, ${fmt(p.startAbove)} mm above Z0`]] : []),
    ['Lines per pass', `${info.lines}, ${fmt(info.step)} mm apart at most${p.cutWay === 'both' ? '' : `, all cut towards ${p.cutWay === 'plus' ? '+' : '−'}${p.direction === 'y' ? 'Y' : 'X'}`}`],
    ['Last pass at', `Z${fmt(info.finalTop)}`],
    spoil ? ['Removes', `${fmt(info.depth)} mm, ${fmt(p.current)} → ${fmt(p.target)} mm thick`]
          : ['Removes', `${fmt(info.depth)} mm from the top`],
    ['Bit centre travels', `X ${fmt(info.bounds.min[0])} … ${fmt(info.bounds.max[0])}, Y ${fmt(info.bounds.min[1])} … ${fmt(info.bounds.max[1])}`],
    ['Run time', `about ${duration(info.time)}`],
  ];
  $('summary').innerHTML = rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('');
  syncButtons();
  if (!state.nameEdited) $('fileName').value = defaultName(p);

  simulation.showStock(p.sizeX, p.sizeY, info.top, info.bottom);
  showProgram(result, p);
  simulation.load(result, p.toolD);
}

function schedule() {
  clearTimeout(state.timer);
  state.timer = setTimeout(() => {
    try {
      update();
    } catch (e) {
      log.error('surfacing: building the program failed:', e);
      $('notes').innerHTML = `<li class="err">Could not build the program: ${esc(e.message)}</li>`;
    }
  }, REBUILD_MS);
}

$('form').addEventListener('input', schedule);
$('form').addEventListener('change', schedule);
for (const f of SHARED_FIELDS) {
  $(f).addEventListener('input', saveSharedSoon);
  $(f).addEventListener('change', saveSharedSoon);
}
$('form').addEventListener('submit', (e) => e.preventDefault());

// ---------------------------------------------------------------- the machine's travel

/** Where the path leaves the machine's travel, as notes for the page. */
function travelNotes(info) {
  if (!state.travel) return ['Machine travel unknown (TNG not connected): check that the path fits on the machine.'];
  const out = [];
  const { min, max } = info.bounds;
  for (const [k, axis] of [[0, 'X'], [1, 'Y']]) {
    if (min[k] < state.travel.min[k] - 0.01 || max[k] > state.travel.max[k] + 0.01) {
      out.push(`The bit goes outside the machine's ${axis} travel (${fmt(min[k])} … ${fmt(max[k])}; ` +
               `travel ${fmt(state.travel.min[k])} … ${fmt(state.travel.max[k])} from the current work zero).`);
    }
  }
  if (min[2] < state.travel.min[2] - 0.01) out.push(`Z${fmt(min[2])} is below the machine's Z travel from the current work zero.`);
  if (max[2] > state.travel.max[2] + 0.01) out.push(`The safe height Z${fmt(max[2])} is above the machine's Z travel from the current work zero.`);
  return out;
}

const round3 = (v) => Math.round(v * 1e3) / 1e3;   // the state's w - m has float noise: it must not look like a move

/** Every state update from followState (name, title and nav are done there; {} = server not reachable). */
function onState(s) {
  if (!Object.keys(s).length) {
    state.tngLoad = UNREACHABLE;
    syncButtons();
    systemOnState({});   // OFFLINE, and no E-stop from here
    return;
  }
  {
    systemOnState(s);   // status and E-stop in the top bar
    const w = s.work || [], m = s.machine || [];
    if (w.length >= 3 && m.length >= 3 && (s.idle || !state.travelOffset)) state.travelOffset = [0, 1, 2].map((k) => round3(w[k] - m[k]));
    // Where TNG's Z zero is now, and the tool: Surface more checks them against the last program's
    state.lastNow = { zOffset: w.length >= 3 && m.length >= 3 ? Math.round((w[2] - m[2]) * 1e4) / 1e4 : null, tool: s.tool ?? null };
    const next = s.limits && state.travelOffset ? {
      min: [0, 1, 2].map((k) => round3(s.limits.min[k] + state.travelOffset[k])),
      max: [0, 1, 2].map((k) => round3(s.limits.max[k] + state.travelOffset[k])),
    } : null;
    const changed = JSON.stringify(next) !== JSON.stringify(state.travel);
    state.travel = next;
    viewer.setBed(state.travel);
    setText($('travelNote'), state.travel ? 'Box: machine travel' : '');
    state.tngLoad = loadBlockReason(s);
    syncButtons();
    more.recheck();   // Surface more checks the Z zero, the tool, TNG and the travel again: only when one changed
    if (s.files_enabled !== state.filesEnabled) {
      state.filesEnabled = !!s.files_enabled;
      showFolder();
    }
    // The end position is kept inside the travel (from the current work zero): build the program again
    if (changed && state.plan) schedule();
  }
}

// ---------------------------------------------------------------- stocks and bits
// Named values kept on the Pi (the Stock & Bit page shows them all): a stock (oak...) holds the cutting
// values, a bit its diameter; see surfacing-library.js.

const stocks = library({
  api: '/api/surfacing/presets', select: 'stock', save: 'stockSave', del: 'stockDelete', msg: 'stockMsg', changed: 'stockChanged',
  none: 'No saved stock', what: 'stock',
  fields: Object.fromEntries(PRESET_KEYS.map((k) => [k, k])),
  missing: 'Fill in spindle speed, feeds, step-down and stepover first.',
  ask: { title: 'Save as a stock', label: 'Stock',
         text: 'The spindle speed, feeds, step-down and stepover, under the name of a stock (e.g. Oak).' },
}, schedule);
const bits = library({
  api: '/api/surfacing/bits', select: 'bit', save: 'bitSave', del: 'bitDelete', msg: 'bitMsg', changed: 'bitChanged',
  none: 'No saved bit', what: 'bit',
  fields: { d: 'toolD' },
  missing: 'Fill in the bit diameter first.',
  ask: { title: 'Save as a bit', label: 'Bit', text: 'The bit diameter, under the name of the bit (e.g. Surfacing 50 mm).' },
}, schedule);

// Changed on the Stock & Bit page (another tab, or another device): pick them up when this page
// is shown again.
document.addEventListener('visibilitychange', async () => {
  if (document.hidden) return;
  const [shared] = await Promise.all([sharedPending() ? null : loadShared(), stocks.load(), bits.load()]);
  // Changed on another device meanwhile: take them (unless a change made here is still to be saved)
  if (shared && !sharedPending()) {
    const now = readForm();
    if (SHARED_FIELDS.some((f) => f in shared && shared[f] !== now[f])) { fillForm(shared); schedule(); }
  }
  const p = readForm();
  stocks.showChanged(p);
  bits.showChanged(p);
});

// ---------------------------------------------------------------- saving the program

$('fileName').addEventListener('input', () => { state.nameEdited = $('fileName').value.trim() !== ''; });
$('fileName').addEventListener('keydown', (e) => { if (e.key === 'Enter' && !$('saveBtn').disabled) $('saveBtn').click(); });

function defaultName(p) {
  const mat = (p.stock || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
  const cut = p.zMode === 'spoilboard' ? `to${fmt(p.target)}mm` : `${fmt(p.depth)}mm`;
  return `surface_${mat ? mat + '_' : ''}${fmt(p.sizeX)}x${fmt(p.sizeY)}_${cut}.nc`;
}

function message(html, kind = '') {
  $('saveMsg').innerHTML = sentence(html);
  $('saveMsg').className = 'pl-msg' + (kind ? ' ' + kind : '');
}

function syncButtons() {
  const ready = !!state.plan && !state.plan.errors.length && !state.busy;
  $('saveBtn').disabled = !ready || !state.filesEnabled;
  setTip($('saveBtn'), !state.filesEnabled ? 'No Files folder: choose one in Settings' : state.busy ? 'Busy…'
    : !ready ? 'Fix the values marked in red first' : 'Save the program in the Files folder');
  $('loadBtn').disabled = !ready || !!state.tngLoad;
  setTip($('loadBtn'), state.tngLoad || (state.busy ? 'Busy…' : !ready ? 'Fix the values marked in red first'
    : 'Load the program into the machine (TNG) without saving it (it does not start it)'));
  $('moreBtn').disabled = !state.lastRun || !!state.tngLoad || state.busy;
  setTip($('moreBtn'), !state.lastRun ? 'Load a program into the machine first: Surface more continues from where it ended'
    : state.tngLoad || (state.busy ? 'Busy…' : `The last program loaded (${state.lastRun.name}) again, deeper: from Z${fmt(state.lastRun.finalTop)}, where it ended, with the same Z zero`));
  // The same reasons in plain sight: a phone shows no tooltips
  setText($('whyHint'), [state.tngLoad && `Send to machine: ${state.tngLoad.replace(/\.$/, "")}.`,
    !state.lastRun && 'Surface more: load a program into the machine first; it continues from where that ended.']
    .filter(Boolean).join(' '));
}

async function showFolder() {
  syncButtons();
  if (!state.filesEnabled) {
    $('folderHint').textContent = 'No Files folder: choose one in Settings to save programs.';
    return;
  }
  // The path comes with /api/surfacing/defaults (a cheap read); an older server doesn't send it: list the folder then
  let dir = null;
  try {
    const d = await (await fetch('/api/surfacing/defaults', { cache: 'no-store' })).json();
    if (typeof d.files_dir === 'string') dir = d.files_dir;
  } catch { /* the fallback below */ }
  if (dir !== null) { $('folderHint').textContent = dir ? `Saved in ${dir}.` : ''; return; }
  try {
    const d = await (await fetch('/api/files?path=', { cache: 'no-store' })).json();
    $('folderHint').textContent = d.ok ? `Saved in ${d.abs}.` : '';
  } catch { $('folderHint').textContent = ''; }
}

async function upload(name, text, overwrite) {
  const url = `/api/files/upload?path=&name=${encodeURIComponent(name)}${overwrite ? '&overwrite=1' : ''}`;
  return fetchJson(url, { method: 'POST', body: text, headers: { 'X-CNC-Control': '1', 'Content-Type': 'application/octet-stream' } });
}

/** Save the program in the Files folder; returns its name, or null when it wasn't saved. */
async function saveProgram() {
  if (!state.plan || state.plan.errors.length) return null;
  let name = $('fileName').value.trim();
  if (!name || /[\\/<>:"|?*]/.test(name) || name.startsWith('.')) { message('Enter a valid file name.', 'err'); return null; }
  name = withGcodeExt(name);
  $('fileName').value = name;
  // The program carries the date it was made: rebuild it now, with the values on screen
  const text = planSurfacing(state.lastParams, { travel: state.travel }).text;
  message('Saving…');
  try {
    let res = await upload(name, text, false);
    if (!res.ok && res.exists) {
      if (!await ask({ title: 'Replace the file?', text: `${name} already exists in the Files folder.`, ok: 'Replace', danger: true })) {
        message('');
        return null;
      }
      res = await upload(name, text, true);
    }
    if (!res.ok) throw new Error(res.message || 'failed');
    log.info(`surfacing: saved ${name} (${state.plan.info.passes} passes, ${fmt(state.plan.info.depth)} mm)`);
    return name;
  } catch (e) {
    log.warn(`surfacing: saving ${name} failed:`, e.message);
    message(`Could not save: ${esc(e.message)}`, 'err');
    return null;
  }
}

async function withButtons(work) {
  state.busy = true;
  syncButtons();
  try { await work(); } finally { state.busy = false; syncButtons(); }
}

$('saveBtn').addEventListener('click', () => withButtons(async () => {
  const name = await saveProgram();
  if (name) message(`Saved ${esc(name)}. Load it into the machine to run it.`, 'ok');
}));

$('loadBtn').addEventListener('click', () => withButtons(async () => {
  if (!state.plan || state.plan.errors.length) return;
  let name = $('fileName').value.trim() || defaultName(state.lastParams);
  name = withGcodeExt(name);
  // The program carries the date it was made: rebuild it now, with the values on screen
  const text = planSurfacing(state.lastParams, { travel: state.travel }).text;
  message('Loading into the machine…');
  // What it was made from, kept on the Pi for Surface more
  const surfacing = { params: state.lastParams, top: state.plan.info.top, finalTop: state.plan.info.finalTop };
  const res = await fetchJson('/api/tng/send', { method: 'POST', headers: writeHeaders, body: JSON.stringify({ name, text, surfacing }) });
  if (res.surfacing_last) state.lastRun = lastRecord(res.surfacing_last);
  if (res.ok && res.loaded) {
    message(`Loaded ${esc(name)} into the machine (not saved): start it there.`, 'ok');
    log.info(`surfacing: sent ${name} to TNG (${state.plan.info.passes} passes, ${fmt(state.plan.info.depth)} mm)`);
  } else if (res.ok) {
    message(`${esc(res.message)}: check TNG.`, 'err');
  } else {
    log.warn(`surfacing: sending ${name} to TNG failed:`, res.message);
    message(`Could not load it into the machine: ${esc(res.message || 'failed')}`, 'err');
  }
}));

const more = initMore({ state, travelNotes, withButtons, syncButtons, message });

// ---------------------------------------------------------------- start

(async () => {
  const saved = recall();
  if (saved && saved.zMode === 'spoilboard' && !('current' in saved) && saved.thickness > 0 && saved.depth > 0) {
    // Saved before the spoilboard mode had its own fields: same cut, in the new terms
    saved.current = saved.thickness;
    saved.target = saved.thickness - saved.depth;
  }
  initSystem();   // the E-stop button
  initHelp($('form'));
  // The Pi's "More settings" win over this browser's copy: the last ones set, on any device
  const shared = await loadShared();
  fillForm({ ...DEFAULTS, ...(saved || {}), ...(shared || {}) });
  await Promise.all([stocks.load(saved?.stock || ''), bits.load(saved?.bit || '')]);
  schedule();
  followState(onState, 'Surfacing');   // every second, so the status and the E-stop are as current as on the dashboard
  more.loadLast();
})();
