// The dashboard's readings: the axes (DRO, work or machine coordinates) and the job's status and times.
import { $, setText } from './util.js';
import { dash } from './dash-state.js';

const AXES = ['X', 'Y', 'Z', 'A', 'B', 'C'];
let coordMode = 'work';
let jobStart = null;      // {time, pct}: where the job was when we started watching it
let wasRunning = false;

let droValues = [];   // the value spans of the axes shown, in order

export function renderDro() {
  const vals = dash.state[coordMode] || [];
  const decimals = dash.state.units === 'in' ? 4 : 3;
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

export function initDro() {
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
}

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

/** The job's status and times. lineCount: the lines of the program shown (when TNG does not say). */
export function renderInfo(lineCount) {
  const s = dash.state;
  // The status pill in the top bar is drawn by estop.js, as on every page
  const file = s.program_name || s.file || '';
  setText($('fileName'), file || 'No program loaded');   // wraps in full: no title needed

  setText($('feed'), String(Math.round(s.feed || 0)));
  setText($('feedUnit'), s.units === 'in' ? 'in/min' : 'mm/min');
  setText($('spindle'), String(Math.round(s.spindle || 0)));
  setText($('tool'), String(s.tool ?? '–'));
  setText($('coordsys'), s.coordsys || '–');

  const total = s.line_count || lineCount || 0;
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


/** A state update: remembers where a job started. True when a job has just started. */
export function trackJob(s, lineCount) {
  const started = !!s.running && !wasRunning;
  if (started) {
    const total = s.line_count || lineCount;
    jobStart = { time: s.server_time ?? Date.now() / 1000, pct: total ? (s.line || 0) / total * 100 : 0 };
  }
  if (!s.running) jobStart = null;
  wasRunning = !!s.running;
  return started;
}
