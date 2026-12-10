// The jobs so far and their statistics, on the History page (observatory/history.py):
// the running job, the totals and the charts per week or month, the list of jobs (each opens to its
// details, its feed chart, its timelapse and a note).
// Charts are inline SVG drawn here, coloured by the theme's CSS variables, so they follow day and night.
import { ask, tell } from './dialog.js';
import { initHelp } from './help.js';
import { fetchJson, sentence } from './msg.js';

const PAGE = 30;              // jobs fetched at a time
const OUTCOMES = {
  finished: 'Finished', stopped: 'Stopped', estop: 'E-stop', interrupted: 'Interrupted', running: 'Running',
};
const SVG_NS = 'http://www.w3.org/2000/svg';

let root = null;
let el = {};                  // the parts of the page, by name
let jobs = [];                // the list so far, newest first
let total = 0;
let seq = -1;                 // the list's version on the server (state.history.seq)
let openId = null;            // the job whose details are open ("current" = the running one)
let period = 'weeks';         // the chart: per week or per month
let measure = 'hours';        // ... cutting hours or jobs
let stats = null;
let running = null;
let liveTimer = 0;
let live = null;              // the running job's samples so far, to ask for the new ones only: {id, interval, rows}
let detail = null;            // the open job's details as drawn: {id, sig} (sig: its list entry then), kept across list reloads
const shown = new Map();      // chart box -> the job drawn in it, to draw again at a new width

/** Charts are drawn at their real width, so the text keeps its size on a phone and on a wide screen. */
function chartWidth(box) {
  const cs = getComputedStyle(box);
  return Math.max(260, Math.round((box.clientWidth || 640) - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight)));
}

// ---------- small helpers ----------

const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

function fmtDur(sec) {
  sec = Math.max(0, Math.round(sec || 0));
  const h = Math.floor(sec / 3600), m = Math.floor(sec / 60) % 60, s = sec % 60;
  return h ? `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}` : `${m}:${String(s).padStart(2, '0')}`;
}
function fmtHours(h) {
  if (!h) return '0 h';
  return h < 1 ? `${Math.round(h * 60)} min` : `${h < 10 ? h.toFixed(1) : Math.round(h)} h`;
}
const fmtDate = (t) => new Date(t * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
const fmtDay = (t) => new Date(t * 1000).toLocaleDateString([], { day: 'numeric', month: 'short' });
const fmtTime = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
const tools = (list) => (list || []).map((t) => `T${t.t}${t.name ? ' ' + t.name : ''}`).join(', ');
const badge = (o) => `<span class="hist-badge" data-o="${esc(o)}">${esc(OUTCOMES[o] || o)}</span>`;

async function post(url, body) {
  return fetchJson(url, {
    method: 'POST', headers: { 'X-CNC-Control': '1', 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
}

function svg(tag, attrs = {}, parent = null) {
  const n = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  if (parent) parent.append(n);
  return n;
}

/** About `n` round steps from 0 to max: [0, step, 2 step...] covering max. */
function ticks(max, n = 4) {
  if (!(max > 0)) return [0, 1];
  const raw = max / n, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw);
  const out = [];
  for (let v = 0; v < max + step * 0.999; v += step) out.push(+v.toFixed(6));
  return out;
}
const fmtTick = (v) => (v >= 10000 ? `${+(v / 1000).toFixed(1)}k` : String(+v.toFixed(2)));

// ---------- the page's frame ----------

const ICON = {
  run: '<path d="M8 5v14l11-7z"/>',
  stats: '<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>',
  list: '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>',
};
const icon = (k) => `<svg viewBox="0 0 24 24" aria-hidden="true">${ICON[k]}</svg>`;

// The page is two columns, as the Surfacing page: the running job and the list of jobs on the wide left
// (#histMain), the statistics on top of the slim right column (#histSide, the maintenance card under them).
function frame() {
  const main = root.querySelector('#histMain'), side = root.querySelector('#histSide');
  main.innerHTML = `
  <section class="card hist-run" id="histRun" aria-label="Running job" hidden>
    <header class="card-h">${icon('run')}<h2>Running</h2><span class="card-sub" id="histRunSub"></span></header>
    <div class="hist-run-body">
      <div class="hist-run-name" id="histRunName"></div>
      <div class="hist-bar"><span id="histRunBar"></span></div>
      <div class="hist-run-meta" id="histRunMeta"></div>
      <button class="vbtn tonal" type="button" id="histRunOpen">Feed chart so far</button>
      <div id="histRunDetail"></div>
    </div>
  </section>

  <section class="card" aria-label="Jobs">
    <header class="card-h">${icon('list')}<h2>Jobs</h2><span class="card-sub" id="histCount"></span></header>
    <div class="hist-list" id="histList"></div>
    <div class="hist-more"><button class="vbtn text" type="button" id="histMore" hidden>Show older jobs</button></div>
  </section>`;
  side.insertAdjacentHTML('afterbegin', `
  <section class="card" aria-label="Statistics">
    <header class="card-h">${icon('stats')}<h2 id="histStatsTitle">Statistics</h2><span class="card-sub" id="histStatsSub"></span></header>
    <p class="set-help" data-help-for="histStatsTitle">Cutting time is a job's time without its pauses.
      Spindle hours count the time the spindle turned during jobs. A job is finished when it reached its
      last lines; stopped otherwise.</p>
    <div class="hist-tiles" id="histTiles"></div>
    <div class="hist-chart-head">
      <div class="seg hist-seg" role="group" aria-label="Period">
        <button type="button" class="vbtn" data-period="weeks">Weeks</button>
        <button type="button" class="vbtn" data-period="months">Months</button>
      </div>
      <div class="seg hist-seg" role="group" aria-label="Measure">
        <button type="button" class="vbtn" data-measure="hours">Hours</button>
        <button type="button" class="vbtn" data-measure="jobs">Jobs</button>
      </div>
    </div>
    <div class="hist-chart" id="histPeriodChart"></div>
    <div class="hist-files" id="histFiles"></div>
  </section>`);
  for (const n of [...main.querySelectorAll('[id]'), ...side.firstElementChild.querySelectorAll('[id]')]) el[n.id] = n;
}

// ---------- statistics ----------

async function loadStats() {
  const r = await fetchJson('/api/history/stats', { cache: 'no-store' });
  if (!r.ok) return;
  stats = r;
  drawStats();
}

function drawStats() {
  const t = stats.totals, w = stats.this_week, m = stats.this_month;
  const done = (t.finished || 0) + (t.stopped || 0) + (t.estop || 0) + (t.interrupted || 0);
  const parts = ['finished', 'stopped', 'estop', 'interrupted'].filter((k) => t[k]);
  const outcomeBar = done ? parts.map((k) => `<span data-o="${k}" style="flex:${t[k]}" title="${esc(OUTCOMES[k])}: ${t[k]}"></span>`).join('') : '';
  el.histTiles.innerHTML = `
    <div class="hist-tile"><span>Jobs</span><b>${t.jobs}</b></div>
    <div class="hist-tile"><span>Cutting time</span><b>${fmtHours(t.hours)}</b></div>
    <div class="hist-tile"><span>Spindle hours</span><b>${t.spindle_hours.toFixed(1)}</b></div>
    <div class="hist-tile"><span>This week</span><b>${w.jobs} <small>jobs</small></b><small>${fmtHours(w.hours)}</small></div>
    <div class="hist-tile"><span>This month</span><b>${m.jobs} <small>jobs</small></b><small>${fmtHours(m.hours)}</small></div>
    <div class="hist-tile wide"><span>How they ended</span>
      <div class="hist-outbar">${outcomeBar}</div>
      <div class="hist-outleg">${parts.map((k) => `<span><i data-o="${k}"></i>${esc(OUTCOMES[k])} ${t[k]}</span>`).join('') || '<span>No jobs yet</span>'}</div>
    </div>`;
  el.histStatsSub.textContent = t.jobs ? `${t.jobs} job${t.jobs > 1 ? 's' : ''}` : '';
  for (const b of root.querySelectorAll('[data-period]')) b.classList.toggle('active', b.dataset.period === period);
  for (const b of root.querySelectorAll('[data-measure]')) b.classList.toggle('active', b.dataset.measure === measure);
  drawPeriodChart();
  el.histFiles.innerHTML = stats.files.length ? `<h3 class="hist-h3">Most run programs</h3>` + stats.files.map((f) => {
    const finished = f.finished < f.jobs ? ` · ${f.finished} finished` : '';
    return `<div class="kv"><span title="${esc(f.file)}">${esc(f.name)}</span>`
      + `<b>${f.jobs}× · ${fmtHours(f.hours)}${finished}</b></div>`;
  }).join('') : '';
}

/** Bars per week or month, with the value of the bar under the pointer. */
function drawPeriodChart() {
  const rows = stats[period];
  const val = (r) => (measure === 'hours' ? r.hours : r.jobs);
  const max = Math.max(...rows.map(val), measure === 'hours' ? 1 : 2);
  const tk = ticks(max, 3), top = tk[tk.length - 1];
  const box = el.histPeriodChart;
  const W = chartWidth(box), H = 200, L = 34, R = 8, T = 10, B = 24;
  box.innerHTML = '';
  const s = svg('svg', {
    viewBox: `0 0 ${W} ${H}`, width: W, height: H, class: 'hist-svg', role: 'group',
    'aria-label': `${measure === 'hours' ? 'Cutting hours' : 'Jobs'} per ${period === 'weeks' ? 'week' : 'month'}`,
  }, box);
  const y = (v) => T + (H - T - B) * (1 - v / top);
  for (const v of tk) {
    svg('line', { x1: L, x2: W - R, y1: y(v), y2: y(v), class: 'hist-grid' }, s);
    svg('text', { x: L - 6, y: y(v) + 4, class: 'hist-axis', 'text-anchor': 'end' }, s).textContent = fmtTick(v);
  }
  const slot = (W - L - R) / rows.length, bw = Math.min(36, slot - 4);
  const every = Math.ceil(48 / slot);
  const tip = el.histPeriodChart.appendChild(document.createElement('div'));
  tip.className = 'help-pop hist-tip';   // the app's popup look (style.css .help-pop), placed inside the chart
  tip.hidden = true;
  rows.forEach((r, i) => {
    const x = L + slot * i + (slot - bw) / 2, v = val(r);
    const title = period === 'weeks' ? 'Week of ' + r.label : r.label + ' ' + r.key.slice(0, 4);
    const detail = `${r.jobs} job${r.jobs === 1 ? '' : 's'} · ${fmtHours(r.hours)} cutting`
      + ` · ${r.spindle_hours.toFixed(1)} spindle h`;
    // A bar with a value can be reached with Tab: its week or month and values are read out, and shown as for a pointer
    const g = svg('g', {
      class: 'hist-barg', ...(v > 0 && { tabindex: 0, role: 'img', 'aria-label': `${title}: ${detail}` }),
    }, s);
    if (v > 0) {
      const h = Math.max(2, y(0) - y(v)), rr = Math.min(4, bw / 2, h);
      // Rounded at the top, square on the baseline
      svg('path', { class: 'hist-bar-fill', d: `M${x},${y(0)} v${-(h - rr)} q0,${-rr} ${rr},${-rr} h${bw - 2 * rr} q${rr},0 ${rr},${rr} v${h - rr} z` }, g);
    }
    svg('rect', { x: L + slot * i, y: T, width: slot, height: H - T - B, class: 'hist-hit' }, g);
    if ((rows.length - 1 - i) % every === 0) {   // as many labels as fit, the latest always
      svg('text', { x: x + bw / 2, y: H - 6, class: 'hist-axis', 'text-anchor': 'middle' }, s).textContent = r.label;
    }
    const show = () => {
      tip.hidden = false;
      tip.innerHTML = `<b>${esc(title)}</b><span>${esc(detail)}</span>`;
      // Centred on the bar, kept inside the chart (the tip is as wide as its text)
      const sr = s.getBoundingClientRect(), cr = tip.offsetParent.getBoundingClientRect();
      const mid = sr.left - cr.left + ((x + bw / 2) / W) * sr.width;
      tip.style.left = `${Math.round(Math.max(0, Math.min(mid - tip.offsetWidth / 2, cr.width - tip.offsetWidth)))}px`;
      g.classList.add('on');
    };
    const hide = () => { tip.hidden = true; g.classList.remove('on'); };
    g.addEventListener('pointerenter', show);
    g.addEventListener('pointerleave', hide);
    g.addEventListener('focus', show);
    g.addEventListener('blur', hide);
  });
  svg('line', { x1: L, x2: W - R, y1: y(0), y2: y(0), class: 'hist-base' }, s);
}

// ---------- the list of jobs ----------

let jobsReq = 0;        // counts loadJobs calls: an answer that is not the newest one's is dropped
let moreBusy = false;   // a "Show older jobs" page is on its way: a second click must not ask for the same page

async function loadJobs(more = false) {
  if (more && moreBusy) return;
  const my = ++jobsReq;
  // A reload (the list changed) fetches as many jobs as are shown, so the older ones don't collapse
  const limit = more ? PAGE : Math.min(500, Math.max(PAGE, jobs.length));
  const offset = more ? jobs.length : 0;
  if (more) moreBusy = true;
  let r;
  try {
    r = await fetchJson(`/api/history?limit=${limit}&offset=${offset}`, { cache: 'no-store' });
  } finally {
    if (more) moreBusy = false;
  }
  if (my !== jobsReq) return;   // a newer request was made meanwhile; its answer is the one that counts
  if (!r.ok) {
    if (!more) el.histList.innerHTML = `<p class="hist-empty">${esc(sentence(r.message || 'Cannot load the jobs'))}</p>`;
    return;
  }
  jobs = more ? jobs.concat(r.jobs) : r.jobs;
  total = r.total;
  seq = r.seq;
  drawList();
}

function drawList() {
  el.histCount.textContent = total ? `${total}` : '';
  el.histMore.hidden = jobs.length >= total;
  if (!jobs.length) {
    el.histList.innerHTML = '<p class="hist-empty">No jobs recorded yet. Each job is added here when it ends.</p>';
    return;
  }
  // The open job's details stay as they are (typed note, "Saved.") while its entry in the list is unchanged
  const kept = openId && detail?.id === openId ? el.histList.querySelector('.hist-job.open .hist-detail') : null;
  el.histList.innerHTML = jobs.map((j) => `
    <div class="hist-job${j.id === openId ? ' open' : ''}" data-id="${esc(j.id)}">
      <button type="button" class="hist-row" aria-expanded="${j.id === openId}">
        <span class="hist-when"><b>${esc(fmtDay(j.start))}</b><small>${esc(fmtTime(j.start))}</small></span>
        <span class="hist-what"><b>${esc(j.name)}</b>
          <small>${esc(tools(j.tools) || 'no tool')}${j.note ? ' · ✎' : ''}${j.timelapse ? ' · ▶ timelapse' : ''}</small></span>
        <span class="hist-dur">${fmtDur(j.duration)}</span>
        ${badge(j.outcome)}
      </button>
      <div class="hist-detail" ${j.id === openId ? '' : 'hidden'}></div>
    </div>`).join('');
  if (!openId || openId === 'current') return;
  const fresh = el.histList.querySelector('.hist-job.open .hist-detail');
  if (kept && fresh && detail.sig === sigOf(openId)) fresh.replaceWith(kept);
  else openJob(openId, false);
}

// The job's list entry without its note (the details hold the note being typed, and our own save changes it)
const sigOf = (id) => JSON.stringify(jobs.find((j) => j.id === id) || null, (k, v) => (k === 'note' ? undefined : v));

function toggleJob(id) {
  clearInterval(liveTimer);   // the running job's charts close
  liveTimer = 0;
  live = null;
  detail = null;
  el.histRunOpen.textContent = 'Feed chart so far';
  openId = openId === id ? null : id;
  window.history.replaceState(null, '', openId ? `#job=${openId}` : location.pathname);   // a link to it
  if (!openId) {
    drawList();
    return;
  }
  for (const n of el.histList.querySelectorAll('.hist-job')) {
    const on = n.dataset.id === id;
    n.classList.toggle('open', on);
    n.querySelector('.hist-row').setAttribute('aria-expanded', on);
    const d = n.querySelector('.hist-detail');
    d.hidden = !on;
    if (!on) d.innerHTML = '';
  }
  el.histRunDetail.innerHTML = '';
  openJob(id, true);
}

async function openJob(id, scroll) {
  const box = el.histList.querySelector(`.hist-job[data-id="${CSS.escape(id)}"] .hist-detail`);
  if (!box) return;
  if (!box.firstChild) box.innerHTML = '<p class="hist-empty">Loading…</p>';
  const r = await fetchJson(`/api/history/job?id=${encodeURIComponent(id)}`, { cache: 'no-store' });
  if (openId !== id || !box.isConnected) return;   // closed, or the list was drawn again meanwhile (it asks again)
  if (!r.ok) { box.innerHTML = `<p class="hist-empty">${esc(sentence(r.message))}</p>`; return; }
  drawDetail(box, r.job);
  detail = { id, sig: sigOf(id) };
  if (scroll) box.parentElement.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
}

function drawDetail(box, j) {
  const m = j.meta || {};
  const rows = [
    ['Started', fmtDate(j.start) + (j.late ? ' (already running when the server started)' : '')],
    j.outcome !== 'running' && ['Ended', fmtDate(j.end)],
    ['Duration', fmtDur(j.duration) + (j.paused ? ` (paused ${fmtDur(j.paused)})` : '')],
    m.est_seconds && ['Estimated', fmtDur(m.est_seconds)],
    ['Line reached', `${j.line} of ${j.line_count || '?'}${j.line_count ? ` (${Math.min(100, Math.round(100 * j.line / j.line_count))} %)` : ''}`],
    ['Tools', tools(j.tools) || '–'],
    ['Coordinates', [j.coordsys, j.units].filter(Boolean).join(', ') || '–'],
    j.spindle_s && ['Spindle on', fmtDur(j.spindle_s)],
    m.extents && ['Extents', extents(m.extents, j.units || m.units)],
    m.size && ['File', `${(m.size / 1024).toFixed(m.size < 10240 ? 1 : 0)} KB, ${m.lines || '?'} lines`],
    ['Path', j.file || '–'],
  ].filter(Boolean);
  const live = j.outcome === 'running';
  box.innerHTML = `
    <div class="hist-kvs">${rows.map(([k, v]) => `<div class="kv"><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join('')}</div>
    <div class="hist-charts"></div>
    ${j.timelapse_ok ? `<div class="hist-tl"><video controls preload="none" playsinline src="/api/history/timelapse?id=${encodeURIComponent(j.id)}"></video>
      <a class="vbtn text" href="/api/history/timelapse?id=${encodeURIComponent(j.id)}" download>Download the timelapse</a></div>` : ''}
    ${live ? '' : `<div class="hist-note set-row"><label for="note-${esc(j.id)}">Note</label>
      <textarea id="note-${esc(j.id)}" rows="2" maxlength="2000" placeholder="Material, settings, what to change next time…">${esc(j.note)}</textarea></div>
    <div class="hist-acts">
      <button type="button" class="vbtn tonal" data-act="note">Save the note</button>
      <span class="set-msg" data-msg></span><span class="sep"></span>
      <button type="button" class="vbtn text danger" data-act="delete">Delete</button>
    </div>`}`;
  drawJobCharts(box.querySelector('.hist-charts'), j);
  box.querySelector('[data-act="note"]')?.addEventListener('click', () => saveNote(box, j));
  box.querySelector('[data-act="delete"]')?.addEventListener('click', () => deleteJob(j));
}

function extents(e, units) {
  if (!e.min || !e.max) return '–';
  const size = e.max.map((v, i) => +(v - e.min[i]).toFixed(1));
  return `${size.join(' × ')} ${units || ''}`.trim();
}

async function saveNote(box, j) {
  const note = box.querySelector('textarea').value;
  const msg = box.querySelector('[data-msg]');
  const r = await post('/api/history/note', { id: j.id, note });
  msg.className = 'set-msg ' + (r.ok ? 'ok' : 'err');
  msg.textContent = sentence(r.message);
  if (r.ok) {
    const item = jobs.find((x) => x.id === j.id);
    if (item) item.note = r.note;
    if (r.seq != null) seq = r.seq;                      // ... and so does the list
  }
}

async function deleteJob(j) {
  const yes = await ask({ title: 'Delete this job?', danger: true, ok: 'Delete',
    text: `${j.name}, ${fmtDate(j.start)}.\n\nIts samples and note are deleted and it no longer counts in the statistics. The timelapse video stays.` });
  if (!yes) return;
  const r = await post('/api/history/delete', { id: j.id });
  if (!r.ok) { await tell({ title: 'Not deleted', text: sentence(r.message), }); return; }
  openId = null;
  detail = null;
  if (r.seq != null) seq = r.seq;
  await Promise.all([loadJobs(), loadStats()]);
}

// ---------- a job's chart: the feed over time ----------

/** One chart per measure (never two scales on one chart), sharing the time axis and one pointer.
 *  Jobs recorded with more fields (rpm, load) show only the feed. */
function drawJobCharts(box, j) {
  for (const b of shown.keys()) if (!b.isConnected) shown.delete(b);
  shown.set(box, j);
  const rows = j.rows || [];
  if (rows.length < 2) {
    box.innerHTML = '<p class="hist-empty">No samples for this job.</p>';
    return;
  }
  const ix = Object.fromEntries((j.fields || ['t', 'feed', 'z']).map((f, i) => [f, i]));
  const se = { title: 'Feed', unit: j.units === 'in' ? 'in/min' : 'mm/min', cls: 'c-primary' };
  const t = rows.map((r) => r[ix.t]);
  box.innerHTML = '';
  const wrap = box.appendChild(document.createElement('div'));
  wrap.className = 'hist-series';
  const charts = [lineChart(wrap, se, t, rows.map((r) => r[ix.feed]))];
  // One pointer for all: the time under it, read on every chart
  let cur = -1;   // the sample the keyboard is on
  for (const c of charts) {
    c.hit.addEventListener('pointermove', (e) => {
      const r = c.svg.getBoundingClientRect();
      const tt = c.tAt((e.clientX - r.left) / r.width);
      let i = 0;
      while (i < t.length - 1 && t[i + 1] <= tt) i++;
      if (i < t.length - 1 && tt - t[i] > t[i + 1] - tt) i++;
      cur = i;
      charts.forEach((o) => o.mark(i));
    });
    c.hit.addEventListener('pointerleave', () => charts.forEach((o) => o.mark(-1)));
    // The same with the keyboard: arrows step through the samples, Home and End jump to the ends
    c.hit.addEventListener('keydown', (e) => {
      const to = { ArrowLeft: cur < 0 ? t.length - 1 : cur - 1, ArrowRight: cur + 1, Home: 0, End: t.length - 1 }[e.key];
      if (to === undefined) return;
      e.preventDefault();
      cur = Math.max(0, Math.min(t.length - 1, to));
      charts.forEach((o) => o.mark(cur));
    });
    c.hit.addEventListener('blur', () => { cur = -1; charts.forEach((o) => o.mark(-1)); });
  }
}

function lineChart(wrap, se, t, vals) {
  const W = chartWidth(wrap), H = 120, L = 40, R = 8, T = 8, B = 20;
  const finite = vals.filter((v) => v != null);
  let hi = 0;
  for (const v of finite) if (v > hi) hi = v;
  const tk = ticks(Math.max(hi, 1), 3), top = tk[tk.length - 1];
  const t1 = t[t.length - 1] || 1;
  const x = (s) => L + (W - L - R) * (s / t1);
  const y = (v) => T + (H - T - B) * (1 - v / top);
  const avg = finite.length ? finite.reduce((a, b) => a + b, 0) / finite.length : 0;
  wrap.innerHTML = `<div class="hist-series-h"><b>${esc(se.title)}</b><span class="hist-read" aria-live="polite"></span>
    <small>avg ${fmtTick(Math.round(avg * 10) / 10)} · max ${fmtTick(hi)} ${esc(se.unit)}</small></div>`;
  const read = wrap.querySelector('.hist-read');
  const s = svg('svg', {
    viewBox: `0 0 ${W} ${H}`, width: W, height: H, class: `hist-svg ${se.cls}`, role: 'group',
    'aria-label': `${se.title} over time, ${se.unit}`,
  }, wrap);
  for (const v of tk) {
    svg('line', { x1: L, x2: W - R, y1: y(v), y2: y(v), class: 'hist-grid' }, s);
    svg('text', { x: L - 6, y: y(v) + 4, class: 'hist-axis', 'text-anchor': 'end' }, s).textContent = fmtTick(v);
  }
  for (const f of [0, 0.25, 0.5, 0.75, 1]) {
    svg('text', { x: x(t1 * f), y: H - 4, class: 'hist-axis', 'text-anchor': f === 0 ? 'start' : f === 1 ? 'end' : 'middle' }, s)
      .textContent = fmtDur(t1 * f);
  }
  // The line, broken where there is no reading; the area under it faint
  let d = '', area = '', pen = false;
  vals.forEach((v, i) => {
    if (v == null) { if (pen) area += `L${x(t[i - 1])},${y(0)}Z`; pen = false; return; }
    if (!pen) { d += `M${x(t[i])},${y(v)}`; area += `M${x(t[i])},${y(0)}L${x(t[i])},${y(v)}`; pen = true; }
    else { d += `L${x(t[i])},${y(v)}`; area += `L${x(t[i])},${y(v)}`; }
  });
  if (pen) area += `L${x(t[t.length - 1])},${y(0)}Z`;
  svg('path', { d: area, class: 'hist-area' }, s);
  svg('path', { d, class: 'hist-line' }, s);
  svg('line', { x1: L, x2: W - R, y1: y(0), y2: y(0), class: 'hist-base' }, s);
  const cross = svg('line', { y1: T, y2: H - B, class: 'hist-cross', visibility: 'hidden' }, s);
  const dot = svg('circle', { r: 4, class: 'hist-dot', visibility: 'hidden' }, s);
  const hit = svg('rect', {
    x: L, y: T, width: W - L - R, height: H - T - B, class: 'hist-hit',
    tabindex: 0, role: 'img', 'aria-label': `${se.title}: the left and right arrow keys read the values`,
  }, s);
  return {
    svg: s, hit,
    tAt: (frac) => Math.max(0, Math.min(t1, ((frac * W) - L) / (W - L - R) * t1)),
    mark(i) {
      const on = i >= 0;
      cross.setAttribute('visibility', on ? 'visible' : 'hidden');
      const v = on ? vals[i] : null;
      dot.setAttribute('visibility', on && v != null ? 'visible' : 'hidden');
      read.textContent = on ? `${fmtDur(t[i])}: ${v == null ? '–' : fmtTick(v)} ${se.unit}` : '';
      if (!on) return;
      cross.setAttribute('x1', x(t[i]));
      cross.setAttribute('x2', x(t[i]));
      if (v != null) { dot.setAttribute('cx', x(t[i])); dot.setAttribute('cy', y(v)); }
    },
  };
}

// ---------- the running job ----------

function drawRunning(s) {
  const r = s.history?.running;
  const was = running;
  running = r && s.job ? r : null;
  el.histRun.hidden = !running;
  if (!running) {
    if (openId === 'current') openId = null;
    live = null;
    el.histRunDetail.innerHTML = '';
    clearInterval(liveTimer);
    liveTimer = 0;
    return;
  }
  if (!was || was.id !== running.id) el.histRunDetail.innerHTML = '';
  const elapsed = (s.server_time || Date.now() / 1000) - running.start;
  const line = s.line ?? 0;
  const pct = running.line_count ? Math.min(100, (100 * line) / running.line_count) : 0;
  const put = (n, v) => { if (n.textContent !== v) n.textContent = v; };   // the SSE rate: only real changes touch the DOM
  put(el.histRunName, running.name);
  put(el.histRunSub, `since ${fmtTime(running.start)}`);
  const w = pct.toFixed(1) + '%';
  if (el.histRunBar.style.width !== w) el.histRunBar.style.width = w;
  put(el.histRunMeta, [`${fmtDur(elapsed)} so far`, s.paused ? 'paused' : '',
    running.line_count ? `line ${line} of ${running.line_count} (${Math.round(pct)} %)` : '',
    tools(running.tools)].filter(Boolean).join(' · '));
  put(el.histRunOpen, openId === 'current' ? 'Hide the chart' : 'Feed chart so far');
}

async function loadCurrent() {
  if (openId !== 'current') return;
  // Only the samples taken since the last time; the whole series again when the server averaged them in pairs
  const after = live && live.rows.length ? live.rows[live.rows.length - 1][0] : null;
  const r = await fetchJson(`/api/history/job?id=current${after != null ? `&after=${after}` : ''}`, { cache: 'no-store' });
  if (openId !== 'current' || !r.ok) return;
  if (after != null && !live) return;   // closed and opened again meanwhile: these are only the new samples
  if (after != null && live && (live.id !== r.job.id || live.interval !== r.job.interval)) {
    live = null;
    loadCurrent();
    return;
  }
  if (after != null && live) {
    const last = live.rows[live.rows.length - 1][0];   // two answers may overlap: take each sample once
    const fresh = (r.job.rows || []).filter((x) => x[0] > last);
    if (!fresh.length && el.histRunDetail.querySelector('.hist-series')) return;   // nothing new
    r.job.rows = live.rows.concat(fresh);
  }
  live = { id: r.job.id, interval: r.job.interval, rows: r.job.rows || [] };
  let box = el.histRunDetail.querySelector('.hist-charts');
  if (!box) {
    el.histRunDetail.innerHTML = '<div class="hist-charts"></div>';
    box = el.histRunDetail.querySelector('.hist-charts');
  }
  drawJobCharts(box, r.job);
}

function toggleCurrent() {
  if (openId === 'current') {
    openId = null;
    live = null;
    el.histRunDetail.innerHTML = '';
    clearInterval(liveTimer);
    liveTimer = 0;
  } else {
    if (openId) { openId = null; window.history.replaceState(null, '', location.pathname); drawList(); }
    openId = 'current';
    live = null;
    detail = null;
    loadCurrent();
    clearInterval(liveTimer);
    liveTimer = setInterval(() => { if (!document.hidden) loadCurrent(); }, 5000);   // not while the tab is hidden
  }
  el.histRunOpen.textContent = openId === 'current' ? 'Hide the chart' : 'Feed chart so far';
}

// ---------- what history-page.js calls ----------

export function initHistory(el0) {
  root = el0;
  if (!root) return;
  frame();
  initHelp(root);   // the "?" of this part: history-page.js's initHelp() ran before it was drawn
  root.addEventListener('click', (e) => {
    const row = e.target.closest('.hist-row');
    if (row) { toggleJob(row.closest('.hist-job').dataset.id); return; }
    const p = e.target.closest('[data-period]');
    if (p) { period = p.dataset.period; if (stats) drawStats(); return; }
    const m = e.target.closest('[data-measure]');
    if (m) { measure = m.dataset.measure; if (stats) drawStats(); }
  });
  el.histMore.addEventListener('click', () => loadJobs(true));
  document.addEventListener('visibilitychange', () => { if (!document.hidden) loadCurrent(); });   // catch up
  el.histRunOpen.addEventListener('click', toggleCurrent);
  let resizeTimer = 0;
  window.addEventListener('resize', () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      if (stats) drawPeriodChart();
      for (const [box, j] of shown) {
        if (box.isConnected) drawJobCharts(box, j); else shown.delete(box);
      }
    }, 150);
  });
  const linked = /^#job=([\w-]+)$/.exec(location.hash);   // /history#job=<id>: open with that job's details
  if (linked) openId = linked[1];
  loadJobs();
  loadStats();
}

export function historyOnState(s) {
  if (!root || !el.histRun) return;
  drawRunning(s);
  const n = s.history?.seq;
  if (n != null && seq >= 0 && n !== seq) {   // a job ended, or one was changed elsewhere
    seq = n;
    loadJobs();
    loadStats();
  }
}
