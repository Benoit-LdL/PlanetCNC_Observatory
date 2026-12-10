// What an action did, worded the same way on every page: a sentence with a capital letter and a full
// stop (the server's own messages come in lower case, without one), and one wording for a server that
// can't be reached (also when fetch() itself fails: "Failed to fetch" means nothing to anyone).

export const UNREACHABLE = 'Server unreachable.';

/** `text` as a sentence: capital first letter, " – " for " - ", a full stop at the end. */
export function sentence(text) {
  let s = String(text ?? '').trim().replace(/ - /g, ' – ');
  if (!s) return s;
  s = s[0].toUpperCase() + s.slice(1);
  return /[.!?…]$/.test(s) ? s : s + '.';
}

/** fetch() a JSON API: {ok: false, message} when the server can't be reached or doesn't answer JSON.
 *  With timeoutMs, a request that gets no answer by then is given up ({ok: false, message: 'No answer'}):
 *  a dropped Wi-Fi or a stalled server can otherwise leave it waiting for minutes. */
export async function fetchJson(url, opts, timeoutMs = 0) {
  const ctl = timeoutMs ? new AbortController() : null;
  const giveUp = ctl ? setTimeout(() => ctl.abort(), timeoutMs) : 0;
  const noAnswer = () => ({ ok: false, message: 'No answer', unreachable: true });
  try {
    let r;
    try {
      r = await fetch(url, ctl ? { ...opts, signal: ctl.signal } : opts);
    } catch {
      return ctl?.signal.aborted ? noAnswer() : { ok: false, message: UNREACHABLE, unreachable: true };
    }
    return await r.json().catch(() => (ctl?.signal.aborted ? noAnswer() : { ok: false, message: `HTTP ${r.status}` }));
  } finally {
    clearTimeout(giveUp);
  }
}

/** The headers of every write to the server (it refuses a write from a page that was not served by it). */
export const WRITE_HEADERS = { 'X-CNC-Control': '1', 'Content-Type': 'application/json' };

/** POST `body` as JSON and read the JSON answer: like fetchJson, so it never throws. */
export const postJson = (url, body = {}, timeoutMs = 0) =>
  fetchJson(url, { method: 'POST', headers: WRITE_HEADERS, body: JSON.stringify(body) }, timeoutMs);
