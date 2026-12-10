// Settings > Camera: each one's name, device, size, frame rate and whether the dashboard shows it; add and
// remove; which one takes the Telegram photos and the timelapse. The whole list is saved at each change.
import { ask } from './dialog.js';
import { getAnchor, setAnchor, limit, listSave, onRender, redraw, setMessage, settingsLoad } from './settings-core.js';
import { $, esc } from './util.js';

let camList = [];    // as last saved: [{n, name, device, size, fps, view, command}]
let camPhotos = 1;   // the camera (1, 2...) for the photos and the timelapse
let camMax = 4;

const camOptions = (opts, value) => opts.map(([v, l]) =>
  `<option value="${esc(v)}"${String(v) === String(value ?? '') ? ' selected' : ''}>${esc(l)}</option>`).join('');

/** The devices a camera can use: automatic, those found on the Pi, Off; one chosen but unplugged stays listed. */
function camDevices(c, found) {
  const opts = [['auto', c.n === 1 ? 'Automatic (first camera found)' : 'Automatic (a camera no other one uses)'],
    ...found.map((f) => [f.path, f.label]), ['none', 'Off']];
  if (!opts.some(([v]) => v === c.device)) opts.splice(opts.length - 1, 0, [c.device, c.device + ' (not connected)']);
  return opts;
}

onRender((d) => {
  camList = d.camera_list || [];
  camPhotos = d.camera_photos || 1;
  camMax = d.camera_max || camMax;
  const found = d.cameras || [];
  const def = d.camera_default || {};
  const many = camList.length > 1;
  const nameMax = limit('camera_name', 24);
  const remove = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>';
  redraw($('camSet'), () => { $('camSet').innerHTML = camList.map((c, i) => {
    const sizes = [['', `Default (${def.size})`], ...(d.camera_sizes || []).map((v) => [v, v])];
    const rates = [['', `Default (${def.fps} fps)`], ...(d.camera_fps || []).map((v) => [v, `${v} fps`])];
    return `<li data-i="${i}">`
      + `<div class="set-row"><label for="camName${i}">Camera ${c.n}</label>`
      + `<input id="camName${i}" data-f="name" value="${esc(c.name)}" maxlength="${esc(nameMax)}" spellcheck="false">`
      + (many && !c.command ? `<button class="icon-btn" type="button" data-act="remove" title="Remove this camera" aria-label="Remove camera ${esc(c.n)}">${remove}</button>` : '')
      + '</div>'
      + `<div class="set-row"><label for="camDev${i}">Device</label>`
      + (c.command ? `<select id="camDev${i}" disabled><option>Custom command, set on the server</option></select>`
        : `<select id="camDev${i}" data-f="device">${camOptions(camDevices(c, found), c.device)}</select>`)
      + '</div>'
      + (c.command ? '' : '<div class="cam-set-pair">'
        + `<div class="set-row"><label for="camSize${i}">Size</label><select id="camSize${i}" data-f="size">${camOptions(sizes, c.size)}</select></div>`
        + `<div class="set-row"><label for="camFps${i}">Frame rate</label><select id="camFps${i}" data-f="fps">${camOptions(rates, c.fps)}</select></div>`
        + '</div>')
      + `<label class="set-check"><input type="checkbox" data-f="view"${c.view ? ' checked' : ''}> On the dashboard</label>`
      + '</li>';
    }).join(''); });
  $('camAddBtn').hidden = !d.has_camera || camList.length >= camMax;
  $('camRescanBtn').disabled = !d.has_camera;
  $('camPhotosRow').hidden = !many;
  $('camPhotos').innerHTML = camOptions(camList.map((c) => [c.n, c.name]), camPhotos);
  $('camUsbHelp').hidden = !many;
  $('camHint').textContent = d.camera_note ? `Cameras unavailable: ${d.camera_note}.`
    : `${found.length} camera${found.length === 1 ? '' : 's'} found on the Pi. The choices are kept when the Pi restarts.`;
  // The camera without the dashboard, and the addresses for other programs (Home Assistant...)
  const origin = esc(location.origin);
  $('camUrls').hidden = !d.has_camera;
  $('camUrls').innerHTML = `On its own: <a href="/camera" target="_blank">${origin}/camera</a>. `
    + `For Home Assistant and other programs (no password): stream <code>${origin}/api/camera.mjpg</code>, `
    + `still picture <code>${origin}/api/camera.jpg</code>`
    + (many ? `; add <code>?cam=2</code> for camera 2 (the same on /camera)` : '') + '. See the README.';
});

/** Save the camera list (and the camera for photos); the server answers with the new settings. */
function camSave(list, photos = camPhotos) {
  if ($('camSet').contains(getAnchor())) setAnchor($('camSet'));   // the list is drawn again: the message goes below it
  return listSave({
    camera_list: list.map(({ name, device, size, fps, view }) => ({ name, device, size, fps, view })),
    camera_photos: photos,
  });
}

$('camRescanBtn').addEventListener('click', async () => {
  const at = getAnchor();
  const d = await settingsLoad();
  if (!d) return;
  const n = (d.cameras || []).length;
  setMessage(`${n} camera${n === 1 ? '' : 's'} found on the Pi`, 'ok', at);
});
$('camSet').addEventListener('change', (e) => {
  const f = e.target.dataset.f;
  const li = e.target.closest('li[data-i]');
  if (!f || !li) return;
  const list = camList.map((c) => ({ ...c }));
  const c = list[li.dataset.i];
  c[f] = f === 'view' ? e.target.checked : f === 'fps' ? (+e.target.value || null)
    : f === 'size' ? (e.target.value || null) : e.target.value.trim();
  camSave(list);
});
$('camSet').addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && e.target.dataset.f === 'name') e.target.blur();   // saves it (change)
});
$('camSet').addEventListener('click', async (e) => {
  const btn = e.target.closest('button[data-act="remove"]');
  if (!btn) return;
  const i = +btn.closest('li').dataset.i;
  const gone = camList[i];
  if (!await ask({ title: `Remove ${gone.name}?`, text: 'Its settings are forgotten; the cameras after it move up one number.',
    ok: 'Remove', danger: true })) return;
  const list = camList.filter((_, k) => k !== i);
  // The camera for photos keeps being the same one (or camera 1 when it is the one removed)
  const photos = camPhotos === i + 1 ? 1 : camPhotos > i + 1 ? camPhotos - 1 : camPhotos;
  camSave(list, photos);
});
$('camAddBtn').addEventListener('click', () => {
  const n = camList.length + 1;
  camSave([...camList, { name: `Camera ${n}`, device: 'auto', size: null, fps: null, view: true }]);
});
$('camPhotos').addEventListener('change', (e) => camSave(camList, +e.target.value));
