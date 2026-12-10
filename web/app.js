import { lazyViewer } from './viewer-lazy.js';
import { ask, askText } from './dialog.js';
import { loadBlockReason } from './load-reason.js';
import { buildToolpath, parseTools } from './gcode.js';
import { log } from './log.js';
import { initSystem, systemOnState } from './system-ui.js';
import { navOnState, viewerQuery } from './nav.js';
import { sentence, UNREACHABLE } from './msg.js';
import { cameraPlayer } from './mjpeg.js';
import { openLiveStream } from './live-stream.js';

const $ = (id) => document.getElementById(id);
const ROW_H = 20;          // must match .row height in style.css
const OVERSCAN = 30;       // extra G-code rows rendered above/below the visible area
const AXES = ['X', 'Y', 'Z', 'A', 'B', 'C'];

// The 3D view loads three.js from a CDN, so it loads after the page starts: without internet it says
// so in its panel and the rest of the dashboard works (viewer-lazy.js)
const viewer = lazyViewer($('viewport'));

let state = {};
let coordMode = 'work';
let programId = null;
let programLoading = null;
let programRetry = null;      // { id, until }: a failed load of this program id is not retried before then
let programBackoff = 5000;    // ms; doubles with each failure (up to 60 s)
let jobStart = null;
let wasRunning = false;
let bedOffset = null;   // work - machine, measured while idle (see the bed in onState)

/** Write text only when it differs: state updates come 5-10 times a second, mostly with the same values,
 *  and every write makes the browser re-check styles (and tooltip.js's MutationObserver run again). */
function setText(el, text) {
  if (el.textContent !== text) el.textContent = text;
}

// ---------------------------------------------------------------- DRO

let droValues = [];   // the value spans of the axes shown, in order

function renderDro() {
  const vals = state[coordMode] || [];
  const decimals = state.units === 'in' ? 4 : 3;
  // Always show XYZ; rotary axes only if they're in use.
  const shown = AXES.filter((_, i) => i < 3 || Math.abs(vals[i] || 0) > 1e-9);
  const dro = $('dro');
  if (dro.childElementCount !== shown.length) {
    dro.innerHTML = shown.map((a) =>
      `<div class="axis"><span class="name">${a}</span><span class="value">0</span></div>`).join('');
    droValues = [...dro.querySelectorAll('.value')];
  }
  shown.forEach((a, k) => {
    const v = vals[AXES.indexOf(a)] || 0;
    setText(droValues[k], v.toFixed(decimals));
  });
}

for (const tab of document.querySelectorAll('.tab')) {
  tab.addEventListener('click', () => {
    coordMode = tab.dataset.coord;
    document.querySelectorAll('.tab').forEach((t) => {
      t.classList.toggle('active', t === tab);
      t.setAttribute('aria-pressed', String(t === tab));
    });
    renderDro();
  });
}

// ---------------------------------------------------------------- status / job info

function fmtDuration(sec) {
  if (sec == null || !isFinite(sec) || sec < 0) return '–';
  sec = Math.round(sec);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return (h ? h + ':' + String(m).padStart(2, '0') : m) + ':' + String(s).padStart(2, '0');
}

// Times are formatted with these, made once (the same as toLocaleTimeString with these options)
const fmtHourMin = new Intl.DateTimeFormat([], { hour: '2-digit', minute: '2-digit' });
const fmtClock = new Intl.DateTimeFormat([], { hour: 'numeric', minute: 'numeric', second: 'numeric' });
let shownBarWidth = '';   // what the job bar's width was last set to

function renderInfo() {
  const s = state;
  // The status pill in the top bar is drawn by system-ui.js, as on every page
  const file = s.program_name || s.file || '';
  setText($('fileName'), file || 'No program loaded');   // wraps in full: no title needed

  setText($('feed'), String(Math.round(s.feed || 0)));
  setText($('feedUnit'), s.units === 'in' ? 'in/min' : 'mm/min');
  setText($('spindle'), String(Math.round(s.spindle || 0)));
  setText($('tool'), String(s.tool ?? '–'));
  updateToolShape();   // also writes the tool name, with the size drawn for it
  setText($('coordsys'), s.coordsys || '–');

  const total = s.line_count || codeLines.length || 0;
  const line = s.line || 0;
  const pct = total ? Math.min(100, Math.max(0, (line / total) * 100)) : 0;
  setText($('lineInfo'), total ? `${line} / ${total}` : '– / –');
  setText($('pctInfo'), pct.toFixed(pct < 10 ? 1 : 0) + ' %');
  const barWidth = pct.toFixed(2) + '%';
  if (barWidth !== shownBarWidth) {
    $('jobBar').style.width = shownBarWidth = barWidth;
    $('jobBar').parentElement.setAttribute('aria-valuenow', String(Math.round(pct)));
  }

  // Remaining: TNG's own estimate when available, else extrapolate from the
  // progress made since we started watching this job.
  let remain = typeof s.time_to_end === 'number' && s.time_to_end >= 0 ? s.time_to_end : null;
  if (remain == null && s.running && jobStart && pct - jobStart.pct > 1) {
    const elapsed = (s.server_time ?? Date.now() / 1000) - jobStart.time;
    remain = elapsed * (100 - pct) / (pct - jobStart.pct);
  }
  setText($('remainInfo'), s.running ? fmtDuration(remain) : '–');
  // Since the job started (pauses included); the server keeps the start time.
  const started = s.running && typeof s.job_started === 'number' ? s.job_started : null;
  setText($('startInfo'), started ? fmtHourMin.format(new Date(started * 1000)) : '–');
  setText($('elapsedInfo'), started ? fmtDuration((s.server_time ?? Date.now() / 1000) - started) : '–');

  setText($('updateInfo'), s.bridge_online
    ? fmtClock.format(new Date((s.server_time ?? Date.now() / 1000) * 1000))
    : 'bridge offline');
}

// ---------------------------------------------------------------- G-code listing (virtualized)

const codeEl = $('code');
const rowsEl = $('codeRows');
let codeLines = [];
let activeLine = 0;
let followCode = true;
let rendered = { first: -1, last: -1, active: -1 };

const esc = (t) => t.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
const TOKEN_CLASS = { G: 'tk-g', M: 'tk-m', F: 'tk-f', S: 'tk-s', T: 'tk-t', N: 'tk-n' };
const TOKEN_RE = /(\([^)]*\)?|;.*$)|([A-Za-z])(\s*[-+]?[\d.]*)/g;

function highlight(line) {
  let out = '', last = 0, m;
  TOKEN_RE.lastIndex = 0;
  while ((m = TOKEN_RE.exec(line))) {
    out += esc(line.slice(last, m.index));
    if (m[1]) {
      out += `<span class="tk-c">${esc(m[1])}</span>`;
    } else {
      const L = m[2].toUpperCase();
      const cls = TOKEN_CLASS[L] || ('XYZABCUVWIJKRPQ'.includes(L) ? 'tk-xyz' : '');
      out += cls ? `<span class="${cls}">${esc(m[0])}</span>` : esc(m[0]);
    }
    last = TOKEN_RE.lastIndex;
  }
  return out + esc(line.slice(last));
}

// The highlighted text of the lines drawn lately (by index; emptied when the program changes)
const highlighted = new Map();

function highlightLine(i) {
  let html = highlighted.get(i);
  if (html === undefined) {
    if (highlighted.size > 1000) highlighted.clear();
    html = highlight(codeLines[i]);
    highlighted.set(i, html);
  }
  return html;
}

const rowClass = (n) => n === activeLine ? 'row active' : n < activeLine ? 'row done' : 'row';

function renderCode(force = false) {
  if (!codeLines.length) {
    rowsEl.innerHTML = `<div class="code-empty">${programLoading ? 'Loading program…' : 'No program loaded'}</div>`;
    rendered = { first: -1, last: -1, active: -1 };
    return;
  }
  const top = codeEl.scrollTop, h = codeEl.clientHeight;
  // The rows drawn stay while the visible ones are well inside them: following a running job then only
  // changes the classes of the rows between the old and the new active line, and rebuilds every
  // OVERSCAN / 2 lines instead of with every line.
  const seenFirst = Math.floor(top / ROW_H), seenLast = Math.ceil((top + h) / ROW_H);
  if (!force && rendered.first >= 0 && rowsEl.childElementCount === rendered.last - rendered.first
      && (rendered.first === 0 || seenFirst - rendered.first >= OVERSCAN / 2)
      && (rendered.last === codeLines.length || rendered.last - seenLast >= OVERSCAN / 2)) {
    if (activeLine !== rendered.active) {
      const from = Math.max(rendered.first + 1, Math.min(rendered.active, activeLine));
      const to = Math.min(rendered.last, Math.max(rendered.active, activeLine));
      for (let n = from; n <= to; n++) rowsEl.children[n - 1 - rendered.first].className = rowClass(n);
      rendered.active = activeLine;
    }
    return;
  }
  const first = Math.max(0, seenFirst - OVERSCAN);
  const last = Math.min(codeLines.length, seenLast + OVERSCAN);
  let html = '';
  for (let i = first; i < last; i++) {
    html += `<div class="${rowClass(i + 1)}"><span class="ln">${i + 1}</span><span class="code-text">${highlightLine(i)}</span></div>`;
  }
  rowsEl.style.transform = `translateY(${first * ROW_H}px)`;
  rowsEl.innerHTML = html;
  rendered = { first, last, active: activeLine };
}

function scrollToActive() {
  if (!followCode || !activeLine) return;
  const target = (activeLine - 1) * ROW_H - codeEl.clientHeight / 3;
  codeEl.scrollTop = Math.max(0, target);
}

function setActiveLine(n) {
  if (n === activeLine) return;
  activeLine = n;
  scrollToActive();
  renderCode();
}

codeEl.addEventListener('scroll', () => renderCode());
new ResizeObserver(() => renderCode()).observe(codeEl);
// Only real user input stops auto-follow (programmatic scrolls also fire 'scroll').
for (const ev of ['wheel', 'touchstart', 'pointerdown']) {
  codeEl.addEventListener(ev, () => {
    if (!followCode) return;
    followCode = false;
    $('resumeBtn').hidden = false;
  }, { passive: true });
}
$('resumeBtn').addEventListener('click', () => {
  followCode = true;
  $('resumeBtn').hidden = true;
  scrollToActive();
});

// The 3D view shows the simplified toolpath, built in a worker (big programs take a second or two). The
// worker also reads the program's tool comments (a fraction of the time the path takes), and sends them first.
// It builds one program at a time: Rotate shows a new program after every pause of its slider, and builds
// queued in the worker would each run to the end (seconds for a big program) although only the last counts.
let pathSeq = 0;
let pathText = '';
let pathStarted = 0;
let pathWorker = null;
let pathBusy = false;   // the worker is building a program
let pathNext = null;    // the newest program that came meanwhile ({seq, text, cam}): built when the worker is free
let toolsWait = '';     // the CAM program whose tool comments the worker is reading for the shown program ('': none)
try {
  pathWorker = new Worker(new URL('./toolpath-worker.js', import.meta.url), { type: 'module' });
  pathWorker.onmessage = (e) => {
    const { seq, tools, cam, path } = e.data;
    if (tools) {   // the tools come before the path
      if (seq === pathSeq) gotTools(tools, cam);
      return;
    }
    pathBusy = false;
    if (seq === pathSeq) {
      toolsWait = '';   // (they came first, unless reading them failed: then updateToolShape reads them)
      setToolpath(path);
    }
    if (pathNext) {
      pathBusy = true;
      pathWorker.postMessage(pathNext);
      pathNext = null;
    }
  };
  pathWorker.onerror = (e) => {
    // The worker couldn't start (old browser): do it here instead.
    log.warn(`toolpath worker failed (${e.message || 'no details'}), building the toolpath on the main thread`);
    pathWorker.terminate();
    pathWorker = null;
    pathBusy = false;
    programTools = null;   // read here (updateToolShape)
    showToolpath(pathText);
    updateToolShape();
  };
} catch (e) {
  log.warn('no module worker, building the toolpath on the main thread:', e);
}

function setToolpath(path) {
  if (path) {
    log.info(`toolpath: ${path.count} of ${path.rawCount} moves drawn (within ${path.tolerance.toPrecision(2)}), ` +
      `built in ${Math.round(performance.now() - pathStarted)} ms`);
  } else if (pathText) {
    log.warn('toolpath: the program has no moves the preview understands');
  }
  viewer.setProgram(path);
  const k = (n) => n >= 1e4 ? Math.round(n / 1000) + 'k' : String(n);
  const unit = path?.inches ? ' in' : ' mm';
  $('pathNote').textContent = !path ? ''
    : path.count < path.rawCount ? `${k(path.count)} of ${k(path.rawCount)} moves drawn (within ${+path.tolerance.toPrecision(2)}${unit})`
    : `${k(path.count)} moves`;
}

/** Show a program's toolpath. Returns true when the worker is also reading the program's tools (it sends them
 *  to gotTools); false when updateToolShape has to read them. */
function showToolpath(text) {
  const seq = ++pathSeq;
  pathText = text;
  pathStarted = performance.now();
  pathNext = null;   // a program that waited for the worker is out of date now
  toolsWait = '';
  if (!text) { setToolpath(null); return false; }
  if (pathWorker) {
    const view = toolView();
    const job = { seq, text, cam: view.enabled ? view.cam : '' };
    toolsWait = job.cam;
    if (pathBusy) {
      pathNext = job;
    } else {
      pathBusy = true;
      pathWorker.postMessage(job);
    }
    return !!job.cam;
  }
  setTimeout(() => {
    if (seq !== pathSeq) return;
    try {
      setToolpath(buildToolpath(text));
    } catch (e) {
      log.error('toolpath failed:', e);
    }
  });
  return false;
}

// Tools the shown program uses (from its CAM tool comments) and where it selects each one;
// read again when the program or the CAM program chosen in Settings changes.
let programTools = null;
let toolShown = '';   // the drawn tool's size and source, shown under the tool number
let programToolsCam = '';
const NO_TOOLS = { tools: {}, changes: [] };

const toolView = () => state.tool_view || { enabled: true, cam: 'fusion' };

/** The worker has read the tools of the program shown. */
function gotTools(tools, cam) {
  toolsWait = '';
  if (cam === toolView().cam) {
    programTools = tools;
    programToolsCam = cam;
  }
  updateToolShape();
}

/** Draw the tool in use at the current line (Settings → Tool in the 3D view): its size from the
 *  program's tool comments, else the diameter TNG reports for the loaded tool, else the
 *  standard marker. Turned off in Settings: always the standard marker. */
function updateToolShape() {
  const view = toolView();
  if (!view.enabled) { viewer.setToolShape(null); renderToolName(); return; }
  let known = programToolsCam === view.cam ? programTools : null;
  if (!known && toolsWait !== view.cam) {   // (else the worker is reading them: none until it has)
    // No worker, or the CAM program changed since the program was sent to it: read them here
    programTools = known = parseTools(codeLines, view.cam);
    programToolsCam = view.cam;
  }
  const { tools, changes } = known || NO_TOOLS;
  const line = state.line || 0;
  let num = null;
  for (const [row, t] of changes) {
    if (row > line && num != null) break;
    num = t;   // before the first T word, show the tool the program is about to use
  }
  let shape = num != null ? tools[num] : null;
  let from = 'program';
  if (!shape?.d && state.tool_diameter > 0) {
    // TNG's tool table is in TNG's units; the 3D view is in the program's units.
    let d = state.tool_diameter;
    const progInches = !!viewer.programInches;
    if (progInches && state.units === 'mm') d /= 25.4;
    else if (!progInches && state.units === 'in') d *= 25.4;
    shape = { d, cr: 0, tipAngle: 0, kind: '' };
    from = 'TNG';
  }
  viewer.setToolShape(shape?.d > 0 ? shape : null);
  // Say which size is drawn and where it came from, so a wrong one can be spotted.
  const unit = viewer.programInches ? 'in' : 'mm';
  toolShown = shape?.d > 0 ? `Ø${+shape.d.toFixed(3)} ${unit} (${from})` : '';
  renderToolName();
}

function renderToolName() {
  const text = [state.tool_name, toolShown].filter(Boolean).join(' · ');
  setText($('toolName'), text);
}

function showProgram(text) {
  codeLines = text ? text.replace(/\r?\n$/, '').split(/\r?\n/) : [];
  highlighted.clear();
  rendered = { first: -1, last: -1, active: -1 };   // the rows drawn are of the old program
  $('codeSpacer').style.height = codeLines.length * ROW_H + 'px';
  // The worker's tools replace the old ones when they arrive (until then the tool keeps its look, rather
  // than blinking with every program the Rotate slider shows); otherwise they are read in updateToolShape
  if (!showToolpath(text)) programTools = null;
  updateToolShape();
  activeLine = -1;
  setActiveLine(0);
}

async function loadProgram(id) {
  programId = id;
  const started = performance.now();
  const req = (programLoading = fetch('/api/program', { cache: 'no-cache' }).then((r) => {
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return r.json();
  }));
  codeLines = [];
  renderCode(true);
  try {
    const prog = await req;
    if (programLoading !== req || preview) return;  // a newer program arrived, or a preview took over
    log.info(`program loaded: ${prog.name || '(none)'}, ${Math.round((prog.text || '').length / 1024)} KB ` +
      `in ${Math.round(performance.now() - started)} ms`);
    showProgram(prog.text);
    programBackoff = 5000;
    setActiveLine(state.line || 0);
    if (programId !== prog.id) programId = null;  // server changed in between: refetch next update
  } catch (e) {
    log.error('program load failed:', e);
    programId = null;
    programRetry = { id, until: performance.now() + programBackoff };   // onState waits before trying again
    programBackoff = Math.min(programBackoff * 2, 60000);
  } finally {
    if (programLoading === req) programLoading = null;
    renderCode(true);
  }
}

// ---------------------------------------------------------------- viewer toolbar

for (const b of document.querySelectorAll('.vbtn[data-view]')) {
  b.addEventListener('click', () => {
    document.querySelectorAll('.vbtn[data-view]').forEach((x) => x.classList.toggle('active', x === b));
    viewer.setView(b.dataset.view);
  });
}
$('fitBtn').addEventListener('click', () => viewer.fit());
$('followBtn').addEventListener('click', (e) => {
  const on = e.currentTarget.classList.toggle('active');
  e.currentTarget.setAttribute('aria-pressed', String(on));
  viewer.setFollow(on);
});
viewer.machineButton($('machineBtn'));
$('traceBtn').addEventListener('click', (e) => {
  const on = e.currentTarget.classList.toggle('active');
  e.currentTarget.setAttribute('aria-pressed', String(on));
  viewer.setTraceVisible(on);
});

// ---------------------------------------------------------------- camera

const camPanel = $('camPanel');
const camImg = $('camImg');
const camToggle = $('camToggleBtn');
let camEnabled = false;   // server has a camera to stream
let camViewOn = false;    // Settings: show the camera on the dashboard (from the first update)
let camWanted = true;     // this browser hasn't folded it away (Hide)
let liveDownSince = null; // the live updates stopped; the camera waits so its connection is free
// With several cameras on the dashboard, the panel shows one at a time, picked with the buttons in
// its header; this browser remembers which (camPick: its number, 1, 2...).
let camPick = 1;
let camPickKey = '';      // the cameras the buttons were made for (numbers and names)

try { camWanted = localStorage.getItem('cncCamHidden') !== '1'; } catch { /* storage unavailable */ }
try { camPick = +localStorage.getItem('cncCamPick') || 1; } catch { /* storage unavailable */ }

const camFps = $('camFps');

const CAM_PANEL_FPS = 5;   // the small panel needs no more frames than this; full screen gets every one

// The stream's life cycle (open/close, fps readout, retry) is mjpeg.js's cameraPlayer, shared with camera.html.
const camPlayer = cameraPlayer({
  img: camImg,
  fpsEl: camFps,
  url: (t) => {
    const rate = document.fullscreenElement === camPanel ? '' : `&fps=${CAM_PANEL_FPS}`;
    return `/api/camera.mjpg?cam=${camPick}${rate}&t=${t}`;
  },
  shouldStream: () => camShouldStream(),
  onState(what, why) {
    if (what !== 'failed') return;
    camMessage('nosignal', CAM_BROKEN, 'The picture broke off. Trying again…');
    log.warn(`camera stream failed after ${Math.round((Date.now() - camPlayer.opened) / 1000)} s (${why}), retrying in 3 s`);
  },
});

function camShouldStream() {
  return camViewOn && camEnabled && camWanted && document.visibilityState === 'visible' && !liveDownSince;
}

function camSync() {
  // Shown whenever Settings says so, also without a camera: then it says why there's no picture.
  camPanel.hidden = !camViewOn;
  camPanel.classList.toggle('collapsed', !camWanted);
  camToggle.textContent = camWanted ? 'Hide' : 'Show';
  camToggle.classList.toggle('active', camWanted);
  $('camFullBtn').hidden = !camWanted || !camEnabled;
  camPlayer.sync();
}

const CAM_BROKEN = "Camera connection doesn't work";

// Written only when it changes: camUpdate runs with every state update.
function camMessage(state, title, detail = '') {
  if (camPanel.dataset.state !== state) camPanel.dataset.state = state;
  if ($('camMsgTitle').textContent !== title) $('camMsgTitle').textContent = title;
  if ($('camMsgDetail').textContent !== detail) $('camMsgDetail').textContent = detail;
}

/** The cameras from a state update: state.cameras, or camera 1 alone from an older server. */
function camList(s) {
  if (Array.isArray(s.cameras)) return s.cameras;
  return [{ n: 1, name: 'Camera', view: s.camera_view !== false, on: !!s.camera, live: !!s.camera?.live,
    problem: s.camera_problem }];
}

/** The panel's title and, with two or more cameras on the dashboard, a button for each on the picture. */
function camHeader(all, shown) {
  const key = shown.map((c) => `${c.n}:${c.name}`).join('|');
  if (key !== camPickKey) {
    camPickKey = key;
    const pick = $('camPick');
    pick.replaceChildren(...(shown.length > 1 ? shown : []).map((c) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.dataset.cam = c.n;
      b.textContent = c.name;
      b.title = `Show ${c.name}`;
      return b;
    }));
    pick.hidden = shown.length < 2;
  }
  for (const b of $('camPick').children) b.classList.toggle('active', +b.dataset.cam === camPick);
  // One camera of several on the dashboard: its name says which
  const one = all.length > 1 && shown.length === 1 ? shown[0].name : '';
  if ($('camTitle').textContent !== (one || 'Camera')) $('camTitle').textContent = one || 'Camera';
}

function camUpdate(s) {
  const all = camList(s);
  const shown = all.filter((c) => c.view !== false);
  if (!shown.some((c) => c.n === camPick) && shown.length) camChoose(shown[0].n, false);
  const cam = shown.find((c) => c.n === camPick);
  camHeader(all, shown);
  const view = shown.length > 0;
  const enabled = !!cam?.on;
  if (view !== camViewOn || enabled !== camEnabled) {
    camViewOn = view;
    camEnabled = enabled;
    camSync();
  }
  if (!view || !camWanted) { if (camPanel.dataset.state !== 'off') camPanel.dataset.state = 'off'; return; }
  // The server streams a placeholder frame while there's no picture; it reports
  // whether the camera really delivers images in every state update.
  if (!enabled) camMessage('nosignal', CAM_BROKEN, cam?.problem || 'The server has no camera.');
  else if (camImg.hidden) camMessage('nosignal', CAM_BROKEN, 'The picture broke off. Trying again…');
  else if (cam.live) { if (camPanel.dataset.state !== 'live') camPanel.dataset.state = 'live'; }
  else if (Date.now() - camPlayer.opened > 4000) {
    camMessage('nosignal', CAM_BROKEN, 'No picture from the camera. Check its cable; the dashboard keeps trying.');
  } else camMessage('connecting', 'Connecting to the camera…');
}

/** Show camera n in the panel (remembered in this browser when the user picked it). */
function camChoose(n, remember = true) {
  if (n === camPick) return;
  camPick = n;
  if (remember) try { localStorage.setItem('cncCamPick', String(n)); } catch { /* ignore */ }
  for (const b of $('camPick').children) b.classList.toggle('active', +b.dataset.cam === camPick);
  if (camPlayer.active) {
    camMessage('connecting', 'Connecting to the camera…');
    camPlayer.choose();
  }
}

$('camPick').addEventListener('click', (e) => {
  const b = e.target.closest('button[data-cam]');
  if (!b) return;
  camChoose(+b.dataset.cam);
  if (state.cameras) camUpdate(state);   // its status and problem right away, not at the next update
});
$('camPick').addEventListener('dblclick', (e) => e.stopPropagation());   // not full screen: quick switching
camToggle.addEventListener('click', () => {
  camWanted = !camWanted;
  try { localStorage.setItem('cncCamHidden', camWanted ? '0' : '1'); } catch { /* ignore */ }
  camSync();
});
$('camFullBtn').addEventListener('click', () => {
  if (document.fullscreenElement) document.exitFullscreen();
  else camPanel.requestFullscreen?.().catch(() => {});
});
$('camView').addEventListener('dblclick', () => { if (camEnabled) $('camFullBtn').click(); });
// In full screen the button takes you back (as do Esc and a double-click); Hide makes no sense there.
document.addEventListener('fullscreenchange', () => {
  const full = document.fullscreenElement === camPanel;
  $('camFullBtn').textContent = full ? 'Exit full screen' : 'Full';
  $('camFullBtn').title = full ? 'Back to the dashboard (Esc)' : 'Full screen';
  camToggle.hidden = full;
  camPlayer.restart();   // full screen asks for every frame, the panel for fewer
});
// Don't keep a video stream running from the Pi for a background tab.
document.addEventListener('visibilitychange', camSync);

// ---------------------------------------------------------------- live updates

function onState(s) {
  state = s;
  log.setDebug(s.log_debug);

  if (s.running && !wasRunning) {
    const total = s.line_count || codeLines.length;
    jobStart = { time: s.server_time ?? Date.now() / 1000, pct: total ? (s.line || 0) / total * 100 : 0 };
    viewer.clearTrace();
  }
  if (!s.running) jobStart = null;
  wasRunning = !!s.running;

  // While a file is previewed, the live program waits; it's reloaded when the preview closes.
  if (!preview) {
    if (s.program_id && s.program_id !== programId && !programLoading
        && !(programRetry?.id === s.program_id && performance.now() < programRetry.until)) loadProgram(s.program_id);
    if (!s.program_id && programId) {
      programId = null;
      showProgram('');
      renderCode(true);
    }
  }

  const w = s.work || [];
  const m = s.machine || [];
  // The bed comes in machine coordinates; shift it by the work offset (work - machine)
  // so it lines up with the toolpath, which is in work coordinates.
  // Work and machine positions aren't sampled at exactly the same instant, so while the
  // machine moves their difference jitters and the box would wobble. The offset only
  // really changes while standing still (zeroing, G54/G55, tool length), so it's only
  // re-measured when TNG reports the machine idle.
  if (w.length >= 3 && m.length >= 3 && (s.idle || !bedOffset)) {
    bedOffset = [0, 1, 2].map((k) => w[k] - m[k]);
  }
  if (s.limits && bedOffset) {
    const off = bedOffset;
    viewer.setBed({
      min: [0, 1, 2].map((k) => s.limits.min[k] + off[k]),
      max: [0, 1, 2].map((k) => s.limits.max[k] + off[k]),
    });
  } else if (s.bridge_online) {
    viewer.setBed(null);
  }
  if (w.length >= 3) {
    viewer.setToolPosition(w[0], w[1], w[2], !!(s.bridge_online && s.running && !s.paused));
  }
  if (!programLoading && !preview) setActiveLine(s.line || 0);

  renderName(s.machine_name);
  renderDro();
  renderInfo();
  filesUpdate(s);
  tuneSync(s);
  outlineSync(s);
  consoleUpdate(s.console_seq);
  systemOnState(s);
  navOnState(s);
  camUpdate(s);
  rotateSync(s);
}

// ---------------------------------------------------------------- file preview

let preview = null;   // {name, text} of a local file shown instead of TNG's program

$('openBtn').addEventListener('click', () => $('fileInput').click());
$('fileInput').addEventListener('change', async (e) => {
  const file = e.target.files[0];
  e.target.value = '';  // allow re-opening the same file after editing it
  if (file) openPreview(file.name, await file.text());
});

function openPreview(name, text) {
  preview = { name, text };
  programLoading = null;
  showProgram(text);
  renderCode(true);
  $('previewName').textContent = name;
  $('previewBar').hidden = false;
}

function closePreview() {
  preview = null;
  $('previewBar').hidden = true;
  programId = null;   // makes the next update reload TNG's program
  showProgram('');
  renderCode(true);
}
$('closePreviewBtn').addEventListener('click', closePreview);

// ---------------------------------------------------------------- Rotate, Trace outline, Feeds & steps

// These three windows (and the code behind them, about 115 KB) are loaded the first time they are needed, not
// with the dashboard: the dashboard, the live connection and the E-stop never wait for them. Until a window's
// code is here, the small sync functions below keep its button right; a failed load shows a message (not a
// dialog, which would block the page, E-stop included) and the next click tries again.
const features = {
  tune: { label: 'Feeds & steps', load: () => import('./tune-ui.js'), init: (m) => m.initTune({
    openPreview: (name, text) => openPreview(name, text),
    filesReload: () => { if (activeTab === 'files') filesLoad(filesPath); },
    loadedFile: () => state.file_rel || '',
    // The program TNG has loaded is already here: Feeds & steps takes it from the dashboard instead of
    // downloading the file again. Only while it is that program, fully loaded, and no preview has replaced it.
    programText: (path) => (path && path === state.file_rel && !preview && !programLoading && programId
      && programId === state.program_id ? pathText : ''),
  }) },
  outline: { label: 'Trace outline', load: () => import('./outline-ui.js'), init: (m) => m.initOutline({
    programId: () => programId,
    programText: () => (preview || programLoading ? '' : pathText),
    programName: () => (state.program_name || state.file || '').split(/[\\/]/).pop(),
    previewing: () => !!preview,
    // TNG's tool, for bits the program doesn't describe (TNG's tool table is in TNG's units)
    toolDiameterMm: () => (state.tool_diameter > 0 ? state.tool_diameter * (state.units === 'in' ? 25.4 : 1) : 0),
    cam: () => state.tool_view?.cam || 'fusion',
  }) },
  // Turns the program shown (TNG's, or a preview) about Z, shows the result as a preview, and loads it in TNG
  rotate: { label: 'Rotate', load: () => import('./rotate-ui.js'), init: (m) => m.initRotate({
    hasProgram: () => !!preview || codeLines.length > 0,
    source: () => (preview ? { name: preview.name, text: preview.text, preview: true }
      : codeLines.length ? { name: (state.file || '').split(/[\\/]/).pop() || 'program.nc', text: codeLines.join('\n'),
                             preview: false, file: state.file || '' }
      : null),
    shown: () => preview?.text ?? null,
    show: (name, text) => {
      preview = { name, text };
      programLoading = null;
      showProgram(text);
      renderCode(true);
      $('previewBar').hidden = true;   // the Rotate bar says what is shown
    },
    restore: (src) => (src.preview ? openPreview(src.name, src.text) : closePreview()),
    fit: (extents, units) => gcodeFit({ extents, units }),
    loadBlocked: () => tngLoad,
  }) },
};
const featureMod = {};      // name -> its module, once loaded and started
const featureLoading = {};  // name -> the promise while it loads
let featureMsgTimer = 0;

function featureMessage(text) {
  const el = $('featureMsg');
  el.textContent = text;
  el.hidden = !text;
  clearTimeout(featureMsgTimer);
  if (text) featureMsgTimer = setTimeout(() => featureMessage(''), 15000);
}

/** The module of a window, loading it on the first call; null (and a message, unless quiet) when it can't load. */
function useFeature(name, quiet = false) {
  if (featureMod[name]) return Promise.resolve(featureMod[name]);
  featureLoading[name] ||= features[name].load().then((m) => {
    features[name].init(m);
    featureMod[name] = m;
    return m;
  }).catch((e) => {
    log.error(`${features[name].label}: its code did not load:`, e);
    if (!quiet) {
      featureMessage(`The ${features[name].label} window could not be loaded (${e?.message || e}). The rest of the `
        + 'dashboard works. Check the connection to this device and try again.');
    }
    return null;
  }).finally(() => { delete featureLoading[name]; });
  return featureLoading[name];
}

/** Run `fn(module)` once the window's code is here. */
async function withFeature(name, fn) {
  const m = await useFeature(name);
  if (m) { featureMessage(''); fn(m); }
}

// Rotate: until its code is here, only the button (and why it is off) is kept up to date, here
let rotateTip = null;
function rotateSync(s) {
  if (featureMod.rotate) { featureMod.rotate.rotateSync(s); return; }
  const btn = $('rotateBtn');
  const why = s.running ? 'The machine is running' : !(preview || codeLines.length) ? 'No program loaded' : '';
  if (btn.disabled !== !!why) btn.disabled = !!why;
  const reason = why && !btn.hidden ? `${why}: nothing to rotate` : '';
  const note = $('rotWhy');
  if (note.textContent !== reason) { note.textContent = reason; note.hidden = !reason; }
  const tip = why ? '' : 'Turn the program on the stock (about Z) and send it to the machine';
  if (tip !== rotateTip) { rotateTip = tip; btn.title = tip; }
}
// (once its code is here, rotate-ui.js has its own click handler on the button)
$('rotateBtn').addEventListener('click', () => {
  if (!featureMod.rotate) withFeature('rotate', (m) => { m.rotateSync(state); m.openRotate(); });
});

// Trace outline: the button and its reason here; when TNG has the trace loaded, its Back button needs the code
let outlineTip = false;
let outlineAuto = false;
function outlineSync(s) {
  if (featureMod.outline) { featureMod.outline.outlineSync(s); return; }
  if (s.outline && !outlineAuto) {
    outlineAuto = true;
    useFeature('outline', true).then((m) => { if (m) m.outlineSync(state); });
  }
  const why = loadBlockReason(s);
  const btn = $('outlineBtn');
  const hide = !!s.outline || !s.program_id || !!preview;
  if (btn.hidden !== hide) btn.hidden = hide;
  if (btn.disabled !== !!why) btn.disabled = !!why;
  if (!outlineTip) {
    outlineTip = true;
    btn.title = 'Follow the outer edge of this job in X and Y at the current height, spindle off, to see where it will cut on the stock';
  }
  const note = $('outlineWhy');
  const shown = !btn.hidden ? why : '';
  if (note.textContent !== shown) { note.textContent = shown; note.hidden = !shown; }
}
// (once its code is here, outline-ui.js has its own click handler on the button)
$('outlineBtn').addEventListener('click', () => {
  if (!featureMod.outline) withFeature('outline', (m) => { m.outlineSync(state); m.openOutline(); });
});

// ---------------------------------------------------------------- Pi files panel (--files-dir)

const filesPanel = $('filesPanel');
const GCODE_RE = /\.(nc|ngc|gcode|gc|tap|cnc|txt)$/i;
const ICONS = {
  view: '<svg viewBox="0 0 24 24"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>',
  down: '<svg viewBox="0 0 24 24"><path d="M12 4v12m0 0-5-5m5 5 5-5M5 20h14"/></svg>',
  move: '<svg viewBox="0 0 24 24"><path d="M3 7a1 1 0 0 1 1-1h5l2 2h9a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z"/><path d="M9 14h7m0 0-2.5-2.5M16 14l-2.5 2.5"/></svg>',
  del: '<svg viewBox="0 0 24 24"><path d="M4 7h16M10 11v6m4-6v6M6 7l1 13h10l1-13M9 7V4h6v3"/></svg>',
  tune: '<svg viewBox="0 0 24 24"><path d="M4 6h9m4 0h3M4 12h3m4 0h9M4 18h11m4 0h1"/><circle cx="15" cy="6" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="17" cy="18" r="2"/></svg>',
  edit: '<svg viewBox="0 0 24 24"><path d="M4 20h4L19 9l-4-4L4 16z"/><path d="m13.5 6.5 4 4"/></svg>',
  load: '<svg viewBox="0 0 24 24"><path d="M12 15V3m0 12-4-4m4 4 4-4"/><rect x="3" y="15" width="18" height="6" rx="2"/></svg>',
  info: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8v.01"/></svg>',
};
let filesPath = '';
let filesKey = '';         // what the folder list on screen was built from (the 15 s refresh skips an unchanged one)
let filesRoot = 'Files';
let filesEnabled = false;
let filesBusy = false;     // an upload is running
let dropTimer = null;

const fmtSize = (n) => n < 1024 ? n + ' B' : n < 1048576 ? (n / 1024).toFixed(0) + ' KB' : (n / 1048576).toFixed(1) + ' MB';
const fmtDate = (t) => new Date(t * 1000).toLocaleString([], { dateStyle: 'short', timeStyle: 'short' });
const joinPath = (dir, name) => (dir ? dir + '/' : '') + name;

/** What an action did, as a sentence; `plain` for the folder's status line ("3 items · drop files to upload"). */
function filesMessage(text, kind = '', plain = false) {
  if (kind === 'err') log.warn('files:', text);
  $('filesMsg').textContent = plain ? text : sentence(text);
  $('filesMsg').className = 'files-msg' + (kind ? ' ' + kind : '');
}

/** Drop overlay state: '' (hidden), over, busy, done, error. */
function dropState(st, text = '', progress = 0) {
  clearTimeout(dropTimer);
  filesPanel.dataset.drop = st;
  $('filesDropText').textContent = text;
  $('filesDropBar').style.width = Math.round(progress * 100) + '%';
  if (st === 'done' || st === 'error') dropTimer = setTimeout(() => dropState(''), st === 'done' ? 1400 : 2600);
}

function filesSync() {
  $('filesTab').hidden = !filesEnabled;
  $('feedsTab').hidden = !filesEnabled;
  if (filesEnabled && (savedTab === 'files' || savedTab === 'feeds')) setTab(savedTab);
  else if (!filesEnabled && (activeTab === 'files' || activeTab === 'feeds')) setTab('code');
}

// ---------------------------------------------------------------- Feeds & steps (tune-ui.js)

/** Line where the job in TNG stopped, when `path` is the program loaded in TNG and it isn't running. */
function stoppedLineFor(path) {
  return state.file_rel && state.file_rel === path && !state.running && state.line > 1 ? state.line : 0;
}
$('tuneLoadedBtn').addEventListener('click', () => {
  if (state.file_rel) openTuneWindow(state.file_rel);
});
/** Open Feeds & steps for a file in the Files folder (loads its code the first time). */
function openTuneWindow(path) {
  withFeature('tune', (m) => m.openTune(path, stoppedLineFor(path)));
}
function tuneSync(s) {
  const hide = activeTab !== 'code' || !s.file_rel || !!preview;
  if ($('tuneLoadedBtn').hidden !== hide) $('tuneLoadedBtn').hidden = hide;
  if (activeTab === 'feeds') featureMod.tune?.tuneLogLoad(false, s.tuning_seq);
}

/** Why a program can't be loaded in TNG now ('' = it can): load-reason.js, the same reasons as on the Surfacing page. */
let tngLoad = 'TNG is not connected';
function syncLoadButtons() {
  for (const b of document.querySelectorAll('#filesList [data-load], #gdetFoot [data-load]')) {
    b.disabled = !!tngLoad;
    b.title = tngLoad || 'Send to machine (TNG; it does not start it)';
  }
}

function filesUpdate(s) {
  const why = loadBlockReason(s);
  if (why !== tngLoad) {
    tngLoad = why;
    syncLoadButtons();
  }
  const enabled = !!s.files_enabled;
  if (enabled !== filesEnabled) {
    filesEnabled = enabled;
    filesSync();
  }
}

async function filesLoad(path) {
  let d;
  try {
    d = await (await fetch('/api/files?path=' + encodeURIComponent(path), { cache: 'no-store' })).json();
  } catch {
    d = { ok: false, message: UNREACHABLE };
  }
  if (!d.ok) {
    if (path) return filesLoad('');  // folder vanished: back to the top
    filesMessage(`Could not open the folder: ${d.message || 'failed'}`, 'err');
    return;
  }
  filesPath = d.path;
  filesRoot = d.root;
  $('filesZipBtn').href = '/api/files/zip?path=' + encodeURIComponent(d.path);
  const key = JSON.stringify([d.path, d.root, d.entries.map((e) => [e.name, e.dir, e.size, e.mtime])]);
  if (key === filesKey && $('filesList').childElementCount) return;   // unchanged: keep the rows (and focus)
  filesKey = key;

  const parts = d.path ? d.path.split('/') : [];
  let crumbs = `<button type="button" data-path="" data-folder="" title="${esc(d.root)}">${esc(d.root)}</button>`;
  parts.forEach((p, i) => {
    const to = esc(parts.slice(0, i + 1).join('/'));
    crumbs += `<span>/</span><button type="button" data-path="${to}" data-folder="${to}">${esc(p)}</button>`;
  });
  $('filesCrumbs').innerHTML = crumbs;

  const rows = d.entries.map((e) => {
    const rel = joinPath(d.path, e.name);
    const p = esc(rel);
    if (e.dir) {
      return `<div class="frow" data-folder="${p}"><span class="fname"><button type="button" data-open="${p}">📁 ${esc(e.name)}</button></span>`
        + `<span class="facts"><button type="button" class="ficon" data-rename="${p}" title="Rename" aria-label="Rename">${ICONS.edit}</button>`
        + `<a class="ficon" href="/api/files/zip?path=${encodeURIComponent(rel)}" download title="Download as a zip" aria-label="Download as a zip">${ICONS.down}</a></span></div>`;
    }
    const prog = GCODE_RE.test(e.name);
    const acts = [
      prog ? `<button type="button" class="ficon" data-info="${p}" title="Details: size, time, tools, does it fit the machine" aria-label="Details">${ICONS.info}</button>` : '',
      prog ? `<button type="button" class="ficon" data-preview="${p}" title="Preview in 3D view" aria-label="Preview in 3D view">${ICONS.view}</button>` : '',
      prog ? `<button type="button" class="ficon" data-load="${p}" title="Send to machine (TNG; it does not start it)" aria-label="Send to machine (TNG; it does not start it)">${ICONS.load}</button>` : '',
      prog ? `<button type="button" class="ficon" data-tune="${p}" title="Feeds &amp; steps: change feeds and step height (saved as a new file)" aria-label="Feeds &amp; steps">${ICONS.tune}</button>` : '',
      `<button type="button" class="ficon" data-move="${p}" title="Move to a folder" aria-label="Move to a folder">${ICONS.move}</button>`,
      `<a class="ficon" href="/api/files/download?path=${encodeURIComponent(rel)}" download title="Download" aria-label="Download">${ICONS.down}</a>`,
      `<button type="button" class="ficon del" data-delete="${p}" title="Delete" aria-label="Delete">${ICONS.del}</button>`,
    ].join('');
    if (prog) {   // a program: its thumbnail and a line of facts (gcodeFill)
      return `<div class="frow gfile" draggable="true" data-file="${p}" data-ver="${e.size}-${e.mtime}" title="${esc(e.name)} – ${fmtDate(e.mtime)} · click for details · drag onto a folder to move it">`
        + `<span class="gthumb pending" aria-hidden="true"></span><span class="fname">${esc(e.name)}</span>`
        + `<span class="facts">${acts}</span><span class="gline">${fmtSize(e.size)}</span></div>`;
    }
    return `<div class="frow" draggable="true" data-file="${p}" title="${esc(e.name)} – ${fmtDate(e.mtime)} · drag onto a folder to move it"><span class="fname">${esc(e.name)}</span>
      <span class="fsize">${fmtSize(e.size)}</span><span class="facts">${acts}</span></div>`;
  });
  $('filesList').innerHTML = rows.join('') || '<div class="files-empty">Empty folder – drop files here</div>';
  gcodeFill();
  gcodeFolder(d.path);
  syncLoadButtons();
  if (!$('filesMsg').classList.contains('err')) {
    filesMessage(`${d.entries.length} item${d.entries.length === 1 ? '' : 's'} · drop files to upload`, '', true);
  }
}

function uploadOne(url, file, onProgress) {
  // XMLHttpRequest instead of fetch: it reports upload progress for the progress bar.
  return new Promise((resolve) => {
    const x = new XMLHttpRequest();
    x.open('POST', url);
    x.setRequestHeader('X-CNC-Control', '1');
    x.setRequestHeader('Content-Type', 'application/octet-stream');
    x.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(e.loaded / e.total); };
    x.onload = () => {
      try { resolve(JSON.parse(x.responseText)); } catch { resolve({ ok: false, message: `HTTP ${x.status}` }); }
    };
    x.onerror = () => resolve({ ok: false, message: UNREACHABLE });
    x.send(file);
  });
}

/** Load a program of the Files folder in TNG (it does not start it); says how it went. True when loaded. */
async function loadInMachine(path) {
  const name = path.split('/').pop();
  filesMessage(`Loading ${name} into the machine…`);
  let res;
  try {
    const r = await fetch('/api/tng/open', {
      method: 'POST', headers: { 'X-CNC-Control': '1', 'Content-Type': 'application/json' },
      body: JSON.stringify({ path }),
    });
    res = await r.json().catch(() => ({ ok: false, message: `HTTP ${r.status}` }));
  } catch {
    res = { ok: false, message: UNREACHABLE };
  }
  const loaded = !!(res.ok && res.loaded);
  filesMessage(loaded ? `Loaded ${name} into the machine: start it there.`
    : res.ok ? `${res.message}: check TNG` : `Could not load ${name} in TNG: ${res.message || 'failed'}`,
  loaded ? 'ok' : 'err');
  return loaded;
}

/** Upload files to the open folder; `load` then loads the (single) program in TNG, as dropped on the lower half. */
async function filesUpload(fileList, load = false) {
  if (filesBusy) return;
  filesBusy = true;
  const folder = filesPath;
  let done = 0, error = null;
  let why = '';   // why a drop on "upload & load" only uploaded
  if (load && (fileList.length !== 1 || !GCODE_RE.test(fileList[0].name))) {
    why = (fileList.length !== 1 ? 'Load one program at a time' : `${fileList[0].name} is not a program`) + ': uploaded only';
    load = false;
  }
  for (const f of fileList) {
    const label = fileList.length > 1 ? `${f.name} (${done + 1}/${fileList.length})` : f.name;
    const url = (overwrite) => `/api/files/upload?path=${encodeURIComponent(folder)}&name=${encodeURIComponent(f.name)}`
      + (overwrite ? '&overwrite=1' : '');
    const progress = (p) => dropState('busy', `Uploading ${label}`, p);
    progress(0);
    let res = await uploadOne(url(false), f, progress);
    if (res.exists) {
      dropState('');
      if (!await ask({ title: 'Replace the file?', text: `"${f.name}" already exists on the Pi.`, ok: 'Replace', danger: true })) continue;
      progress(0);
      res = await uploadOne(url(true), f, progress);
    }
    if (!res.ok) { error = `Could not upload ${f.name}: ${res.message || 'failed'}`; break; }
    done++;
  }
  await filesLoad(folder);
  if (!error && done && load) {
    // Still busy, so no other drop starts while TNG opens it
    const f = fileList[0];
    dropState('busy', `Loading ${f.name} into the machine`, 1);
    const loaded = await loadInMachine(joinPath(folder, f.name.trim()));
    filesBusy = false;
    syncLoadButtons();
    if (loaded) dropState('done', `Uploaded and loaded ${f.name}`);
    else dropState('error', $('filesMsg').textContent);
    return;
  }
  filesBusy = false;
  if (error) {
    dropState('error', error);
    filesMessage(error, 'err');
  } else if (done) {
    const what = done === 1 ? fileList[0].name : `${done} files`;
    dropState(why ? 'error' : 'done', why || `Uploaded ${what}`);
    filesMessage(why || `Uploaded ${what} to ${filesPath || filesRoot}`, why ? 'err' : 'ok');
  }
}

$('filesUploadBtn').addEventListener('click', () => $('filesUploadInput').click());
$('filesMkdirBtn').addEventListener('click', async () => {
  const name = await askText({ title: 'New folder', text: `In ${filesPath || filesRoot}.`, label: 'Name', ok: 'Make' });
  if (!name) return;
  let res;
  try {
    const r = await fetch('/api/files/mkdir', {
      method: 'POST', headers: { 'X-CNC-Control': '1', 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: filesPath, name }),
    });
    res = await r.json().catch(() => ({ ok: false, message: `HTTP ${r.status}` }));
  } catch {
    res = { ok: false, message: UNREACHABLE };
  }
  filesMessage(res.ok ? res.message || 'Folder made.' : `Could not make the folder: ${res.message || 'failed'}`, res.ok ? 'ok' : 'err');
  await filesLoad(filesPath);
});
$('filesUploadInput').addEventListener('change', (e) => {
  const files = [...e.target.files];
  e.target.value = '';
  if (files.length) filesUpload(files);
});
filesPanel.addEventListener('click', (e) => {
  const b = e.target.closest('button');
  if (b) { filesAction(b); return; }
  // A click elsewhere on a program's row (not a link) opens its details
  const row = e.target.closest('.gfile');
  if (row && !e.target.closest('a')) gcodeDetails(row.dataset.file);
});
async function filesAction(b) {
  if (b.dataset.info) gcodeDetails(b.dataset.info);
  else if (b.dataset.path !== undefined) filesLoad(b.dataset.path);
  else if (b.dataset.open) filesLoad(b.dataset.open);
  else if (b.dataset.load) {
    b.disabled = true;
    await loadInMachine(b.dataset.load);
    syncLoadButtons();
  }
  else if (b.dataset.tune) openTuneWindow(b.dataset.tune);
  else if (b.dataset.move) {
    // The keyboard (and phone) way to move a file: name the folder, as dragging the row onto it does
    const path = b.dataset.move;
    const folder = await askText({ title: 'Move to a folder', label: `Folder in ${filesRoot} (empty: ${filesRoot} itself)`,
      value: parentOf(path), ok: 'Move' });
    if (folder === null) return;
    const to = folder.trim().replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
    if (to !== parentOf(path)) moveFile(path, to);
  }
  else if (b.dataset.rename) {
    const path = b.dataset.rename;
    const old = path.split('/').pop();
    const name = await askText({ title: 'Rename the folder', label: 'New name', value: old, ok: 'Rename' });
    if (!name || name === old) return;
    let res;
    try {
      const r = await fetch('/api/files/rename', {
        method: 'POST', headers: { 'X-CNC-Control': '1', 'Content-Type': 'application/json' },
        body: JSON.stringify({ path, name }),
      });
      res = await r.json().catch(() => ({ ok: false, message: `HTTP ${r.status}` }));
    } catch {
      res = { ok: false, message: UNREACHABLE };
    }
    filesMessage(res.ok ? res.message || 'Renamed.' : `Could not rename: ${res.message || 'failed'}`, res.ok ? 'ok' : 'err');
    await filesLoad(filesPath);
  }
  else if (b.dataset.preview) {
    const path = b.dataset.preview;
    try {
      const r = await fetch('/api/files/download?inline=1&path=' + encodeURIComponent(path), { cache: 'no-store' });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      openPreview(path.split('/').pop(), await r.text());
      filesMessage('Previewing ' + path.split('/').pop());
    } catch (err) {
      filesMessage(`Could not open it: ${err.message}`, 'err');
    }
  } else if (b.dataset.delete) {
    const path = b.dataset.delete;
    if (!await ask({ title: 'Delete the file?', text: `"${path.split('/').pop()}" is deleted from the Pi. This cannot be undone.`,
      ok: 'Delete', danger: true })) return;
    let res;
    try {
      const r = await fetch('/api/files/delete', {
        method: 'POST', headers: { 'X-CNC-Control': '1', 'Content-Type': 'application/json' },
        body: JSON.stringify({ path }),
      });
      res = await r.json().catch(() => ({ ok: false, message: `HTTP ${r.status}` }));
    } catch {
      res = { ok: false, message: UNREACHABLE };
    }
    filesMessage(res.ok ? res.message || 'Deleted.' : `Could not delete: ${res.message || 'failed'}`, res.ok ? 'ok' : 'err');
    await filesLoad(filesPath);
  }
}

// ---------------------------------------------------------------- Files tab: G-code details and thumbnails
// The server reads each program once (observatory/gcode_meta.py). /api/gcode/folder gives the facts of
// a folder's programs, {pending: true} for those still being read: the page asks again until all are.

const gcodeMeta = new Map();   // path in the Files folder -> its facts (as /api/gcode/meta)
let gcodeTimer = null;
let gcodeOpen = '';            // the program the details dialog shows
const gdet = $('gdetDlg');
const DEPTH_COLOURS = ['#17929f', '#2f86c8', '#6a6fdc', '#9b5cc9', '#c94f86'];   // as gcode_meta.py, shallow to deep

const gcodeThumb = (path, m, size) => `/api/gcode/thumb?path=${encodeURIComponent(path)}&size=${size}&v=${m.size}-${m.mtime}`;
/** A length in the program's units, without needless decimals. */
const fmtLen = (v, units) => String(Number(v.toFixed(units === 'in' ? 3 : 1))).replace('-', '−');
/** An estimated time, rounded the way an estimate should be: "45 s", "12 min", "2 h 05". */
function fmtEstimate(sec) {
  if (sec < 60) return `${Math.max(1, Math.round(sec))} s`;
  const min = Math.round(sec / 60);
  return min < 60 ? `${min} min` : `${Math.floor(min / 60)} h ${String(min % 60).padStart(2, '0')}`;
}

/** The short line under a program's name: size · time · tools · width × depth · lowest Z. */
function gcodeSummary(m) {
  const parts = [fmtSize(m.size)];
  if (m.est_seconds) parts.push('≈ ' + fmtEstimate(m.est_seconds));
  if (m.tools?.length) parts.push(m.tools.map((t) => 'T' + t.t).join(' '));
  const c = m.cut_extents;
  if (c) {
    parts.push(`${fmtLen(c.max[0] - c.min[0], m.units)}×${fmtLen(c.max[1] - c.min[1], m.units)} ${m.units}`);
    if (m.depth != null) parts.push('Z' + fmtLen(m.depth, m.units));
  }
  return parts.join(' · ');
}

/** Put the known facts and thumbnails in the program rows of the list. */
function gcodeFill() {
  for (const row of $('filesList').querySelectorAll('.gfile')) {
    const path = row.dataset.file;
    const [size, mtime] = row.dataset.ver.split('-').map(Number);
    const m = gcodeMeta.get(path);
    const thumb = row.querySelector('.gthumb');
    const line = row.querySelector('.gline');
    // The facts are of this version of the file (the server rounds the time to a millisecond)
    const known = m && !m.pending && m.size === size && Math.abs(m.mtime - mtime) < 0.01;
    if (!known) {
      thumb.className = 'gthumb pending';
      line.textContent = fmtSize(size) + (m?.pending ? ' · reading…' : '');
    } else if (m.error) {
      thumb.className = 'gthumb none';
      line.textContent = `${fmtSize(size)} · ${m.error}`;
    } else {
      line.textContent = gcodeSummary(m);
      if (!m.cut_extents) {
        thumb.className = 'gthumb none';
        thumb.textContent = '';
        delete thumb.dataset.src;
        continue;
      }
      const src = gcodeThumb(path, m, 's');
      if (thumb.dataset.src !== src) {   // only when it changed: no flicker on the 15 s refresh
        thumb.dataset.src = src;
        thumb.innerHTML = `<img src="${esc(src)}" alt="" loading="lazy" draggable="false">`;
      }
      thumb.className = 'gthumb';
    }
  }
}

/** Ask the server for the facts of a folder's programs, again every 2 s while some are being read. */
async function gcodeFolder(folder) {
  clearTimeout(gcodeTimer);
  let d;
  try {
    d = await (await fetch('/api/gcode/folder?path=' + encodeURIComponent(folder), { cache: 'no-store' })).json();
  } catch {
    return;
  }
  if (!d.ok || folder !== filesPath) return;
  let pending = false;
  for (const [name, m] of Object.entries(d.files)) {
    gcodeMeta.set(joinPath(folder, name), m);
    pending ||= !!m.pending;
  }
  gcodeFill();
  if (pending) {
    gcodeTimer = setTimeout(() => {
      if (activeTab === 'files' && folder === filesPath && document.visibilityState === 'visible') gcodeFolder(folder);
    }, 2000);
  }
}

/**
 * Does the toolpath fit the machine's travel, with the work zero where it is now? The program's
 * extents (all moves) are moved into machine coordinates with the current work offset (bedOffset,
 * work - machine) and compared with TNG's limits (state.limits, machine coordinates, state.units).
 * -> {ok: true|false|null, lines: [text]}
 */
function gcodeFit(m) {
  if (!m.extents) return { ok: null, lines: ['No moves: nothing to check.'] };
  if (!state.limits || !bedOffset) return { ok: null, lines: ["The machine's travel isn't known now (TNG not connected)."] };
  const u = state.units === 'in' ? 'in' : 'mm';
  const f = (m.units === 'in' ? 25.4 : 1) / (u === 'in' ? 25.4 : 1);   // program units -> machine units
  const tol = u === 'in' ? 0.0005 : 0.01;
  const lines = [];
  for (let k = 0; k < 3; k++) {
    const lo = m.extents.min[k] * f - bedOffset[k];
    const hi = m.extents.max[k] * f - bedOffset[k];
    const below = state.limits.min[k] - lo, above = hi - state.limits.max[k];
    if (below > tol) lines.push(`${AXES[k]} exceeds by ${fmtLen(below, u)} ${u} (toward ${AXES[k]}−)`);
    if (above > tol) lines.push(`${AXES[k]} exceeds by ${fmtLen(above, u)} ${u} (toward ${AXES[k]}+)`);
  }
  return lines.length ? { ok: false, lines } : { ok: true, lines: ["Fits the machine's travel."] };
}

function gcodeDetailsHtml(path, m) {
  const u = m.units;
  const len = (v) => fmtLen(v, u);
  const kv = (label, value) => value === '' || value == null ? ''
    : `<div class="kv"><span>${esc(label)}</span><b title="${esc(String(value))}">${esc(String(value))}</b></div>`;
  const c = m.cut_extents;
  const pic = c
    ? `<img src="${esc(gcodeThumb(path, m, 'l'))}" alt="The toolpath seen from above">`
    : '<div class="gdet-nopic">No cutting moves</div>';
  const legend = c && m.cut_top != null && m.depth != null && m.cut_top > m.depth
    ? `<div class="gdet-legend"><span>Z${len(m.cut_top)}</span><i style="background: linear-gradient(90deg, ${DEPTH_COLOURS.join(', ')})"></i><span>Z${len(m.depth)}</span></div>`
    : '';
  const facts = [
    kv('Size', `${fmtSize(m.size)} · ${m.lines.toLocaleString()} lines`),
    kv('Modified', fmtDate(m.mtime)),
    kv('Units', u === 'in' ? 'inch (G20)' : 'mm (G21)'),
    kv('Estimated time', m.est_seconds ? '≈ ' + fmtEstimate(m.est_seconds) : '–'),
    c ? kv('Cut area', `${len(c.max[0] - c.min[0])} × ${len(c.max[1] - c.min[1])} ${u}`) : '',
    m.depth != null ? kv('Lowest Z', `${len(m.depth)} ${u}`) : '',
    m.spindle ? kv('Spindle', `${Math.round(m.spindle).toLocaleString()} rpm`) : '',
    kv('Program', m.program),
    kv('CAM', m.cam),
  ].join('');

  const fit = gcodeFit(m);
  const fitHtml = `<div class="gdet-fit ${fit.ok === true ? 'ok' : fit.ok === false ? 'bad' : ''}">`
    + `<b>${fit.lines.map(esc).join('<br>')}</b>`
    + (fit.ok !== null ? `<span>Assumes the current work zero${state.coordsys ? ' (' + esc(state.coordsys) + ')' : ''}: set it before you check again.</span>` : '')
    + '</div>';

  const tools = m.tools.length
    ? '<h3>Tools</h3><table class="tune-table gdet-table"><thead><tr><th>Tool</th><th>Kind</th><th class="num">Ø</th><th class="num">Time</th></tr></thead><tbody>'
      + m.tools.map((t) => `<tr><td>T${t.t}</td><td>${esc(t.name || '–')}</td>`
        + `<td class="num">${t.d != null ? len(t.d) : '–'}</td><td class="num">${t.seconds ? fmtEstimate(t.seconds) : '–'}</td></tr>`).join('')
      + '</tbody></table>'
    : '<h3>Tools</h3><p class="gdet-note">No tool change (T) in the program.</p>';

  const row = (name, e) => e ? `<tr><th>${name}</th>${[0, 1, 2].map((k) => `<td class="num">${len(e.min[k])} … ${len(e.max[k])}</td>`).join('')}</tr>` : '';
  const extents = m.extents
    ? `<h3>Extents <small>(${esc(u)})</small></h3><table class="tune-table gdet-table"><thead><tr><th></th><th class="num">X</th><th class="num">Y</th><th class="num">Z</th></tr></thead><tbody>`
      + row('All moves', m.extents) + row('Cutting', c) + '</tbody></table>'
    : '';

  const ops = m.operations?.length
    ? `<h3>Operations</h3><ol class="gdet-ops">${m.operations.map((o) => `<li>${esc(o)}</li>`).join('')}</ol>` : '';
  const comments = m.comments?.length
    ? `<details class="gdet-comments"><summary>Comments at the top (${m.comments.length})</summary><pre>${m.comments.map(esc).join('\n')}</pre></details>` : '';
  const warnings = (m.warnings || []).map((w) => `<p class="gdet-note warn">${esc(sentence(w))}</p>`).join('');
  return `<div class="gdet-top"><div class="gdet-pic">${pic}${legend}</div><div class="gdet-facts">${facts}</div></div>`
    + fitHtml + tools + extents + ops + comments + warnings
    + `<p class="gdet-note">The time is an estimate to compare files: feeds as programmed, rapids at ${m.units === 'in'
      ? Math.round(m.rapid_mm_min / 25.4) + ' in' : m.rapid_mm_min + ' mm'}/min, no acceleration. TNG shows its own once the program is loaded.</p>`;
}

/** Open the details dialog of a program; it fills in when the server has read the file. */
async function gcodeDetails(path) {
  gcodeOpen = path;
  const p = esc(path);
  $('gdetTitle').textContent = path.split('/').pop();
  $('gdetFoot').innerHTML = `<button class="vbtn text" data-preview="${p}">Preview</button>`
    + `<button class="vbtn text" data-tune="${p}">Feeds &amp; steps</button>`
    + `<a class="vbtn text" href="/api/files/download?path=${encodeURIComponent(path)}" download>Download</a>`
    + `<button class="vbtn primary" data-load="${p}">Send to machine</button>`;
  syncLoadButtons();
  const body = $('gdetBody');
  body.innerHTML = '<p class="gdet-wait">Reading the program…</p>';
  if (!gdet.open) gdet.showModal();
  for (;;) {
    let m;
    try {
      m = await (await fetch('/api/gcode/meta?path=' + encodeURIComponent(path), { cache: 'no-store' })).json();
    } catch {
      m = { ok: false, message: UNREACHABLE };
    }
    if (gcodeOpen !== path || !gdet.open) return;
    if (m.pending) {   // a big file: the server is still reading it
      await new Promise((r) => setTimeout(r, 1500));
      continue;
    }
    if (!m.ok || m.error) {
      body.innerHTML = `<p class="gdet-note warn">${esc(sentence(`Could not read it: ${m.error || m.message || 'failed'}`))}</p>`;
      return;
    }
    gcodeMeta.set(path, m);
    gcodeFill();
    body.innerHTML = gcodeDetailsHtml(path, m);
    return;
  }
}
gdet.addEventListener('close', () => { gcodeOpen = ''; });
// The dialog's buttons do what the row's do; the preview and Feeds & steps need the screen, so it closes
gdet.addEventListener('click', (e) => {
  const b = e.target.closest('#gdetFoot button, #gdetFoot a');
  if (!b) return;
  gdet.close();
  if (b.tagName === 'BUTTON') filesAction(b);
});

// Moving a file: drag its row onto a folder row, or onto a folder in the path above the list.
const MOVE_TYPE = 'application/x-cnc-file';
let moving = null;   // path of the file being dragged
const isMove = (e) => moving !== null && [...(e.dataTransfer?.types || [])].includes(MOVE_TYPE);
const moveTarget = (e) => {
  const t = e.target.closest?.('[data-folder]');
  return t && filesPanel.contains(t) ? t : null;
};
const parentOf = (p) => p.split('/').slice(0, -1).join('/');
const clearMoveOver = () => filesPanel.querySelectorAll('.move-over').forEach((el) => el.classList.remove('move-over'));
filesPanel.addEventListener('dragstart', (e) => {
  const row = e.target.closest?.('[data-file]');
  if (!row) return;
  moving = row.dataset.file;
  e.dataTransfer.setData(MOVE_TYPE, moving);
  e.dataTransfer.setData('text/plain', moving.split('/').pop());
  e.dataTransfer.effectAllowed = 'move';
  row.classList.add('dragging');
});
filesPanel.addEventListener('dragend', (e) => {
  e.target.closest?.('[data-file]')?.classList.remove('dragging');
  moving = null;
  clearMoveOver();
});
filesPanel.addEventListener('dragover', (e) => {
  if (!isMove(e)) return;
  const t = moveTarget(e);
  clearMoveOver();
  if (!t || t.dataset.folder === parentOf(moving)) { e.dataTransfer.dropEffect = 'none'; return; }
  e.preventDefault();
  e.dataTransfer.dropEffect = 'move';
  t.classList.add('move-over');
});
filesPanel.addEventListener('dragleave', (e) => {
  if (isMove(e) && !filesPanel.contains(e.relatedTarget)) clearMoveOver();
});
filesPanel.addEventListener('drop', async (e) => {
  if (!isMove(e)) return;
  e.preventDefault();
  e.stopPropagation();
  clearMoveOver();
  const t = moveTarget(e);
  const path = moving;
  moving = null;
  if (!t || t.dataset.folder === parentOf(path)) return;
  moveFile(path, t.dataset.folder);
});

/** Move a file into a folder (both relative to the Files folder; '' = the folder itself), asking before it replaces one. */
async function moveFile(path, to) {
  const name = path.split('/').pop();
  const send = async (overwrite) => {
    try {
      const r = await fetch('/api/files/move', {
        method: 'POST', headers: { 'X-CNC-Control': '1', 'Content-Type': 'application/json' },
        body: JSON.stringify({ path, to, overwrite }),
      });
      return await r.json().catch(() => ({ ok: false, message: `HTTP ${r.status}` }));
    } catch {
      return { ok: false, message: UNREACHABLE };
    }
  };
  let res = await send(false);
  if (res.exists) {
    if (!await ask({ title: 'Replace the file?', text: `"${name}" already exists in ${to || filesRoot}.`, ok: 'Replace', danger: true })) return;
    res = await send(true);
  }
  await filesLoad(filesPath);
  filesMessage(res.ok ? res.message || 'Moved.' : `Could not move: ${res.message || 'failed'}`, res.ok ? 'ok' : 'err');
}

// Drag & drop onto the right panel, whichever tab it shows. dragenter/dragleave also fire
// for every child element, so count them to know when the pointer really left the panel.
const sidePanel = $('sidePanel');
const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes('Files');
let dragDepth = 0;
// The overlay is split: the top half uploads, the bottom half uploads and loads the program in TNG.
// The browser tells how many files are dragged but not their names, so "not a program" waits for the drop.
const dropZoneAt = (e) => {
  if (filesPanel.hasAttribute('data-load-off')) return 'upload';
  const r = filesPanel.querySelector('.files-drop').getBoundingClientRect();
  return e.clientY >= r.top + r.height / 2 ? 'load' : 'upload';
};
const setDropZone = (zone) => {
  if (zone) filesPanel.dataset.zone = zone;
  else delete filesPanel.dataset.zone;
};
/** Grey out the "upload & load" half, with the reason, when TNG can't take a program or several files are dragged. */
const syncDropLoad = (e) => {
  const off = tngLoad || ((e.dataTransfer.items?.length || 1) > 1 ? 'One program at a time: drop above to upload' : '');
  filesPanel.toggleAttribute('data-load-off', !!off);
  const sub = off || 'Then opens it in TNG (it does not start)';
  if ($('filesDropLoadSub').textContent !== sub) $('filesDropLoadSub').textContent = sub;
  setDropZone(dropZoneAt(e));
};
sidePanel.addEventListener('dragenter', (e) => {
  if (!hasFiles(e) || filesBusy || !filesEnabled) return;
  e.preventDefault();
  if (dragDepth++ === 0) {
    if (activeTab !== 'files') setTab('files');
    $('filesDropUpSub').textContent = `To ${filesPath || filesRoot}`;
    dropState('over');
    syncDropLoad(e);
  }
});
sidePanel.addEventListener('dragover', (e) => {
  if (!hasFiles(e) || filesBusy || !filesEnabled) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = 'copy';
  syncDropLoad(e);
});
sidePanel.addEventListener('dragleave', (e) => {
  if (!hasFiles(e) || filesBusy || !filesEnabled) return;
  if (--dragDepth <= 0) {
    dragDepth = 0;
    setDropZone('');
    if (filesPanel.dataset.drop === 'over') dropState('');
  }
});
sidePanel.addEventListener('drop', (e) => {
  if (!hasFiles(e) || !filesEnabled) return;
  e.preventDefault();
  dragDepth = 0;
  const load = dropZoneAt(e) === 'load';
  setDropZone('');
  const files = [...e.dataTransfer.files];
  if (files.length) filesUpload(files, load);
  else if (filesPanel.dataset.drop === 'over') dropState('');
});
// A file dropped next to the panel would make the browser open it and leave the dashboard.
window.addEventListener('dragover', (e) => { if (hasFiles(e)) e.preventDefault(); });
window.addEventListener('drop', (e) => { if (hasFiles(e)) e.preventDefault(); });
// Pick up files added on the Pi itself every now and then.
setInterval(() => {
  if (filesEnabled && activeTab === 'files' && !filesBusy && document.visibilityState === 'visible') filesLoad(filesPath);
}, 15000);

// ---------------------------------------------------------------- G-code / Console / Files / Feeds tabs

let activeTab = 'code';
let savedTab = '';           // tab from the last visit; Files only appears once the server says it's on
let consoleSeq = 0;          // last console line we have
let consoleFetching = false;

function setTab(tab) {
  activeTab = tab;
  savedTab = '';
  document.querySelectorAll('.ptab').forEach((b) => {
    const on = b.dataset.ptab === tab;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', String(on));
    b.tabIndex = on ? 0 : -1;   // one stop in the tab order; the arrow keys move between the tabs
  });
  $('code').hidden = tab !== 'code';
  $('console').hidden = tab !== 'console';
  filesPanel.hidden = tab !== 'files';
  $('tunePanel').hidden = tab !== 'feeds';
  $('tuneLoadedBtn').hidden = tab !== 'code' || !state.file_rel || !!preview;
  $('resumeBtn').hidden = tab !== 'code' || followCode;
  $('consoleClearBtn').hidden = tab !== 'console';
  $('filesUploadBtn').hidden = tab !== 'files';
  $('filesMkdirBtn').hidden = tab !== 'files';
  $('filesZipBtn').hidden = tab !== 'files';
  if (tab === 'console') {
    $('consoleBadge').hidden = true;
    const log = $('consoleLog');
    log.scrollTop = log.scrollHeight;
  } else if (tab === 'files') {
    filesLoad(filesPath);
  } else if (tab === 'feeds') {
    withFeature('tune', (m) => { if (activeTab === 'feeds') m.tuneLogLoad(true); });
  } else {
    renderCode(true);
  }
  try { localStorage.setItem('cncTab', tab); } catch { /* ignore */ }
}
document.querySelectorAll('.ptab').forEach((b) => b.addEventListener('click', () => setTab(b.dataset.ptab)));
// Arrow keys, Home and End move between the tabs (and open them), as a tab list does
$('sidePanel').querySelector('[role=tablist]').addEventListener('keydown', (e) => {
  const tabs = [...document.querySelectorAll('.ptab')].filter((b) => !b.hidden);
  const at = tabs.indexOf(document.activeElement);
  if (at < 0) return;
  const to = e.key === 'ArrowRight' ? tabs[(at + 1) % tabs.length] : e.key === 'ArrowLeft' ? tabs[(at + tabs.length - 1) % tabs.length]
    : e.key === 'Home' ? tabs[0] : e.key === 'End' ? tabs[tabs.length - 1] : null;
  if (!to) return;
  e.preventDefault();
  to.focus();
  setTab(to.dataset.ptab);
});
$('consoleClearBtn').addEventListener('click', () => { $('consoleLog').innerHTML = ''; });

function addConsoleLines(lines) {
  const log = $('consoleLog');
  const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 30;
  log.querySelector('.console-empty')?.remove();
  for (const l of lines) {
    const row = document.createElement('div');
    row.className = 'cline ' + l.kind;
    const time = new Date(l.t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    row.innerHTML = `<span class="ct">${time}</span><span class="cx">${esc(l.text)}</span>`;
    log.appendChild(row);
  }
  while (log.childElementCount > 500) log.firstChild.remove();
  if (atBottom || activeTab !== 'console') log.scrollTop = log.scrollHeight;
  if (activeTab !== 'console' && lines.length) {
    const badge = $('consoleBadge');
    badge.hidden = false;
    if (lines.some((l) => l.kind === 'err')) badge.classList.add('err');
  }
}

async function consoleUpdate(seq) {
  if (seq == null || consoleFetching) return;
  if (seq < consoleSeq) {  // server restarted: start over
    consoleSeq = 0;
    $('consoleLog').innerHTML = '';
  }
  if (seq === consoleSeq) return;
  consoleFetching = true;
  try {
    const d = await (await fetch('/api/console?after=' + consoleSeq, { cache: 'no-store' })).json();
    if (d.lines.length) {
      consoleSeq = d.lines[d.lines.length - 1].seq;
      addConsoleLines(d.lines);
    }
  } catch { /* next update retries */ }
  consoleFetching = false;
}

$('consoleLog').innerHTML = '<div class="console-empty">Messages appear here: jobs, machine events, updates and the bridge connecting.</div>';

// ---------------------------------------------------------------- machine name (top bar, tab title)

let machineName = '';

function renderName(name) {
  if (!name || name === machineName) return;
  machineName = name;
  $('machineName').textContent = name;
  document.title = `${name} – Observatory`;
}

// ---------------------------------------------------------------- connection to the server

const STALL_MS = 6000;     // the server sends at least one update a second
let lastMessage = 0;

/** Live updates stopped: show it, log it once, and free the camera's connection for the reconnect. */
function connectionLost(why) {
  if (!liveDownSince) {
    liveDownSince = Date.now();
    log.warn(`live connection lost: ${why}; last update ${lastMessage ? ((Date.now() - lastMessage) / 1000).toFixed(1) + ' s ago' : 'never'}`);
    if (camPlayer.active) camPlayer.stop();
  }
  state = { ...state, bridge_online: false };
  renderInfo();
}

// One tab per browser holds the stream and relays it to the others (live-stream.js): the browser has only 6
// connections to the Pi, and a few tabs each holding one would leave the rest, and the E-stop, waiting.
const stream = openLiveStream({
  url: '/api/events?' + viewerQuery('dashboard') + '&delta=1',
  onState(live) {
    lastMessage = Date.now();
    if (liveDownSince) {
      log.info(`live connection back after ${((Date.now() - liveDownSince) / 1000).toFixed(0)} s`);
      liveDownSince = null;
      camSync();  // reopen the camera stream it closed
    }
    try { onState(live); } catch (err) { log.error('state update failed:', err); }
  },
  onOpen() {
    log.debug('live connection open');
    // After a server restart the old camera stream is dead: reopen it (not one that visibilitychange
    // has just opened as the tab came back).
    if (camShouldStream() && !camPlayer.playing) camPlayer.start();
  },
  onError: connectionLost,
  onFault: (err) => log.error('state update failed:', err),
});

function connect() {
  if (resting) return;
  lastMessage = Date.now();  // give the new connection time before the watchdog judges it
  stream.connect();
}

// A connection can also go silent without an error (Wi-Fi dropped, a stuck proxy, the browser out
// of connections): then the page would show old values forever. Reconnect when updates stop.
setInterval(() => {
  if (!stream.active || document.visibilityState !== 'visible' || Date.now() - lastMessage < STALL_MS) return;
  connectionLost(`no update for ${((Date.now() - lastMessage) / 1000).toFixed(0)} s`);
  log.info('reconnecting');
  lastMessage = Date.now();  // give the new connection time before judging it again
  stream.reconnect();
}, 1000);

// A tab that stays hidden doesn't need the stream (about 10 updates a second, each rendered): after a
// while it is closed, and the tab only reports in every few seconds, so that it still counts as open
// (observatory/viewers.py). Coming back reconnects at once; the first update carries the whole state.
const HIDDEN_AFTER_MS = 60000;
const RESTING_POLL_MS = 5000;
let resting = false;       // the live connection is closed because the tab has been hidden for a while
let restTimer = null;      // until the tab has been hidden for HIDDEN_AFTER_MS, then the polling
let restRun = 0;           // which stretch of resting the polling belongs to

function restPoll(run) {
  if (!resting || run !== restRun) return;
  fetch('/api/state?' + viewerQuery('dashboard'), { cache: 'no-store', signal: AbortSignal.timeout?.(4000) })
    .then((r) => r.text())
    .catch(() => { /* the server is away: the next one tries again */ })
    .finally(() => { if (resting && run === restRun) restTimer = setTimeout(restPoll, RESTING_POLL_MS, run); });
}

function watchHidden() {
  clearTimeout(restTimer);
  if (document.visibilityState === 'hidden') {
    restTimer = setTimeout(() => {
      resting = true;
      stream.close();
      log.debug('tab hidden: live connection closed');
      restPoll(++restRun);
    }, HIDDEN_AFTER_MS);
  } else if (resting) {
    resting = false;
    log.debug('tab visible again: live connection reopened');
    connect();
  }
}
document.addEventListener('visibilitychange', watchHidden);

try {
  const tab = localStorage.getItem('cncTab');
  if (tab === 'console') setTab(tab);   // (a 'settings' tab from before: Settings is its own page now)
  else if (tab === 'files' || tab === 'feeds') savedTab = tab;
} catch { /* ignore */ }
initSystem();
renderDro();
renderCode(true);
connect();
watchHidden();   // a tab opened in the background rests too
