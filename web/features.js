// Rotate, Trace outline and Feeds & steps: three windows (and the code behind them, about 115 KB) loaded the
// first time they are needed, not with the dashboard, so the dashboard, the live connection and the E-stop never
// wait for them. Here: the loading, and the small sync functions that keep each button right until its code is here.
import { loadBlockReason } from './load-reason.js';
import { log } from './log.js';
import { $ } from './util.js';
import { dash } from './dash-state.js';
import { getLines, lineCount } from './code-listing.js';
import { getPathText } from './view3d.js';
import { getPreview, getProgramId, isProgramLoading, openPreview, closePreview, showPreviewQuiet } from './program.js';

// These three windows (and the code behind them, about 115 KB) are loaded the first time they are needed, not
// with the dashboard: the dashboard, the live connection and the E-stop never wait for them. Until a window's
// code is here, the small sync functions below keep its button right; a failed load shows a message (not a
// dialog, which would block the page, E-stop included) and the next click tries again.
let ctx = null;   // what the app gives these windows: see initFeatures
const features = {
  tune: { label: 'Feeds & steps', load: () => import('./tune-ui.js'), init: (m) => m.initTune({
    openPreview: (name, text) => openPreview(name, text),
    filesReload: () => ctx.filesReload(),
    loadedFile: () => dash.state.file_rel || '',
    // The program TNG has loaded is already here: Feeds & steps takes it from the dashboard instead of
    // downloading the file again. Only while it is that program, fully loaded, and no preview has replaced it.
    programText: (path) => (path && path === dash.state.file_rel && !getPreview() && !isProgramLoading() && getProgramId()
      && getProgramId() === dash.state.program_id ? getPathText() : ''),
  }) },
  outline: { label: 'Trace outline', load: () => import('./outline-ui.js'), init: (m) => m.initOutline({
    programId: () => getProgramId(),
    programText: () => (getPreview() || isProgramLoading() ? '' : getPathText()),
    programName: () => (dash.state.program_name || dash.state.file || '').split(/[\\/]/).pop(),
    previewing: () => !!getPreview(),
    // TNG's tool, for bits the program doesn't describe (TNG's tool table is in TNG's units)
    toolDiameterMm: () => (dash.state.tool_diameter > 0 ? dash.state.tool_diameter * (dash.state.units === 'in' ? 25.4 : 1) : 0),
    cam: () => dash.state.tool_view?.cam || 'fusion',
  }) },
  // Turns the program shown (TNG's, or a preview) about Z, shows the result as a preview, and loads it in TNG
  rotate: { label: 'Rotate', load: () => import('./rotate-ui.js'), init: (m) => m.initRotate({
    hasProgram: () => !!getPreview() || lineCount() > 0,
    source: () => (getPreview() ? { name: getPreview().name, text: getPreview().text, preview: true }
      : lineCount() ? { name: (dash.state.file || '').split(/[\\/]/).pop() || 'program.nc', text: getLines().join('\n'),
                        preview: false, file: dash.state.file || '' }
      : null),
    shown: () => getPreview()?.text ?? null,
    show: (name, text) => showPreviewQuiet(name, text),   // the Rotate bar says what is shown
    restore: (src) => (src.preview ? openPreview(src.name, src.text) : closePreview()),
    fit: (extents, units) => ctx.fit({ extents, units }),
    loadBlocked: () => ctx.loadBlocked(),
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
export async function withFeature(name, fn) {
  const m = await useFeature(name);
  if (m) { featureMessage(''); fn(m); }
}

// Rotate: until its code is here, only the button (and why it is off) is kept up to date, here
let rotateTip = null;
function rotateSync(s) {
  if (featureMod.rotate) { featureMod.rotate.rotateSync(s); return; }
  const btn = $('rotateBtn');
  const why = s.running ? 'The machine is running' : !(getPreview() || lineCount()) ? 'No program loaded' : '';
  if (btn.disabled !== !!why) btn.disabled = !!why;
  const reason = why && !btn.hidden ? `${why}: nothing to rotate` : '';
  const note = $('rotWhy');
  if (note.textContent !== reason) { note.textContent = reason; note.hidden = !reason; }
  const tip = why ? '' : 'Turn the program on the stock (about Z) and send it to the machine';
  if (tip !== rotateTip) { rotateTip = tip; btn.title = tip; }
}
// (once its code is here, rotate-ui.js has its own click handler on the button)
$('rotateBtn').addEventListener('click', () => {
  if (!featureMod.rotate) withFeature('rotate', (m) => { m.rotateSync(dash.state); m.openRotate(); });
});

// Trace outline: the button and its reason here; when TNG has the trace loaded, its Back button needs the code
let outlineTip = false;
let outlineAuto = false;
function outlineSync(s) {
  if (featureMod.outline) { featureMod.outline.outlineSync(s); return; }
  if (s.outline && !outlineAuto) {
    outlineAuto = true;
    useFeature('outline', true).then((m) => { if (m) m.outlineSync(dash.state); });
  }
  const why = loadBlockReason(s);
  const btn = $('outlineBtn');
  const hide = !!s.outline || !s.program_id || !!getPreview();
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
  if (!featureMod.outline) withFeature('outline', (m) => { m.outlineSync(dash.state); m.openOutline(); });
});


// Feeds & steps (tune-ui.js): the Files tab's and the code tab's buttons
/** Line where the job in TNG stopped, when `path` is the program loaded in TNG and it isn't running. */
function stoppedLineFor(path) {
  const s = dash.state;
  return s.file_rel && s.file_rel === path && !s.running && s.line > 1 ? s.line : 0;
}
/** Open Feeds & steps for a file in the Files folder (loads its code the first time). */
export function openTuneWindow(path) {
  withFeature('tune', (m) => m.openTune(path, stoppedLineFor(path)));
}
function tuneSync(s) {
  const hide = ctx.activeTab() !== 'code' || !s.file_rel || !!getPreview();
  if ($('tuneLoadedBtn').hidden !== hide) $('tuneLoadedBtn').hidden = hide;
  if (ctx.activeTab() === 'feeds') featureMod.tune?.tuneLogLoad(false, s.tuning_seq);
}

/** Why a program can't be loaded in TNG now ('' = it can): load-reason.js, the same reasons as on the Surfacing page. */
let tngLoad = 'TNG is not connected';
function syncLoadButtons() {
  for (const b of document.querySelectorAll('#filesList [data-load], #gdetFoot [data-load]')) {
    b.disabled = !!tngLoad;
    b.title = tngLoad || 'Send to machine (TNG; it does not start it)';
  }
}

/** ctx: {activeTab(): the right panel's tab, filesReload(): reload the Files list when it is shown, fit(m): does the
 *  program m = {extents, units} fit the machine's travel, loadBlocked(): why TNG can't take a program ('' = it can)} */
export function initFeatures(c) {
  ctx = c;
  $('tuneLoadedBtn').addEventListener('click', () => {
    if (dash.state.file_rel) openTuneWindow(dash.state.file_rel);
  });
}

/** A state update: each window's button. */
export function featureSync(s) {
  tuneSync(s);
  outlineSync(s);
  rotateSync(s);
}
