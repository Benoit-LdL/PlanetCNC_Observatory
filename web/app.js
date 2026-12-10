// The dashboard (index.html): this file wires its parts together and runs the state update. Each part keeps its
// own state and is a module of its own (dash-state.js has the last state message, the only thing they share):
//   dro-info.js        the axes and the job's status and times
//   code-listing.js    the G-code listing        program.js     TNG's program, or a previewed file
//   view3d.js          the 3D view, toolpath, tool, travel      features.js    Rotate, Trace outline, Feeds & steps
//   files-ui.js        the Files tab (files-gcode.js: facts, thumbnails, details)
//   console-ui.js      the Console tab           camera-panel.js   the camera panel
//   live.js            the connection to the server              estop.js, nav.js   the top bar
import { log } from './log.js';
import { initEstop, estopOnState } from './estop.js';
import { navOnState } from './nav.js';
import { $ } from './util.js';
import { dash } from './dash-state.js';
import { initDro, renderDro, renderInfo, trackJob } from './dro-info.js';
import { initCode, renderCode, lineCount, isFollowing } from './code-listing.js';
import { viewer, initView, viewSync, updateToolShape } from './view3d.js';
import { initProgram, programSync, getPreview } from './program.js';
import { initFeatures, featureSync, withFeature } from './features.js';
import { initFiles, filesLoad, filesUpdate, getTngLoad, getFilesPath } from './files-ui.js';
import { gcodeFit } from './files-gcode.js';
import { initConsole, consoleUpdate } from './console-ui.js';
import { camUpdate, camLiveLost, camLiveBack, camLiveOpen } from './camera-panel.js';
import { startLive } from './live.js';

/** The job's readings, and the tool drawn for the line TNG is at. */
function renderInfoAll() {
  renderInfo(lineCount());
  updateToolShape();   // also writes the tool name, with the size drawn for it
}

// ---------------------------------------------------------------- live updates

function onState(s) {
  dash.state = s;
  log.setDebug(s.log_debug);
  if (trackJob(s, lineCount())) viewer.clearTrace();
  programSync(s);
  viewSync(s);
  renderName(s.machine_name);
  renderDro();
  renderInfoAll();
  filesUpdate(s);
  featureSync(s);
  consoleUpdate(s.console_seq);
  estopOnState(s);
  navOnState(s);
  camUpdate(s);
}

// ---------------------------------------------------------------- tabs: G-code / Console / Files / Feeds

let activeTab = 'code';
let savedTab = '';           // tab from the last visit; Files only appears once the server says it's on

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
  $('filesPanel').hidden = tab !== 'files';
  $('tunePanel').hidden = tab !== 'feeds';
  $('tuneLoadedBtn').hidden = tab !== 'code' || !dash.state.file_rel || !!getPreview();
  $('resumeBtn').hidden = tab !== 'code' || isFollowing();
  $('consoleClearBtn').hidden = tab !== 'console';
  $('filesUploadBtn').hidden = tab !== 'files';
  $('filesMkdirBtn').hidden = tab !== 'files';
  $('filesZipBtn').hidden = tab !== 'files';
  if (tab === 'console') {
    $('consoleBadge').hidden = true;
    const consoleLog = $('consoleLog');
    consoleLog.scrollTop = consoleLog.scrollHeight;
  } else if (tab === 'files') {
    filesLoad(getFilesPath());
  } else if (tab === 'feeds') {
    withFeature('tune', (m) => { if (activeTab === 'feeds') m.tuneLogLoad(true); });
  } else {
    renderCode(true);
  }
  try { localStorage.setItem('obs.tab', tab); } catch { /* ignore */ }
}

function initTabs() {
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
}

let machineName = '';

function renderName(name) {
  if (!name || name === machineName) return;
  machineName = name;
  $('machineName').textContent = name;
  document.title = `${name} – Observatory`;
}

// ---------------------------------------------------------------- start

initEstop();
initDro();
initCode();
initView();
initProgram();
initConsole(() => activeTab === 'console');
initFeatures({
  activeTab: () => activeTab,
  filesReload: () => { if (activeTab === 'files') filesLoad(getFilesPath()); },
  fit: gcodeFit,
  loadBlocked: getTngLoad,
});
initFiles({ activeTab: () => activeTab, savedTab: () => savedTab, setTab });
initTabs();
try {
  const tab = localStorage.getItem('obs.tab');
  if (tab === 'console') setTab(tab);   // (a 'settings' tab from before: Settings is its own page now)
  else if (tab === 'files' || tab === 'feeds') savedTab = tab;
} catch { /* ignore */ }
renderDro();
renderCode(true);
startLive({
  onState,
  onLost(first) {
    if (first) camLiveLost();
    dash.state = { ...dash.state, bridge_online: false };
    renderInfoAll();
  },
  onBack: camLiveBack,
  onOpen: camLiveOpen,
});
