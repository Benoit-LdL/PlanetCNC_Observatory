// The live connection to the server: the state, about ten times a second, over one stream (shared by the
// browser's tabs), a watchdog that reconnects when updates stop, and rest for a tab that stays hidden.
import { log } from './log.js';
import { viewerQuery } from './nav.js';
import { openLiveStream } from './live-stream.js';

const STALL_MS = 6000;     // the server sends at least one update a second
let lastMessage = 0;
let liveDownSince = null;  // when the live updates stopped (null: they are coming)
let hooks = null;          // what the app does with them: see startLive

/** Live updates stopped: show it, log it once, and free the camera's connection for the reconnect. */
function connectionLost(why) {
  const first = !liveDownSince;
  if (first) {
    liveDownSince = Date.now();
    log.warn(`live connection lost: ${why}; last update ${lastMessage ? ((Date.now() - lastMessage) / 1000).toFixed(1) + ' s ago' : 'never'}`);
  }
  hooks.onLost(first);
}

// One tab per browser holds the stream and relays it to the others (live-stream.js): the browser has only 6
// connections to the Pi, and a few tabs each holding one would leave the rest, and the E-stop, waiting.
const stream = openLiveStream({
  url: '/api/events?' + viewerQuery('dashboard') + '&delta=1',
  onState(live) {
    lastMessage = Date.now();
    if (liveDownSince) {
      log.info(`live connection back after ${((Date.now() - liveDownSince) / 1000).toFixed(0)} s`);
      liveDownSince = null;
      hooks.onBack();
    }
    try { hooks.onState(live); } catch (err) { log.error('state update failed:', err); }
  },
  onOpen() {
    log.debug('live connection open');
    hooks.onOpen();
  },
  onError: connectionLost,
  onFault: (err) => log.error('state update failed:', err),
});

function connect() {
  if (resting) return;
  lastMessage = Date.now();  // give the new connection time before the watchdog judges it
  stream.connect();
}

// A connection can also go silent without an error (Wi-Fi dropped, a stuck proxy, the browser out
// of connections): then the page would show old values forever. Reconnect when updates stop.
setInterval(() => {
  if (!stream.active || document.visibilityState !== 'visible' || Date.now() - lastMessage < STALL_MS) return;
  connectionLost(`no update for ${((Date.now() - lastMessage) / 1000).toFixed(0)} s`);
  log.info('reconnecting');
  lastMessage = Date.now();  // give the new connection time before judging it again
  stream.reconnect();
}, 1000);

// A tab that stays hidden doesn't need the stream (about 10 updates a second, each rendered): after a
// while it is closed, and the tab only reports in every few seconds, so that it still counts as open
// (observatory/viewers.py). Coming back reconnects at once; the first update carries the whole state.
const HIDDEN_AFTER_MS = 60000;
const RESTING_POLL_MS = 5000;
let resting = false;       // the live connection is closed because the tab has been hidden for a while
let restTimer = null;      // until the tab has been hidden for HIDDEN_AFTER_MS, then the polling
let restRun = 0;           // which stretch of resting the polling belongs to

function restPoll(run) {
  if (!resting || run !== restRun) return;
  fetch('/api/state?' + viewerQuery('dashboard'), { cache: 'no-store', signal: AbortSignal.timeout?.(4000) })
    .then((r) => r.text())
    .catch(() => { /* the server is away: the next one tries again */ })
    .finally(() => { if (resting && run === restRun) restTimer = setTimeout(restPoll, RESTING_POLL_MS, run); });
}

function watchHidden() {
  clearTimeout(restTimer);
  if (document.visibilityState === 'hidden') {
    restTimer = setTimeout(() => {
      resting = true;
      stream.close();
      log.debug('tab hidden: live connection closed');
      restPoll(++restRun);
    }, HIDDEN_AFTER_MS);
  } else if (resting) {
    resting = false;
    log.debug('tab visible again: live connection reopened');
    connect();
  }
}
document.addEventListener('visibilitychange', watchHidden);

/** hooks: {onState(s): a state message, onLost(first): the live updates stopped (first: just now, not again),
 *  onBack(): they came back, onOpen(): the connection (re)opened}. */
export function startLive(h) {
  hooks = h;
  connect();
  watchHidden();   // a tab opened in the background rests too
}
