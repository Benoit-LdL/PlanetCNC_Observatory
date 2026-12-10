// The 3D view: the viewer itself (three.js, loaded lazily), its buttons, the toolpath (built in a worker), the
// tool drawn at the current line, and the machine's position and travel.
import { lazyViewer } from './viewer-lazy.js';
import { buildToolpath, parseTools } from './gcode.js';
import { log } from './log.js';
import { $, setText } from './util.js';
import { dash } from './dash-state.js';
import { getLines } from './code-listing.js';

// The 3D view loads three.js from a CDN, so it loads after the page starts: without internet it says
// so in its panel and the rest of the dashboard works (viewer-lazy.js)
export const viewer = lazyViewer($('viewport'));
let bedOffset = null;   // work - machine, measured while idle (see viewSync)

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

const toolView = () => dash.state.tool_view || { enabled: true, cam: 'fusion' };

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
export function updateToolShape() {
  const view = toolView();
  if (!view.enabled) { viewer.setToolShape(null); renderToolName(); return; }
  let known = programToolsCam === view.cam ? programTools : null;
  if (!known && toolsWait !== view.cam) {   // (else the worker is reading them: none until it has)
    // No worker, or the CAM program changed since the program was sent to it: read them here
    programTools = known = parseTools(getLines(), view.cam);
    programToolsCam = view.cam;
  }
  const { tools, changes } = known || NO_TOOLS;
  const line = dash.state.line || 0;
  let num = null;
  for (const [row, t] of changes) {
    if (row > line && num != null) break;
    num = t;   // before the first T word, show the tool the program is about to use
  }
  let shape = num != null ? tools[num] : null;
  let from = 'program';
  if (!shape?.d && dash.state.tool_diameter > 0) {
    // TNG's tool table is in TNG's units; the 3D view is in the program's units.
    let d = dash.state.tool_diameter;
    const progInches = !!viewer.programInches;
    if (progInches && dash.state.units === 'mm') d /= 25.4;
    else if (!progInches && dash.state.units === 'in') d *= 25.4;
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
  const text = [dash.state.tool_name, toolShown].filter(Boolean).join(' · ');
  setText($('toolName'), text);
}


/** The view buttons (top, front, fit, follow the tool, machine, trace). */
export function initView() {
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
}

/** The machine's position and travel in the 3D view, from a state update. */
export function viewSync(s) {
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
}

/** work - machine, measured while idle (null until known): the Files tab checks a program against the travel with it. */
export const getBedOffset = () => bedOffset;
/** The program shown, as the toolpath builder got it. */
export const getPathText = () => pathText;

/** Another program is shown: its toolpath, and its tools (read by the worker, or in updateToolShape). The worker's
 *  tools replace the old ones when they arrive (until then the tool keeps its look, rather than blinking with every
 *  program the Rotate slider shows). */
export function setProgramPath(text) {
  if (!showToolpath(text)) programTools = null;
  updateToolShape();
}
