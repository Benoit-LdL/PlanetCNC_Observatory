// The Files tab: the Files folder on the Pi (--files-dir): its list, folders, upload by button or drag and drop,
// load in TNG, preview, move, rename, delete (one file, or the ticked ones at once).
import { ask, askText } from './dialog.js';
import { loadBlockReason } from './load-reason.js';
import { log } from './log.js';
import { GCODE_RE } from './gcode-name.js';
import { sentence, postJson, UNREACHABLE } from './msg.js';
import { $, esc, fmtSize, fmtDate, joinPath } from './util.js';
import { gcodeFill, gcodeFolder, gcodeDetails, initGcodeInfo } from './files-gcode.js';
import { openPreview } from './program.js';
import { openTuneWindow } from './features.js';

const filesPanel = $('filesPanel');
const ICONS = {
  view: '<svg viewBox="0 0 24 24"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>',
  down: '<svg viewBox="0 0 24 24"><path d="M12 4v12m0 0-5-5m5 5 5-5M5 20h14"/></svg>',
  move: '<svg viewBox="0 0 24 24"><path d="M3 7a1 1 0 0 1 1-1h5l2 2h9a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z"/><path d="M9 14h7m0 0-2.5-2.5M16 14l-2.5 2.5"/></svg>',
  del: '<svg viewBox="0 0 24 24"><path d="M4 7h16M10 11v6m4-6v6M6 7l1 13h10l1-13M9 7V4h6v3"/></svg>',
  tune: '<svg viewBox="0 0 24 24"><path d="M4 6h9m4 0h3M4 12h3m4 0h9M4 18h11m4 0h1"/><circle cx="15" cy="6" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="17" cy="18" r="2"/></svg>',
  edit: '<svg viewBox="0 0 24 24"><path d="M4 20h4L19 9l-4-4L4 16z"/><path d="m13.5 6.5 4 4"/></svg>',
  load: '<svg viewBox="0 0 24 24"><path d="M12 15V3m0 12-4-4m4 4 4-4"/><rect x="3" y="15" width="18" height="6" rx="2"/></svg>',
  info: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8v.01"/></svg>',
};
let filesPath = '';
let filesKey = '';         // what the folder list on screen was built from (the 15 s refresh skips an unchanged one)
let filesRoot = 'Files';
let filesEnabled = false;
let filesBusy = false;     // an upload is running
let dropTimer = null;
let ctx = null;           // what the app gives the Files tab: see initFiles
const selected = new Set(); // the ticked files (paths in the Files folder), all in the open folder
let selAnchor = null;       // the last box ticked by hand: shift+click ticks every file between it and the next

// The list's order (the dropdown in the folder bar, remembered in this browser). Folders stay on top, as in a
// file manager; names compare naturally ("part2" before "part10").
const SORTS = {
  name: (a, b) => byName(a, b),
  'name-desc': (a, b) => byName(b, a),
  new: (a, b) => b.mtime - a.mtime || byName(a, b),
  old: (a, b) => a.mtime - b.mtime || byName(a, b),
  big: (a, b) => (a.dir ? 0 : b.size - a.size) || byName(a, b),     // a folder's size says nothing: by name
  small: (a, b) => (a.dir ? 0 : a.size - b.size) || byName(a, b),
};
const nameOrder = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });
function byName(a, b) { return nameOrder.compare(a.name, b.name); }
let filesSort = 'name';
try { filesSort = SORTS[localStorage.getItem('obs.filesSort')] ? localStorage.getItem('obs.filesSort') : 'name'; } catch { /* storage unavailable */ }
const sortEntries = (entries) => entries.slice().sort((a, b) => (b.dir - a.dir) || SORTS[filesSort](a, b));

/** What an action did, as a sentence; `plain` for the folder's status line ("3 items · drop files to upload"). */
function filesMessage(text, kind = '', plain = false) {
  if (kind === 'err') log.warn('files:', text);
  $('filesMsg').textContent = plain ? text : sentence(text);
  $('filesMsg').className = 'files-msg' + (kind ? ' ' + kind : '');
}

/** Drop overlay state: '' (hidden), over, busy, done, error. */
function dropState(st, text = '', progress = 0) {
  clearTimeout(dropTimer);
  filesPanel.dataset.drop = st;
  $('filesDropText').textContent = text;
  $('filesDropBar').style.width = Math.round(progress * 100) + '%';
  if (st === 'done' || st === 'error') dropTimer = setTimeout(() => dropState(''), st === 'done' ? 1400 : 2600);
}

function filesSync() {
  $('filesTab').hidden = !filesEnabled;
  $('feedsTab').hidden = !filesEnabled;
  const saved = ctx.savedTab(), active = ctx.activeTab();
  if (filesEnabled && (saved === 'files' || saved === 'feeds')) ctx.setTab(saved);
  else if (!filesEnabled && (active === 'files' || active === 'feeds')) ctx.setTab('code');
}


let tngLoad = 'TNG is not connected';
export function syncLoadButtons() {
  for (const b of document.querySelectorAll('#filesList [data-load], #gdetFoot [data-load]')) {
    b.disabled = !!tngLoad;
    b.title = tngLoad || 'Send to machine (TNG; it does not start it)';
  }
}

export function filesUpdate(s) {
  const why = loadBlockReason(s);
  if (why !== tngLoad) {
    tngLoad = why;
    syncLoadButtons();
  }
  const enabled = !!s.files_enabled;
  if (enabled !== filesEnabled) {
    filesEnabled = enabled;
    filesSync();
  }
}

export async function filesLoad(path) {
  let d;
  try {
    d = await (await fetch('/api/files?path=' + encodeURIComponent(path), { cache: 'no-store' })).json();
  } catch {
    d = { ok: false, message: UNREACHABLE };
  }
  if (!d.ok) {
    if (path) return filesLoad('');  // folder vanished: back to the top
    filesMessage(`Could not open the folder: ${d.message || 'failed'}`, 'err');
    return;
  }
  if (d.path !== filesPath) { selected.clear(); selAnchor = null; }
  filesPath = d.path;
  filesRoot = d.root;
  $('filesZipBtn').href = '/api/files/zip?path=' + encodeURIComponent(d.path);
  const entries = sortEntries(d.entries);
  const key = JSON.stringify([d.path, d.root, filesSort, entries.map((e) => [e.name, e.dir, e.size, e.mtime])]);
  if (key === filesKey && $('filesList').childElementCount) { syncSel(); return; }   // unchanged: keep the rows (and focus)
  filesKey = key;
  const here = new Set(entries.filter((e) => !e.dir).map((e) => joinPath(d.path, e.name)));
  for (const p of [...selected]) if (!here.has(p)) selected.delete(p);   // deleted or moved meanwhile

  const parts = d.path ? d.path.split('/') : [];
  let crumbs = `<button type="button" data-path="" data-folder="" title="${esc(d.root)}">${esc(d.root)}</button>`;
  parts.forEach((p, i) => {
    const to = esc(parts.slice(0, i + 1).join('/'));
    crumbs += `<span>/</span><button type="button" data-path="${to}" data-folder="${to}">${esc(p)}</button>`;
  });
  $('filesCrumbs').innerHTML = crumbs;

  const rows = entries.map((e) => {
    const rel = joinPath(d.path, e.name);
    const p = esc(rel);
    if (e.dir) {
      return `<div class="frow" data-folder="${p}"><span class="fsel-gap" aria-hidden="true"></span><span class="fname"><button type="button" data-open="${p}">📁 ${esc(e.name)}</button></span>`
        + `<span class="facts"><button type="button" class="ficon" data-rename="${p}" title="Rename" aria-label="Rename">${ICONS.edit}</button>`
        + `<a class="ficon" href="/api/files/zip?path=${encodeURIComponent(rel)}" download title="Download as a zip" aria-label="Download as a zip">${ICONS.down}</a></span></div>`;
    }
    const prog = GCODE_RE.test(e.name);
    const box = `<input type="checkbox" class="fsel" data-sel="${p}" aria-label="Select ${esc(e.name)}"${selected.has(rel) ? ' checked' : ''}>`;
    const acts = [
      prog ? `<button type="button" class="ficon" data-info="${p}" title="Details: size, time, tools, does it fit the machine" aria-label="Details">${ICONS.info}</button>` : '',
      prog ? `<button type="button" class="ficon" data-preview="${p}" title="Preview in 3D view" aria-label="Preview in 3D view">${ICONS.view}</button>` : '',
      prog ? `<button type="button" class="ficon" data-load="${p}" title="Send to machine (TNG; it does not start it)" aria-label="Send to machine (TNG; it does not start it)">${ICONS.load}</button>` : '',
      prog ? `<button type="button" class="ficon" data-tune="${p}" title="Feeds &amp; steps: change feeds and step height (saved as a new file)" aria-label="Feeds &amp; steps">${ICONS.tune}</button>` : '',
      `<button type="button" class="ficon" data-move="${p}" title="Move to a folder" aria-label="Move to a folder">${ICONS.move}</button>`,
      `<a class="ficon" href="/api/files/download?path=${encodeURIComponent(rel)}" download title="Download" aria-label="Download">${ICONS.down}</a>`,
      `<button type="button" class="ficon del" data-delete="${p}" title="Delete" aria-label="Delete">${ICONS.del}</button>`,
    ].join('');
    if (prog) {   // a program: its thumbnail and a line of facts (gcodeFill)
      return `<div class="frow gfile" draggable="true" data-file="${p}" data-ver="${e.size}-${e.mtime}" title="${esc(e.name)} – ${fmtDate(e.mtime)} · click for details · drag onto a folder to move it">`
        + `${box}<span class="gthumb pending" aria-hidden="true"></span><span class="fname">${esc(e.name)}</span>`
        + `<span class="facts">${acts}</span><span class="gline">${fmtSize(e.size)}</span></div>`;
    }
    return `<div class="frow" draggable="true" data-file="${p}" title="${esc(e.name)} – ${fmtDate(e.mtime)} · drag onto a folder to move it">${box}<span class="fname">${esc(e.name)}</span>
      <span class="fsize">${fmtSize(e.size)}</span><span class="facts">${acts}</span></div>`;
  });
  $('filesList').innerHTML = rows.join('') || '<div class="files-empty">Empty folder – drop files here</div>';
  gcodeFill();
  gcodeFolder(d.path);
  syncLoadButtons();
  syncSel();
  if (!$('filesMsg').classList.contains('err')) {
    filesMessage(`${d.entries.length} item${d.entries.length === 1 ? '' : 's'} · drop files to upload`, '', true);
  }
}

function uploadOne(url, file, onProgress) {
  // XMLHttpRequest instead of fetch: it reports upload progress for the progress bar.
  return new Promise((resolve) => {
    const x = new XMLHttpRequest();
    x.open('POST', url);
    x.setRequestHeader('X-CNC-Control', '1');
    x.setRequestHeader('Content-Type', 'application/octet-stream');
    x.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(e.loaded / e.total); };
    x.onload = () => {
      try { resolve(JSON.parse(x.responseText)); } catch { resolve({ ok: false, message: `HTTP ${x.status}` }); }
    };
    x.onerror = () => resolve({ ok: false, message: UNREACHABLE });
    x.send(file);
  });
}

/** Load a program of the Files folder in TNG (it does not start it); says how it went. True when loaded. */
async function loadInMachine(path) {
  const name = path.split('/').pop();
  filesMessage(`Loading ${name} into the machine…`);
  const res = await postJson('/api/tng/open', { path });
  const loaded = !!(res.ok && res.loaded);
  filesMessage(loaded ? `Loaded ${name} into the machine: start it there.`
    : res.ok ? `${res.message}: check TNG` : `Could not load ${name} in TNG: ${res.message || 'failed'}`,
  loaded ? 'ok' : 'err');
  return loaded;
}

/** Upload files to the open folder; `load` then loads the (single) program in TNG, as dropped on the lower half. */
async function filesUpload(fileList, load = false) {
  if (filesBusy) return;
  filesBusy = true;
  const folder = filesPath;
  let done = 0, error = null;
  let why = '';   // why a drop on "upload & load" only uploaded
  if (load && (fileList.length !== 1 || !GCODE_RE.test(fileList[0].name))) {
    why = (fileList.length !== 1 ? 'Load one program at a time' : `${fileList[0].name} is not a program`) + ': uploaded only';
    load = false;
  }
  for (const f of fileList) {
    const label = fileList.length > 1 ? `${f.name} (${done + 1}/${fileList.length})` : f.name;
    const url = (overwrite) => `/api/files/upload?path=${encodeURIComponent(folder)}&name=${encodeURIComponent(f.name)}`
      + (overwrite ? '&overwrite=1' : '');
    const progress = (p) => dropState('busy', `Uploading ${label}`, p);
    progress(0);
    let res = await uploadOne(url(false), f, progress);
    if (res.exists) {
      dropState('');
      if (!await ask({ title: 'Replace the file?', text: `"${f.name}" already exists on the Pi.`, ok: 'Replace', danger: true })) continue;
      progress(0);
      res = await uploadOne(url(true), f, progress);
    }
    if (!res.ok) { error = `Could not upload ${f.name}: ${res.message || 'failed'}`; break; }
    done++;
  }
  await filesLoad(folder);
  if (!error && done && load) {
    // Still busy, so no other drop starts while TNG opens it
    const f = fileList[0];
    dropState('busy', `Loading ${f.name} into the machine`, 1);
    const loaded = await loadInMachine(joinPath(folder, f.name.trim()));
    filesBusy = false;
    syncLoadButtons();
    if (loaded) dropState('done', `Uploaded and loaded ${f.name}`);
    else dropState('error', $('filesMsg').textContent);
    return;
  }
  filesBusy = false;
  if (error) {
    dropState('error', error);
    filesMessage(error, 'err');
  } else if (done) {
    const what = done === 1 ? fileList[0].name : `${done} files`;
    dropState(why ? 'error' : 'done', why || `Uploaded ${what}`);
    filesMessage(why || `Uploaded ${what} to ${filesPath || filesRoot}`, why ? 'err' : 'ok');
  }
}

$('filesUploadBtn').addEventListener('click', () => $('filesUploadInput').click());
$('filesMkdirBtn').addEventListener('click', async () => {
  const name = await askText({ title: 'New folder', text: `In ${filesPath || filesRoot}.`, label: 'Name', ok: 'Make' });
  if (!name) return;
  const res = await postJson('/api/files/mkdir', { path: filesPath, name });
  filesMessage(res.ok ? res.message || 'Folder made.' : `Could not make the folder: ${res.message || 'failed'}`, res.ok ? 'ok' : 'err');
  await filesLoad(filesPath);
});
$('filesUploadInput').addEventListener('change', (e) => {
  const files = [...e.target.files];
  e.target.value = '';
  if (files.length) filesUpload(files);
});
filesPanel.addEventListener('click', (e) => {
  if (e.target.matches?.('input.fsel')) { tick(e.target, e.shiftKey); return; }   // not the row's details
  const b = e.target.closest('button');
  if (b) { filesAction(b); return; }
  // A click elsewhere on a program's row (not a link) opens its details
  const row = e.target.closest('.gfile');
  if (row && !e.target.closest('a')) gcodeDetails(row.dataset.file);
});
async function filesAction(b) {
  if (b.dataset.info) gcodeDetails(b.dataset.info);
  else if (b.dataset.path !== undefined) filesLoad(b.dataset.path);
  else if (b.dataset.open) filesLoad(b.dataset.open);
  else if (b.dataset.load) {
    b.disabled = true;
    await loadInMachine(b.dataset.load);
    syncLoadButtons();
  }
  else if (b.dataset.tune) openTuneWindow(b.dataset.tune);
  else if (b.dataset.move) {
    // The keyboard (and phone) way to move a file: name the folder, as dragging the row onto it does
    const path = b.dataset.move;
    const folder = await askText({ title: 'Move to a folder', label: `Folder in ${filesRoot} (empty: ${filesRoot} itself)`,
      value: parentOf(path), ok: 'Move' });
    if (folder === null) return;
    const to = folder.trim().replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
    if (to !== parentOf(path)) moveFile(path, to);
  }
  else if (b.dataset.rename) {
    const path = b.dataset.rename;
    const old = path.split('/').pop();
    const name = await askText({ title: 'Rename the folder', label: 'New name', value: old, ok: 'Rename' });
    if (!name || name === old) return;
    const res = await postJson('/api/files/rename', { path, name });
    filesMessage(res.ok ? res.message || 'Renamed.' : `Could not rename: ${res.message || 'failed'}`, res.ok ? 'ok' : 'err');
    await filesLoad(filesPath);
  }
  else if (b.dataset.preview) {
    const path = b.dataset.preview;
    try {
      const r = await fetch('/api/files/download?inline=1&path=' + encodeURIComponent(path), { cache: 'no-store' });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      openPreview(path.split('/').pop(), await r.text());
      filesMessage('Previewing ' + path.split('/').pop());
    } catch (err) {
      filesMessage(`Could not open it: ${err.message}`, 'err');
    }
  } else if (b.dataset.delete) {
    const path = b.dataset.delete;
    if (!await ask({ title: 'Delete the file?', text: `"${path.split('/').pop()}" is deleted from the Pi. This cannot be undone.`,
      ok: 'Delete', danger: true })) return;
    const res = await postJson('/api/files/delete', { path });
    filesMessage(res.ok ? res.message || 'Deleted.' : `Could not delete: ${res.message || 'failed'}`, res.ok ? 'ok' : 'err');
    await filesLoad(filesPath);
  }
}


// ---------------------------------------------------------------- ticking files (to delete many at once)

const boxes = () => [...$('filesList').querySelectorAll('input.fsel')];

/** A box ticked or unticked by hand; with shift, every file from the last one ticked to this one takes its state. */
function tick(box, range) {
  const all = boxes();
  const from = range && selAnchor ? all.findIndex((b) => b.dataset.sel === selAnchor) : -1;
  const to = all.indexOf(box);
  const span = from >= 0 ? all.slice(Math.min(from, to), Math.max(from, to) + 1) : [box];
  for (const b of span) {
    b.checked = box.checked;
    if (box.checked) selected.add(b.dataset.sel); else selected.delete(b.dataset.sel);
  }
  selAnchor = box.dataset.sel;
  syncSel();
}

/** The bar above the list and the rows follow what is ticked. */
function syncSel() {
  const all = boxes();
  for (const b of all) {
    b.checked = selected.has(b.dataset.sel);
    b.closest('.frow').classList.toggle('selected', b.checked);
  }
  const n = selected.size;
  $('filesSel').hidden = !n;
  $('filesSelCount').textContent = `${n} file${n === 1 ? '' : 's'} selected`;
  const every = $('filesSelAll');
  every.checked = n > 0 && n === all.length;
  every.indeterminate = n > 0 && n < all.length;
}

$('filesSelAll').addEventListener('change', (e) => {
  for (const b of boxes()) if (e.target.checked) selected.add(b.dataset.sel); else selected.delete(b.dataset.sel);
  selAnchor = null;
  syncSel();
});
$('filesSelClear').addEventListener('click', () => { selected.clear(); selAnchor = null; syncSel(); });
$('filesSelDelete').addEventListener('click', async () => {
  const paths = [...selected];
  if (!paths.length) return;
  const names = paths.map((p) => p.split('/').pop());
  const one = paths.length === 1;
  if (!await ask({ title: one ? 'Delete the file?' : `Delete ${paths.length} files?`,
    text: `${one ? `"${names[0]}" is` : `These files are`} deleted from the Pi. This cannot be undone.`
      + (one ? '' : `\n\n${names.join(', ')}`),
    ok: one ? 'Delete' : `Delete ${paths.length} files`, danger: true })) return;
  const btn = $('filesSelDelete');
  btn.disabled = true;
  const failed = [];
  for (const path of paths) {   // one at a time: the Pi's SD card, and a clear message for each that fails
    const res = await postJson('/api/files/delete', { path });
    if (res.ok) selected.delete(path);
    else failed.push(`${path.split('/').pop()} (${res.message || 'failed'})`);
  }
  btn.disabled = false;
  const done = paths.length - failed.length;
  await filesLoad(filesPath);
  filesMessage(failed.length ? `Deleted ${done} of ${paths.length}. Could not delete ${failed.join(', ')}`
    : `Deleted ${done} file${done === 1 ? '' : 's'}`, failed.length ? 'err' : 'ok');
  syncSel();
});

// Moving a file: drag its row onto a folder row, or onto a folder in the path above the list.
const MOVE_TYPE = 'application/x-cnc-file';
let moving = null;   // path of the file being dragged
const isMove = (e) => moving !== null && [...(e.dataTransfer?.types || [])].includes(MOVE_TYPE);
const moveTarget = (e) => {
  const t = e.target.closest?.('[data-folder]');
  return t && filesPanel.contains(t) ? t : null;
};
const parentOf = (p) => p.split('/').slice(0, -1).join('/');
const clearMoveOver = () => filesPanel.querySelectorAll('.move-over').forEach((el) => el.classList.remove('move-over'));
filesPanel.addEventListener('dragstart', (e) => {
  const row = e.target.closest?.('[data-file]');
  if (!row) return;
  moving = row.dataset.file;
  e.dataTransfer.setData(MOVE_TYPE, moving);
  e.dataTransfer.setData('text/plain', moving.split('/').pop());
  e.dataTransfer.effectAllowed = 'move';
  row.classList.add('dragging');
});
filesPanel.addEventListener('dragend', (e) => {
  e.target.closest?.('[data-file]')?.classList.remove('dragging');
  moving = null;
  clearMoveOver();
});
filesPanel.addEventListener('dragover', (e) => {
  if (!isMove(e)) return;
  const t = moveTarget(e);
  clearMoveOver();
  if (!t || t.dataset.folder === parentOf(moving)) { e.dataTransfer.dropEffect = 'none'; return; }
  e.preventDefault();
  e.dataTransfer.dropEffect = 'move';
  t.classList.add('move-over');
});
filesPanel.addEventListener('dragleave', (e) => {
  if (isMove(e) && !filesPanel.contains(e.relatedTarget)) clearMoveOver();
});
filesPanel.addEventListener('drop', async (e) => {
  if (!isMove(e)) return;
  e.preventDefault();
  e.stopPropagation();
  clearMoveOver();
  const t = moveTarget(e);
  const path = moving;
  moving = null;
  if (!t || t.dataset.folder === parentOf(path)) return;
  moveFile(path, t.dataset.folder);
});

/** Move a file into a folder (both relative to the Files folder; '' = the folder itself), asking before it replaces one. */
async function moveFile(path, to) {
  const name = path.split('/').pop();
  const send = async (overwrite) => {
    return postJson('/api/files/move', { path, to, overwrite });
  };
  let res = await send(false);
  if (res.exists) {
    if (!await ask({ title: 'Replace the file?', text: `"${name}" already exists in ${to || filesRoot}.`, ok: 'Replace', danger: true })) return;
    res = await send(true);
  }
  await filesLoad(filesPath);
  filesMessage(res.ok ? res.message || 'Moved.' : `Could not move: ${res.message || 'failed'}`, res.ok ? 'ok' : 'err');
}

// Drag & drop onto the right panel, whichever tab it shows. dragenter/dragleave also fire
// for every child element, so count them to know when the pointer really left the panel.
const sidePanel = $('sidePanel');
const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes('Files');
let dragDepth = 0;
// The overlay is split: the top half uploads, the bottom half uploads and loads the program in TNG.
// The browser tells how many files are dragged but not their names, so "not a program" waits for the drop.
const dropZoneAt = (e) => {
  if (filesPanel.hasAttribute('data-load-off')) return 'upload';
  const r = filesPanel.querySelector('.files-drop').getBoundingClientRect();
  return e.clientY >= r.top + r.height / 2 ? 'load' : 'upload';
};
const setDropZone = (zone) => {
  if (zone) filesPanel.dataset.zone = zone;
  else delete filesPanel.dataset.zone;
};
/** Grey out the "upload & load" half, with the reason, when TNG can't take a program or several files are dragged. */
const syncDropLoad = (e) => {
  const off = tngLoad || ((e.dataTransfer.items?.length || 1) > 1 ? 'One program at a time: drop above to upload' : '');
  filesPanel.toggleAttribute('data-load-off', !!off);
  const sub = off || 'Then opens it in TNG (it does not start)';
  if ($('filesDropLoadSub').textContent !== sub) $('filesDropLoadSub').textContent = sub;
  setDropZone(dropZoneAt(e));
};
sidePanel.addEventListener('dragenter', (e) => {
  if (!hasFiles(e) || filesBusy || !filesEnabled) return;
  e.preventDefault();
  if (dragDepth++ === 0) {
    if (ctx.activeTab() !== 'files') ctx.setTab('files');
    $('filesDropUpSub').textContent = `To ${filesPath || filesRoot}`;
    dropState('over');
    syncDropLoad(e);
  }
});
sidePanel.addEventListener('dragover', (e) => {
  if (!hasFiles(e) || filesBusy || !filesEnabled) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = 'copy';
  syncDropLoad(e);
});
sidePanel.addEventListener('dragleave', (e) => {
  if (!hasFiles(e) || filesBusy || !filesEnabled) return;
  if (--dragDepth <= 0) {
    dragDepth = 0;
    setDropZone('');
    if (filesPanel.dataset.drop === 'over') dropState('');
  }
});
sidePanel.addEventListener('drop', (e) => {
  if (!hasFiles(e) || !filesEnabled) return;
  e.preventDefault();
  dragDepth = 0;
  const load = dropZoneAt(e) === 'load';
  setDropZone('');
  const files = [...e.dataTransfer.files];
  if (files.length) filesUpload(files, load);
  else if (filesPanel.dataset.drop === 'over') dropState('');
});
// A file dropped next to the panel would make the browser open it and leave the dashboard.
window.addEventListener('dragover', (e) => { if (hasFiles(e)) e.preventDefault(); });
window.addEventListener('drop', (e) => { if (hasFiles(e)) e.preventDefault(); });
// Pick up files added on the Pi itself every now and then.
setInterval(() => {
  if (filesEnabled && ctx.activeTab() === 'files' && !filesBusy && document.visibilityState === 'visible') filesLoad(filesPath);
}, 15000);

export const getTngLoad = () => tngLoad;
export const getFilesPath = () => filesPath;

/** ctx: {activeTab(), savedTab(), setTab(tab)}: the right panel's tabs, which the app runs. */
export function initFiles(c) {
  ctx = c;
  const sort = $('filesSort');
  sort.value = filesSort;
  sort.addEventListener('change', () => {
    filesSort = SORTS[sort.value] ? sort.value : 'name';
    try { localStorage.setItem('obs.filesSort', filesSort); } catch { /* ignore */ }
    filesLoad(filesPath);
  });
  initGcodeInfo({ path: () => filesPath, active: () => ctx.activeTab() === 'files', syncLoad: syncLoadButtons, action: filesAction });
}
