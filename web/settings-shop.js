// Settings > Home Assistant > Shop devices: the switches, lights and fans that are switched from the top bar:
// the list (name, icon, order, what each does when a job runs), and adding one from Home Assistant's own list.
import { sentence, UNREACHABLE } from './msg.js';
import { SHOP_ICONS, shopIcon, guessIcon } from './shop.js';
import { $, esc, getAnchor, setAnchor, limit, listSave, onFoldOpen, onRender, redraw, setHint, setMessage } from './settings-core.js';
import { haOn, onHaConnected } from './settings-ha.js';
import { iconBtn, iconLabel, pickCloseIn, pickOpen, shopIconAdd, shopIconFetch } from './settings-icons.js';

// as saved: [{entity, name, icon, path, job_on, job_preset, job_off}] (path: the drawing of an mdi: icon;
// job_*: what it does when a job runs, see ShopDevices in observatory/shop.py)
let shopDevices = [];
let shopMax = 12;
let shopChoices = null;   // Home Assistant's switches, lights and fans: [{entity, name, state, icon, presets}]; null: not loaded
let shopChoicesError = '';
let shopChoicesAsked = false;
let shopChoicesAt = 0;    // when they were last asked for (ms); a focus on "Add a device" reloads them after 30 s
// "Turn off after the job": minutes after it ends (0: at once)
const JOB_OFF_MINUTES = [0, 1, 2, 5, 10, 15, 20, 30, 45, 60, 90, 120];
let shopDraft = null;     // the device being added: {entity, name, icon, haIcon}, shown before Add
const SHOP_DOMAIN_NAMES = { switch: 'Switches', light: 'Lights', fan: 'Fans', input_boolean: 'Helpers (on/off)' };

const shopChoice = (eid) => shopChoices?.find((c) => c.entity === eid);
const shopName = (eid) => shopChoice(eid)?.name || '';
/** What a device is called here: the name given, else the one Home Assistant gives it. */
const deviceName = (x) => x.name || shopName(x.entity) || x.entity;
const nameMax = () => limit('name', 40);

/** A device's job automation: on when a job starts (a fan in one of its presets), off when it ends or later. */
function jobHtml(x) {
  const presets = [...(shopChoice(x.entity)?.presets || [])];
  if (x.job_preset && !presets.includes(x.job_preset)) presets.push(x.job_preset);
  const on = x.job_on ? (x.job_preset ? 'preset:' + x.job_preset : 'on') : '';
  const offs = JOB_OFF_MINUTES.includes(x.job_off) || x.job_off == null ? JOB_OFF_MINUTES
    : [...JOB_OFF_MINUTES, x.job_off].sort((a, b) => a - b);
  const opt = (v, label, cur) => `<option value="${esc(v)}"${v === cur ? ' selected' : ''}>${esc(label)}</option>`;
  return '<span class="shop-job-lbl">When a job runs</span>'
    + `<select data-job="on" aria-label="When a job starts">${opt('', 'Nothing at the start', on)}${opt('on', 'Turn on', on)}`
    + presets.map((p) => opt('preset:' + p, `Turn on in ${p}`, on)).join('') + '</select>'
    + `<select data-job="off" aria-label="When the job ends">${opt('', 'Leave it ON after', x.job_off == null ? '' : String(x.job_off))}`
    + offs.map((m) => opt(String(m), m ? `Off ${m} min after` : 'Off at the end', x.job_off == null ? '' : String(x.job_off))).join('')
    + '</select>';
}

const upIcon = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 19V5M6 11l6-6 6 6"/></svg>';
const crossIcon = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>';

onRender((d) => {
  if (!d.shop_devices) return;
  shopChoicesFirst();
  shopMax = d.shop_max || shopMax;
  for (const x of d.shop_devices) shopIconAdd(x.icon, x.path);
  const list = $('shopSet');
  // Not while a name is being typed or an icon chosen: it would be lost
  if (JSON.stringify(d.shop_devices) !== JSON.stringify(shopDevices) || !list.contains(document.activeElement)) {
    pickCloseIn(list);
    shopDevices = d.shop_devices.map((x) => ({ ...x }));
    redraw(list, () => { list.innerHTML = shopDevices.map((x, i) => `<li data-i="${i}">${iconBtn(x.icon)}`
      + `<input class="shop-set-name" value="${esc(x.name)}" placeholder="${esc(shopName(x.entity) || x.entity)}" maxlength="${esc(nameMax())}" spellcheck="false" aria-label="Name on the dashboard">`
      + `<button class="icon-btn" type="button" data-act="up" title="Move up" aria-label="Move ${esc(deviceName(x))} up"${i ? '' : ' disabled'}>${upIcon}</button>`
      + `<button class="icon-btn" type="button" data-act="remove" title="Remove from the dashboard" aria-label="Remove ${esc(deviceName(x))} from the dashboard">${crossIcon}</button>`
      + `<code>${esc(x.entity)}</code>`
      + `<div class="shop-job">${jobHtml(x)}</div></li>`).join(''); });
  }
  renderShopAdd();
});

function renderShopAdd() {
  const sel = $('shopAdd');
  const taken = new Set(shopDevices.map((x) => x.entity));
  const free = (shopChoices || []).filter((c) => !taken.has(c.entity));
  const full = shopDevices.length >= shopMax;
  if (!sel.matches(':focus')) {
    const groups = {};
    for (const c of free) (groups[c.entity.split('.')[0]] ||= []).push(c);
    const keep = sel.value;
    sel.innerHTML = !haOn ? '<option value="">Set up the address and token first</option>'
      : shopChoices === null ? `<option value="">${shopChoicesError ? 'Home Assistant not reachable' : 'Loading…'}</option>`
      : !free.length ? '<option value="">No more switches, lights or fans</option>'
      : '<option value="">Choose a switch, light or fan…</option>' + Object.entries(groups)
        .sort(([a], [b]) => (SHOP_DOMAIN_NAMES[a] || a).localeCompare(SHOP_DOMAIN_NAMES[b] || b)).map(([dom, cs]) =>
        `<optgroup label="${esc(SHOP_DOMAIN_NAMES[dom] || dom)}">${cs.map((c) =>
          `<option value="${esc(c.entity)}">${esc(c.name || c.entity)} (${esc(c.state)})</option>`).join('')}</optgroup>`).join('');
    if ([...sel.options].some((o) => o.value === keep)) sel.value = keep;
  }
  sel.disabled = !haOn || !free.length || full;
  if (shopDraft && (sel.disabled || taken.has(shopDraft.entity))) shopDraftSet(null);
  const [text, kind] = !haOn ? ['Off: save the Home Assistant address and token first.', '']
    : shopChoicesError ? [sentence(`Can't list Home Assistant's devices: ${shopChoicesError}`), 'err']
    : full ? [`${shopMax} devices: the most there can be.`, '']
    : !shopDevices.length ? ['No devices yet: the dashboard shows none.', '']
    : [`${shopDevices.length} device${shopDevices.length === 1 ? '' : 's'} on the dashboard.`, 'ok'];
  setHint('shopStatus', text, kind);
}

/** Home Assistant's device list costs the Pi a download of all its states, so it is asked for once, when the
 *  Shop devices part is open (the names and the fans' presets for "Turn on in…" are only seen there). */
function shopChoicesFirst() {
  if (haOn && shopChoices === null && !shopChoicesAsked && !$('shopFold').hidden) {
    shopChoicesAsked = true;
    shopChoicesLoad();
  }
}
onFoldOpen(shopChoicesFirst);   // Home Assistant's device list is only fetched once the Shop devices part is opened
onHaConnected(() => shopChoicesLoad());

async function shopChoicesLoad() {
  if (!haOn) return;
  shopChoicesAt = Date.now();
  try {
    const r = await fetch('/api/shop/choices', { cache: 'no-store' });
    const res = await r.json().catch(() => ({ ok: false, message: `HTTP ${r.status}` }));
    shopChoices = res.ok ? res.entities : null;
    shopChoicesError = res.ok ? '' : res.message || 'failed';
  } catch {
    shopChoices = null;
    shopChoicesError = UNREACHABLE;
  }
  if (shopChoices === null) shopChoicesAt = 0;   // failed: the next focus tries again
  // The names Home Assistant gives them, as placeholders of the names given here
  for (const input of $('shopSet').querySelectorAll('.shop-set-name')) {
    const li = input.closest('li');
    const x = shopDevices[li.dataset.i];
    if (!x) continue;
    input.placeholder = shopName(x.entity) || x.entity;
    li.querySelector('[data-act="up"]')?.setAttribute('aria-label', `Move ${deviceName(x)} up`);
    li.querySelector('[data-act="remove"]')?.setAttribute('aria-label', `Remove ${deviceName(x)} from the dashboard`);
  }
  // ...and the fans' presets, for "Turn on in…"
  for (const job of $('shopSet').querySelectorAll('.shop-job')) {
    const x = shopDevices[job.closest('li').dataset.i];
    if (x && !job.contains(document.activeElement)) job.innerHTML = jobHtml(x);
  }
  renderShopAdd();
}

async function shopSave(devices, done) {
  if ($('shopSet').contains(getAnchor())) setAnchor($('shopSet'));   // the list is drawn again: the message goes below it
  const res = await listSave({ shop_devices: devices.map(({ entity, name, icon, job_on, job_preset, job_off }) =>
    ({ entity, name, icon, job_on, job_preset, job_off })) });
  if (res.ok && done) setMessage(done, 'ok');
  return res;
}

// ---- The device being added: its name and icon to check before Add. The icon it has in Home Assistant if it
// has one there (looked up first: shown once its drawing is here), else one guessed from its name.

/** What picking an icon for a device gives the keyboard focus back to when its button is gone (the list was drawn again). */
const pickBack = () => $('shopNew').querySelector('[data-act="icon"]');

function shopDraftSet(draft) {
  shopDraft = draft;
  const box = $('shopNew');
  pickCloseIn(box);
  box.hidden = !draft;
  if (!draft) { box.innerHTML = ''; return; }
  box.innerHTML = `<li>${iconBtn(draft.icon)}`
    + `<input class="shop-set-name" value="${esc(draft.name)}" placeholder="${esc(draft.entity)}" maxlength="${esc(nameMax())}" spellcheck="false" aria-label="Name on the dashboard">`
    + `<button class="vbtn" type="button" data-act="add">Add</button>`
    + `<button class="icon-btn" type="button" data-act="cancel" title="Don't add it" aria-label="Don't add ${esc(draft.name || shopName(draft.entity) || draft.entity)}">${crossIcon}</button>`
    + `<code>${esc(draft.entity)}</code></li>`;
}
function shopDraftIcon(icon) {
  shopDraft.icon = icon;
  $('shopNew').querySelector('[data-act="icon"]').outerHTML = iconBtn(icon);
}

$('shopAdd').addEventListener('focus', () => { if (Date.now() - shopChoicesAt > 30000) shopChoicesLoad(); });
$('shopAdd').addEventListener('change', async () => {
  const eid = $('shopAdd').value;
  if (!eid) { shopDraftSet(null); return; }
  const c = shopChoice(eid), name = c?.name || '';
  const haIcon = c?.icon || '';
  shopDraftSet({ entity: eid, name, icon: haIcon && SHOP_ICONS[haIcon] ? haIcon : guessIcon(eid, name), haIcon });
  $('shopNew').querySelector('.shop-set-name').focus();
  if (haIcon && !SHOP_ICONS[haIcon]) {
    const res = await shopIconFetch(haIcon);
    if (res.ok && shopDraft?.entity === eid) shopDraftIcon(haIcon);
  }
});
async function shopDraftAdd() {
  const d = shopDraft;
  if (!d) return;
  d.name = $('shopNew').querySelector('.shop-set-name').value.trim();
  const res = await shopSave([...shopDevices, { entity: d.entity, name: d.name, icon: d.icon }],
    `${d.name || shopName(d.entity) || d.entity} added to the dashboard.`);
  if (res.ok) {
    $('shopAdd').value = '';
    shopDraftSet(null);
  }
}
$('shopNew').addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-act]');
  if (!btn || !shopDraft) return;
  if (btn.dataset.act === 'add') shopDraftAdd();
  else if (btn.dataset.act === 'cancel') { $('shopAdd').value = ''; shopDraftSet(null); }
  else if (btn.dataset.act === 'icon') pickOpen(btn, shopDraft.icon, shopDraft.haIcon, shopDraftIcon, pickBack);
});
$('shopNew').addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && e.target.matches('.shop-set-name')) shopDraftAdd();
});

// ---- The devices on the dashboard: name, icon, order, remove

$('shopSet').addEventListener('change', (e) => {
  const li = e.target.closest('li[data-i]');
  if (!li) return;
  const devices = shopDevices.map((x) => ({ ...x }));
  const x = devices[li.dataset.i];
  if (e.target.matches('.shop-set-name')) {
    x.name = e.target.value.trim();
    shopSave(devices);
  } else if (e.target.dataset.job) {
    const v = e.target.value, name = deviceName(x);
    if (e.target.dataset.job === 'on') {
      x.job_on = !!v;
      x.job_preset = v.startsWith('preset:') ? v.slice(7) : '';
    } else {
      x.job_off = v === '' ? null : Number(v);
    }
    const start = x.job_on ? `turned on${x.job_preset ? ' in ' + x.job_preset : ''} when a job starts` : '';
    const end = x.job_off == null ? '' : x.job_off ? `turned off ${x.job_off} min after it ends` : 'turned off when it ends';
    shopSave(devices, `${name}: ${[start, end].filter(Boolean).join(', ') || 'nothing done for the jobs'}.`);
  }
});
$('shopSet').addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && e.target.matches('.shop-set-name')) e.target.blur();   // saves it (change)
});
$('shopSet').addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-act]');
  if (!btn || !btn.closest('li[data-i]')) return;
  const i = Number(btn.closest('li').dataset.i);
  const devices = shopDevices.map((x) => ({ ...x }));
  if (btn.dataset.act === 'icon') {
    pickOpen(btn, devices[i].icon, shopChoice(devices[i].entity)?.icon || '', (icon) => {
      if (icon === devices[i].icon) return;
      devices[i].icon = icon;
      btn.innerHTML = shopIcon(icon);
      shopSave(devices, `Icon of ${deviceName(devices[i])}: ${iconLabel(icon)}.`);
    }, pickBack);
  } else if (btn.dataset.act === 'up' && i > 0) {
    [devices[i - 1], devices[i]] = [devices[i], devices[i - 1]];
    shopSave(devices);
  } else if (btn.dataset.act === 'remove') {
    const [gone] = devices.splice(i, 1);
    shopSave(devices, `${deviceName(gone)} removed from the dashboard.`);
  }
});
