// The /camera page: one camera's live picture, its status and the buttons to switch camera.
import { cameraPlayer } from './mjpeg.js';
import { viewerQuery, watchVersion } from './nav.js';
import './log.js';   // errors on this page reach the server log
{
  const $ = (id) => document.getElementById(id);
  const cam = $('cam');
  const fpsEl = $('fps');
  let enabled = true;  // the server has a camera (known after the first status poll)
  let camN = +new URLSearchParams(location.search).get('cam') || 1;   // which camera: 1, 2...
  let pickKey = '';    // the cameras the buttons were made for

  // ---- the stream (the server's ffmpeg only runs while a stream is open, so it is
  //      closed when the tab is hidden, like the dashboard does): mjpeg.js's cameraPlayer
  const player = cameraPlayer({
    img: cam, fpsEl,
    url: (t) => `/api/camera.mjpg?cam=${camN}&t=${t}`,
    shouldStream: () => enabled && document.visibilityState === 'visible',
    onState: (what) => { if (what === 'failed') setState('nosignal', 'Camera stream lost – retrying…'); },
  });
  document.addEventListener('visibilitychange', player.sync);

  // ---- status: whether the camera really delivers a picture (the stream shows a dark
  //      placeholder frame while it doesn't), and the machine's name for the title
  function setState(state, text) {
    document.body.dataset.state = state;
    if (text) $('msg').textContent = text;
  }
  async function poll() {
    try {
      const s = await (await fetch('/api/state?only=cameras,camera,machine_name,update&' + viewerQuery('camera'), { cache: 'no-store' })).json();
      watchVersion(s);
      // Every camera (state.cameras), or camera 1 alone from an older server
      const list = Array.isArray(s.cameras) ? s.cameras
        : [{ n: 1, name: 'Camera', on: !!s.camera, live: !!s.camera?.live }];
      const now = list.find((c) => c.n === camN);
      const name = (s.machine_name || 'Camera') + (list.length > 1 && now ? ' · ' + now.name : '');
      document.title = name + ' – camera';
      $('name').textContent = name;
      showPick(list);
      enabled = !!now?.on;
      player.sync();
      if (!now) setState('nosignal', list.length ? `No camera ${camN}: choose one above` : 'No camera on this machine');
      else if (!enabled) setState('nosignal', now.problem || 'No camera on this machine');
      else if (now.live) setState('live');
      else if (Date.now() - player.opened > 4000) setState('nosignal', 'No camera signal');
      else setState('connecting', 'Connecting…');
    } catch {
      if (Date.now() - player.opened > 4000) setState('nosignal', 'Server unreachable – retrying…');
    }
    setTimeout(poll, document.visibilityState === 'visible' ? 2000 : 10000);
  }

  // ---- the camera buttons (two or more cameras): switching keeps the page, its address says which
  function showPick(list) {
    const key = list.map((c) => c.n + ':' + c.name).join('|');
    if (key !== pickKey) {
      pickKey = key;
      $('pick').replaceChildren(...(list.length > 1 ? list : []).map((c) => {
        const b = document.createElement('button');
        b.type = 'button';
        b.dataset.cam = c.n;
        b.textContent = c.name;
        b.title = 'Show ' + c.name;
        return b;
      }));
      $('pick').hidden = list.length < 2;
    }
    for (const b of $('pick').children) b.classList.toggle('on', +b.dataset.cam === camN);
  }
  $('pick').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-cam]');
    if (!b || +b.dataset.cam === camN) return;
    camN = +b.dataset.cam;
    history.replaceState(null, '', location.pathname + '?cam=' + camN);
    for (const x of $('pick').children) x.classList.toggle('on', +x.dataset.cam === camN);
    setState('connecting', 'Connecting…');
    enabled = true;
    player.choose();
  });
  $('pick').addEventListener('dblclick', (e) => e.stopPropagation());   // quick switching isn't full screen

  // ---- fullscreen on a double-click (or double-tap), and a bar that hides itself
  const toggleFull = () => {
    if (document.fullscreenElement) document.exitFullscreen();
    else $('view').requestFullscreen?.().catch(() => {});
  };
  $('view').addEventListener('dblclick', toggleFull);
  // The same from the keyboard (not while a field or the camera choice has the keys)
  document.addEventListener('keydown', (e) => {
    if ((e.key === 'f' || e.key === 'F') && !e.ctrlKey && !e.metaKey && !e.altKey
        && !/^(INPUT|SELECT|TEXTAREA|BUTTON)$/.test(e.target.tagName)) toggleFull();
  });
  let quiet = null;
  function wake() {
    document.body.classList.remove('quiet');
    clearTimeout(quiet);
    quiet = setTimeout(() => document.body.classList.add('quiet'), 4000);
  }
  ['mousemove', 'touchstart', 'keydown'].forEach((ev) => document.addEventListener(ev, wake, { passive: true }));
  if (!matchMedia('(hover: hover)').matches) $('hint').textContent = 'Double-tap for full screen';

  wake();
  player.sync();
  poll();
}
