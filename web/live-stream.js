// The dashboard's live connection (the server's /api/events stream), shared by all tabs of a browser.
//
// A browser allows 6 HTTP/1.1 connections to the Pi, and every dashboard tab used to hold one stream: a few
// forgotten tabs left the others (and the E-stop's POST) waiting for a free connection. Now one tab, the
// leader, holds the EventSource and relays what it gets to the other tabs over a BroadcastChannel; they
// merge it as if it came from their own stream. Only the live updates are shared: every command, the E-stop
// first, is still sent by the tab where it was pressed, never relayed.
//
// The leader is elected with BroadcastChannel and a heartbeat, not navigator.locks: locks need a secure
// context (https or localhost) and the Pi is served over plain http://<address>, where navigator.locks
// doesn't exist. The election:
//   - a tab that connects says 'hello' and waits a moment (CLAIM_MS): a leader answers with 'lead' and the whole
//     state at once; with no answer the tab becomes the leader itself;
//   - the leader says 'lead' every BEAT_MS; followers that hear nothing for LEADER_TIMEOUT_MS (a tab that
//     crashed or froze) say so, and one of them takes over (after a random delay, so they don't all try);
//   - a leader that leaves (page closed, or hidden so long that the dashboard rests) says 'bye' at once;
//   - two leaders at once (two tabs started together) settle it: the one with the lower id stays.
// Without BroadcastChannel every tab simply holds its own EventSource, as before.
//
//   const stream = openLiveStream({ url, onState, onOpen, onError, onFault });
//   stream.connect()    join: become the leader, or a follower of the one there is
//   stream.close()      leave (resting tab, page leaving); a leader hands over to another tab
//   stream.reconnect()  the updates stopped: a leader opens a new EventSource, a follower asks the leader to
//   stream.active       connect() was called and not close()d
//   onState(live): the whole state, merged, after every update (own or relayed)
//   onOpen():      a stream (the leader's own, or the one a new leader opened) started: its first update follows
//   onError(why):  the stream broke, or the tab that held it stopped answering
//   onFault(err):  an update could not be read

const CLAIM_MS = 120;            // a new tab waits this long (plus up to CLAIM_JITTER_MS) for a leader to answer
const CLAIM_JITTER_MS = 200;     // tabs taking over wait a random part of this, so that one gets in first
const SETTLE_MS = 60;            // a new leader waits this long for a rival (another tab claiming too) before it opens the stream
const BEAT_MS = 1000;
const LEADER_TIMEOUT_MS = 3500;  // the leader sends a heartbeat every second (and every update counts as one)
const SYNC_RETRY_MS = 1000;
const RECONNECT_MIN_MS = 5000;   // a leader's stream that has been silent this long may be reopened on a follower's request
const RESTART_MS = 3000;         // a stream the browser gave up on is opened again after this

/** The stream sends only the keys that changed since its last message (the first one has all of them),
 *  and `gone` names keys that left. A server that sends whole states (an older one) merges just as well. */
export function mergeState(live, patch) {
  const { gone, ...changed } = patch;
  const merged = { ...live, ...changed };
  for (const key of gone || []) delete merged[key];
  return merged;
}

export function openLiveStream({ url, onState, onOpen = () => {}, onError = () => {}, onFault = () => {} }) {
  const id = Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
  let chan = null;
  try { if (typeof BroadcastChannel === 'function') chan = new BroadcastChannel('cnc-live'); } catch { /* none: every tab streams */ }

  let wanted = false;       // connect() called, not yet close()d
  let role = 'idle';        // idle | claiming (looking for a leader) | leader | follower
  let tick = null;          // the heartbeat (leader) and the leader's watch (follower)
  let claimTimer = null;
  let settleTimer = null;
  let resumeOnShow = false;
  // leader
  let es = null;
  let live = {};            // the state as merged from the stream's messages
  let lastSse = 0;
  let epoch = '';           // names one opening of the stream: followers start over when it changes
  let seq = 0;              // messages sent in this epoch
  let opened = 0;
  // follower
  let leaderId = null;
  let lastHeard = 0;
  let fEpoch = null;
  let fSeq = 0;
  let fLive = {};
  let lastSyncAsk = 0;

  const send = (msg) => { try { chan?.postMessage({ ...msg, from: id }); } catch { /* channel closed */ } };

  // ------------------------------------------------------------ the leader's stream

  function openSource() {
    es?.close();
    lastSse = Date.now();    // give the new connection time before it is judged
    live = {};
    seq = 0;   // nothing to share until the new stream sends its first whole state (a 'hello' must not get {})
    const src = es = new EventSource(url);
    src.onopen = () => {
      live = {};   // a new connection starts with a whole state
      epoch = `${id}.${++opened}`;
      seq = 0;
      onOpen();
    };
    src.onmessage = (e) => {
      lastSse = Date.now();
      let patch;
      try { patch = JSON.parse(e.data); live = mergeState(live, patch); } catch (err) { onFault(err); return; }
      const first = ++seq === 1;
      send({ k: 'state', epoch, seq, full: first, data: first ? live : patch });
      onState(live);
    };
    src.onerror = () => {
      if (src !== es) return;
      const why = `connection error (${['connecting', 'open', 'closed'][src.readyState]})`;
      send({ k: 'lost', why });
      onError(why);
      // EventSource reconnects by itself unless the server answered with an error.
      if (src.readyState === 2) setTimeout(() => { if (role === 'leader' && es === src) openSource(); }, RESTART_MS);
    };
  }

  /** The stream went silent: tell the followers, and open a new one. */
  function restart() {
    send({ k: 'lost', why: 'no update from the server' });
    openSource();
  }

  function becomeLeader() {
    clearTimeout(claimTimer);
    role = 'leader';
    leaderId = null;
    send({ k: 'lead' });
    // (a rival's 'lead' arriving meanwhile makes the one with the higher id follow, before it has opened anything)
    settleTimer = setTimeout(() => { if (role === 'leader' && !es) openSource(); }, SETTLE_MS);
  }

  /** Another tab leads (it has the lower id, or was there first): drop my stream and follow it. */
  function follow(who, needSync) {
    clearTimeout(claimTimer);
    clearTimeout(settleTimer);
    if (role === 'leader') { es?.close(); es = null; }
    role = 'follower';
    leaderId = who;
    lastHeard = Date.now();
    fEpoch = null;
    fSeq = 0;
    fLive = {};
    if (needSync) askSync();
  }

  function askSync() {
    if (Date.now() - lastSyncAsk < SYNC_RETRY_MS) return;
    lastSyncAsk = Date.now();
    send({ k: 'hello' });
  }

  /** Look for a leader; none answering within `wait` ms: be it. */
  function startClaim(wait) {
    clearTimeout(claimTimer);
    if (role === 'leader') { es?.close(); es = null; }
    role = 'claiming';
    leaderId = null;
    send({ k: 'hello' });
    claimTimer = setTimeout(() => { if (wanted && role === 'claiming') becomeLeader(); }, wait);
  }

  function onTick() {
    if (role === 'leader') send({ k: 'lead' });
    else if (role === 'follower' && Date.now() - lastHeard > LEADER_TIMEOUT_MS) {
      onError('the tab that receives the updates stopped answering');
      startClaim(50 + Math.random() * CLAIM_JITTER_MS);
    }
  }

  // ------------------------------------------------------------ messages from the other tabs

  function onChannel(m) {
    if (!wanted || !m || m.from === id) return;
    switch (m.k) {
      case 'hello':
        if (role === 'leader') {
          send({ k: 'lead' });
          if (seq) send({ k: 'state', epoch, seq, full: true, data: live });
        }
        break;
      case 'lead':
      case 'state':
      case 'lost':
        if (role === 'leader') {
          // two leaders: the lower id stays
          if (m.from < id) { follow(m.from, true); } else send({ k: 'lead' });
          break;
        }
        if (role === 'claiming') follow(m.from, false);   // (a leader answering 'hello' sends the state right after)
        else if (m.from !== leaderId) {
          if (m.from < leaderId || Date.now() - lastHeard > LEADER_TIMEOUT_MS) follow(m.from, true);
          else break;
        }
        lastHeard = Date.now();
        if (m.k === 'state') followerState(m);
        else if (m.k === 'lost') onError(m.why || 'the live connection was lost');
        break;
      case 'bye':
        if (role === 'follower' && m.from === leaderId) startClaim(Math.random() * CLAIM_JITTER_MS);
        break;
      case 'reconnect':
        if (role === 'leader' && Date.now() - lastSse >= RECONNECT_MIN_MS) restart();
        break;
      default:
    }
  }

  function followerState(m) {
    if (m.full) {
      if (m.epoch !== fEpoch) { fEpoch = m.epoch; onOpen(); }
      fSeq = m.seq;
      fLive = m.data;
    } else if (m.epoch === fEpoch && m.seq === fSeq + 1) {
      fSeq = m.seq;
      fLive = mergeState(fLive, m.data);
    } else {
      askSync();   // joined in the middle of a stream, or missed one: the leader sends the whole state
      return;
    }
    onState(fLive);
  }

  if (chan) chan.onmessage = (e) => onChannel(e.data);

  // ------------------------------------------------------------ the page's calls

  function shutdown() {
    clearTimeout(claimTimer);
    clearTimeout(settleTimer);
    clearInterval(tick);
    tick = null;
    if (role === 'leader') send({ k: 'bye' });
    es?.close();
    es = null;
    role = 'idle';
    leaderId = null;
  }

  function connect() {
    if (wanted) return;
    wanted = true;
    resumeOnShow = false;
    if (!chan) { role = 'leader'; openSource(); return; }
    tick = setInterval(onTick, BEAT_MS);
    startClaim(CLAIM_MS + Math.random() * CLAIM_JITTER_MS);   // (tabs opened together don't all claim at once)
  }

  function close() {
    wanted = false;
    resumeOnShow = false;
    shutdown();
  }

  function reconnect() {
    if (!wanted) return;
    if (role === 'leader') restart();
    else if (role === 'follower') send({ k: 'reconnect' });
  }

  // A page that leaves hands the stream over at once (the others don't wait for the heartbeat to stop);
  // one restored from the back/forward cache joins again.
  if (typeof addEventListener === 'function') {
    addEventListener('pagehide', () => {
      if (!wanted) return;
      resumeOnShow = true;
      wanted = false;
      shutdown();
    });
    addEventListener('pageshow', (e) => { if (e.persisted && resumeOnShow) connect(); });
  }

  return { connect, close, reconnect, get active() { return wanted; } };
}
