"""Telegram notifications. The bot reports: messages and camera photos about jobs, and answers /status
and /photo in the configured chat. It can't control the machine; /devices switches the shop devices
(Home Assistant, see shop.py), only from the configured chat. It only makes outgoing connections to
Telegram (long polling), so nothing on the Pi is opened to the internet."""

import http.client
import json
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.request
import zlib
from html import unescape as html_unescape
from urllib.parse import urlencode

from observatory import app
from observatory.bridge import BRIDGE_TIMEOUT
from observatory.camera import camera_snapshot
from observatory.logs import log_notify, log_shop
from observatory.outline import is_trace
from observatory.routes import error_changed
from observatory.settings import NOTIFY_EVENTS, SETTINGS, clean_keys, clean_setting, notify_rule
from observatory.shop import SHOP_FAST_FOR
from observatory.util import fmt_duration, html_escape, job_finished, job_name


TELEGRAM_API = os.environ.get("PCNC_TELEGRAM_API", "https://api.telegram.org")  # changeable for testing
TELEGRAM_POLL = 50              # seconds a getUpdates long poll waits for messages
TELEGRAM_BATCH = 100            # most updates one getUpdates answers with (Telegram's default limit)
TELEGRAM_MAX_UPLOAD = 49 * 2**20
TELEGRAM_TEXT = 4096            # most characters in a message
TELEGRAM_CAPTION = 1024         # ... and in a photo or video caption
TELEGRAM_OLD_MESSAGE = 120      # commands older than this (s) when they arrive are ignored
CONNECT_WAIT = 3.0              # s a saved Telegram token waits for getMe before Settings gets its answer anyway


class TelegramBusy(RuntimeError):
    """Telegram answered 429: too many messages, try again after `wait` seconds."""

    def __init__(self, text, wait):
        super().__init__(text)
        self.wait = wait


# One builder per kind of message: (data, escaped job name) -> (text, photo), photo None = what Settings say.
def _msg_job_start(d, name):
    left = d.get("time_to_end") or -1
    return "▶️ <b>Job started</b>: %s%s" % (name, "\nEstimated %s" % fmt_duration(left) if left > 0 else ""), None


def _msg_progress(d, name):
    left = d.get("time_to_end") or -1
    return "⏳ <b>%d %%</b> of %s\nLine %s of %s%s" % (
        d["pct"], name, d.get("line"), d.get("line_count"), ", %s left" % fmt_duration(left) if left > 0 else ""), None


def _msg_job_end(d, name):
    job = d.get("job") or {}
    took = " in %s" % fmt_duration(time.time() - job["started"]) if job.get("started") else ""
    line, total = d.get("line") or 0, d.get("line_count") or 0
    if job_finished(line, total):
        text = "✅ <b>Job finished</b>: %s%s" % (name, took)
    else:
        text = "⏹ <b>Job stopped%s</b>: %s at line %s of %s%s%s" % (
            " by E-stop" if d.get("estop") else "", name, line, total or "?",
            " (%d %%)" % (100 * line / total) if total else "", took.replace(" in", " after"))
    return text, True  # the end always shows the result: the timelapse, or else a photo


def _msg_estop(d, name):
    return "\U0001f6d1 <b>E-STOP</b> on %s%s" % (html_escape(SETTINGS["name"]), " at line %s of %s" % (
        d.get("line"), name) if d.get("running") or d.get("line") else ""), None


def _msg_paused(d, name):
    return "⏸ <b>Paused</b>: %s at line %s" % (name, d.get("line")), None


def _msg_resumed(d, name):
    return "▶️ Resumed: %s" % name, False


def _msg_bridge_lost(d, name):
    return ("⚠️ <b>TNG not reachable</b> during the job (no update for %d s). Check the machine."
            % BRIDGE_TIMEOUT), False


def _msg_disk(d, name):
    return "\U0001f4be <b>Disk space low</b> on %s: %s" % (
        html_escape(SETTINGS["name"]), html_escape(d.get("text"))), False


def _msg_maintenance(d, name):
    return "\U0001f527 <b>Maintenance due</b> on %s: %s" % (
        html_escape(SETTINGS["name"]), html_escape(d.get("text"))), False


def _msg_pi(d, name):
    return "⚠️ <b>Raspberry Pi</b>: %s" % html_escape(d.get("text")), False


def _msg_air(d, name):
    return "😷 <b>Air quality high</b> at %s" % html_escape(SETTINGS["name"]) + "".join(
        "\n• <b>%s %s%s</b> (high from %s): %s" % (
            html_escape(n["label"]), n["value"], n["unit"], n["limit"], html_escape(n["advice"]))
        for n in d.get("items") or []), False


_MESSAGES = {"job_start": _msg_job_start, "progress": _msg_progress, "job_end": _msg_job_end, "estop": _msg_estop,
             "paused": _msg_paused, "resumed": _msg_resumed, "bridge_lost": _msg_bridge_lost, "disk": _msg_disk,
             "maintenance": _msg_maintenance, "pi": _msg_pi, "air": _msg_air}


class Notifier:
    """Follows the machine state, runs the timelapse, and reports to Telegram.

    on_state() is called with every state change (under the hub's lock), so it only decides
    what happened and queues it; one worker thread takes photos and talks to Telegram, and another
    makes the timelapse videos (slow) and sends them. A third thread long-polls Telegram for /status, /photo and
    /devices, and the shop devices' buttons.
    """

    COMMANDS = [("status", "What the machine is doing, with a photo"), ("photo", "A photo from each camera"),
                ("devices", "Switch the shop devices on and off"), ("help", "What this bot does")]

    def __init__(self):
        self.q = queue.Queue()
        self.q_videos = queue.Queue()   # finished jobs waiting for their timelapse video (see _work_videos)
        self.lock = threading.Lock()
        self.bot = ""             # @username of the bot, once getMe worked
        self.error = ""
        self.chats = {}           # chats that wrote to the bot lately: id -> {"name", "t"}, for Settings
        self.offset = 0
        self.draining = True      # the next getUpdates fetches what piled up while we weren't listening
        self.bot_tried = 0.0      # when getMe was last asked
        self.job = None         # {"file", "started", "bucket", "estop"} while a job runs
        self.progress_msg = None  # id of the job's latest progress message (worker thread only), to replace it
        self.pause_line = None    # program line the job paused at, until it really goes on (see _pause)
        self.poll_wake = threading.Event()
        self.q_connect = queue.Queue()   # Events: connect() was asked for (see connect_soon)

    def start(self):
        """Start the worker threads (the constructor starts none: server.py calls this once it is set up)."""
        threading.Thread(target=self._connect_worker, name="telegram-connect", daemon=True).start()
        threading.Thread(target=self._work, name="notify", daemon=True).start()
        threading.Thread(target=self._work_videos, name="notify-timelapse", daemon=True).start()
        threading.Thread(target=self._poll, name="telegram-poll", daemon=True).start()

    # ----- what happened (called with the hub's lock held: only queue) -----

    def on_state(self, old, new):
        """Compare the old and new machine state and queue the messages that follow (job start, pause, E-stop...)."""
        if not old:
            return
        # "job", not "running": homing, jogging and MDI moves are not reported (see Hub._mark_job)
        running, was = bool(new.get("job")), bool(old.get("job"))
        if new.get("estop") and not old.get("estop"):  # first: the most urgent message
            self.q.put(("estop", dict(new, line=old.get("line") if was else new.get("line"), running=was)))
        if (running or was) and is_trace((new if running else old).get("file")):
            # A Trace outline run, in the air: no messages, progress or timelapse (an E-stop is still reported)
            self.job, self.pause_line = None, None
            return
        if running and not was:
            # A job that was already going when the server started: only its end is reported.
            self.job = {"file": new.get("file"), "started": time.time(), "bucket": None,
                        "late": bool(new.get("job_late")), "last": time.time()}
            self.pause_line = None
            if not self.job["late"]:
                self.q.put(("job_start", dict(new)))
        elif was and not running:
            job, self.job, self.pause_line = self.job, None, None
            self.q.put(("job_end", dict(old, job=job, estop=bool(new.get("estop")))))
        if running and was:
            self._pause(old, new)
        self._progress(new)

    def _pause(self, old, new):
        """One "Paused" per pause, one "Resumed" when the program really goes on.

        During a pause (a tool change) the spindle is jogged and the new tool measured. TNG clears
        _hw_pause for each of those moves and sets it again after, still at the line it paused at.
        So a pause is reported only when the job isn't already held at a line, and the hold ends
        (with "Resumed") only once the job runs, not paused, past that line.
        """
        line, kind = int(new.get("line") or 0), None
        if new.get("paused") and not old.get("paused"):
            if self.pause_line is None or line > self.pause_line:  # not the same pause again: a new one
                self.pause_line, kind = line, "paused"
        elif self.pause_line is not None and not new.get("paused") and line > self.pause_line:
            self.pause_line, kind = None, "resumed"
        if kind:
            self.q.put((kind, dict(new)))
            if self.job:
                self.job["last"] = time.time()  # the timed progress messages count from here

    def _progress(self, new):
        """A progress message at every `notify_progress` % and, when `notify_minutes` is set, also
        when that long has passed since the last message - whichever comes first. A percentage
        step right after a timed message (within half the interval) is skipped: no pairs."""
        job, total = self.job, new.get("line_count") or 0
        if not job or job["late"] or not new.get("job") or not total:
            return
        step, minutes = SETTINGS["notify_progress"], SETTINGS["notify_minutes"]
        pct = 100.0 * (new.get("line") or 0) / total
        if step:
            bucket = int(pct // step)
            if job["bucket"] is None or step != job.get("step"):  # first look, or the setting changed:
                job["bucket"], job["step"] = bucket, step            # nothing to report for what already passed
            elif bucket > job["bucket"]:
                job["bucket"] = bucket
                just_timed = job.get("timed") and time.time() - job["last"] < minutes * 30
                if 0 < bucket * step < 100 and not just_timed:
                    job["last"], job["timed"] = time.time(), False
                    self.q.put(("progress", dict(new, pct=bucket * step)))
                    return
        if minutes and time.time() - job["last"] >= minutes * 60 and not new.get("paused") \
                and self.pause_line is None and pct < 100:
            job["last"], job["timed"] = time.time(), True
            self.q.put(("progress", dict(new, pct=int(pct))))

    def event(self, kind, **data):
        """Queue a message of `kind` for the worker thread (called with the hub's lock held, so it only queues)."""
        self.q.put((kind, data))

    # ----- the worker -----

    def _work(self):
        while True:
            kind, data = self.q.get()
            try:
                configured = self.configured()
                # The timelapse only goes to Telegram: none without a bot and a chat
                if kind == "job_start" and app.TIMELAPSE and configured:
                    app.TIMELAPSE.start(data.get("file"))
                if kind in ("job_start", "job_end") and configured:
                    self._drop_progress()  # a leftover from the last job, or this job's last one: the end says it all
                rec = app.TIMELAPSE.take() if kind == "job_end" and app.TIMELAPSE else None
                if rec:
                    # The video takes minutes (ffmpeg, then the upload): in its own thread, so that the alerts
                    # and the next job's start, queued meanwhile, aren't held up. The recording is already
                    # detached, so the next job can record at once.
                    self.q_videos.put((data, rec))
                elif configured:
                    self._report(kind, data)
            except Exception:
                log_notify.exception("%s notification failed", kind)

    def _work_videos(self):
        """Makes the timelapse of each finished job and sends its "Job finished" message, one job at a time."""
        while True:
            data, rec = self.q_videos.get()
            try:
                video = app.TIMELAPSE.finish(rec)
                if self.configured():
                    self._report("job_end", data, video)
            except Exception:
                log_notify.exception("job_end notification failed")

    def _drop_progress(self):
        """Delete the job's last progress message (when Settings say to replace them)."""
        msg, self.progress_msg = self.progress_msg, None
        if msg:
            try:
                self.api("deleteMessage", {"chat_id": SETTINGS["telegram_chat"], "message_id": msg}, timeout=10)
            except RuntimeError as e:  # e.g. older than 48 h, or deleted by hand: leave it
                log_notify.info("could not delete the previous progress message: %s", e)

    def _report(self, kind, d, video=None):
        build = _MESSAGES.get(kind)
        send, quiet = notify_rule(kind)  # Settings: whether to send it, and whether with sound
        if not build or not send:
            return
        text, photo = build(d, html_escape(job_name(d.get("file"))))
        if photo is None:
            photo = SETTINGS["notify_photos"]
        if kind == "job_end" and video:
            self._send_file("sendAnimation", "animation", video, text, quiet)
            return
        if kind == "progress" and SETTINGS["notify_replace"]:
            # One progress message at a time: the new one, then the previous one goes (as the
            # Moonraker Telegram bot's progress_update_message does), so the chat isn't flooded.
            err, msg = self._send(text, photo=photo, quiet=quiet)
            if not err:
                self._drop_progress()
                self.progress_msg = msg
            return
        self.send(text, photo=photo, quiet=quiet)

    # ----- Telegram -----

    def configured(self):
        """Whether a bot token and a chat are set in Settings."""
        return bool(SETTINGS["telegram_token"] and SETTINGS["telegram_chat"])

    def api(self, method, fields=None, file=None, timeout=30):
        """Call the Bot API. `file` = (field, filename, bytes or a file path, content type) uploads it
        (a path is streamed, not read into memory). When Telegram answers 429 (too many messages), waits
        the time it asks for and tries again, twice at most (not for getUpdates, which has its own wait,
        nor when the caller is in a hurry: timeout 5 s or less)."""
        tries = 3 if method != "getUpdates" and timeout > 5 else 1
        for attempt in range(tries):
            try:
                return self._api_once(method, fields, file, timeout)
            except TelegramBusy as e:
                if attempt == tries - 1:
                    raise
                log_notify.info("Telegram asks to wait %d s before the next message", e.wait)
                time.sleep(e.wait)

    def _api_once(self, method, fields, file, timeout):
        token = SETTINGS["telegram_token"]
        if not token:
            raise RuntimeError("no bot token")
        fields = {k: (json.dumps(v) if isinstance(v, (list, dict)) else str(v)) for k, v in (fields or {}).items()}
        headers = {}
        if file:
            boundary = "pcnc" + os.urandom(12).hex()
            head = b"".join(
                ('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (boundary, k, v)).encode()
                for k, v in fields.items())
            field, filename, data, ctype = file
            head += ('--%s\r\nContent-Disposition: form-data; name="%s"; filename="%s"\r\nContent-Type: %s\r\n\r\n'
                     % (boundary, field, filename, ctype)).encode()
            tail = ("\r\n--%s--\r\n" % boundary).encode()
            size = len(data) if isinstance(data, bytes) else os.path.getsize(data)
            headers["Content-Length"] = str(len(head) + size + len(tail))
            body = self._multipart(head, data, tail)
            ctype = "multipart/form-data; boundary=" + boundary
        else:
            body, ctype = urlencode(fields).encode(), "application/x-www-form-urlencoded"
        headers["Content-Type"] = ctype
        req = urllib.request.Request("%s/bot%s/%s" % (TELEGRAM_API, token, method), data=body, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                reply = json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                reply = json.loads(e.read() or b"{}")
            except (ValueError, http.client.HTTPException):
                raise RuntimeError("Telegram answered HTTP %d" % e.code)
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:  # never shows the URL (the token)
            raise RuntimeError("cannot reach Telegram (%s)" % getattr(e, "reason", e))
        except ValueError:  # a 200 that isn't JSON: a proxy or a captive portal
            raise RuntimeError("Telegram sent something that isn't JSON")
        if not isinstance(reply, dict):
            raise RuntimeError("Telegram sent something unexpected")
        if not reply.get("ok"):
            if reply.get("error_code") == 429:
                try:
                    wait = int((reply.get("parameters") or {}).get("retry_after") or 5)
                except (TypeError, ValueError):
                    wait = 5
                raise TelegramBusy(reply.get("description") or "Too Many Requests", min(max(wait, 1), 60))
            raise RuntimeError(reply.get("description") or "Telegram refused the request")
        return reply.get("result")

    @staticmethod
    def _multipart(head, data, tail):
        """The body of an upload, in pieces: the file is read from disk as it goes out."""
        yield head
        if isinstance(data, bytes):
            yield data
        else:
            with open(data, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    yield chunk
        yield tail

    def send(self, text, photo=False, quiet=False, chat=None, timeout=30, cam=None):
        """A message, with a camera photo when asked and available (from `cam`, by default the camera
        chosen for photos in Settings). Returns an error text or ""."""
        return self._send(text, photo, quiet, chat, timeout, cam)[0]

    def _send(self, text, photo=False, quiet=False, chat=None, timeout=30, cam=None):
        """As send(), returning (error text or "", the message's id or None). Nothing is cut: a text over
        Telegram's limits goes out in several messages (a photo's long caption follows it as a message)."""
        chat = chat or SETTINGS["telegram_chat"]
        jpeg = camera_snapshot(cam) if photo else None
        try:
            if jpeg:
                caption = text if len(text) <= TELEGRAM_CAPTION else ""
                sent = self.api("sendPhoto", {"chat_id": chat, "caption": caption, "parse_mode": "HTML",
                                              "disable_notification": quiet},
                                ("photo", "camera.jpg", jpeg, "image/jpeg"), timeout=timeout)
                if not caption:
                    return self._send(text, False, quiet, chat, timeout)
                return "", (sent or {}).get("message_id")
            fields = {"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_notification": quiet,
                      "disable_web_page_preview": True}
            if len(text) > TELEGRAM_TEXT:   # too long to keep its formatting: plain text, in pieces
                plain = html_unescape(re.sub(r"<[^>]*>", "", text))
                sent = None
                for n in range(0, len(plain), TELEGRAM_TEXT):
                    fields.pop("parse_mode", None)
                    sent = self.api("sendMessage", dict(fields, text=plain[n:n + TELEGRAM_TEXT]), timeout=timeout)
            else:
                sent = self.api("sendMessage", fields, timeout=timeout)
            return "", (sent or {}).get("message_id")
        except RuntimeError as e:
            log_notify.warning("sending to Telegram failed: %s", e)
            return str(e), None

    def system(self, text, now=False):
        """A message about the app or the Pi (started, updated, shutting down), when Settings allow.
        now: send it before returning, briefly (the Pi is about to go down); otherwise in the
        background, trying again for a few minutes (just after a boot the network may not be up)."""
        send, quiet = notify_rule("system")
        if not self.configured() or not send:
            return
        if now:
            err = self.send(text, quiet=quiet, timeout=5)
            if err:
                log_notify.warning("not sent before stopping: %s", err)
            return

        def retry():
            for attempt in range(18):
                err = self.send(text, quiet=quiet)
                if not err or "cannot reach" not in err:
                    return
                time.sleep(10)
            log_notify.warning("gave up sending: %s", text)
        threading.Thread(target=retry, name="telegram-system", daemon=True).start()

    def _send_file(self, method, field, path, caption, quiet=False):
        if os.path.getsize(path) > TELEGRAM_MAX_UPLOAD:
            self.send(caption + "\n(The timelapse is too big for Telegram; it's kept on the Pi, in the "
                      "timelapses folder.)", quiet=quiet)
            return
        ctype = "image/gif" if path.endswith(".gif") else "video/mp4"
        try:
            self.api(method, {"chat_id": SETTINGS["telegram_chat"],
                              "caption": caption if len(caption) <= TELEGRAM_CAPTION else "",
                              "parse_mode": "HTML", "disable_notification": quiet},
                     (field, os.path.basename(path), path, ctype), timeout=300)
            if len(caption) > TELEGRAM_CAPTION:   # too long for a caption: it follows as a message
                self.send(caption, quiet=quiet)
        except RuntimeError as e:
            log_notify.warning("sending the timelapse failed: %s", e)
            self.send(caption)

    def connect_soon(self, wait=CONNECT_WAIT):
        """connect() on the connect thread, so a Telegram that doesn't answer doesn't hold up the caller (the HTTP
        request that saved a new token): waits at most `wait` s for it, and True when it finished by then. The
        result is logged to the console once it is known."""
        done = threading.Event()
        self.q_connect.put(done)
        return done.wait(wait)

    def _connect_worker(self):
        while True:
            done = self.q_connect.get()
            try:
                self.connect()
                v = self.view()
                app.HUB.log("info" if v["bot"] or not v["token_set"] else "warn", "Telegram: %s" % (
                    "connected as @%s" % v["bot"] if v["bot"] else v["error"] or "off"))
            except Exception:
                log_notify.exception("connecting to Telegram failed")
            done.set()

    def connect(self):
        """Check the token (getMe) and set the bot's command menu. Called when the token changes."""
        if not SETTINGS["telegram_token"]:
            self.bot, self.error = "", ""
            return
        self._check_bot()
        self.offset, self.draining = 0, True
        self.poll_wake.set()

    def _check_bot(self):
        self.bot_tried = time.time()
        try:
            me = self.api("getMe")
            self.bot, self.error = me.get("username", ""), ""
            self.api("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in self.COMMANDS]})
            log_notify.info("connected as @%s", self.bot)
        except RuntimeError as e:
            self.bot, self.error = "", str(e)
            log_notify.warning("Telegram: %s", e)

    def view(self):
        """The Telegram status for Settings: token set, chat, bot name, last error, and the chats that wrote lately."""
        with self.lock:
            chats = sorted(({"id": k, "name": v["name"], "t": v["t"]} for k, v in self.chats.items()),
                           key=lambda c: -c["t"])
        return {"token_set": bool(SETTINGS["telegram_token"]), "chat": SETTINGS["telegram_chat"],
                "bot": self.bot, "error": self.error, "chats": chats}

    def test(self):
        """Send a test message to the chat; {"ok", "message"} for Settings."""
        if not SETTINGS["telegram_token"]:
            return {"ok": False, "message": "enter the bot token first"}
        if not SETTINGS["telegram_chat"]:
            return {"ok": False, "message": "choose the chat first: send /start to your bot, then Refresh"}
        error = self.send("\U0001f44b Test from <b>%s</b>. Messages about jobs will arrive here.\n\n%s" % (
            html_escape(SETTINGS["name"]), status_text()), photo=SETTINGS["notify_photos"])
        return {"ok": not error, "message": error or "Sent - look in Telegram"}

    # ----- commands from the chat: reading only -----

    def _poll(self):
        while True:
            try:
                self._poll_once()
            except Exception:  # a reply nobody expected must not end the polling for good
                log_notify.exception("Telegram polling failed")
                self.draining = True
                self.poll_wake.wait(30)
                self.poll_wake.clear()

    def _poll_once(self):
        if not SETTINGS["telegram_token"]:
            self.poll_wake.wait(60)
            self.poll_wake.clear()
            return
        if not self.bot and not self.error:
            self.connect()
        # What piled up at Telegram while we weren't listening (server down, network out) is fetched first,
        # without waiting: its messages are judged by their age (see _command), its button taps are ignored.
        backlog = self.draining
        wait = 0 if backlog else TELEGRAM_POLL
        try:
            updates = self.api("getUpdates", {"offset": self.offset, "timeout": wait,
                                              "allowed_updates": ["message", "callback_query"]},
                               timeout=wait + 15)
        except RuntimeError as e:
            error_changed(log_notify, self.error, str(e), "Telegram: %s")
            self.error = str(e)
            self.draining = True  # taps made during the outage arrive with the next answer: old by then
            self.poll_wake.wait(30)
            self.poll_wake.clear()
            return
        self.draining = backlog and len(updates or []) >= TELEGRAM_BATCH  # more waiting?
        if not self.bot and time.time() - self.bot_tried > 20:
            self._check_bot()  # getMe failed (the network is often not up yet at boot): Telegram answers now
        elif self.error and self.bot:
            self.error = ""
        for u in updates or []:
            self.offset = max(self.offset, u.get("update_id", 0) + 1)
            try:
                if "callback_query" in u:
                    if backlog:
                        log_notify.info("ignored a button tap made before the server was listening")
                    else:
                        self._button(u["callback_query"])
                else:
                    self._command(u.get("message") or {})
            except Exception:
                log_notify.exception("answering a Telegram message failed")

    def _devices_message(self, note=""):
        """The /devices message: the devices' state as buttons, a tap switches one. (text, reply_markup)"""
        view = app.SHOP.view() if app.SHOP else None
        head = "\U0001f50c <b>Shop devices</b> · %s" % html_escape(SETTINGS["name"])
        if not view:
            return (head + "\nNone yet: add them in the dashboard, Settings → Home Assistant → Shop devices.", None)
        rows = []
        for i, d in enumerate(view["devices"]):
            st = d["state"]
            if st == "on":
                label, want = "\U0001f7e2 on%s · %s" % (" %d %%" % d["pct"] if d.get("pct") else "", d["name"]), 0
            elif st == "off":
                label, want = "\u26aa off · %s" % d["name"], 1
            else:
                label, want = "\u26d4 %s · %s" % ("not found" if st == "missing" else st or "…", d["name"]), None
            # 64 bytes at most: the device's place in the list and a checksum of its entity id, not the id
            data = "shop:%d:%08x:%s" % (i, zlib.crc32(d["entity"].encode()), "-" if want is None else want)
            rows.append([{"text": label, "callback_data": data}])
        rows.append([{"text": "\U0001f504 Refresh", "callback_data": "shop:refresh"}])
        lines = [head]
        if view["error"]:
            lines.append("\u26a0\ufe0f " + html_escape(view["error"]))
        lines.append(note or "Tap a device to switch it on or off.")
        lines.append("<i>%s</i>" % time.strftime("%H:%M:%S"))
        return "\n".join(lines), {"inline_keyboard": rows}

    def _send_devices(self):
        text, markup = self._devices_message()
        fields = {"chat_id": SETTINGS["telegram_chat"], "text": text, "parse_mode": "HTML"}
        if markup:
            fields["reply_markup"] = markup
        try:
            self.api("sendMessage", fields)
        except RuntimeError as e:
            log_notify.warning("sending the devices failed: %s", e)

    def _edit_devices(self, msg, note=""):
        text, markup = self._devices_message(note)
        try:
            self.api("editMessageText", {"chat_id": msg["chat"]["id"], "message_id": msg["message_id"], "text": text,
                                         "parse_mode": "HTML", "reply_markup": markup or {"inline_keyboard": []}})
        except RuntimeError as e:
            if "not modified" not in str(e):
                log_notify.warning("updating the devices message failed: %s", e)

    def _answer_button(self, cq, text=""):
        try:
            self.api("answerCallbackQuery", {"callback_query_id": cq.get("id"), "text": text[:200]})
        except RuntimeError as e:
            log_notify.warning("answering a button failed: %s", e)

    def _button(self, cq):
        """A tap on a /devices button: switch the device, then show its new state in the message."""
        msg = cq.get("message") or {}
        cid = str((msg.get("chat") or {}).get("id", ""))
        data = str(cq.get("data") or "")

        def answer(text=""):
            self._answer_button(cq, text)
        if cid != SETTINGS["telegram_chat"] or not data.startswith("shop:"):
            answer("Not from this chat.")
            return
        who = (cq.get("from") or {}).get("first_name") or "Telegram"
        if data == "shop:refresh":
            answer()
            threading.Thread(target=lambda: (app.SHOP and app.SHOP.poll(), self._edit_devices(msg)),
                             name="telegram-devices", daemon=True).start()
            return
        try:
            _, i, crc, want = data.split(":")
            device = (app.SHOP.devices() if app.SHOP else [])[int(i)]
            if "%08x" % zlib.crc32(device["entity"].encode()) != crc:
                raise ValueError
        except (ValueError, IndexError):
            answer("The list changed: here it is again.")
            self._edit_devices(msg)
            return
        name = device["name"] or app.SHOP.states.get(device["entity"], {}).get("name") or device["entity"]
        if want == "-":
            answer("%s can't be switched now." % name)
            return
        self._switch_from_button(msg, answer, device, name, want == "1", who)

    def _switch_from_button(self, msg, answer, device, name, on, who):
        """Switch `device` for a tapped button, answer the tap and follow the switching in the message."""
        if app.SHOP.states.get(device["entity"], {}).get("state") == ("on" if on else "off"):
            answer("%s is already %s." % (name, "on" if on else "off"))   # an old button: just show the state
            self._edit_devices(msg)
            return
        try:
            app.SHOP.switch(device["entity"], on)
        except (ValueError, RuntimeError) as e:
            answer("Could not switch %s: %s" % (name, e))
            return
        answer("Turning %s %s…" % (name, "on" if on else "off"))
        log_shop.info("%s turned %s from Telegram (%s)", device["entity"], "on" if on else "off", who)
        app.HUB.log("info", "%s turned %s (Telegram)" % (name, "on" if on else "off"))
        threading.Thread(target=self._follow_switch, args=(msg, device, name, on), name="telegram-devices",
                         daemon=True).start()

    def _follow_switch(self, msg, device, name, on):
        """Until Home Assistant shows the new state (as the dashboard's "Turning on..."), then update the message."""
        def state():
            return app.SHOP.states.get(device["entity"], {}).get("state")
        want = "on" if on else "off"
        until = time.time() + SHOP_FAST_FOR
        while time.time() < until and state() != want:
            time.sleep(0.5)
        self._edit_devices(msg, "%s turned %s." % (html_escape(name), want) if state() == want else
                           "%s: no answer from Home Assistant yet; Refresh to see." % html_escape(name))

    def _command(self, msg):
        chat = msg.get("chat") or {}
        if "id" not in chat:
            return
        cid = str(chat["id"])
        name = chat.get("title") or " ".join(filter(None, (chat.get("first_name"), chat.get("last_name")))) \
            or chat.get("username") or cid
        with self.lock:
            self.chats[cid] = {"name": name, "t": time.time()}
            for old in sorted(self.chats, key=lambda k: self.chats[k]["t"])[:-10]:
                del self.chats[old]
        text = (msg.get("text") or "").strip()
        if not text.startswith("/") or time.time() - msg.get("date", 0) > TELEGRAM_OLD_MESSAGE:
            return
        cmd = text.split()[0][1:].split("@")[0].lower()
        if cid != SETTINGS["telegram_chat"]:
            log_notify.info("message from chat %s (%s), which isn't the configured chat", cid, name)
            self.send("This bot reports on a CNC machine. To get its messages in this chat, enter the chat id "
                      "<code>%s</code> in the dashboard: Settings → Telegram." % cid, chat=cid)
            return
        log_notify.info("/%s from %s", cmd, name)
        if cmd == "status":
            self.send(status_text(), photo=True)
        elif cmd == "photo":
            # A photo from each camera, one after the other (named when there are several)
            cams = [c for c in app.CAMERAS if c.enabled()]
            for cam in cams:
                suffix = " · " + html_escape(cam.name) if len(app.CAMERAS) > 1 else ""
                self.send("\U0001f4f7 %s%s" % (html_escape(SETTINGS["name"]), suffix), photo=True, cam=cam)
            if not cams:
                self.send("There is no camera on this machine.")
        elif cmd == "devices":
            self._send_devices()
        else:
            self.send("This bot reports on <b>%s</b>: jobs starting and ending, progress, pauses and E-stop, with "
                      "camera photos and a timelapse of each job. It can't control the machine; it can switch the "
                      "shop devices set up in the dashboard (/devices).\n\n%s"
                      % (html_escape(SETTINGS["name"]), "\n".join("/%s - %s" % c for c in self.COMMANDS)))


def status_text():
    """The machine's status as the lines of the /status message and the test message (HTML)."""
    s = app.HUB.snapshot()[1]
    head = "<b>%s</b>" % html_escape(SETTINGS["name"])
    if not s["bridge_online"]:
        return head + " · OFFLINE (TNG not connected)"
    word = "E-STOP" if s.get("estop") else "PAUSED" if s.get("paused") else "RUNNING" if s.get("running") else "IDLE"
    lines = [head + " · " + word]
    if s.get("file"):
        lines.append(html_escape(job_name(s["file"])))
    total = s.get("line_count") or 0
    if s.get("job") and total:
        line = s.get("line") or 0
        lines.append("Line %s of %s (%d %%)" % (line, total, 100 * line / total))
        left = s.get("time_to_end") or -1
        started = s.get("job_started")
        lines.append(" · ".join(filter(None, (
            "running %s" % fmt_duration(time.time() - started) if started else "",
            "%s left" % fmt_duration(left) if left > 0 else ""))))
    units = "in/min" if s.get("units") == "in" else "mm/min"
    lines.append("Feed %d %s · spindle %d rpm · T%s" % (
        s.get("feed") or 0, units, s.get("spindle") or 0, s.get("tool") or "-"))
    pi = s.get("system") or {}
    if pi.get("temp") is not None:
        lines.append("Pi %.0f °C%s" % (pi["temp"], ", CPU %.0f %%" % pi["cpu"] if pi.get("cpu") is not None else ""))
    return "\n".join(line for line in lines if line)


# ----- Settings: the checks and what follows a change (called by settings_api.py) -----

def _telegram_token(v):
    token = str(v or "").strip()
    if token and not re.match(r"^\d+:[\w-]{20,}$", token):
        raise ValueError("that doesn't look like a bot token (123456:ABC-...)")
    return token


def _telegram_chat(v):
    chat = str(v or "").strip()
    if chat and not re.match(r"^-?\d+$", chat):
        raise ValueError("a chat id is a number")
    return chat


def _setting(key):
    return key, lambda v: clean_setting(key, v)


_SETTINGS_CHECKS = (
    ("telegram_token", _telegram_token), ("telegram_chat", _telegram_chat),
    _setting("notify_progress"), _setting("notify_minutes"), _setting("timelapse_interval"),
    ("notify_photos", bool), ("notify_replace", bool), ("timelapse", bool),
)


def clean_settings(data):
    """The Telegram and timelapse settings asked for in `data` (the bot token and chat, the progress steps, photos
    and timelapse), cleaned: {key: value}. Raises ValueError with what to enter."""
    return clean_keys(data, _SETTINGS_CHECKS)


def clean_event_settings(data):
    """"notify_events" in `data`: {kind: {"send": bool, "silent": bool}}, only the kinds that changed (merged by
    save_settings, under its lock). Raises ValueError for an unknown kind."""
    return clean_keys(data, (("notify_events", _events),))


def _events(asked):
    kinds = {kind for kind, _, _ in NOTIFY_EVENTS}
    if not isinstance(asked, dict) or any(k not in kinds or not isinstance(v, dict) for k, v in asked.items()):
        raise ValueError("notify_events: unknown message kind")
    return {kind: {f: bool(rule[f]) for f in ("send", "silent") if f in rule} for kind, rule in asked.items()}


def on_settings_changed(changes):
    """The settings in `changes` were saved: a new bot token is checked (getMe) on the connect thread, and
    Settings waits for it only a moment."""
    if "telegram_token" in changes and app.NOTIFY:
        app.NOTIFY.connect_soon()
