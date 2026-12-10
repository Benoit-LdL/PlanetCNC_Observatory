"""A stand-in for Telegram's Bot API, for dev mode (dev/run.py): the bot's messages arrive in a chat page
instead of on your phone, and you can type commands and press its buttons there:

    python dev/fake_telegram.py [port]        (dev/run.py starts it on the dashboard's port + 2)

Open http://localhost:<port>/ to see the chat. The app is pointed at it with PCNC_TELEGRAM_API. It answers the
methods the app uses (getMe, setMyCommands, getUpdates, sendMessage, sendPhoto, sendAnimation, editMessageText,
deleteMessage, answerCallbackQuery). Like Telegram it refuses text over 4096 and captions over 1024 characters
(400), and the chat page's 429 button makes the next send answer 429 with parameters.retry_after, to try the
app's retry. Its page is dev/fake_telegram.html. Python standard library only; it listens on this computer only (127.0.0.1).
"""
import json
import sys
import threading
import time
from email.parser import BytesParser
from email.policy import HTTP
from urllib.parse import parse_qs

from _fakehttp import FakeHandler, serve

CHAT_ID = 1000            # the chat dev/run.py writes into the dev settings
USER = {"id": CHAT_ID, "first_name": "Dev", "username": "dev"}
LOCK = threading.Condition()
MESSAGES = {}             # message id -> {"id", "from": "bot"/"you"/"note", "text", "buttons", "file", "kind", "t", "gone"}
UPDATES = []              # what getUpdates hands out: {"update_id", "message" | "callback_query"}
FILES = {}                # message id -> (content type, bytes): photos and timelapses
COMMANDS = []             # the bot's command menu (setMyCommands)
COUNTER = {"msg": 0, "update": 0, "seq": 0}
LIMIT = {"count": 0, "retry_after": 3}   # the next sends answer 429 (set from the chat page or POST /dev/limit)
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


class Handler(FakeHandler):
    page = "fake_telegram.html"

    def _ok(self, result):
        self._send(200, {"ok": True, "result": result})

    def do_GET(self):
        if self.path in ("/", "/index.html", "/dev.js"):
            self._page()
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
                text = fields.get("text") or fields.get("caption") or ""
                if LIMIT["count"] > 0:
                    LIMIT["count"] -= 1
                    self._send(429, {"ok": False, "error_code": 429, "description": "Too Many Requests: retry after %d" % LIMIT["retry_after"],
                                     "parameters": {"retry_after": LIMIT["retry_after"]}})
                    return
                if method == "sendMessage" and len(text) > 4096:
                    self._send(400, {"ok": False, "error_code": 400, "description": "Bad Request: message is too long"})
                    return
                if method != "sendMessage" and len(fields.get("caption") or "") > 1024:
                    self._send(400, {"ok": False, "error_code": 400, "description": "Bad Request: message caption is too long"})
                    return
                kind = {"sendPhoto": "photo", "sendAnimation": "animation", "sendVideo": "video",
                        "sendDocument": "document"}.get(method)
                m = _add(**{"from": "bot", "text": text, "kind": kind,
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
            elif what == "limit":
                LIMIT.update(count=int(d.get("count") or 0), retry_after=int(d.get("retry_after") or 3))
            elif what == "clear":
                MESSAGES.clear()
                FILES.clear()
                COUNTER["seq"] += 1
        self._send(200, {"ok": True})





def main():
    serve(int(sys.argv[1]) if len(sys.argv) > 1 else 8092, Handler, "Fake Telegram")


if __name__ == "__main__":
    main()
