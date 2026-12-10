// The dashboard's camera panel: the stream (mjpeg.js's cameraPlayer, shared with the camera page), the pick between
// several cameras, Hide, full screen, and what it says while there is no picture.
import { cameraPlayer } from './mjpeg.js';
import { log } from './log.js';
import { $ } from './util.js';
import { dash } from './dash-state.js';

const camPanel = $('camPanel');
const camImg = $('camImg');
const camToggle = $('camToggleBtn');
let camEnabled = false;   // server has a camera to stream
let camViewOn = false;    // Settings: show the camera on the dashboard (from the first update)
let camWanted = true;     // this browser hasn't folded it away (Hide)
let liveDown = false;     // the live updates stopped; the camera waits so its connection is free
// With several cameras on the dashboard, the panel shows one at a time, picked with the buttons in
// its header; this browser remembers which (camPick: its number, 1, 2...).
let camPick = 1;
let camPickKey = '';      // the cameras the buttons were made for (numbers and names)

try { camWanted = localStorage.getItem('obs.camHidden') !== '1'; } catch { /* storage unavailable */ }
try { camPick = +localStorage.getItem('obs.camPick') || 1; } catch { /* storage unavailable */ }

const camFps = $('camFps');

const CAM_PANEL_FPS = 5;   // the small panel needs no more frames than this; full screen gets every one

// The stream's life cycle (open/close, fps readout, retry) is mjpeg.js's cameraPlayer, shared with camera.html.
export const camPlayer = cameraPlayer({
  img: camImg,
  fpsEl: camFps,
  url: (t) => {
    const rate = document.fullscreenElement === camPanel ? '' : `&fps=${CAM_PANEL_FPS}`;
    return `/api/camera.mjpg?cam=${camPick}${rate}&t=${t}`;
  },
  shouldStream: () => camShouldStream(),
  onState(what, why) {
    if (what !== 'failed') return;
    camMessage('nosignal', CAM_BROKEN, 'The picture broke off. Trying again…');
    log.warn(`camera stream failed after ${Math.round((Date.now() - camPlayer.opened) / 1000)} s (${why}), retrying in 3 s`);
  },
});

export function camShouldStream() {
  return camViewOn && camEnabled && camWanted && document.visibilityState === 'visible' && !liveDown;
}

export function camSync() {
  // Shown whenever Settings says so, also without a camera: then it says why there's no picture.
  camPanel.hidden = !camViewOn;
  camPanel.classList.toggle('collapsed', !camWanted);
  camToggle.textContent = camWanted ? 'Hide' : 'Show';
  camToggle.classList.toggle('active', camWanted);
  $('camFullBtn').hidden = !camWanted || !camEnabled;
  camPlayer.sync();
}

const CAM_BROKEN = "Camera connection doesn't work";

// Written only when it changes: camUpdate runs with every state update.
function camMessage(state, title, detail = '') {
  if (camPanel.dataset.state !== state) camPanel.dataset.state = state;
  if ($('camMsgTitle').textContent !== title) $('camMsgTitle').textContent = title;
  if ($('camMsgDetail').textContent !== detail) $('camMsgDetail').textContent = detail;
}

/** The cameras from a state update (state.cameras). */
const camList = (s) => Array.isArray(s.cameras) ? s.cameras : [];

/** The panel's title and, with two or more cameras on the dashboard, a button for each on the picture. */
function camHeader(all, shown) {
  const key = shown.map((c) => `${c.n}:${c.name}`).join('|');
  if (key !== camPickKey) {
    camPickKey = key;
    const pick = $('camPick');
    pick.replaceChildren(...(shown.length > 1 ? shown : []).map((c) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.dataset.cam = c.n;
      b.textContent = c.name;
      b.title = `Show ${c.name}`;
      return b;
    }));
    pick.hidden = shown.length < 2;
  }
  for (const b of $('camPick').children) b.classList.toggle('active', +b.dataset.cam === camPick);
  // One camera of several on the dashboard: its name says which
  const one = all.length > 1 && shown.length === 1 ? shown[0].name : '';
  if ($('camTitle').textContent !== (one || 'Camera')) $('camTitle').textContent = one || 'Camera';
}

export function camUpdate(s) {
  const all = camList(s);
  const shown = all.filter((c) => c.view !== false);
  if (!shown.some((c) => c.n === camPick) && shown.length) camChoose(shown[0].n, false);
  const cam = shown.find((c) => c.n === camPick);
  camHeader(all, shown);
  const view = shown.length > 0;
  const enabled = !!cam?.on;
  if (view !== camViewOn || enabled !== camEnabled) {
    camViewOn = view;
    camEnabled = enabled;
    camSync();
  }
  if (!view || !camWanted) { if (camPanel.dataset.state !== 'off') camPanel.dataset.state = 'off'; return; }
  // The server streams a placeholder frame while there's no picture; it reports
  // whether the camera really delivers images in every state update.
  if (!enabled) camMessage('nosignal', CAM_BROKEN, cam?.problem || 'The server has no camera.');
  else if (camImg.hidden) camMessage('nosignal', CAM_BROKEN, 'The picture broke off. Trying again…');
  else if (cam.live) { if (camPanel.dataset.state !== 'live') camPanel.dataset.state = 'live'; }
  else if (Date.now() - camPlayer.opened > 4000) {
    camMessage('nosignal', CAM_BROKEN, 'No picture from the camera. Check its cable; the dashboard keeps trying.');
  } else camMessage('connecting', 'Connecting to the camera…');
}

/** Show camera n in the panel (remembered in this browser when the user picked it). */
function camChoose(n, remember = true) {
  if (n === camPick) return;
  camPick = n;
  if (remember) try { localStorage.setItem('obs.camPick', String(n)); } catch { /* ignore */ }
  for (const b of $('camPick').children) b.classList.toggle('active', +b.dataset.cam === camPick);
  if (camPlayer.active) {
    camMessage('connecting', 'Connecting to the camera…');
    camPlayer.choose();
  }
}

$('camPick').addEventListener('click', (e) => {
  const b = e.target.closest('button[data-cam]');
  if (!b) return;
  camChoose(+b.dataset.cam);
  if (dash.state.cameras) camUpdate(dash.state);   // its status and problem right away, not at the next update
});
$('camPick').addEventListener('dblclick', (e) => e.stopPropagation());   // not full screen: quick switching
camToggle.addEventListener('click', () => {
  camWanted = !camWanted;
  try { localStorage.setItem('obs.camHidden', camWanted ? '0' : '1'); } catch { /* ignore */ }
  camSync();
});
$('camFullBtn').addEventListener('click', () => {
  if (document.fullscreenElement) document.exitFullscreen();
  else camPanel.requestFullscreen?.().catch(() => {});
});
$('camView').addEventListener('dblclick', () => { if (camEnabled) $('camFullBtn').click(); });
// In full screen the button takes you back (as do Esc and a double-click); Hide makes no sense there.
document.addEventListener('fullscreenchange', () => {
  const full = document.fullscreenElement === camPanel;
  $('camFullBtn').textContent = full ? 'Exit full screen' : 'Full';
  $('camFullBtn').title = full ? 'Back to the dashboard (Esc)' : 'Full screen';
  camToggle.hidden = full;
  camPlayer.restart();   // full screen asks for every frame, the panel for fewer
});
// Don't keep a video stream running from the Pi for a background tab.
document.addEventListener('visibilitychange', camSync);

/** The live updates stopped: free the camera's connection for the reconnect. */
export function camLiveLost() {
  liveDown = true;
  if (camPlayer.active) camPlayer.stop();
}

/** The live updates are back: reopen the stream that was closed. */
export function camLiveBack() {
  liveDown = false;
  camSync();
}

/** The live connection (re)opened: after a server restart the old stream is dead, reopen it (not one that
 *  visibilitychange has just opened as the tab came back). */
export function camLiveOpen() {
  if (camShouldStream() && !camPlayer.playing) camPlayer.start();
}
