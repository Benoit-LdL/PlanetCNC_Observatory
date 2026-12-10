// What the Settings page's cards share (settings.js and the settings-*.js modules, one per card): the
// small helpers, where a message goes, loading and saving /api/settings, and the list of what draws each card.
import { log } from './log.js';
import { sentence, UNREACHABLE } from './msg.js';

export const $ = (id) => document.getElementById(id);
export const esc = (t) => String(t ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
export const fmtSize = (n) => n < 1024 ? n + ' B' : n < 1048576 ? (n / 1024).toFixed(0) + ' KB' : (n / 1048576).toFixed(1) + ' MB';
export const fmtDate = (t) => new Date(t * 1000).toLocaleString([], { dateStyle: 'short', timeStyle: 'short' });

// The same words in every interval list (Telegram, timelapse, MQTT): Every second, Every 5 s, Every minute, Every hour
export const fmtEvery = (s) => s === 1 ? 'Every second' : s < 60 ? `Every ${s} s` : s === 60 ? 'Every minute'
  : s === 3600 ? 'Every hour' : s % 3600 === 0 ? `Every ${s / 3600} hours` : s % 60 === 0 ? `Every ${s / 60} minutes` : `Every ${s} s`;

export const WRITE_HEADERS = { 'X-CNC-Control': '1', 'Content-Type': 'application/json' };

// ---------------------------------------------------------------- small helpers for the forms

/** The status line under a card's part (class set-hint, plus `extra` and a kind: ok, err...). `target`: an id or an element. */
export function setHint(target, text, kind = '', extra = '') {
  const el = typeof target === 'string' ? $(target) : target;
  el.textContent = text;
  el.className = 'set-hint' + (extra ? ' ' + extra : '') + (kind ? ' ' + kind : '');
}

/** The placeholder of a field that holds a secret (a token, a password): it says so when one is saved, since it is never sent back. */
export const secretPlaceholder = (isSet, fallback) => isSet ? 'saved – paste a new one to change it' : fallback;

/** True when the keyboard focus is not in this form: its fields can be redrawn (what is being typed is not overwritten). */
export const notTyping = (formId) => !$(formId).contains(document.activeElement);

/** POST JSON to the Pi: its answer, or {ok: false, message} when it can't be reached or doesn't answer JSON. */
export async function postJson(url, body = {}) {
  try {
    const r = await fetch(url, { method: 'POST', headers: WRITE_HEADERS, body: JSON.stringify(body) });
    return await r.json().catch(() => ({ ok: false, message: `HTTP ${r.status}` }));
  } catch {
    return { ok: false, message: UNREACHABLE };
  }
}

/** A limit the server sent with the settings (d.limits), or the one this page was written with. */
export const limit = (key, fallback) => lastSettings?.limits?.[key] ?? fallback;

/** A select's choices from the list the server sent (d.choices), when it sent one and it changed; else the
 *  options written in the HTML stay. `label` words each value. */
export function fillChoices(id, list, label) {
  const sel = $(id);
  if (!Array.isArray(list) || !list.length) return;
  const key = list.join(',');
  if (sel.dataset.choices === key) return;
  sel.dataset.choices = key;
  sel.innerHTML = list.map((v) => `<option value="${esc(v)}">${esc(label(v))}</option>`).join('');
}

// ---------------------------------------------------------------- where a message goes

// What an action did goes in its card, right below the control that was used (the last one clicked,
// changed or submitted), as on the other pages; an OK message goes away after a while, an error stays
// until the next action. Without such a control (the page can't reach the server) it goes at the bottom.
// The box moves about, so a screen reader is told through a fixed live region (#setLive) instead.
let anchor = null;
let msgTimer = 0;
let liveTimer = 0;
for (const type of ['pointerdown', 'change', 'keydown']) {
  document.addEventListener(type, (e) => {
    const card = e.target.closest?.('.set-card');
    if (card && !e.target.closest('.set-msg')) anchor = e.target;
  }, true);
}
document.addEventListener('submit', (e) => { anchor = e.submitter || e.target.querySelector('[type=submit]'); }, true);

/** The control the last action came from (a message goes below it). */
export const getAnchor = () => anchor;
/** Say where the next messages go, for a control that is drawn again (a list's own box, a closed dialog's opener). */
export const setAnchor = (el) => { anchor = el; };

function announce(text) {
  const live = $('setLive');
  if (!live) return;
  clearTimeout(liveTimer);
  live.textContent = '';
  // Emptied first, then set a moment later: the same text twice (Saved. Saved.) is still read out
  if (text) liveTimer = setTimeout(() => { live.textContent = text; }, 60);
}

export function setMessage(text, kind = '', at = anchor) {
  const box = $('setMsg');
  clearTimeout(msgTimer);
  box.textContent = sentence(text);
  box.className = 'set-msg' + (kind ? ' ' + kind : '');
  announce(box.textContent);
  const card = at?.closest?.('.set-card');
  if (card && text) {
    // Below the control's own block: its row, its buttons, its switch, its table
    const block = at.closest('.set-btns, .set-row, .set-check, .tg-events, .tg-chats, .shop-set') || at;
    if (block.nextElementSibling !== box) block.after(box);
  } else if (box.parentElement !== $('settings').parentElement) {
    $('settings').after(box);
  }
  if (kind === 'ok') msgTimer = setTimeout(() => { box.textContent = ''; announce(''); }, 6000);
}

// ---------------------------------------------------------------- redrawing a list

/** The control a list's redraw can give the keyboard focus back to (a CSS selector; '' when it has no stable address). */
function focusKey(el) {
  if (el.id) return '#' + CSS.escape(el.id);
  const { kind, field, f, job, act } = el.dataset;
  if (kind) return `input[data-kind="${CSS.escape(kind)}"][data-field="${CSS.escape(field)}"]`;
  const li = el.closest('li[data-i]');
  const own = f ? `[data-f="${f}"]` : job ? `[data-job="${job}"]` : act ? `[data-act="${act}"]`
    : el.matches('.shop-set-name') ? '.shop-set-name' : '';
  return li && own ? `li[data-i="${li.dataset.i}"] ${own}` : '';
}

/** Draw a list again (build() sets its innerHTML) without losing the keyboard focus: the control that had it gets
 *  it back, with what was typed in it and the caret. */
export function redraw(box, build) {
  const a = document.activeElement;
  const key = a && a !== box && box.contains(a) ? focusKey(a) : '';
  const typed = key && a.matches('input:not([type=checkbox])') ? { value: a.value, from: a.selectionStart, to: a.selectionEnd } : null;
  build();
  const el = key && box.querySelector(key);
  if (!el) return;
  if (typed) {
    el.value = typed.value;
    try { el.setSelectionRange(typed.from, typed.to); } catch { /* not a text field */ }
  }
  el.focus({ preventScroll: true });
}

// ---------------------------------------------------------------- loading and saving

let lastSettings = null;   // as the server last told them: what a failed save puts back on the page
let settingsRev = null;    // the server's count of saves (settings_rev) in them: another one means a change made elsewhere
let settingsBusy = 0;      // saves and loads under way
let listBusy = false;      // a camera or shop device list is being saved

const renderers = [];      // what draws each card from the settings, in the order the modules were loaded

/** A card's module says what draws it: fn(d), called with the settings each time they are shown. */
export function onRender(fn) { renderers.push(fn); }

/** Controls marked data-setting="key" (data-type="number" for a number; a checkbox is a yes/no) are filled from
 *  the settings and saved when changed (see bindSettings). A select's options are in place by then. */
function fillSettings(d) {
  for (const el of document.querySelectorAll('[data-setting]')) {
    const v = d[el.dataset.setting];
    if (v === undefined || v === null) continue;
    if (el.type === 'checkbox') el.checked = !!v;
    else el.value = String(v);
  }
}

export function renderSettings(d) {
  lastSettings = d;
  if (d.settings_rev !== undefined) settingsRev = d.settings_rev;
  for (const fn of renderers) fn(d);
  fillSettings(d);
}

/** Load and show the settings; returns them (null when the server can't be reached). */
export async function settingsLoad(quiet = false) {
  settingsBusy++;
  try {
    const d = await (await fetch('/api/settings', { cache: 'no-store' })).json();
    renderSettings(d);
    return d;
  } catch {
    if (!quiet) setMessage(UNREACHABLE, 'err', null);
    return null;
  } finally {
    settingsBusy--;
  }
}

/** Another browser saved something (the state's settings_rev moved on): show it here, unless a save or a load is under way. */
export function settingsOnRev(s) {
  if (settingsRev !== null && s?.settings_rev !== undefined && s.settings_rev !== settingsRev && !settingsBusy) settingsLoad(true);
}

/** Save changes; the server answers with the new settings. A failed save puts every control back to what is saved,
 *  except for the forms (revert false): what was typed in them stays to be corrected. */
export async function settingsSave(changes, revert = true) {
  const at = anchor;   // the control used now: the result goes below it even if another one is used meanwhile
  settingsBusy++;
  const res = await postJson('/api/settings', changes);
  settingsBusy--;
  if (res.ok) renderSettings(res);
  else if (revert && lastSettings) renderSettings(lastSettings);
  setMessage(res.ok ? res.message || 'Saved.' : `Could not save: ${res.message || 'failed'}`, res.ok ? 'ok' : 'err', at);
  // Only the names: the values can be a bot token, an HA token or an MQTT password, and the log is readable on the LAN.
  if (!res.ok) log.warn(`saving settings (${Object.keys(changes).join(', ')}) failed: ${res.message}`);
  return res;
}

/** Save a whole list (cameras, shop devices), one save at a time: a second one would start from the same list as the
 *  first and undo it. The page shows the saved list when the first one is done, so the change is made again from there. */
export async function listSave(changes) {
  if (listBusy) {
    setMessage('Still saving the last change: try again in a moment.');
    return { ok: false };
  }
  listBusy = true;
  try {
    return await settingsSave(changes);
  } finally {
    listBusy = false;
  }
}

/** One change listener for every simple control (data-setting): the value goes to the server under that key. */
export function bindSettings() {
  $('settings').addEventListener('change', (e) => {
    const el = e.target.closest?.('[data-setting]');
    if (!el) return;
    const value = el.type === 'checkbox' ? el.checked : el.dataset.type === 'number' ? Number(el.value) : el.value;
    settingsSave({ [el.dataset.setting]: value });
  });
}

// ---------------------------------------------------------------- parts folded behind their heading

const foldOpened = [];

/** fn() is called each time a folded part is opened. */
export function onFoldOpen(fn) { foldOpened.push(fn); }

// Parts of a card folded behind their heading (Telegram: Messages; Home Assistant: Shop devices, MQTT): closed when the page opens
export function initFolds() {
  for (const btn of document.querySelectorAll('.fold-btn')) {
    btn.addEventListener('click', () => {
      const open = btn.getAttribute('aria-expanded') !== 'true';
      btn.setAttribute('aria-expanded', String(open));
      $(btn.getAttribute('aria-controls')).hidden = !open;
      if (open) for (const fn of foldOpened) fn();
    });
  }
}
