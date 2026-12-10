// Surface more: when the program didn't reach the lowest part of the top, the last program loaded from the Surfacing
// page, again, from where it ended and deeper, with the same Z zero - instead of setting Z again on the new surface and
// loading the same program. The Pi keeps the last program (any device can continue from it) and refuses if Z zero has moved.

import { planSurfacing, migrateParams, fmt } from './surfacing-gcode.js';
import { duration } from './stock-sim.js';
import { log } from './log.js';
import { stripGcodeExt } from './gcode-name.js';
import { sentence, fetchJson, WRITE_HEADERS as writeHeaders } from './msg.js';
import { $, esc } from './util.js';

/** What the Pi kept of the last program loaded (surfacing_last.json) may hold the form's values with the old names. */
export const lastRecord = (r) => (r && r.params ? { ...r, params: migrateParams(r.params) } : r);

/** Wire the Surface more button and dialog. `state` is the page's (lastRun, lastNow, tngLoad, travel, busy); the rest is
 *  what the page does: travelNotes(info), withButtons(work), syncButtons(), message(html, kind) under the Save button.
 *  Returns {recheck(), loadLast()}: recheck() after a state update, to check the open dialog again when something it
 *  depends on changed. */
export function initMore({ state, travelNotes, withButtons, syncButtons, message }) {
  let morePlanned = null;
  let moreKey = '';   // what the open dialog was last checked against (recheck)

  async function loadLast() {
    const d = await fetchJson('/api/surfacing/last', { cache: 'no-store' });
    if (d.ok) {
      state.lastRun = lastRecord(d.last);
      if (!state.lastNow) state.lastNow = d.now;
    }
    syncButtons();
  }

  /** What the new program will do, as typed: the summary, and what stops it or deserves a look.
   *  Returns whether it can be loaded. */
  function moreShow() {
    const r = state.lastRun;
    if (!r) return false;
    const spoil = r.params.zMode === 'spoilboard';
    const raw = $('moreExtra').value.trim().replace(',', '.');
    const extra = raw === '' ? NaN : Number(raw);
    const errs = [], notes = [];
    // Z zero set again since (touched off, zeroed): the program would cut from the wrong height. Work minus
    // machine Z grows when the zero goes down.
    const moved = state.lastNow?.zOffset != null && r.zOffset != null ? state.lastNow.zOffset - r.zOffset : 0;
    if (Math.abs(moved) > 0.005) {
      errs.push(`Z zero is ${fmt(Math.abs(moved))} mm ${moved > 0 ? 'lower' : 'higher'} than when that program was loaded (Z was set again): `
        + 'Surface more would cut from the wrong height. Make a new program with the form instead, from the new Z zero.');
    }
    if (state.tngLoad) errs.push(state.tngLoad);
    if (state.lastNow?.tool != null && r.tool != null && String(state.lastNow.tool) !== String(r.tool)) {
      notes.push(`The tool is T${state.lastNow.tool} now, it was T${r.tool}: if the bit was changed, its length (and so the Z zero) changed too.`);
    }
    let res = null;
    if (raw !== '') {
      res = planSurfacing(r.params, { travel: state.travel, more: { from: r.finalTop, extra } });
      errs.push(...res.errors);
      if (!res.errors.length) notes.push(...res.warnings, ...travelNotes(res.info));
    }
    morePlanned = res && !res.errors.length ? { res, extra } : null;
    const info = morePlanned?.res.info;
    $('moreSum').innerHTML = !info ? '' : [
      ['Cuts', `Z${fmt(r.finalTop)} → Z${fmt(info.finalTop)}`],
      ['Passes', `${info.passes} × ${fmt(info.passDepth)} mm`],
      spoil ? ['Thickness after', `${fmt(info.finalTop)} mm`] : ['Removed in all', `${fmt(info.removed)} mm from Z0`],
      ['Run time', `about ${duration(info.time)}`],
    ].map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('');
    $('moreNotes').innerHTML = [...errs.map((e) => `<li class="err">${esc(e)}</li>`), ...notes.map((w) => `<li>${esc(w)}</li>`)].join('');
    const ok = !!morePlanned && !errs.length;
    $('moreLoad').disabled = !ok || state.busy;
    return ok;
  }

  $('moreBtn').addEventListener('click', async () => {
    await loadLast();
    if (!state.lastRun) return;
    $('moreExtra').value = '';
    $('moreMsg').textContent = '';
    moreShow();
    $('moreDlg').showModal();
    $('moreExtra').focus();
  });
  $('moreExtra').addEventListener('input', moreShow);
  $('moreExtra').addEventListener('keydown', (e) => { if (e.key === 'Enter' && !$('moreLoad').disabled) $('moreLoad').click(); });
  $('moreCancel').addEventListener('click', () => $('moreDlg').close());
  $('moreLoad').addEventListener('click', () => withButtons(async () => {
    if (!moreShow()) return;   // checked again with the latest Z zero and state
    const r = state.lastRun, { extra } = morePlanned;
    const res0 = planSurfacing(r.params, { travel: state.travel, more: { from: r.finalTop, extra } });   // made now: today's date in it
    const base = stripGcodeExt(r.first || r.name);
    const name = `${base}_more_to_Z${fmt(res0.info.finalTop)}.nc`;
    const msg = (html, kind = '') => { $('moreMsg').innerHTML = sentence(html); $('moreMsg').className = 'pl-msg' + (kind ? ' ' + kind : ''); };
    msg('Loading into the machine…');
    $('moreLoad').disabled = true;
    const surfacing = { params: r.params, top: r.top, finalTop: res0.info.finalTop, more: true };
    const res = await fetchJson('/api/tng/send', { method: 'POST', headers: writeHeaders, body: JSON.stringify({ name, text: res0.text, surfacing }) });
    if (res.surfacing_last) state.lastRun = lastRecord(res.surfacing_last);
    if (res.ok) {
      log.info(`surfacing: Surface more, sent ${name} to TNG (${fmt(extra)} mm more, to Z${fmt(res0.info.finalTop)})`);
      $('moreDlg').close();
      message(res.loaded ? `Loaded ${esc(name)} into the machine: ${fmt(extra)} mm more, down to Z${fmt(res0.info.finalTop)}. Start it there.`
        : `${esc(res.message)}: check TNG.`, res.loaded ? 'ok' : 'err');
    } else {
      log.warn(`surfacing: Surface more ${name} failed:`, res.message);
      msg(`Could not load it into the machine: ${esc(res.message || 'failed')}`, 'err');
      moreShow();
    }
  }));

  /** The state updates come 5 times a second: check the open dialog (the Z zero, the tool, TNG and the travel) only when one changed. */
  function recheck() {
    if (!$('moreDlg').open) return;
    const key = JSON.stringify([state.lastNow, state.tngLoad, state.travel]);
    if (key !== moreKey) { moreKey = key; moreShow(); }
  }

  return { recheck, loadLast };
}
