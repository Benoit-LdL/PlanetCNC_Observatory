// The Surfacing page's form: reading and filling it, what this browser remembers of it (localStorage), and the "More
// settings" the Pi keeps for every device (/api/surfacing/defaults).

import { log } from './log.js';
import { fetchJson, WRITE_HEADERS as writeHeaders } from './msg.js';
import { migrateParams } from './surfacing-gcode.js';
import { $ } from './util.js';

export const FIELDS = ['sizeX', 'sizeY', 'thickness', 'zMode', 'startAbove', 'current', 'target', 'toolD', 'depth', 'direction', 'cutWay',
                       'rpm', 'feed', 'plunge', 'stepdown', 'stepover', 'safe', 'clearance', 'clearTurn', 'cleanEdges', 'parkGap', 'dwell'];
export const TEXT_FIELDS = new Set(['zMode', 'direction', 'cutWay']);
export const CHECK_FIELDS = new Set(['clearTurn', 'cleanEdges']);
// "More settings": kept on the Pi (surfacing_defaults.json), so every device and every new tab
// starts from the last values set anywhere; the rest of the form stays in this browser
export const SHARED_FIELDS = ['safe', 'clearance', 'clearTurn', 'cleanEdges', 'parkGap', 'dwell'];
const SHARED_MIN = { safe: 1, clearance: 0, parkGap: 0, dwell: 0 };
const STORE_KEY = 'obs.surfacing.form';
const OLD_STORE_KEY = 'planing.form';   // before the page was called Surfacing: read once, then moved
const SHARED_SAVE_MS = 800;      // the shared settings are saved this long after the last edit

export function readForm() {
  const p = {};
  for (const f of FIELDS) {
    const el = $(f);
    p[f] = CHECK_FIELDS.has(f) ? el.checked
      : TEXT_FIELDS.has(f) ? el.value : (el.value.trim() === '' ? NaN : Number(el.value));
  }
  p.stock = $('stock').value;
  p.bit = $('bit').value;
  return p;
}

export function fillForm(values) {
  for (const f of FIELDS) {
    const v = values[f];
    if (v === undefined || v === null || Number.isNaN(v)) continue;
    if (CHECK_FIELDS.has(f)) $(f).checked = !!v; else $(f).value = v;
  }
}

export function remember(p) {
  try { localStorage.setItem(STORE_KEY, JSON.stringify(p)); } catch { /* private window: not kept */ }
}

export function recall() {
  try {
    let saved = localStorage.getItem(STORE_KEY);
    if (saved === null && (saved = localStorage.getItem(OLD_STORE_KEY)) !== null) {
      localStorage.setItem(STORE_KEY, saved);
      localStorage.removeItem(OLD_STORE_KEY);
    }
    const form = JSON.parse(saved || 'null');
    return form && typeof form === 'object' ? migrateParams(form) : null;   // an older browser copy has the old names
  } catch { return null; }
}

// ---------------------------------------------------------------- "More settings" on the Pi

let sharedSent = {};       // the values the Pi has, as last read or saved
let sharedTimer = null;    // a save waiting for typing to stop

export async function loadShared() {
  try {
    const d = await (await fetch('/api/surfacing/defaults', { cache: 'no-store' })).json();
    if (d && d.ok && d.values) { sharedSent = d.values; return d.values; }
  } catch (e) { log.warn('surfacing: cannot read the shared settings:', e); }
  return null;
}

/** The "More settings" values that are valid now and differ from the Pi's: saved after a pause. */
export function saveSharedSoon() {
  clearTimeout(sharedTimer);
  sharedTimer = setTimeout(async () => {
    sharedTimer = null;
    const p = readForm();
    const values = {};
    for (const f of SHARED_FIELDS) {
      const v = p[f];
      const ok = CHECK_FIELDS.has(f) ? typeof v === 'boolean' : Number.isFinite(v) && v >= SHARED_MIN[f];
      if (ok && sharedSent[f] !== v) values[f] = v;
    }
    if (!Object.keys(values).length) return;
    try {
      const d = await fetchJson('/api/surfacing/defaults', { method: 'POST', headers: writeHeaders, body: JSON.stringify({ values }) });
      if (d && d.ok && d.values) sharedSent = d.values;
    } catch (e) { log.warn('surfacing: cannot save the shared settings:', e); }
  }, SHARED_SAVE_MS);
}

/** Whether a save of the shared settings is waiting for typing to stop. */
export const sharedPending = () => !!sharedTimer;
