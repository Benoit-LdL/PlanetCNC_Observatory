// The maintenance reminders, on the History page (observatory/maintenance.py): each task with how far it
// is to being due, "Mark done", adding / editing / deleting tasks, the counters (spindle hours, jobs...)
// and the cutting hours per tool. Everything is drawn inside the page's #maintCard.
import { ask, askText, form, tell } from './dialog.js';
import { initHelp } from './help.js';

const writeHeaders = { 'X-CNC-Control': '1', 'Content-Type': 'application/json' };
const esc = (t) => String(t ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
const svg = (paths) => `<svg viewBox="0 0 24 24" aria-hidden="true">${paths}</svg>`;
const IC = {
  wrench: '<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.8-3.8a6 6 0 0 1-7.9 7.9l-6.9 6.9a2.1 2.1 0 0 1-3-3l6.9-6.9a6 6 0 0 1 7.9-7.9z"/>',
  add: '<path d="M12 5v14M5 12h14"/>',
  edit: '<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="m13.5 6.5 4 4"/>',
  check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
  close: '<path d="M6 6l12 12M18 6 6 18"/>',
  del: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>',
};
const REFRESH = 60000;   // ms: the counters move during jobs

let card = null;
let body = null;
let sub = null;
let data = null;                 // the last GET /api/maintenance
let lastSummary = '';            // due/soon from the state, to refresh when it changes
let timer = null;
let lastText = '';               // the last response, to redraw only when it changed
const openLogs = new Set();      // tasks whose done-log is unfolded (kept across refreshes)

// ---------------------------------------------------------------- formatting

const fmtNum = (v, unit) => {
  if (unit === 'jobs' || unit === 'days') return String(Math.floor(v + 1e-9));
  if (v >= 100) return String(Math.round(v));
  if (v < 1) return String(Number(v.toPrecision(2)));
  return v.toFixed(1).replace(/\.0$/, '');
};
const unitText = (unit, v) => (unit === 'h' ? 'h' : unit === 'jobs' ? (v === 1 ? 'job' : 'jobs') : (v === 1 ? 'day' : 'days'));
const amount = (v, unit) => `${fmtNum(v, unit)} ${unitText(unit, Number(fmtNum(v, unit)))}`;
const fmtDate = (t) => (t ? new Date(t * 1000).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' }) : '–');
const kindLabel = (task) => {
  if (task.counts === 'tool') return `cutting hours on T${task.tool}${task.tool_name ? ' ' + task.tool_name : ''}`;
  return { spindle: 'spindle hours', job: 'job hours', running: 'running hours' }[task.counts] || '';
};

// ---------------------------------------------------------------- server

async function load() {
  if (document.hidden) { clearTimeout(timer); timer = setTimeout(load, REFRESH); return; }
  try {
    const r = await fetch('/api/maintenance', { cache: 'no-store' });
    if (!r.ok) throw new Error(r.status);
    const text = await r.text();
    data = JSON.parse(text);
    if (text !== lastText) { lastText = text; render(); }   // an identical answer keeps the card (and its focus) as is
  } catch {
    if (!data) body.innerHTML = '<p class="set-hint">Maintenance is not available right now.</p>';
  }
  clearTimeout(timer);
  timer = setTimeout(load, REFRESH);
}

// A hidden tab does not poll; it reloads when shown again
document.addEventListener('visibilitychange', () => { if (!document.hidden && card) load(); });

/** POST a change; on success reload, else say why. Returns true when it worked. */
async function send(path, obj) {
  let reply = {};
  try {
    const r = await fetch(path, { method: 'POST', headers: writeHeaders, body: JSON.stringify(obj) });
    reply = await r.json().catch(() => ({}));
    if (!r.ok || reply.ok === false) throw new Error(reply.error || reply.message || `error ${r.status}`);
  } catch (e) {
    await tell({ title: 'Not saved', text: String(e.message || e), danger: true });
    return false;
  }
  await load();
  return true;
}

// ---------------------------------------------------------------- drawing

function render() {
  const tasks = data.tasks || [];
  sub.textContent = data.due ? `${data.due} due${data.soon ? ` · ${data.soon} soon` : ''}`
    : data.soon ? `${data.soon} soon` : tasks.length ? 'All good' : '';
  card.dataset.due = data.due ? '1' : '';

  const list = tasks.length ? tasks.map(taskHtml).join('')
    : '<p class="set-hint maint-empty">No tasks. Add one with +.</p>';
  const c = data.counters || {};
  const counters = [
    ['spindle', 'Spindle hours', c.spindle, 'h'],
    ['job', 'Job hours', c.job, 'h'],
    ['running', 'Running hours', c.running, 'h'],
    ['jobs', 'Jobs', c.jobs, 'jobs'],
  ].map(([id, label, v, unit]) => `
    <div class="maint-count">
      <span>${label}</span>
      <b>${esc(fmtNum(v || 0, unit))}</b>
      <button type="button" class="icon-btn maint-mini" data-act="counter" data-counter="${id}"
              title="Set ${label.toLowerCase()}" aria-label="Set ${label.toLowerCase()}">${svg(IC.edit)}</button>
    </div>`).join('');
  const tools = (data.tools || []).map((t) => `
    <div class="maint-tool">
      <b class="maint-tnum">T${t.tool}</b>
      <span class="maint-tname">${esc(t.name || '')}</span>
      <span class="maint-thours">${esc(fmtNum(t.hours, 'h'))} h</span>
      <span class="maint-tdate" title="Last used">${fmtDate(t.t)}</span>
      <button type="button" class="icon-btn maint-mini" data-act="tool-set" data-tool="${t.tool}"
              title="Set the hours of T${t.tool}" aria-label="Set the hours of T${t.tool}">${svg(IC.edit)}</button>
      <button type="button" class="icon-btn maint-mini" data-act="tool-remove" data-tool="${t.tool}"
              title="Remove T${t.tool} from the list" aria-label="Remove T${t.tool} from the list">${svg(IC.close)}</button>
    </div>`).join('');

  body.innerHTML = `
    <div class="maint-tasks">${list}</div>
    <h3 class="maint-sub" id="maintCountTitle">Counters</h3>
    <div class="maint-counts">${counters}</div>
    <p class="set-hint">Counting since ${fmtDate(c.since)}${data.in_job ? ' · a job is running' : ''}</p>
    <h3 class="maint-sub" id="maintToolTitle">Cutting hours per tool</h3>
    ${tools ? `<div class="maint-tools">${tools}</div>`
      : '<p class="set-hint">None yet: tools appear here once they have cut (the spindle on, in a program).</p>'}`;
}

function taskHtml(t) {
  const pct = Math.min(100, Math.max(0, t.progress * 100));
  const chip = t.status === 'due' ? '<span class="maint-chip">Due</span>' : t.status === 'soon' ? '<span class="maint-chip">Soon</span>' : '';
  const left = t.left > 0 ? `${amount(t.left, t.unit)} left` : `${amount(-t.left, t.unit)} over`;
  const last = t.last || {};
  const lastText = last.start
    ? `Not marked done yet: counting since ${fmtDate(last.t)}`
    : `Last done ${fmtDate(last.t)}${last.note ? ` – ${esc(last.note)}` : ''}`;
  const log = (t.log || []).map((d) => {
    const after = d.after != null ? ` after ${esc(amount(d.after, t.unit))}` : '';
    return `<li><b>${fmtDate(d.t)}</b>${after}${d.note ? ` – ${esc(d.note)}` : ''}</li>`;
  }).join('');
  const doneClass = t.status === 'due' ? 'primary' : t.status === 'soon' ? 'tonal' : '';
  return `
    <div class="maint-task" data-status="${t.status}" data-id="${esc(t.id)}">
      <div class="maint-top">
        <b class="maint-name">${esc(t.name)}</b>${chip}
        <span class="maint-gap"></span>
        <button type="button" class="vbtn ${doneClass} maint-done" data-act="done" title="Mark done"
                aria-label="Mark done: ${esc(t.name)}">${svg(IC.check)}<span>Mark done</span></button>
        <button type="button" class="icon-btn" data-act="edit" title="Edit" aria-label="Edit ${esc(t.name)}">${svg(IC.edit)}</button>
      </div>
      <div class="maint-bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(pct)}"
           aria-label="${esc(t.name)}"><span style="width:${pct.toFixed(1)}%"></span></div>
      <div class="maint-meta">
        <span><b>${esc(amount(t.since, t.unit))}</b> of every ${esc(amount(t.interval, t.unit))}${kindLabel(t) ? ' · ' + esc(kindLabel(t)) : ''}</span>
        <span class="maint-left">${esc(left)}</span>
      </div>
      <p class="maint-last">${lastText}</p>
      ${t.notes ? `<p class="maint-notes">${esc(t.notes)}</p>` : ''}
      ${log ? `<details class="maint-log" ${openLogs.has(t.id) ? 'open' : ''}>
        <summary>Done ${t.log.length} time${t.log.length === 1 ? '' : 's'}</summary><ul>${log}</ul></details>` : ''}
    </div>`;
}

// ---------------------------------------------------------------- actions

async function markDone(task) {
  const note = await askText({
    title: `Mark done: ${task.name}`,
    text: 'Counting starts again from now. A note, if you like (what you used, what you found):',
    label: 'Note (optional)', value: '', ok: 'Mark done',
  });
  if (note === null) return;
  await send('/api/maintenance/done', { id: task.id, note });
}

async function setCounter(which, label, value) {
  const v = await askText({
    title: `Set ${label.toLowerCase()}`,
    text: 'For example what the machine had before this app was installed. Tasks that count it keep what they have counted since they were last done.',
    label, value: String(value ?? 0), ok: 'Set', inputmode: 'decimal',
  });
  if (v === null) return;
  const n = Number(v.replace(',', '.'));
  if (!v || !Number.isFinite(n) || n < 0) { await tell({ title: 'Not a number', text: `"${v}" is not 0 or more.`, danger: true }); return; }
  await send('/api/maintenance/counter', { counter: which, value: n });
}

async function setTool(tool) {
  const t = (data.tools || []).find((x) => x.tool === tool) || { hours: 0 };
  const v = await askText({
    title: `Hours on T${tool}`,
    text: 'The cutting hours of this tool number: 0 when you put a new bit in it.',
    label: 'Hours', value: fmtNum(t.hours, 'h'), ok: 'Set', inputmode: 'decimal',
  });
  if (v === null) return;
  const n = Number(v.replace(',', '.'));
  if (!v || !Number.isFinite(n) || n < 0) { await tell({ title: 'Not a number', text: `"${v}" is not 0 or more.`, danger: true }); return; }
  await send('/api/maintenance/counter', { counter: 'tool', tool, value: n });
}

async function removeTool(tool) {
  if (!await ask({ title: `Remove T${tool}?`, text: 'Its hours are forgotten. It comes back when it cuts again.', ok: 'Remove', danger: true })) return;
  await send('/api/maintenance/counter', { counter: 'tool', tool, remove: true });
}

// The add / edit dialog: dialog.js form() holds the frame (header, buttons, Enter, Esc), the fields are here
function editTask(task = null) {
  const kinds = data.kinds || [];
  const wrap = document.createElement('div');
  wrap.className = 'maint-fields';
  wrap.innerHTML = `
    <div class="set-row ask-field"><label for="mtName">Task</label>
      <input id="mtName" maxlength="80" autocomplete="off" required></div>
    <div class="set-row ask-field"><label for="mtCounts">Counts</label>
      <select id="mtCounts">${kinds.map((k) => `<option value="${esc(k.id)}">${esc(k.label)}</option>`).join('')}</select></div>
    <div class="set-row ask-field" id="mtToolRow"><label for="mtTool">Tool number</label>
      <input id="mtTool" type="number" min="1" step="1" inputmode="numeric"></div>
    <div class="maint-pair">
      <div class="set-row ask-field"><label for="mtEvery" id="mtEveryLabel">Every</label>
        <input id="mtEvery" type="number" min="0" step="any" inputmode="decimal" required></div>
      <div class="set-row ask-field"><label for="mtWarn">Warn before (%)</label>
        <input id="mtWarn" type="number" min="0" max="90" step="1" inputmode="numeric"></div>
    </div>
    <div class="set-row ask-field"><label for="mtNotes">Notes</label>
      <textarea id="mtNotes" rows="3" maxlength="1000"></textarea></div>
    <p class="set-hint">"Soon" when that share of the interval is left; "due" when the interval is reached:
      a Telegram message then (if Maintenance due is on in Settings), again once a day while due, never during a job.</p>
    <p class="set-hint err" id="mtErr" aria-live="polite"></p>`;
  const $ = (id) => wrap.querySelector('#' + id);
  $('mtName').value = task?.name || '';
  $('mtCounts').value = task?.counts || 'spindle';
  $('mtTool').value = task?.tool || '';
  $('mtEvery').value = task ? String(task.interval) : '';
  $('mtWarn').value = task?.warn ?? 10;
  $('mtNotes').value = task?.notes || '';
  const sync = () => {
    const k = $('mtCounts').value;
    $('mtToolRow').hidden = k !== 'tool';
    $('mtEveryLabel').textContent = `Every (${{ jobs: 'jobs', days: 'days' }[k] || 'hours'})`;
  };
  $('mtCounts').addEventListener('change', sync);
  sync();

  const save = async () => {
    const obj = {
      id: task?.id, name: $('mtName').value.trim(), counts: $('mtCounts').value,
      tool: Number($('mtTool').value) || null, interval: Number(String($('mtEvery').value).replace(',', '.')),
      warn: Number($('mtWarn').value || 0), notes: $('mtNotes').value,
    };
    const bad = (msg, field) => { $('mtErr').textContent = msg; $(field).focus(); return false; };
    if (!obj.name) return bad('A name, please.', 'mtName');
    if (!(obj.interval > 0)) return bad('The interval must be more than 0.', 'mtEvery');
    if (obj.counts === 'tool' && !(obj.tool >= 1)) return bad('Which tool number?', 'mtTool');
    const counterChanged = task && (task.counts !== obj.counts || (obj.counts === 'tool' && task.tool !== obj.tool));
    if (counterChanged && !await ask({
      title: 'Count something else?', ok: 'Change',
      text: 'What was counted since it was last done is for the old counter: the task starts counting again from now.',
    })) return false;
    return send('/api/maintenance/task', obj);
  };

  const extra = [];
  if (task) {
    const del = document.createElement('button');
    del.type = 'button';
    del.className = 'vbtn text maint-del';
    del.innerHTML = `${svg(IC.del)}Delete`;
    del.addEventListener('click', async () => {
      if (!await ask({ title: `Delete "${task.name}"?`, text: 'The task and its done-log are deleted.', ok: 'Delete', danger: true })) return;
      if (await send('/api/maintenance/delete', { id: task.id })) del.closest('dialog').close();
    });
    extra.push(del);
  }
  form({
    title: task ? 'Edit the task' : 'New maintenance task', icon: task ? 'edit' : 'wrench',
    content: wrap, ok: task ? 'Save' : 'Add', onOk: save, extra, focus: $('mtName'),
    className: 'maint-dlg', bodyClass: 'maint-form',
  });
}

function onClick(e) {
  const btn = e.target.closest('button[data-act]');
  if (!btn || !data) return;
  const act = btn.dataset.act;
  const task = (data.tasks || []).find((t) => t.id === btn.closest('.maint-task')?.dataset.id);
  if (act === 'add') editTask();
  else if (act === 'edit' && task) editTask(task);
  else if (act === 'done' && task) markDone(task);
  else if (act === 'counter') {
    const id = btn.dataset.counter;
    const label = { spindle: 'Spindle hours', job: 'Job hours', running: 'Running hours', jobs: 'Jobs' }[id];
    setCounter(id, label, data.counters?.[id]);
  } else if (act === 'tool-set') setTool(Number(btn.dataset.tool));
  else if (act === 'tool-remove') removeTool(Number(btn.dataset.tool));
}

// ---------------------------------------------------------------- the page's calls

export function initMaintenance(el) {
  card = el;
  if (!card) return;
  card.classList.add('maint-card');
  card.innerHTML = `
    <header class="card-h">
      ${svg(IC.wrench)}
      <h2 id="maintTitle">Maintenance</h2>
      <span class="card-sub" id="maintSub"></span>
      <button type="button" class="icon-btn primary-ic" data-act="add" title="Add a task" aria-label="Add a task">${svg(IC.add)}</button>
    </header>
    <div class="maint-body" id="maintBody"><p class="set-hint">Loading…</p></div>
    <p class="set-help" data-help-for="maintTitle">Reminders for the machine's care. The app counts what the machine
      does: running hours, hours in a job, spindle hours (whenever the spindle turns, also when switched on by hand in TNG), jobs, and the
      spindle hours of each tool number. Each task counts one of them (or days) from when it was last marked done.</p>
    <p class="set-help" data-help-for="maintTitle">The bar turns amber when the task is soon due and red when it is due.
      A task that becomes due is sent to Telegram (Settings &gt; Telegram: Maintenance due) and written to the
      Console; again once a day while it is due, but never during a job: after it.</p>
    <p class="set-help" data-help-for="maintTitle">Set a counter by hand (the pencil) to start from what the machine had
      before the app, e.g. the spindle's hours; tasks keep what they had counted. A tool's hours go back to 0 when you
      put a new bit in it.</p>`;
  body = card.querySelector('#maintBody');
  sub = card.querySelector('#maintSub');
  card.addEventListener('click', onClick);
  // Keep which done-logs are unfolded across refreshes
  card.addEventListener('toggle', (e) => {
    const id = e.target.closest?.('.maint-task')?.dataset.id;
    if (id && e.target.matches('details')) (e.target.open ? openLogs.add(id) : openLogs.delete(id));
  }, true);
  initHelp(card);
  load();
}

export function maintenanceOnState(s) {
  if (!card || !s || !s.maintenance) return;
  const now = `${s.maintenance.due || 0}/${s.maintenance.soon || 0}`;
  if (lastSummary && now !== lastSummary) load();   // a task became due or soon, or was done elsewhere
  lastSummary = now;
}
