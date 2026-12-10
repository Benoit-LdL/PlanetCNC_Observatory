// The Files tab's G-code facts: a line and a thumbnail on each program's row, the details dialog (size, time,
// tools, extents, does it fit the machine). The server reads each program once (observatory/gcode_meta.py).
import { sentence, UNREACHABLE } from './msg.js';
import { $, esc, fmtSize, fmtDate, joinPath } from './util.js';
import { dash } from './dash-state.js';
import { getBedOffset } from './view3d.js';

// The server reads each program once (observatory/gcode_meta.py). /api/gcode/folder gives the facts of
// a folder's programs, {pending: true} for those still being read: the page asks again until all are.

let ctx = null;               // what the Files tab gives: see initGcodeInfo
const AXES = ['X', 'Y', 'Z'];
const gcodeMeta = new Map();   // path in the Files folder -> its facts (as /api/gcode/meta)
let gcodeTimer = null;
let gcodeOpen = '';            // the program the details dialog shows
const gdet = $('gdetDlg');
const DEPTH_COLOURS = ['#17929f', '#2f86c8', '#6a6fdc', '#9b5cc9', '#c94f86'];   // as gcode_meta.py, shallow to deep

const gcodeThumb = (path, m, size) => `/api/gcode/thumb?path=${encodeURIComponent(path)}&size=${size}&v=${m.size}-${m.mtime}`;
/** A length in the program's units, without needless decimals. */
const fmtLen = (v, units) => String(Number(v.toFixed(units === 'in' ? 3 : 1))).replace('-', '−');
/** An estimated time, rounded the way an estimate should be: "45 s", "12 min", "2 h 05". */
function fmtEstimate(sec) {
  if (sec < 60) return `${Math.max(1, Math.round(sec))} s`;
  const min = Math.round(sec / 60);
  return min < 60 ? `${min} min` : `${Math.floor(min / 60)} h ${String(min % 60).padStart(2, '0')}`;
}

/** The short line under a program's name: size · time · tools · width × depth · lowest Z. */
function gcodeSummary(m) {
  const parts = [fmtSize(m.size)];
  if (m.est_seconds) parts.push('≈ ' + fmtEstimate(m.est_seconds));
  if (m.tools?.length) parts.push(m.tools.map((t) => 'T' + t.t).join(' '));
  const c = m.cut_extents;
  if (c) {
    parts.push(`${fmtLen(c.max[0] - c.min[0], m.units)}×${fmtLen(c.max[1] - c.min[1], m.units)} ${m.units}`);
    if (m.depth != null) parts.push('Z' + fmtLen(m.depth, m.units));
  }
  return parts.join(' · ');
}

/** Put the known facts and thumbnails in the program rows of the list. */
export function gcodeFill() {
  for (const row of $('filesList').querySelectorAll('.gfile')) {
    const path = row.dataset.file;
    const [size, mtime] = row.dataset.ver.split('-').map(Number);
    const m = gcodeMeta.get(path);
    const thumb = row.querySelector('.gthumb');
    const line = row.querySelector('.gline');
    // The facts are of this version of the file (the server rounds the time to a millisecond)
    const known = m && !m.pending && m.size === size && Math.abs(m.mtime - mtime) < 0.01;
    if (!known) {
      thumb.className = 'gthumb pending';
      line.textContent = fmtSize(size) + (m?.pending ? ' · reading…' : '');
    } else if (m.error) {
      thumb.className = 'gthumb none';
      line.textContent = `${fmtSize(size)} · ${m.error}`;
    } else {
      line.textContent = gcodeSummary(m);
      if (!m.cut_extents) {
        thumb.className = 'gthumb none';
        thumb.textContent = '';
        delete thumb.dataset.src;
        continue;
      }
      const src = gcodeThumb(path, m, 's');
      if (thumb.dataset.src !== src) {   // only when it changed: no flicker on the 15 s refresh
        thumb.dataset.src = src;
        thumb.innerHTML = `<img src="${esc(src)}" alt="" loading="lazy" draggable="false">`;
      }
      thumb.className = 'gthumb';
    }
  }
}

/** Ask the server for the facts of a folder's programs, again every 2 s while some are being read. */
export async function gcodeFolder(folder) {
  clearTimeout(gcodeTimer);
  let d;
  try {
    d = await (await fetch('/api/gcode/folder?path=' + encodeURIComponent(folder), { cache: 'no-store' })).json();
  } catch {
    return;
  }
  if (!d.ok || folder !== ctx.path()) return;
  let pending = false;
  for (const [name, m] of Object.entries(d.files)) {
    gcodeMeta.set(joinPath(folder, name), m);
    pending ||= !!m.pending;
  }
  gcodeFill();
  if (pending) {
    gcodeTimer = setTimeout(() => {
      if (ctx.active() && folder === ctx.path() && document.visibilityState === 'visible') gcodeFolder(folder);
    }, 2000);
  }
}

/**
 * Does the toolpath fit the machine's travel, with the work zero where it is now? The program's
 * extents (all moves) are moved into machine coordinates with the current work offset (bedOffset,
 * work - machine) and compared with TNG's limits (state.limits, machine coordinates, state.units).
 * -> {ok: true|false|null, lines: [text]}
 */
export function gcodeFit(m) {
  if (!m.extents) return { ok: null, lines: ['No moves: nothing to check.'] };
  const state = dash.state, bedOffset = getBedOffset();
  if (!state.limits || !bedOffset) return { ok: null, lines: ["The machine's travel isn't known now (TNG not connected)."] };
  const u = state.units === 'in' ? 'in' : 'mm';
  const f = (m.units === 'in' ? 25.4 : 1) / (u === 'in' ? 25.4 : 1);   // program units -> machine units
  const tol = u === 'in' ? 0.0005 : 0.01;
  const lines = [];
  for (let k = 0; k < 3; k++) {
    const lo = m.extents.min[k] * f - bedOffset[k];
    const hi = m.extents.max[k] * f - bedOffset[k];
    const below = state.limits.min[k] - lo, above = hi - state.limits.max[k];
    if (below > tol) lines.push(`${AXES[k]} exceeds by ${fmtLen(below, u)} ${u} (toward ${AXES[k]}−)`);
    if (above > tol) lines.push(`${AXES[k]} exceeds by ${fmtLen(above, u)} ${u} (toward ${AXES[k]}+)`);
  }
  return lines.length ? { ok: false, lines } : { ok: true, lines: ["Fits the machine's travel."] };
}

function gcodeDetailsHtml(path, m) {
  const state = dash.state;
  const u = m.units;
  const len = (v) => fmtLen(v, u);
  const kv = (label, value) => value === '' || value == null ? ''
    : `<div class="kv"><span>${esc(label)}</span><b title="${esc(String(value))}">${esc(String(value))}</b></div>`;
  const c = m.cut_extents;
  const pic = c
    ? `<img src="${esc(gcodeThumb(path, m, 'l'))}" alt="The toolpath seen from above">`
    : '<div class="gdet-nopic">No cutting moves</div>';
  const legend = c && m.cut_top != null && m.depth != null && m.cut_top > m.depth
    ? `<div class="gdet-legend"><span>Z${len(m.cut_top)}</span><i style="background: linear-gradient(90deg, ${DEPTH_COLOURS.join(', ')})"></i><span>Z${len(m.depth)}</span></div>`
    : '';
  const facts = [
    kv('Size', `${fmtSize(m.size)} · ${m.lines.toLocaleString()} lines`),
    kv('Modified', fmtDate(m.mtime)),
    kv('Units', u === 'in' ? 'inch (G20)' : 'mm (G21)'),
    kv('Estimated time', m.est_seconds ? '≈ ' + fmtEstimate(m.est_seconds) : '–'),
    c ? kv('Cut area', `${len(c.max[0] - c.min[0])} × ${len(c.max[1] - c.min[1])} ${u}`) : '',
    m.depth != null ? kv('Lowest Z', `${len(m.depth)} ${u}`) : '',
    m.spindle ? kv('Spindle', `${Math.round(m.spindle).toLocaleString()} rpm`) : '',
    kv('Program', m.program),
    kv('CAM', m.cam),
  ].join('');

  const fit = gcodeFit(m);
  const fitHtml = `<div class="gdet-fit ${fit.ok === true ? 'ok' : fit.ok === false ? 'bad' : ''}">`
    + `<b>${fit.lines.map(esc).join('<br>')}</b>`
    + (fit.ok !== null ? `<span>Assumes the current work zero${state.coordsys ? ' (' + esc(state.coordsys) + ')' : ''}: set it before you check again.</span>` : '')
    + '</div>';

  const tools = m.tools.length
    ? '<h3>Tools</h3><table class="tune-table gdet-table"><thead><tr><th>Tool</th><th>Kind</th><th class="num">Ø</th><th class="num">Time</th></tr></thead><tbody>'
      + m.tools.map((t) => `<tr><td>T${t.t}</td><td>${esc(t.name || '–')}</td>`
        + `<td class="num">${t.d != null ? len(t.d) : '–'}</td><td class="num">${t.seconds ? fmtEstimate(t.seconds) : '–'}</td></tr>`).join('')
      + '</tbody></table>'
    : '<h3>Tools</h3><p class="gdet-note">No tool change (T) in the program.</p>';

  const row = (name, e) => e ? `<tr><th>${name}</th>${[0, 1, 2].map((k) => `<td class="num">${len(e.min[k])} … ${len(e.max[k])}</td>`).join('')}</tr>` : '';
  const extents = m.extents
    ? `<h3>Extents <small>(${esc(u)})</small></h3><table class="tune-table gdet-table"><thead><tr><th></th><th class="num">X</th><th class="num">Y</th><th class="num">Z</th></tr></thead><tbody>`
      + row('All moves', m.extents) + row('Cutting', c) + '</tbody></table>'
    : '';

  const ops = m.operations?.length
    ? `<h3>Operations</h3><ol class="gdet-ops">${m.operations.map((o) => `<li>${esc(o)}</li>`).join('')}</ol>` : '';
  const comments = m.comments?.length
    ? `<details class="gdet-comments"><summary>Comments at the top (${m.comments.length})</summary><pre>${m.comments.map(esc).join('\n')}</pre></details>` : '';
  const warnings = (m.warnings || []).map((w) => `<p class="gdet-note warn">${esc(sentence(w))}</p>`).join('');
  return `<div class="gdet-top"><div class="gdet-pic">${pic}${legend}</div><div class="gdet-facts">${facts}</div></div>`
    + fitHtml + tools + extents + ops + comments + warnings
    + `<p class="gdet-note">The time is an estimate to compare files: feeds as programmed, rapids at ${m.units === 'in'
      ? Math.round(m.rapid_mm_min / 25.4) + ' in' : m.rapid_mm_min + ' mm'}/min, no acceleration. TNG shows its own once the program is loaded.</p>`;
}

/** Open the details dialog of a program; it fills in when the server has read the file. */
export async function gcodeDetails(path) {
  gcodeOpen = path;
  const p = esc(path);
  $('gdetTitle').textContent = path.split('/').pop();
  $('gdetFoot').innerHTML = `<button class="vbtn text" data-preview="${p}">Preview</button>`
    + `<button class="vbtn text" data-tune="${p}">Feeds &amp; steps</button>`
    + `<a class="vbtn text" href="/api/files/download?path=${encodeURIComponent(path)}" download>Download</a>`
    + `<button class="vbtn primary" data-load="${p}">Send to machine</button>`;
  ctx.syncLoad();
  const body = $('gdetBody');
  body.innerHTML = '<p class="gdet-wait">Reading the program…</p>';
  if (!gdet.open) gdet.showModal();
  for (;;) {
    let m;
    try {
      m = await (await fetch('/api/gcode/meta?path=' + encodeURIComponent(path), { cache: 'no-store' })).json();
    } catch {
      m = { ok: false, message: UNREACHABLE };
    }
    if (gcodeOpen !== path || !gdet.open) return;
    if (m.pending) {   // a big file: the server is still reading it
      await new Promise((r) => setTimeout(r, 1500));
      continue;
    }
    if (!m.ok || m.error) {
      body.innerHTML = `<p class="gdet-note warn">${esc(sentence(`Could not read it: ${m.error || m.message || 'failed'}`))}</p>`;
      return;
    }
    gcodeMeta.set(path, m);
    gcodeFill();
    body.innerHTML = gcodeDetailsHtml(path, m);
    return;
  }
}
/** ctx: {path(): the open folder of the Files tab, active(): the tab is shown, syncLoad(): the Send buttons follow
 *  what TNG can take, action(b): what a button of a row does (the dialog's buttons do the same)} */
export function initGcodeInfo(c) {
  ctx = c;
  gdet.addEventListener('close', () => { gcodeOpen = ''; });
  // The dialog's buttons do what the row's do; the preview and Feeds & steps need the screen, so it closes
  gdet.addEventListener('click', (e) => {
    const b = e.target.closest('#gdetFoot button, #gdetFoot a');
    if (!b) return;
    gdet.close();
    if (b.tagName === 'BUTTON') ctx.action(b);
  });
}
