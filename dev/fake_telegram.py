"""A stand-in for Telegram's Bot API, for dev mode (dev/run.py): the bot's messages arrive in a chat page
instead of on your phone, and you can type commands and press its buttons there:

    python dev/fake_telegram.py [port]        (dev/run.py starts it on the dashboard's port + 2)

Open http://localhost:<port>/ to see the chat. The app is pointed at it with PCNC_TELEGRAM_API. It answers the
methods the app uses (getMe, setMyCommands, getUpdates, sendMessage, sendPhoto, sendAnimation, editMessageText,
deleteMessage, answerCallbackQuery). Python standard library only; it listens on this computer only (127.0.0.1).
"""
import json
import sys
import threading
import time
from email.parser import BytesParser
from email.policy import HTTP
from urllib.parse import parse_qs

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CHAT_ID = 1000            # the chat dev/run.py writes into the dev settings
USER = {"id": CHAT_ID, "first_name": "Dev", "username": "dev"}
LOCK = threading.Condition()
MESSAGES = {}             # message id -> {"id", "from": "bot"/"you"/"note", "text", "buttons", "file", "kind", "t", "gone"}
UPDATES = []              # what getUpdates hands out: {"update_id", "message" | "callback_query"}
FILES = {}                # message id -> (content type, bytes): photos and timelapses
COMMANDS = []             # the bot's command menu (setMyCommands)
COUNTER = {"msg": 0, "update": 0, "seq": 0}
KEEP = 200                # messages kept (the page shows this many); older ones go, with their files


def _add(**m):
    COUNTER["msg"] += 1
    m.update(id=COUNTER["msg"], t=time.strftime("%H:%M:%S"))
    MESSAGES[m["id"]] = m
    while len(MESSAGES) > KEEP:
        FILES.pop(next(iter(MESSAGES)), None)
        del MESSAGES[next(iter(MESSAGES))]
    COUNTER["seq"] += 1
    return m


def _update(kind, payload):
    COUNTER["update"] += 1
    UPDATES.append({"update_id": COUNTER["update"], kind: payload})
    LOCK.notify_all()


def _fields(handler, body):
    ctype = handler.headers.get("Content-Type", "")
    files = {}
    if ctype.startswith("multipart/form-data"):
        msg = BytesParser(policy=HTTP).parsebytes(b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + body)
        fields = {}
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition")
            data = part.get_payload(decode=True) or b""
            if part.get_filename():
                files[name] = (part.get_content_type(), data)
            else:
                fields[name] = data.decode("utf-8", "replace")
        return fields, files
    return {k: v[0] for k, v in parse_qs(body.decode("utf-8")).items()}, files


def _buttons(fields):
    try:
        return (json.loads(fields.get("reply_markup") or "{}") or {}).get("inline_keyboard") or []
    except ValueError:
        return []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _ok(self, result):
        self._send(200, {"ok": True, "result": result})

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
        elif self.path.startswith("/dev/chat"):
            with LOCK:
                self._send(200, {"seq": COUNTER["seq"], "messages": list(MESSAGES.values()), "commands": COMMANDS})
        elif self.path.startswith("/dev/file/"):
            f = FILES.get(int(self.path.rsplit("/", 1)[1] or 0))
            self._send(200, f[1], f[0]) if f else self._send(404, b"", "text/plain")
        else:
            self._send(404, {"ok": False, "description": "Not Found"})

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path.startswith("/dev/"):
            self._dev(self.path[5:], json.loads(body or b"{}"))
            return
        if "/bot" not in self.path:
            self._send(404, {"ok": False, "description": "Not Found"})
            return
        method = self.path.rsplit("/", 1)[1]
        fields, files = _fields(self, body)
        if method == "getUpdates":
            offset, wait = int(fields.get("offset") or 0), min(float(fields.get("timeout") or 0), 25)
            with LOCK:
                UPDATES[:] = [u for u in UPDATES if u["update_id"] >= offset]   # confirmed by the offset, as in Telegram
                LOCK.wait_for(lambda: any(u["update_id"] >= offset for u in UPDATES), timeout=wait)
                self._ok([u for u in UPDATES if u["update_id"] >= offset])
            return
        with LOCK:
            if method == "getMe":
                self._ok({"id": 4242, "is_bot": True, "first_name": "Observatory (dev)", "username": "observatory_dev_bot"})
            elif method == "setMyCommands":
                COMMANDS[:] = json.loads(fields.get("commands") or "[]")
                COUNTER["seq"] += 1
                self._ok(True)
            elif method in ("sendMessage", "sendPhoto", "sendAnimation", "sendVideo", "sendDocument"):
                kind = {"sendPhoto": "photo", "sendAnimation": "animation", "sendVideo": "video",
                        "sendDocument": "document"}.get(method)
                m = _add(**{"from": "bot", "text": fields.get("text") or fields.get("caption") or "", "kind": kind,
                            "buttons": _buttons(fields), "silent": fields.get("disable_notification") == "True"})
                if files:
                    FILES[m["id"]] = next(iter(files.values()))
                    m["file"] = "/dev/file/%d" % m["id"]
                    m["size"] = len(FILES[m["id"]][1])
                self._ok({"message_id": m["id"], "date": int(time.time()), "chat": {"id": int(fields.get("chat_id") or 0)}})
            elif method == "editMessageText":
                m = MESSAGES.get(int(fields.get("message_id") or 0))
                if not m:
                    self._send(400, {"ok": False, "description": "Bad Request: message to edit not found"})
                    return
                text, buttons = fields.get("text") or "", _buttons(fields)
                if text == m["text"] and buttons == m["buttons"]:
                    self._send(400, {"ok": False, "description": "Bad Request: message is not modified"})
                    return
                m.update(text=text, buttons=buttons, edited=time.strftime("%H:%M:%S"))
                COUNTER["seq"] += 1
                self._ok(True)
            elif method == "deleteMessage":
                m = MESSAGES.get(int(fields.get("message_id") or 0))
                if m:
                    m["gone"] = True
                    COUNTER["seq"] += 1
                self._ok(True)
            elif method == "answerCallbackQuery":
                if fields.get("text"):
                    _add(**{"from": "note", "text": fields["text"]})
                self._ok(True)
            else:
                self._send(400, {"ok": False, "description": "Bad Request: method %s not in the fake" % method})

    def _dev(self, what, d):
        """From the chat page: a message typed, or a button pressed."""
        with LOCK:
            if what == "say":
                text = str(d.get("text") or "").strip()
                if text:
                    m = _add(**{"from": "you", "text": text})
                    _update("message", {"message_id": m["id"], "date": int(time.time()), "text": text, "from": USER,
                                        "chat": dict(USER, type="private")})
            elif what == "tap":
                m = MESSAGES.get(int(d.get("message_id") or 0))
                if m:
                    _update("callback_query", {"id": str(time.time_ns()), "from": USER, "data": str(d.get("data") or ""),
                                               "message": {"message_id": m["id"], "chat": dict(USER, type="private")}})
            elif what == "clear":
                MESSAGES.clear()
                FILES.clear()
                COUNTER["seq"] += 1
        self._send(200, {"ok": True})


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Fake Telegram</title>
<style>
  :root { color-scheme: light dark; --bg: #dfe7ee; --bot: #fff; --you: #e1fec6; --text: #111; --muted: #6b7785; --btn: #f1f5f9; --accent: #2a8bd6; }
  @media (prefers-color-scheme: dark) { :root { --bg: #0e1621; --bot: #182533; --you: #2b5278; --text: #f0f4f8; --muted: #8b9bab; --btn: #22303f; --accent: #5ab0ff; } }
  * { box-sizing: border-box; }
  body { margin: 0; height: 100vh; display: flex; flex-direction: column; background: var(--bg); color: var(--text); font: 14px/1.4 system-ui, sans-serif; }
  header { padding: 10px 16px; background: var(--bot); display: flex; gap: 12px; align-items: center; }
  header b { flex: 1; } header small { color: var(--muted); }
  #log { flex: 1; overflow-y: auto; padding: 16px; display: flex; flex-direction: column; gap: 8px; }
  .m { max-width: min(520px, 85%); padding: 8px 12px; border-radius: 12px; background: var(--bot); white-space: pre-wrap; word-wrap: break-word; }
  .m.you { align-self: flex-end; background: var(--you); }
  .m.note { align-self: center; background: rgba(0,0,0,.55); color: #fff; font-size: 12px; border-radius: 16px; }
  .m.gone { opacity: .4; } .m.gone::before { content: "deleted · "; color: var(--muted); }
  .meta { font-size: 11px; color: var(--muted); margin-top: 2px; text-align: right; }
  .m img, .m video { display: block; max-width: 100%; border-radius: 8px; margin-bottom: 6px; }
  .kb { display: flex; flex-direction: column; gap: 4px; margin-top: 6px; }
  .kb button { padding: 7px; border: 0; border-radius: 8px; background: var(--btn); color: var(--accent); font: inherit; cursor: pointer; }
  form { display: flex; gap: 8px; padding: 10px 16px; background: var(--bot); flex-wrap: wrap; }
  form input { flex: 1; min-width: 160px; padding: 8px 10px; border-radius: 8px; border: 1px solid var(--muted); background: transparent; color: var(--text); font: inherit; }
  form button { padding: 8px 12px; border-radius: 8px; border: 1px solid var(--muted); background: transparent; color: var(--accent); font: inherit; cursor: pointer; }
  code { font-size: 12px; }
</style></head><body>
<header><b>Fake Telegram · chat with @observatory_dev_bot</b><small>dev/fake_telegram.py</small><button id="clear" type="button">Clear</button></header>
<div id="log"></div>
<form id="say"><span id="cmds"></span><input id="text" placeholder="Message or command, e.g. /status" autocomplete="off"><button>Send</button></form>
<script>
let seq = -1;
const log = document.getElementById('log');
const esc = (t) => String(t).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
// The bot's text is Telegram HTML: keep only its tags (b, i, u, s, code, pre, a)
const html = (t) => esc(t).replace(/&lt;(\/?)(b|i|u|s|code|pre|a)( href=&quot;[^&]*&quot;)?&gt;/g, (m, slash, tag, href) =>
  '<' + slash + tag + (href ? href.replace(/&quot;/g, '"') : '') + '>');
async function load() {
  const d = await (await fetch('/dev/chat')).json();
  if (d.seq === seq) return;
  seq = d.seq;
  const atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
  log.innerHTML = d.messages.map((m) => {
    const file = !m.file ? '' : m.kind === 'photo' ? `<img src="${m.file}" alt="photo">`
      : `<video src="${m.file}" controls muted autoplay loop playsinline></video>`;
    const kb = (m.buttons || []).map((row) => row.map((b) =>
      `<button data-m="${m.id}" data-data="${esc(b.callback_data || '')}">${esc(b.text)}</button>`).join('')).join('');
    return `<div class="m ${m.from}${m.gone ? ' gone' : ''}">${file}${m.from === 'bot' ? html(m.text) : esc(m.text)}`
      + (kb ? `<div class="kb">${kb}</div>` : '')
      + (m.from !== 'note' ? `<div class="meta">${m.t}${m.edited ? ' · edited ' + m.edited : ''}${m.silent ? ' · silent' : ''}${m.size ? ' · ' + Math.round(m.size / 1024) + ' KB' : ''}</div>` : '')
      + '</div>';
  }).join('') || '<div class="m note">No messages yet. Type /start or /status below.</div>';
  document.getElementById('cmds').innerHTML = d.commands.map((c) => `<button type="button" data-cmd="/${esc(c.command)}" title="${esc(c.description)}">/${esc(c.command)}</button>`).join(' ');
  if (atEnd) log.scrollTop = log.scrollHeight;
}
const post = (what, d) => fetch('/dev/' + what, { method: 'POST', body: JSON.stringify(d) }).then(load);
document.getElementById('say').addEventListener('submit', (e) => {
  e.preventDefault();
  const t = document.getElementById('text');
  if (t.value.trim()) post('say', { text: t.value });
  t.value = '';
});
document.addEventListener('click', (e) => {
  const b = e.target.closest('button');
  if (!b) return;
  if (b.dataset.m) post('tap', { message_id: Number(b.dataset.m), data: b.dataset.data });
  else if (b.dataset.cmd) post('say', { text: b.dataset.cmd });
  else if (b.id === 'clear') post('clear', {});
});
load(); setInterval(load, 1000);
</script></body></html>"""


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8092
    print("Fake Telegram on http://localhost:%d" % port, flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
