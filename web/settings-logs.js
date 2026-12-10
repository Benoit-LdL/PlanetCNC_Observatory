// Settings > Logs: detailed logging on or off, the log files to download, and the last lines.
import { UNREACHABLE, WRITE_HEADERS } from './msg.js';
import { getAnchor, setMessage } from './settings-core.js';
import { $, esc, fmtDate, fmtSize } from './util.js';

export async function logsLoad() {
  let d;
  try {
    d = await (await fetch('/api/logs', { cache: 'no-store' })).json();
  } catch {
    $('logInfo').textContent = UNREACHABLE;
    return;
  }
  $('logDebug').checked = d.debug;
  $('logDebug').disabled = !d.dir;
  $('logInfo').textContent = !d.dir ? 'No log files: the server was started with --log-dir none.'
    : `${fmtSize(d.total)} of at most ${fmtSize(d.max)} used. Files older than ${d.keep_days} days are deleted. ` +
      `Folder on the Pi: ${d.dir}`;
  $('logFiles').innerHTML = !d.files.length && d.dir ? '<li class="muted">No log files yet.</li>' : d.files.map((f) =>
    `<li><a href="/api/logs/download?name=${encodeURIComponent(f.name)}" download>${esc(f.name)}</a>` +
    `<span>${fmtSize(f.size)}</span><span>${fmtDate(f.mtime)}</span></li>`).join('');
}

async function logsShow() {
  const view = $('logView');
  view.hidden = false;
  view.textContent = 'Loading…';
  try {
    const r = await fetch('/api/logs/tail?lines=400&level=' + encodeURIComponent($('logFilter').value), { cache: 'no-store' });
    view.textContent = r.ok ? (await r.text()) || '(nothing yet)' : `Could not read the log (HTTP ${r.status})`;
  } catch {
    view.textContent = UNREACHABLE;
  }
  view.scrollTop = view.scrollHeight;
}

$('logShowBtn').addEventListener('click', logsShow);
$('logFilter').addEventListener('change', () => { if (!$('logView').hidden) logsShow(); });
$('logDebug').addEventListener('change', async (e) => {
  const debug = e.target.checked;
  const at = getAnchor();
  try {
    const r = await fetch('/api/logs/level', {
      method: 'POST', headers: WRITE_HEADERS,
      body: JSON.stringify({ debug }),
    });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    setMessage(debug ? 'Detailed logging on.' : 'Detailed logging off.', 'ok', at);
  } catch (err) {
    e.target.checked = !debug;
    setMessage('Could not change logging: ' + err.message, 'err', at);
  }
  logsLoad();
});
