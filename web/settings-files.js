// Settings > Files: the folder shown in the Files tab, typed or chosen with the folder picker (Browse…).
// The picker lists folders on the Pi, by name only (/api/folders), to choose the folder without typing it.
import { sentence, UNREACHABLE } from './msg.js';
import { onRender, setAnchor, settingsSave } from './settings-core.js';
import { $, esc } from './util.js';

let filesDir = '';

onRender((d) => {
  filesDir = d.files_dir || '';
  if (document.activeElement !== $('filesDirInput')) $('filesDirInput').value = filesDir;
  $('filesDirResetBtn').disabled = !d.files_dir_set;
  $('filesDirResetBtn').title = d.files_dir_set ? `Back to the folder given when the server starts: ${d.files_default || 'none'}`
    : 'This is already the default folder (--files-dir)';
  $('filesDirHint').textContent = d.files_dir_set ? `Chosen here; kept when the Pi restarts. Default: ${d.files_default || 'none'}.`
    : 'The default folder (--files-dir).';
});

const filesDirSave = (folder) => settingsSave({ files_dir: folder }, false);   // what was typed stays to be corrected
$('filesDirForm').addEventListener('submit', (e) => {
  e.preventDefault();
  filesDirSave($('filesDirInput').value);
});

// ---------------------------------------------------------------- folder picker

const folderDlg = $('folderDlg');
let folderAt = '';

async function folderShow(path) {
  $('folderUse').disabled = true;   // only a folder that was listed can be used (not '', which means "the default")
  let d;
  try {
    d = await (await fetch('/api/folders' + (path ? '?path=' + encodeURIComponent(path) : ''), { cache: 'no-store' })).json();
  } catch {
    d = { ok: false, message: UNREACHABLE };
  }
  if (!d.ok) {
    const msg = sentence(d.message || 'Cannot open that folder');
    if (path) await folderShow('');   // the start folder, so Home, the drives and Whole disk are always there
    $('folderMsg').textContent = msg;
    return;
  }
  $('folderMsg').textContent = '';
  folderAt = d.path;
  $('folderUse').disabled = false;
  $('folderPath').textContent = d.path;
  $('folderPlaces').innerHTML = d.places.map((p) =>
    `<button class="vbtn toggle${p.path === d.path ? ' active' : ''}" type="button" data-folder="${esc(p.path)}">${esc(p.name)}</button>`).join('');
  const icon = (d) => `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${d}"/></svg>`;
  const up = d.parent
    ? `<button class="frow" type="button" data-folder="${esc(d.parent)}">${icon('M12 19V5M5 12l7-7 7 7')}<span class="fname">Up one level</span></button>` : '';
  // A plain list of buttons (not a listbox: it would need arrow keys, and holds the Up button and a message too)
  $('folderList').innerHTML = up + (d.dirs.length
    ? d.dirs.map((n) => `<button class="frow" type="button" data-folder="${esc(d.path.replace(/[\\/]$/, '') + (d.path.includes('\\') ? '\\' : '/') + n)}">`
      + `${icon('M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z')}<span class="fname">${esc(n)}</span></button>`).join('')
    : '<p class="files-empty">No folders inside</p>');
  $('folderList').scrollTop = 0;
}

$('filesDirBrowseBtn').addEventListener('click', () => {
  folderDlg.showModal();
  folderShow($('filesDirInput').value.trim() || filesDir);
});
folderDlg.addEventListener('click', (e) => {
  const b = e.target.closest('[data-folder]');
  if (b) folderShow(b.dataset.folder);
});
$('folderCancel').addEventListener('click', () => folderDlg.close());
$('folderUse').addEventListener('click', () => {
  folderDlg.close();
  setAnchor($('filesDirBrowseBtn'));   // the message goes in the Files card, not in the closed dialog
  $('filesDirInput').value = folderAt;
  filesDirSave(folderAt);
});
$('filesDirResetBtn').addEventListener('click', () => filesDirSave(''));
