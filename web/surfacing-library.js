// The named values kept on the Pi that the Surfacing page picks from: a stock (oak...) holds the cutting values, a bit its
// diameter. library() is one such list on the page: its select, Save as... and Delete, and the "Changed" marks. The
// Stock & Bit page (materials.js) shows and edits the same lists; the client and the keys they share are in presets.js.

import { ask, askText } from './dialog.js';
import { sentence } from './msg.js';
import { presetsApi, findClash } from './presets.js';
import { readForm, fillForm } from './surfacing-form.js';
import { $, esc } from './surfacing-util.js';

// Picking one fills in the form; "Changed" shows when the form no longer matches it; Save as... and Delete change the list.

export function library(cfg, schedule) {
  // schedule: builds the program again (the page's). cfg: {api, select, save, del, msg, changed, none, what, fields: {stored key: form field}, ask}
  const sel = $(cfg.select);
  // What Save as... and Delete did: under the list, not by the program's Save button
  const message = (html, kind = '') => { $(cfg.msg).innerHTML = sentence(html); $(cfg.msg).className = 'pl-msg' + (kind ? ' ' + kind : ''); };
  const syncDelete = () => {
    $(cfg.del).disabled = !sel.value;
    $(cfg.del).title = sel.value ? `Delete the ${cfg.what} ${sel.value}` : `Pick a saved ${cfg.what} to delete it`;
  };
  const keys = Object.entries(cfg.fields);
  const lib = { items: {} };
  const api = presetsApi(cfg.api);

  lib.render = (pick) => {
    const names = Object.keys(lib.items).sort((a, b) => a.localeCompare(b));
    const cur = pick ?? sel.value;
    sel.innerHTML = `<option value="">${cfg.none}</option>` + names.map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join('');
    sel.value = names.includes(cur) ? cur : '';
    syncDelete();
  };
  // Each value that differs from the picked stock or bit: an amber field and a ↺ button that puts the saved
  // value back (as OrcaSlicer does); "Changed" next to the title while any differs
  const revertBtn = (k, f) => {
    let b = $(f).parentNode.querySelector('.pl-revert');
    if (!b) {
      b = document.createElement('button');
      b.type = 'button';
      b.className = 'pl-revert';
      b.hidden = true;
      b.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/></svg>';
      b.addEventListener('click', () => {
        const it = lib.items[sel.value];
        if (!it) return;
        $(f).value = it[k];
        $(f).dispatchEvent(new Event('input', { bubbles: true }));   // builds the program again
        $(f).focus();
      });
      $(f).before(b);
    }
    return b;
  };
  lib.showChanged = (p) => {
    const it = lib.items[sel.value];
    let any = false;
    for (const [k, f] of keys) {
      const differs = !!it && it[k] !== p[f];
      any = any || differs;
      const b = revertBtn(k, f);
      b.hidden = !differs;
      if (differs) {
        b.title = `Back to ${sel.value}'s value: ${it[k]}`;
        b.setAttribute('aria-label', b.title);
      }
      $(f).classList.toggle('changed', differs);
    }
    $(cfg.changed).hidden = !any;
  };
  lib.load = async (pick) => {
    try {
      lib.items = await api.list();
    } catch { lib.items = {}; }
    lib.render(pick);
  };
  async function call(body) {
    const res = await api.call(body);
    lib.items = res.presets || lib.items;
    return res;
  }

  sel.addEventListener('change', () => {
    const it = lib.items[sel.value];
    if (it) fillForm(Object.fromEntries(keys.map(([k, f]) => [f, it[k]])));
    syncDelete();
    schedule();
  });

  $(cfg.save).addEventListener('click', async () => {
    const p = readForm();
    const values = Object.fromEntries(keys.map(([k, f]) => [k, p[f]]));
    if (!keys.every(([k]) => Number.isFinite(values[k]) && values[k] > 0)) {
      message(cfg.missing, 'err');
      return;
    }
    const name = await askText({ ...cfg.ask, value: sel.value, ok: 'Save' });
    if (!name) return;
    const existing = findClash(lib.items, name, sel.value);
    if (existing
        && !await ask({ title: `Replace the ${cfg.what}?`, text: `${existing} is already saved.`, ok: 'Replace', danger: true })) return;
    try {
      const res = await call({ action: 'save', name, values });
      lib.render(res.name);
      lib.showChanged(readForm());
      message(`Saved the ${cfg.what} ${esc(res.name)}.`, 'ok');
      schedule();   // the file name follows the stock
    } catch (e) {
      message(`Could not save the ${cfg.what}: ${esc(e.message)}`, 'err');
    }
  });

  $(cfg.del).addEventListener('click', async () => {
    const name = sel.value;
    if (!name || !await ask({ title: `Delete the ${cfg.what}?`, text: `${name} is deleted, for every device; this cannot be undone. The values in the form stay.`,
      ok: 'Delete', danger: true })) return;
    try {
      await call({ action: 'delete', name });
      lib.render('');
      message(`Deleted ${esc(name)}.`, 'ok');
      schedule();
    } catch (e) {
      message(`Could not delete the ${cfg.what}: ${esc(e.message)}`, 'err');
    }
  });
  return lib;
}
