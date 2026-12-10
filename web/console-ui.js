// The Console tab: the server's messages (jobs, machine events, updates, the bridge connecting), fetched when its
// sequence number moves.
import { $, esc } from './util.js';

let consoleSeq = 0;          // last console line we have
let consoleFetching = false;
let shown = () => true;      // the Console tab is the one shown (app.js says)

/** isShown(): the Console tab is the shown one (else new lines make its badge light up). */
export function initConsole(isShown) {
  shown = isShown;
  $('consoleLog').innerHTML = '<div class="console-empty">Messages appear here: jobs, machine events, updates and the bridge connecting.</div>';
  $('consoleClearBtn').addEventListener('click', () => { $('consoleLog').innerHTML = ''; });
}

function addConsoleLines(lines) {
  const log = $('consoleLog');
  const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 30;
  log.querySelector('.console-empty')?.remove();
  for (const l of lines) {
    const row = document.createElement('div');
    row.className = 'cline ' + l.kind;
    const time = new Date(l.t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    row.innerHTML = `<span class="ct">${time}</span><span class="cx">${esc(l.text)}</span>`;
    log.appendChild(row);
  }
  while (log.childElementCount > 500) log.firstChild.remove();
  if (atBottom || !shown()) log.scrollTop = log.scrollHeight;
  if (!shown() && lines.length) {
    const badge = $('consoleBadge');
    badge.hidden = false;
    if (lines.some((l) => l.kind === 'err')) badge.classList.add('err');
  }
}

/** A state update: fetch the new lines when the server has some (console_seq). */
export async function consoleUpdate(seq) {
  if (seq == null || consoleFetching) return;
  if (seq < consoleSeq) {  // server restarted: start over
    consoleSeq = 0;
    $('consoleLog').innerHTML = '';
  }
  if (seq === consoleSeq) return;
  consoleFetching = true;
  try {
    const d = await (await fetch('/api/console?after=' + consoleSeq, { cache: 'no-store' })).json();
    if (d.lines.length) {
      consoleSeq = d.lines[d.lines.length - 1].seq;
      addConsoleLines(d.lines);
    }
  } catch { /* next update retries */ }
  consoleFetching = false;
}
