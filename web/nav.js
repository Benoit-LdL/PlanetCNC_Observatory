// The top bar's and the menu's live parts, the same on every page. The menu itself is drawn by
// topbar-boot.js while the page loads; this keeps the update dot, the machine name, the Raspberry
// Pi's health rings, the air quality, the viewers, the shop devices and the maintenance dot current
// (navOnState hands each its part of the state: gauges.js, viewers.js, shop-bar.js draw them), keeps this
// browser's viewer id (myViewerId), runs the state loop for the pages (followState), and remembers what is
// shown (sessionStorage) so the next page starts with the same picture.
import { piGauges, airGauges } from './gauges.js';
import { shopDevices } from './shop-bar.js';
import { showViewers } from './viewers.js';

const nav = document.getElementById('pagenav');
const GB = 1024 ** 3;

// The widgets' places: what is in them is kept as HTML for the next page, which pastes it before its first
// picture (topbar-boot.js; v: the version of this list, bump it when it changes)
const SNAPSHOT = ['.topbar .shop-bar', '.topbar .shop-btn', '.topbar .air-btn', '.topbar .viewers',
  '#pagenav .air-gauges', '#pagenav .pi-gauges'];
function snapshot() {
  const html = {};
  for (const sel of SNAPSHOT) {
    const el = document.querySelector(sel);
    if (el) html[sel] = el.outerHTML;
  }
  return { v: 1, html };
}

/** Remember part of the top bar for the next page (see topbar-boot.js). This is called many times per state
 *  message, so the patches are collected and written to sessionStorage once a second, and when the page is left. */
let pendingTopbar = null, topbarTimer = 0;
function flushTopbar(leaving) {
  clearTimeout(topbarTimer);
  topbarTimer = 0;
  if (!pendingTopbar && leaving !== true) return;
  const patch = pendingTopbar || {};
  pendingTopbar = null;
  if (nav) patch.snap = snapshot();
  try {
    const c = JSON.parse(sessionStorage.getItem('obs.topbar') || '{}');
    sessionStorage.setItem('obs.topbar', JSON.stringify(Object.assign(c, patch)));
  } catch { /* no storage: the next page just starts plain */ }
}
export function saveTopbar(patch) {
  pendingTopbar = Object.assign(pendingTopbar || {}, patch);
  if (!topbarTimer) topbarTimer = setTimeout(flushTopbar, 1000);
}
addEventListener('pagehide', () => flushTopbar(true));
document.addEventListener('visibilitychange', () => { if (document.hidden) flushTopbar(true); });

/** For counting the browsers that have the app open (observatory/viewers.py): this browser's id (kept in
 *  localStorage, so its tabs count once) and the page, as a query string for /api/state and /api/events. */
let viewerId = null;
export function myViewerId() {
  if (!viewerId) {
    try { viewerId = localStorage.getItem('obs.viewerId') || localStorage.getItem('viewerId'); } catch { /* no storage: one id for this page */ }
    if (!viewerId) {
      viewerId = Math.random().toString(36).slice(2, 12) + Date.now().toString(36);
      try { localStorage.setItem('obs.viewerId', viewerId); } catch { /* not remembered */ }
    }
  }
  return viewerId;
}
export function viewerQuery(page = nav?.dataset.page || '') {
  return `v=${encodeURIComponent(myViewerId())}&p=${encodeURIComponent(page)}`;
}

/** The Pi's health (state.system) as rings: CPU, memory, temperature, disk, each with the level
 *  it warns at (amber) and at which it is bad (red), and the power flags from the Pi's firmware. */
function piHealth(sys) {
  if (!sys) return null;
  // detail: what the ring shows, in full ("Memory 1.2 of 3.8 GB"), for its popup (gauge-info.js)
  const ring = (key, label, frac, value, unit, tip, warnAt, errAt, warnWord, errWord) => {
    if (frac == null || Number.isNaN(frac)) return null;
    const level = frac >= errAt ? 'err' : frac >= warnAt ? 'warn' : '';
    return { key, label, frac, value, unit, level, detail: tip,
             tip: tip + (level ? ` – ${level === 'err' ? errWord : warnWord}` : '') };
  };
  const gb = (used, total) => `${(used / GB).toFixed(1)} of ${(total / GB).toFixed(1)} GB`;
  const gauges = [
    sys.cpu == null ? null
      : ring('cpu', 'CPU', sys.cpu / 100, Math.round(sys.cpu), '%', `CPU ${Math.round(sys.cpu)} %`, 0.8, 0.95, 'busy', 'busy'),
    !sys.mem_total ? null
      : ring('mem', 'RAM', sys.mem_used / sys.mem_total, Math.round(100 * sys.mem_used / sys.mem_total), '%',
        `Memory ${gb(sys.mem_used, sys.mem_total)}`, 0.85, 0.95, 'high', 'full'),
    // The ring spans 20–90 °C; the Pi slows itself down from about 80 °C.
    sys.temp == null ? null
      : ring('temp', 'Temp', (sys.temp - 20) / 70, Math.round(sys.temp), '°', `Temperature ${Math.round(sys.temp)} °C`,
        (70 - 20) / 70, (80 - 20) / 70, 'warm', 'hot'),
    !sys.disk_total ? null
      : ring('disk', 'Disk', sys.disk_used / sys.disk_total, Math.round(100 * sys.disk_used / sys.disk_total), '%',
        `Disk ${gb(sys.disk_used, sys.disk_total)}`, 0.85, 0.95, 'high', 'full'),
  ].filter(Boolean);
  // The power flags (vcgencmd get_throttled) are decoded by the server: sys.power = {level, text}, null when unknown
  let up = '';
  if (sys.uptime != null) {
    const d = Math.floor(sys.uptime / 86400), h = Math.floor((sys.uptime % 86400) / 3600), m = Math.floor((sys.uptime % 3600) / 60);
    up = 'Up ' + (d ? `${d} d ${h} h` : h ? `${h} h ${m} min` : `${m} min`);
  }
  return { gauges, power: sys.power || null, up, throttled: sys.throttled };
}

/** The Pi rings everywhere they are, and the dashboard's Pi card (shown on a phone only). */
function renderPi(pi) {
  piGauges(pi);
  const card = document.getElementById('sys');
  if (card) {
    card.hidden = !pi;
    if (pi) {
      document.getElementById('sysUptime').textContent = pi.up;
      const power = document.getElementById('sysPower');
      power.hidden = !pi.power;
      if (pi.power) {
        power.dataset.level = pi.power.level;
        power.textContent = pi.power.text;   // a tap: the Pi's summary popup (gauge-info.js)
      }
    }
  }
}

// Air quality (a SEN55 read from Home Assistant, state.air). Each ring: the sensor, its full scale,
// amber from, red from. Dust in µg/m³: amber from the WHO 2021 24-hour guideline (PM2.5 15, PM10 45),
// red from 50 and 100, far above it. VOC and NOx are Sensirion indexes from 1 to 500: VOC 100 is the
// room's usual air, NOx 1 is clean air; both rise with pollution. PM1 and PM4 have no WHO guideline and
// are part of PM2.5 and PM10 (which turn amber and red for them), so they stay uncoloured. In pairs, as
// the short window's menu lays them out two per row: PM1 PM2.5, PM4 PM10, VOC NOx.
// The amber and red edges come from the server (air.limits); these are for an older server.
const AIR_RINGS = [
  ['pm1', 'PM1', 100],
  ['pm25', 'PM2.5', 100, 15, 50],
  ['pm4', 'PM4', 150],
  ['pm10', 'PM10', 150, 45, 100],
  ['voc', 'VOC', 500, 150, 250],
  ['nox', 'NOx', 500, 20, 150],
];
const AIR_TIPS = { pm1: 'Ultrafine dust', pm25: 'Fine dust', pm4: 'Dust up to 4 µm', pm10: 'Dust',
  voc: 'VOC index (solvents, glue, finishes, burning wood; 100 = usual)', nox: 'NOx index (combustion gases; 1 = clean)' };

const fmtAir = (key, v) => v == null ? '–' : key.startsWith('pm') && v < 10 ? v.toFixed(1) : String(Math.round(v));

const AIR_NAMES = { pm1: 'PM1', pm25: 'PM2.5', pm4: 'PM4', pm10: 'PM10', voc: 'VOC', nox: 'NOx', temp: 'Temperature', hum: 'Humidity' };
const fmtFor = (sec) => sec < 90 ? `${Math.round(sec)} s` : sec < 5400 ? `${Math.round(sec / 60)} min` : `${Math.round(sec / 3600)} h`;

/** The air quality (state.air) as rings, a status and the temperature and humidity; null when not set up.
 *  down: {head, text} while nothing is measured (Home Assistant unreachable, the sensor offline, or the data
 *  old), for the alert box that says the air isn't being watched (gauges.js). */
function airHealth(air) {
  if (!air) return null;
  const vals = air.values || {};
  let worst = 0;
  const gauges = AIR_RINGS.filter(([key]) => vals[key]).map(([key, label, full, warnAt0, errAt0]) => {
    const [warnAt, errAt] = air.limits?.[key] || [warnAt0, errAt0];
    const v = vals[key].v;
    const lvl = v == null || warnAt == null ? 0 : v >= errAt ? 2 : v >= warnAt ? 1 : 0;
    worst = Math.max(worst, lvl);
    const unit = key.startsWith('pm') ? ' µg/m³' : '';
    let tip = `${label} ${fmtAir(key, v)}${v == null ? ' (no value)' : unit} – ${AIR_TIPS[key]}`;
    if (lvl) tip += lvl === 2 ? ' – bad' : ' – high';
    // v, warnAt and errAt: for the popup that explains the value (gauge-info.js)
    return { key, label, frac: v == null ? 0 : v / full, value: fmtAir(key, v), unit: '', level: ['', 'warn', 'err'][lvl], tip,
             v, warnAt, errAt };
  });
  const t = vals.temp?.v, h = vals.hum?.v;
  // Readings Home Assistant has as "unavailable" or "unknown": all of them when the sensor is offline
  const keys = Object.keys(vals);
  const missing = keys.filter((k) => vals[k].v == null).map((k) => AIR_NAMES[k] || k);
  const offline = keys.length > 0 && missing.length === keys.length;
  const since = air.down_for != null ? ` for ${fmtFor(air.down_for)}` : '';
  const status = air.error ? { level: 'err', text: 'No data: ' + air.error }
    : air.age == null ? { level: 'off', text: 'Waiting for Home Assistant' }
    : air.stale ? { level: 'err', text: `Old data: last reading ${fmtFor(air.age)} ago` }
    : offline ? { level: 'err', text: `Sensor offline${since}: Home Assistant has no readings from it` }
    : missing.length ? { level: worst === 2 ? 'err' : 'warn',
                         text: `${['Partly offline', 'Raised', 'High'][worst]}: no ${missing.join(', ')}` }
    : { level: ['', 'warn', 'err'][worst], text: ['Good', 'Raised', 'High'][worst] };   // as the popups' ranges
  const down = air.error ? { head: 'Air quality: no connection', text: `Home Assistant can't be reached${since} (${air.error}).` }
    : air.age != null && air.stale ? { head: 'Air quality: old data', text: `The last reading is ${fmtFor(air.age)} old.` }
    : offline ? { head: 'Air sensor offline', text: `Home Assistant has had no readings from it${since}. Check its power and Wi-Fi.` }
    : null;
  // When the sensor last reported, on this device's clock (the server sends how long ago): its age stays
  // right in the top bar kept between pages (gauges.js shows it)
  const at = air.reading_age != null ? Date.now() - air.reading_age * 1000 : null;
  return { gauges, status, down, at,
           temp: t != null ? Math.round(t) + '°' : null, hum: h != null ? Math.round(h) + ' %' : null,
           fresh: !air.error && air.age != null && !air.stale && !offline };   // only fresh values raise the alert (gauges.js)
}

/** The air rings everywhere they are: the menu, and on a phone the air button in the top bar (gauges.js). */
function renderAir(air) {
  airGauges(air);
}

/** A page left open keeps the JS it was loaded with: after an update (or a rollback) the server reports another
 *  installed version (state.update.current). The page then reloads, as soon as nothing is being done in it (no
 *  dialog, no field being edited, no job running: a wall tablet gets the new version by itself); until then a
 *  bar offers the reload. s: a state, or part of one (only what changed is sent). */
let loadedVersion = null, versionTimer = 0, jobRunning = false;
const pageBusy = () => jobRunning
  || document.querySelector('dialog[open]')
  || document.activeElement?.matches?.('input, textarea, select, [contenteditable]');
function showReloadBar() {
  if (document.getElementById('newVersion')) return;
  const bar = document.createElement('div');
  bar.id = 'newVersion';
  bar.className = 'new-version';
  bar.setAttribute('role', 'status');
  bar.innerHTML = 'A new version is installed. <button type="button" class="vbtn tonal">Reload</button>';
  bar.querySelector('button').addEventListener('click', () => location.reload());
  document.body.appendChild(bar);
}
export function watchVersion(s) {
  if (s && 'running' in s) jobRunning = !!s.running;
  const sha = s?.update?.current;
  if (!sha) return;
  if (!loadedVersion) { loadedVersion = sha; return; }
  if (sha === loadedVersion || versionTimer) return;
  const tryReload = () => {
    if (!pageBusy()) { location.reload(); return; }
    showReloadBar();
    versionTimer = setTimeout(tryReload, 5000);
  };
  tryReload();
}

/** Show on the System item whether updates are waiting, the machine's name and the Pi's health
 *  (from /api/state). */
let lastSystem;   // the Pi's health as last drawn: it changes every few seconds, the messages come 5-10 times a second
const setHidden = (el, hidden) => { if (el.hidden !== hidden) el.hidden = hidden; };   // not on every message: a same-value write still counts as a change
export function navOnState(s) {
  watchVersion(s);
  if (s?.machine_name) {
    const el = document.getElementById('machineName');
    if (el && el.textContent !== s.machine_name) el.textContent = s.machine_name;
  }
  if (s && 'system' in s) {
    const pi = piHealth(s.system);   // not state.system itself: its uptime changes with every message
    const key = JSON.stringify(pi);
    if (key !== lastSystem) {
      lastSystem = key;
      renderPi(pi);
    }
  }
  if (s && 'air' in s) renderAir(airHealth(s.air));
  if (s?.viewers) {   // left of the status in the top bar (viewers.js)
    const viewers = { list: s.viewers, now: s.server_time };
    showViewers(viewers, myViewerId());
  }
  if (s && 'shop' in s) {   // the shop devices in the top bar (shop-bar.js)
    shopDevices(s.shop);
  }
  // Maintenance due (maintenance.py: state.maintenance = {due: n, ...}): a dot on the History item
  const hist = nav?.querySelector('[data-nav=history]');
  if (hist && s && 'maintenance' in s) {
    const due = s.maintenance?.due || 0;
    setHidden(hist.querySelector('.nav-dot'), !due);
    const title = hist.dataset.desc + (due ? ` – ${due} maintenance task${due === 1 ? '' : 's'} due` : '');
    if (hist.title !== title) hist.title = title;
    saveTopbar({ maint: !!due });
  }
  const link = nav?.querySelector('[data-nav=system]');
  if (!link || !s) return;
  const appN = s.update?.behind || 0, osN = s.os_updates || 0;
  setHidden(link.querySelector('.nav-dot'), !(appN || osN));
  const parts = [];
  if (appN) parts.push(`app update available (${appN} change${appN === 1 ? '' : 's'})`);
  if (osN) parts.push(`${osN} OS package update${osN === 1 ? '' : 's'}`);
  const linkTitle = link.dataset.desc + (parts.length ? ' – ' + parts.join(', ') : '');
  if (link.title !== linkTitle) link.title = linkTitle;
  saveTopbar({ dot: !!(appN || osN), ...(s.machine_name ? { name: s.machine_name } : {}) });
}

const POLL_MS = 1000, POLL_HIDDEN_MS = 5000;   // state poll: page shown / hidden

/** For pages without the dashboard's live connection: fetch the machine state every second
 *  (every 5 s while the page is hidden) and pass it on; an empty state when the server is
 *  unreachable, so the status shows Offline and the E-stop can't be pressed from here. */
export function followState(onState, page) {
  let timer = null;
  let busy = false;
  // A poll that gets no answer is given up after a few seconds and counts as offline (a dropped Wi-Fi
  // or a stalled server can leave a request waiting for minutes)
  const load = async () => {
    const ctl = new AbortController();
    const giveUp = setTimeout(() => ctl.abort(), 4000);
    try {
      const r = await fetch('/api/state?' + viewerQuery(), { cache: 'no-store', signal: ctl.signal });
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return await r.json();
    } finally {
      clearTimeout(giveUp);
    }
  };
  const tick = async () => {
    if (busy) return;
    busy = true;
    clearTimeout(timer);
    let s = {};
    try {
      s = await load();
      navOnState(s);
      if (s.machine_name) document.title = (page ? page + ' – ' : '') + s.machine_name;
    } catch { /* offline */ }
    try {
      onState(s);
    } finally {
      busy = false;
      timer = setTimeout(tick, document.hidden ? POLL_HIDDEN_MS : POLL_MS);
    }
  };
  // Coming back to the page: show the current state now, not after the 5 s wait of a hidden page
  document.addEventListener('visibilitychange', () => { if (!document.hidden) tick(); });
  tick();
}
