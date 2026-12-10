// Plays the server's MJPEG stream (/api/camera.mjpg) in an <img>, reading it with fetch
// instead of giving the <img> the stream's address: a browser doesn't say when an MJPEG
// <img> gets a new frame, so this is the only way to count the frames that really arrive.
//
//   const stop = playMjpeg(img, url, { onFps, onFail });
//   onFps(fps, idleMs): about twice a second; frames per second over the last 2 s, and how
//                       long ago the last frame came (before the first one: how long ago the
//                       stream was opened, so a stream that never delivers a frame is caught too).
//   onFail(why):        the stream broke off or ended (not called after stop()).

const WINDOW_MS = 2000;
const MAX_HEADER = 4096;            // bytes a part's headers may take before the stream is called broken
const MAX_FRAME = 8 * 1024 * 1024;  // largest frame accepted
const decoder = new TextDecoder();

export function playMjpeg(img, url, { onFps = () => {}, onFail = () => {} } = {}) {
  const ctl = new AbortController();
  const arrived = [];        // times of the frames in the last WINDOW_MS
  const opened = performance.now();
  let lastFrame = 0;
  let shown = null;         // object URL of the frame in the <img>
  let stopped = false;

  const report = () => {
    const now = performance.now();
    while (arrived.length && now - arrived[0] > WINDOW_MS) arrived.shift();
    onFps(arrived.length * 1000 / WINDOW_MS, now - (lastFrame || opened));
  };
  const timer = setInterval(report, 500);

  const show = (jpeg) => {
    const now = performance.now();
    arrived.push(now);
    lastFrame = now;
    const old = shown;
    shown = URL.createObjectURL(new Blob([jpeg], { type: 'image/jpeg' }));
    img.src = shown;
    if (old) URL.revokeObjectURL(old);
  };

  (async () => {
    const res = await fetch(url, { cache: 'no-store', signal: ctl.signal });
    if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);
    const reader = res.body.getReader();
    // One growing receive buffer: live bytes are buf[start..end]. A chunk is copied in once, a frame is
    // read out of it (Blob copies it) without slicing, and the rest stays where it is.
    let buf = new Uint8Array(256 * 1024);
    let start = 0;
    let end = 0;
    for (;;) {
      const { value, done } = await reader.read();
      if (done) throw new Error('the stream ended');
      if (end + value.length > buf.length) {
        if (start) { buf.copyWithin(0, start, end); end -= start; start = 0; }
        if (end + value.length > buf.length) {
          const grown = new Uint8Array(Math.max(buf.length * 2, end + value.length));
          grown.set(buf.subarray(0, end));
          buf = grown;
        }
      }
      buf.set(value, end);
      end += value.length;
      // Each part: "--frame\r\nContent-Type: image/jpeg\r\nContent-Length: N\r\n\r\n" + N bytes + "\r\n"
      for (;;) {
        const head = headerEnd(buf, start, end);
        if (head < 0) {
          if (end - start > MAX_HEADER) throw new Error('a frame without a header');
          break;
        }
        const m = /content-length:\s*(\d+)/i.exec(decoder.decode(buf.subarray(start, head)));
        if (!m) throw new Error('a frame without Content-Length');
        const size = +m[1];
        if (size > MAX_FRAME) throw new Error('a frame that is too large');
        if (end < head + 4 + size) break;
        show(buf.subarray(head + 4, head + 4 + size));
        start = head + 4 + size;
        if (start === end) start = end = 0;
      }
    }
  })().catch((e) => {
    if (!stopped) onFail(e?.message || String(e));
  }).finally(() => {
    clearInterval(timer);
    if (!stopped) report();
  });

  return () => {
    stopped = true;
    clearInterval(timer);
    ctl.abort();
    if (shown) URL.revokeObjectURL(shown);
    img.removeAttribute('src');
  };
}

/** Index (in b, from `from` up to `to`) of the "\r\n\r\n" that ends a part's headers, or -1. */
function headerEnd(b, from, to) {
  for (let i = from; i + 3 < to; i++) {
    if (b[i] === 13 && b[i + 1] === 10 && b[i + 2] === 13 && b[i + 3] === 10) return i;
  }
  return -1;
}

const RETRY_MS = 3000;       // wait before a broken stream is opened again
const STALLED_MS = 2000;     // no frame for this long: the fps readout says so and turns red
const DEAD_MS = 10000;       // no frame for this long: the connection is dead, open a new one

/**
 * The camera's life cycle on a page: open the stream when the page wants it, close it when it doesn't
 * (the server's ffmpeg only runs while a stream is open), show the frames per second, open a new
 * stream 3 s after one breaks or goes quiet. It holds the one stream connection and never another.
 *
 *   const cam = cameraPlayer({ img, fpsEl, url: (t) => `/api/camera.mjpg?cam=1&t=${t}`,
 *                              shouldStream: () => visible && enabled,
 *                              onState: (what, why) => ... });
 *   url(t):        the stream's address; t is the time it is opened (keeps the browser from reusing one).
 *   shouldStream(): whether a stream should be open now; call sync() whenever the answer may have changed.
 *   onState('failed', why): a stream broke off and a new one is tried in 3 s (only while shouldStream()).
 *
 * Returns { sync, start, stop, restart, choose, opened, playing, active }:
 *   sync()     opens or closes the stream to match shouldStream().
 *   start()    opens a stream now (closing the one playing); stop() closes it and cancels a pending retry.
 *   restart()  start() only if a stream is playing now (its address changed).
 *   choose()   stop() then sync(): the address changed to another camera.
 *   opened     when (ms since 1970) the current stream was opened, 0 before the first.
 *   playing    a stream is open; active: playing, or a retry is pending.
 */
export function cameraPlayer({ img, fpsEl, url, shouldStream, onState = () => {} }) {
  let opened = 0;
  let retry = null;
  let stream = null;      // stops the stream that is playing

  function showFps(fps, idleMs) {
    const stalled = idleMs > STALLED_MS;
    fpsEl.hidden = false;
    fpsEl.textContent = stalled ? `No frame for ${Math.round(idleMs / 1000)} s`
      : `${fps < 10 ? fps.toFixed(1) : Math.round(fps)} fps`;
    fpsEl.classList.toggle('bad', stalled || fps < 1);
    // The server sends a frame at least every 2 s, so a connection this quiet is dead: open a new one.
    if (idleMs > DEAD_MS && stream) { stream(); failed('no frame for 10 s'); }
  }
  function start() {
    clearTimeout(retry);
    retry = null;
    stream?.();
    opened = Date.now();
    img.hidden = false;
    fpsEl.hidden = true;
    stream = playMjpeg(img, url(opened), { onFps: showFps, onFail: failed });
  }
  function stop() {
    clearTimeout(retry);
    retry = null;
    stream?.();
    stream = null;
    img.hidden = true;
    fpsEl.hidden = true;
  }
  function failed(why) {
    stream = null;
    fpsEl.hidden = true;
    if (!shouldStream()) return;
    img.hidden = true;
    onState('failed', why);
    retry = setTimeout(start, RETRY_MS);
  }
  function sync() {
    const want = shouldStream();
    const streaming = !!(stream || retry);   // playing, or about to try again
    if (want && !streaming) start();
    else if (!want && streaming) stop();
  }
  return {
    sync, start, stop,
    restart() { if (stream) start(); },
    choose() { stop(); sync(); },
    get opened() { return opened; },
    get playing() { return !!stream; },
    get active() { return !!(stream || retry); },
  };
}
