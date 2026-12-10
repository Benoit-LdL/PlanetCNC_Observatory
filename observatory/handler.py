"""The web server's requests: the bridge's updates (/api/state), the pages and the dashboard's API
(/api/...), the live streams (state, camera), files, settings, updates and logs. The routes are in
Handler.do_GET / do_POST, except what the features add: those register in routes.GET / routes.POST (gcode_meta,
history, maintenance, outline...). What they do is in the methods below them, grouped by subject."""

import functools
import gzip
import hmac
import ipaddress
import json
import logging
import math
import mimetypes
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
import zipfile
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

from observatory import app, demo, routes
from observatory.app import APP_DIR, CONFIG, DEV_MODE, WEB_DIR
from observatory.bridge import BRIDGE_SPEC, ESTOP_PROTOCOL, OPEN_PROTOCOL, derive_state
from observatory.camera import (CAMERA_FPS, CAMERA_KEEPALIVE, CAMERA_SIZES, DEFAULTS as CAMERA_DEFAULTS, MAX_CAMERAS,
                                camera_by_number, camera_entries, camera_snapshot, clean_entry, list_cameras,
                                photo_camera, sync_cameras)
from observatory.demo import DEMO, DEMO_OFFSET, DEMO_START, demo_own
from observatory.ha_api import ha_configured
from observatory.logs import (LOG, LOGS, LOG_FILE, STREAMS, log_bridge, log_camera, log_client, log_files, log_http,
                              log_shop, short_agent)
from observatory.mqtt import MQTT_EVERY
from observatory.settings import (AIR_DEFAULT_PREFIX, DEFAULT_NAME, MAX_NAME_LENGTH, NOTIFY_EVENTS, NOTIFY_MINUTES,
                                  NOTIFY_PROGRESS_STEPS, SETTINGS, SETTINGS_REV, TIMELAPSE_INTERVALS, TOOL_CAMS,
                                  apply_files_dir, files_dir_refusal, files_path, norm_path, notify_rule, save_settings)
from observatory.shop import SHOP_MAX, mdi_path, shop_devices_clean
from observatory.surfacing import MAX_SEND_BYTES, SENT_DIR, SURF_LAST_FILE, work_z_offset
from observatory.system import power_action, system_view
from observatory.tuning import TuningLog
from observatory.util import fmt_duration, html_escape, to_float
from observatory.viewers import VIEWERS


GCODE_EXTS = (".nc", ".ngc", ".gcode", ".gc", ".tap", ".cnc", ".txt")  # as the Files tab and the bridge
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
MAX_BODY_BYTES = 1 * 2**20     # a JSON request body (the pages send a few KB); a bigger one gets a 413 unread
MAX_BRIDGE_STATE_BYTES = 8 * 2**20      # the bridge's /api/state: values, log lines, command results
MAX_BRIDGE_PROGRAM_BYTES = 101 * 2**20  # its /api/program: the bridge's 50 MB limit (MAX_PROGRAM_BYTES), as JSON
SLOW_REQUEST = 3.0             # requests taking longer than this are logged as warnings
IDLE_TIMEOUT = 60.0            # a connection that sends nothing for this long is closed (see Handler.timeout)
STREAM_WRITE_TIMEOUT = 20.0    # a browser that stops reading a live stream for this long is dropped
SSE_TOUCH_EVERY = 5.0          # a live connection tells VIEWERS it is there this often (they expire after 15 s)
SSE_FEED = {"key": None, "entry": None}   # the last state built for the live streams: see sse_entry
AIR_AGES = ("age", "reading_age", "down_for")   # the air quality's fields that change with the clock (air.py view)
SSE_FEED_LOCK = threading.Lock()
SEND_CHUNK = 1 << 20           # _send writes this much at a time: IDLE_TIMEOUT applies to each write
GZIP_MIN_BYTES = 600           # smaller files are sent as they are
GZIP_TYPES = ("text/", "application/json", "application/javascript", "image/svg+xml")  # worth compressing
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
                ".json": "application/json; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png",
                ".webp": "image/webp", ".woff2": "font/woff2", ".glb": "model/gltf-binary"}
STATIC_GZIP = {}               # file path -> (mtime_ns, size, gzip of it): the pages are compressed once
PROGRAM_GZIP = {"id": None, "body": None}   # the loaded program's JSON, gzipped once per program id (_program)
PROGRAM_GZIP_LOCK = threading.Lock()
# The names this server answers to (the Host header): an IP number, a name without a dot (pi, localhost, the
# computer's name: nobody else can own one), a name ending in one of PRIVATE_SUFFIXES (not for sale on the
# internet), and what --allow-host adds. A public name pointing here is DNS rebinding.
PRIVATE_SUFFIXES = (".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain", ".localhost", ".ts.net")
FRAMEABLE_PATHS = ("/camera", "/camera.html")   # a viewer without controls: a Home Assistant card may frame it
ALLOWED_HOSTS = {"localhost", socket.gethostname().lower(), socket.gethostname().lower().split(".")[0]}
REFUSED_HOSTS = set()          # Host names already reported
BRIDGE_PATHS = ("/api/state", "/api/program")   # the bridge's posts: it may use any name for this server
CLIENT_LOG_LIMIT = 120         # lines per minute a browser may send to the log
REJECTED_BRIDGES = {}     # address -> when it was last reported for a wrong token (again after REJECTED_REPORT_EVERY)
REJECTED_REPORT_EVERY = 600   # s; so a token broken again later is logged again without a restart
REJECTED_LOCK = threading.Lock()
CLIENT_LOG_RATE = {}      # browser address -> (minute started, lines received), for CLIENT_LOG_LIMIT
CLIENT_LOG_LOCK = threading.Lock()


def answers_errors(method):
    """A bug in a route becomes a JSON 500, and a traceback in the log, instead of a dropped connection (the page
    would call that 'server unreachable'), as long as nothing was sent yet."""
    @functools.wraps(method)
    def guarded(self):
        try:
            method(self)
        except OSError:
            raise   # a closed or timed out connection: Server.handle_error knows these
        except Exception:
            if self._responded:
                raise
            log_http.error("error while answering %s %s from %s", self.command, self.path, self.client_address[0],
                           exc_info=True)
            self.close_connection = True
            self._json(500, {"ok": False, "message": "server error: see the log"})
    return guarded


def sse_entry(fresh=False):
    """The dashboard's state for the live streams: (state_seq, its JSON without what the clock changes, the SSE
    message, each key's JSON for sse_delta, server_time). Every connected dashboard needs the same one, so it is
    built (the snapshot and its JSON) once per state update and second, not once per connection and message;
    `fresh` builds it again."""
    with SSE_FEED_LOCK:
        key = (app.HUB.state_seq, int(time.time()))
        if fresh or SSE_FEED["key"] != key:
            seq, snap = app.HUB.snapshot()
            now = snap.pop("server_time", None) or time.time()
            air = snap.pop("air", None)   # its ages grow with every message: not news either
            rest = json.dumps(snap, separators=(",", ":"))
            news = rest + json.dumps({k: v for k, v in air.items() if k not in AIR_AGES} if air else air)
            message = 'data: %s,"air":%s,"server_time":%s}\n\n' % (rest[:-1], json.dumps(air, separators=(",", ":")),
                                                                    json.dumps(now))
            # What a delta stream compares key by key: with the air's ages in whole seconds, so it differs once a second
            air_s = dict(air, **{k: int(air[k]) for k in AIR_AGES if air.get(k) is not None}) if air else air
            parts = {k: json.dumps(v, separators=(",", ":")) for k, v in dict(snap, air=air_s).items()}
            SSE_FEED["key"], SSE_FEED["entry"] = (seq, int(now)), (seq, news, message.encode("utf-8"), parts, now)
        return SSE_FEED["entry"]


def sse_delta(parts, now, sent):
    """The message of a delta stream (/api/events?delta=1): the keys of `parts` (key -> JSON) that differ from `sent`,
    what this connection got last (updated here; empty: the first message, with every key), "gone" for the keys that
    left, and server_time. The page merges it into the state it has (web/live-stream.js mergeState)."""
    items = ["%s:%s" % (json.dumps(k), v) for k, v in parts.items() if sent.get(k) != v]
    gone = [k for k in sent if k not in parts]
    sent.update(parts)
    for k in gone:
        del sent[k]
    if gone:
        items.append('"gone":%s' % json.dumps(gone))
    items.append('"server_time":%s' % json.dumps(now))
    return ("data: {%s}\n\n" % ",".join(items)).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    server_version = "PlanetCNCWeb/1.0"
    protocol_version = "HTTP/1.1"
    # The stdlib default (None) waits for ever: a phone that left the Wi-Fi without closing its connection would hold
    # a thread for good, and so would an upload cut off half way. This covers the wait for the next request, the
    # request body, and each write of a response (not the live streams: they set STREAM_WRITE_TIMEOUT).
    timeout = IDLE_TIMEOUT
    _responded = False   # the response headers are out (set by end_headers)

    def log_request(self, code="-", size="-"):
        if self.command == "POST" and self.path == "/api/state":
            return  # the bridge posts 5 times a second
        log_http.debug("%s %s -> %s", self.client_address[0], self.requestline, code)

    def log_error(self, fmt, *args):
        if fmt.startswith("Request timed out"):   # an idle keep-alive connection ended: nothing to warn about
            log_http.debug("%s: %s", self.client_address[0], fmt % args)
            return
        log_http.warning("%s: %s", self.client_address[0], fmt % args)

    def parse_request(self):
        self._started = time.time()
        if not super().parse_request():
            return False
        name = self._refused_host()
        if name:
            self.close_connection = True
            self._send(421, "This server does not answer to the name %s. Open it by its IP number or a name without a "
                            "dot (the computer's name), or start server.py with --allow-host %s\n" % (name, name),
                       "text/plain; charset=utf-8")
            return False
        return True

    def _refused_host(self):
        """The Host name of this request if this server doesn't answer to it, else "". A page on another site
        can point its own name at this server's address (DNS rebinding) and then read the server as if it were
        its own, with the browser's checks gone: refuse names that are not an IP number, a name without
        a dot, a private name (PRIVATE_SUFFIXES), or one of --allow-host. The bridge's posts are not from a browser, and have
        the token: any name will do for them."""
        host = (self.headers.get("Host") or "").strip().lower()
        if not host or (self.command == "POST" and urlparse(self.path).path in BRIDGE_PATHS):
            return ""
        name = host[1:].split("]")[0] if host.startswith("[") else host.rsplit(":", 1)[0] if host.count(":") == 1 else host
        name = name.rstrip(".")
        try:
            ipaddress.ip_address(name.split("%")[0])
            return ""
        except ValueError:
            pass
        if "." not in name or name in ALLOWED_HOSTS or name.endswith(PRIVATE_SUFFIXES) or name in CONFIG.allow_hosts:
            return ""
        if name not in REFUSED_HOSTS:
            REFUSED_HOSTS.add(name)
            log_http.warning("refused %s: Host %s is not an IP number, a name without a dot or a private name "
                             "(*.local, *.lan, *.ts.net...) (to allow it, start server.py with --allow-host %s)",
                             self.client_address[0], host, name)
        return name or host

    def end_headers(self):
        # No page of this app may be shown in a frame on another site: the framed page's own scripts would send
        # X-CNC-Control for a visitor's click (clickjacking). Except the camera page: it only shows the picture.
        if urlparse(self.path).path not in FRAMEABLE_PATHS:
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self._responded = True
        super().end_headers()

    def handle_one_request(self):
        self._started = None
        self._responded = False
        super().handle_one_request()
        if self._started:
            took = time.time() - self._started
            path = urlparse(getattr(self, "path", "")).path
            if took > SLOW_REQUEST and path not in ("/api/events", "/api/camera.mjpg", "/api/camera.jpg",
                                                     "/api/estop", "/api/tng/open", "/api/tng/send",
                                                     "/api/outline/load", "/api/outline/back",
                                                     "/api/update/check", "/api/update/apply", "/api/update/rollback",
                                                     "/api/system/os/check"):
                log_http.warning("slow request: %s %s from %s took %.1f s", self.command, path,
                                 self.client_address[0], took)

    # ---------- helpers ----------

    def _send(self, code, body=b"", ctype="application/json", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        extra = dict(extra or {})
        self.send_header("Cache-Control", extra.pop("Cache-Control", "no-store"))
        for k, v in extra.items():
            self.send_header(k, v)
        if self.close_connection:
            self.send_header("Connection", "close")   # so the client doesn't send its next request on this one
        self.end_headers()
        if self.command != "HEAD":
            # In pieces, because IDLE_TIMEOUT is for a whole write: a big file for a slow phone takes a while
            view = memoryview(body)
            for start in range(0, len(view), SEND_CHUNK):
                self.wfile.write(view[start:start + SEND_CHUNK])

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, separators=(",", ":")))

    def _read_body(self, max_bytes=MAX_BODY_BYTES):
        """The request body (b"" if there is none), or None after answering 400 for a Content-Length that is not
        a number, or 413 for a body over max_bytes (which is then not read)."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > max_bytes:
            self.close_connection = True   # the body stays unread
            if length < 0:
                self._json(400, {"ok": False, "message": "invalid Content-Length"})
            else:
                self._json(413, {"ok": False, "message": "request larger than %.3g MB" % (max_bytes / 2**20)})
            return None
        return self.rfile.read(length) if length else b""

    def json_body(self, max_bytes=MAX_BODY_BYTES):
        """The request body as a dict (a missing body is {}), or None after answering 400 (not a JSON object) or
        413 (over max_bytes) itself: the caller just returns."""
        raw = self._read_body(max_bytes)
        if raw is None:
            return None
        try:
            data = json.loads(raw or b"{}")
        except (ValueError, RecursionError):   # ValueError also covers a UnicodeDecodeError
            data = None
        if not isinstance(data, dict):
            self._json(400, {"ok": False, "message": "expected a JSON object"})
            return None
        return data

    def _bridge_authorized(self):
        if not CONFIG.token:
            # The bridge receives machine commands, so without a token only TNG on this machine may act as one.
            return self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")
        return hmac.compare_digest(self.headers.get("X-Bridge-Token", ""), CONFIG.token)

    # ---------- routes ----------

    def do_HEAD(self):
        # HEAD is answered by the GET handler, which would stream a live body, build a whole zip or queue a TNG
        # call just to throw the body away: only the cheap routes (pages, files, JSON) answer it.
        path = urlparse(self.path).path
        if path in ("/api/events", "/api/camera.mjpg", "/api/files/zip") or path.startswith("/api/tng/"):
            self.send_response(405)
            self.send_header("Allow", "GET, POST")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.do_GET()

    @answers_errors
    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/state":
            self._viewer()
            self._json(200, app.HUB.snapshot()[1])
        elif path == "/api/program":
            self._program()
        elif path == "/api/events":
            self._sse()
        elif path == "/api/camera.mjpg":
            self._camera_stream()
        elif path == "/api/camera.jpg":
            self._camera_still()
        elif path == "/api/update":
            self._json(200, app.UPDATER.status() if app.UPDATER else {"git": False, "message": app.UPDATES_OFF_REASON})
        elif path == "/api/system":
            self._json(200, system_view())
        elif path == "/api/settings":
            self._json(200, self._settings_view())
        elif path == "/api/console":
            try:
                after = int(self._query("after") or 0)
            except ValueError:
                after = 0
            self._json(200, {"lines": app.HUB.console_since(after)})
        elif path == "/api/files":
            self._files_list()
        elif path == "/api/folders":
            self._folders()
        elif path == "/api/files/zip":
            self._files_zip()
        elif path == "/api/files/download":
            self._files_download()
        elif path == "/api/tuning":
            entries, seq = app.TUNING.list()
            self._json(200, {"ok": True, "entries": entries, "seq": seq})
        elif path == "/api/surfacing/presets":
            self._json(200, {"ok": True, "presets": app.PRESETS.list()})
        elif path == "/api/surfacing/bits":
            self._json(200, {"ok": True, "presets": app.BITS.list()})
        elif path == "/dev" and DEV_MODE:
            # Dev mode's page for the simulated machine (dev/machine.html): stop, start, move the Z zero
            try:
                with open(os.path.join(APP_DIR, "dev", "machine.html"), "rb") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            except OSError:
                self._send(404, "dev/machine.html not found", "text/plain")
        elif path == "/api/surfacing/last":
            state = app.HUB.machine()
            self._json(200, {"ok": True, "last": app.SURF_LAST.get(),
                             "now": {"zOffset": work_z_offset(state), "tool": state.get("tool"),
                                     "online": state["bridge_online"]}})
        elif path == "/api/surfacing/defaults":
            self._json(200, {"ok": True, "values": app.SURF_DEFAULTS.get()})
        elif path == "/api/shop/choices":
            self._shop_choices()
        elif path == "/api/shop/icon":
            self._shop_icon()
        elif path == "/api/logs":
            self._logs_list()
        elif path == "/api/logs/tail":
            self._logs_tail()
        elif path == "/api/logs/download":
            self._logs_download()
        elif path in routes.GET:   # what the features add (observatory/routes.py)
            routes.GET[path](self)
        else:
            self._static(path)

    @answers_errors
    def do_POST(self):
        path = urlparse(self.path).path
        if path in routes.POST:   # what the features add (observatory/routes.py)
            if self._require_writer():
                routes.POST[path](self)
            return
        if path in ("/api/update/check", "/api/update/apply", "/api/update/rollback"):
            self._update({"check": "check", "apply": "update", "rollback": "rollback"}[path.rsplit("/", 1)[1]])
            return
        if path == "/api/estop":
            if self._require_writer():
                self._estop()
            return
        if path == "/api/air/check":
            if self._require_writer():
                app.AIR.poll()
                self._json(200, dict(self._settings_view(), message=(
                    "Home Assistant: %d sensors read" % len(app.AIR.values) if not app.AIR.error else app.AIR.error)))
            return
        if path == "/api/shop/switch":
            if self._require_writer():
                self._shop_switch()
            return
        if path == "/api/shop/preset":
            if self._require_writer():
                self._shop_preset()
            return
        if path == "/api/tng/open":
            if self._require_writer():
                self._tng_open()
            return
        if path == "/api/tng/send":
            if self._require_writer():
                self._tng_send()
            return
        if path == "/api/dev/machine" and DEV_MODE and demo.DEMO_RUNNING:
            if self._require_writer():
                self._dev_machine()
            return
        if path == "/api/telegram/test":
            if self._require_writer():
                result = app.NOTIFY.test() if app.NOTIFY else {"ok": False, "message": "not available"}
                self._json(200 if result["ok"] else 409, result)
            return
        if path in ("/api/system/os/check", "/api/system/os/upgrade", "/api/system/power"):
            if self._require_writer():
                self._system_action(path.rsplit("/", 1)[1])
            return
        if path in ("/api/files/upload", "/api/files/delete", "/api/files/move", "/api/files/mkdir",
                    "/api/files/rename"):
            if self._require_writer():
                {"upload": self._files_upload, "delete": self._files_delete,
                 "move": self._files_move, "mkdir": self._files_mkdir,
                 "rename": self._files_rename}[path.rsplit("/", 1)[1]]()
            return
        if path == "/api/settings":
            if self._require_writer():
                self._settings_change()
            return
        if path == "/api/tuning":
            if self._require_writer():
                self._tuning_change()
            return
        if path in ("/api/surfacing/presets", "/api/surfacing/bits"):
            if self._require_writer():
                self._presets_change(app.PRESETS if path.endswith("presets") else app.BITS)
            return
        if path == "/api/surfacing/defaults":
            if self._require_writer():
                self._surf_defaults_change()
            return
        if path == "/api/log":
            if self._require_writer():
                self._client_log()
            return
        if path == "/api/logs/level":
            if self._require_writer():
                self._logs_level()
            return
        if path not in BRIDGE_PATHS:   # not a route: a page's typo is a 404, not a bridge with a wrong token
            self.close_connection = True  # the request body was not read
            self._json(404, {"error": "not found"})
            return
        if not self._bridge_authorized():
            client = self.client_address[0]
            with REJECTED_LOCK:
                now = time.time()
                report = now - REJECTED_BRIDGES.get(client, -REJECTED_REPORT_EVERY) >= REJECTED_REPORT_EVERY
                if report:
                    REJECTED_BRIDGES[client] = now
                    for ip in [a for a, t in REJECTED_BRIDGES.items() if now - t > 6 * REJECTED_REPORT_EVERY]:
                        del REJECTED_BRIDGES[ip]   # an address that stopped trying is forgotten
            if report:
                log_bridge.warning("rejected a bridge from %s: %s", client, (
                    "wrong token (TOKEN in the bridge must match --token)" if CONFIG.token else
                    "without --token only a bridge on this machine is accepted"))
            self.close_connection = True  # the request body was not read
            self._json(403, {"error": "bad token"})
            return
        data = self.json_body(MAX_BRIDGE_PROGRAM_BYTES if path == "/api/program" else MAX_BRIDGE_STATE_BYTES)
        if data is None:
            return
        if path == "/api/state":
            self._bridge_log(data.pop("log", None) or [])
            app.HUB.add_results(data.pop("results", None) or [])
            values = data.get("values")
            if not isinstance(values, dict):
                self._json(400, {"ok": False, "message": "no values: this bridge is too old for this server"})
                return
            reply = {"ok": True}
            # Generic bridge: raw values in, dashboard state out. Send the spec when the bridge doesn't have the
            # current one (first update, or after a server update). Values read without it (the first update has
            # none) or for an older spec would make a blank state, and a running job would "end": not applied.
            current = data.get("spec_id") == BRIDGE_SPEC["id"]
            if not current:
                reply["spec"] = BRIDGE_SPEC
                log_bridge.info("sending the reading spec %s to the bridge (it had %s)",
                                BRIDGE_SPEC["id"], data.get("spec_id"))
            if current and values:
                state = derive_state(values)
                state["bridge_protocol"] = data.get("protocol")
                app.HUB.set_state(state, source=self.client_address[0])
            with app.HUB.cond:
                reply["program_id"] = app.HUB.program["id"]
            # The program id lets the bridge resend the program after a server restart.
            reply["commands"] = app.HUB.take_commands()
            self._json(200, reply)
        elif path == "/api/program":
            name, text = str(data.get("name", "")), str(data.get("text", ""))
            pid = app.HUB.set_program(name, text)
            log_bridge.info("program received: %s (%d lines, %.0f KB, id %s)", name or "(none)",
                            text.count("\n") + (1 if text and not text.endswith("\n") else 0), len(text) / 1024, pid)
            self._json(200, {"ok": True, "program_id": pid})

    def _require_writer(self):
        """Check for anything that changes the machine or the Pi (E-stop, uploads, settings, updates)."""
        self.close_connection = True  # error replies may leave the request body unread
        # A custom header can't be sent by another website without CORS approval, so a
        # page elsewhere can't make the visitor's browser act on the machine.
        if self.headers.get("X-CNC-Control") != "1":
            log_http.warning("refused %s %s from %s: missing X-CNC-Control header", self.command, self.path,
                             self.client_address[0])
            self._json(403, {"ok": False, "message": "missing X-CNC-Control header"})
            return False
        return True

    # ---------- log: from the bridge, from browsers, for the Settings tab ----------

    def _bridge_log(self, entries):
        """Log lines the bridge collected in TNG (sent with its next update, so also those from
        while it couldn't reach the server)."""
        for e in entries[:200]:
            if not isinstance(e, dict):
                continue
            level = {"debug": logging.DEBUG, "warn": logging.WARNING, "error": logging.ERROR}.get(e.get("level"),
                                                                                                  logging.INFO)
            late = time.time() - to_float(e.get("t"), time.time())
            log_bridge.log(level, "[TNG] %s%s", str(e.get("msg", ""))[:4000],
                           " (at %s)" % time.strftime("%H:%M:%S", time.localtime(e["t"])) if late > 3 else "")

    def _client_log(self):
        """Errors and events from a dashboard in a browser."""
        data = self.json_body()
        if data is None:
            return
        ip = self.client_address[0]
        now = time.time()
        with CLIENT_LOG_LOCK:
            window_start, count = CLIENT_LOG_RATE.get(ip, (now, 0))
            if now - window_start > 60:
                window_start, count = now, 0
                for old in [a for a, (t, _) in CLIENT_LOG_RATE.items() if now - t > 60]:
                    del CLIENT_LOG_RATE[old]   # one entry per address seen would only grow
            entries = data.get("entries") if isinstance(data.get("entries"), list) else []
            allowed = max(0, CLIENT_LOG_LIMIT - count)
            CLIENT_LOG_RATE[ip] = (window_start, count + len(entries))
        who = "%s %s" % (ip, short_agent(self.headers.get("User-Agent")))
        for e in entries[:allowed]:
            if isinstance(e, dict):
                level = {"debug": logging.DEBUG, "warn": logging.WARNING,
                         "error": logging.ERROR}.get(e.get("level"), logging.INFO)
                late = now - to_float(e.get("t"), now)  # sent later, e.g. after the connection came back
                log_client.log(level, "[%s] %s%s", who, str(e.get("msg", ""))[:4000],
                               " (page time %s)" % time.strftime("%H:%M:%S", time.localtime(e["t"])) if late > 5 else "")
        if len(entries) > allowed:
            log_client.warning("[%s] %d log lines dropped (more than %d per minute)", who,
                               len(entries) - allowed, CLIENT_LOG_LIMIT)
        if data.get("dropped"):
            log_client.warning("[%s] the page dropped %d log lines it could not send", who, data["dropped"])
        self._json(200, {"ok": True})

    def _logs_list(self):
        files = LOGS.files()
        self._json(200, {"ok": True, "dir": LOGS.dir, "files": files, "total": sum(f["size"] for f in files),
                         "max": LOGS.max_bytes, "keep_days": LOGS.keep_days, "debug": LOGS.debug_enabled()})

    def _logs_tail(self):
        """The end of the current log, optionally only warnings and errors."""
        try:
            lines = max(10, min(2000, int(self._query("lines") or 300)))
        except ValueError:
            lines = 300
        full = LOGS.path(LOG_FILE)
        if not full:
            self._send(200, "No log file (the server was started with --log-dir none).", "text/plain; charset=utf-8")
            return
        with open(full, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 2 * 2**20))  # the last 2 MB is plenty
            text = f.read().decode("utf-8", "replace").splitlines()
        if self._query("level") == "warn":
            text = [t for t in text if " WARNING " in t or " ERROR " in t or " CRITICAL " in t]
        self._send(200, "\n".join(text[-lines:]), "text/plain; charset=utf-8")

    def _logs_download(self):
        full = LOGS.path(self._query("name"))
        if not full:
            self._send(404, "Not found", "text/plain")
            return
        with open(full, "rb") as f:
            self._send(200, f.read(), "text/plain; charset=utf-8",
                       {"Content-Disposition": "attachment; filename*=UTF-8''%s" % quote(os.path.basename(full))})

    def _logs_level(self):
        data = self.json_body()
        if data is None:
            return
        debug = bool(data.get("debug"))
        LOGS.set_debug(debug)
        try:
            save_settings({"log_debug": debug})
        except OSError as e:
            LOG.warning("could not save the log level: %s", e)
        LOG.info("detailed (debug) logging %s from %s", "on" if debug else "off", self.client_address[0])
        with app.HUB.cond:
            app.HUB.state_seq += 1  # tell the dashboards, so they send their debug lines too
            app.HUB.cond.notify_all()
        self._json(200, {"ok": True, "debug": debug})

    # ---------- E-stop: the one command the dashboard can give the machine ----------

    def _estop(self):
        """Switch TNG's E-stop on. The bridge only ever engages it; releasing happens at the machine."""
        who = "%s %s" % (self.client_address[0], short_agent(self.headers.get("User-Agent", "")))
        state = app.HUB.machine()
        if not state["bridge_online"]:
            result = {"ok": False, "message": "TNG bridge is offline - the dashboard cannot reach the machine"}
        elif (state.get("bridge_protocol") or 1) < ESTOP_PROTOCOL:
            result = {"ok": False, "message": "the bridge running in TNG is too old for the E-stop - "
                                              "install the update, or restart TNG"}
        else:
            app.HUB.log("err", "E-STOP pressed on the dashboard (%s)" % who)
            result = app.HUB.wait_result(app.HUB.queue_command({"op": "estop"}, first=True))
        app.HUB.log("ok" if result["ok"] else "err",
                "E-stop: %s" % (result.get("message") or ("done" if result["ok"] else "failed")))
        self._json(200 if result["ok"] else 409, result)

    def _tng_open(self):
        """POST /api/tng/open {"path": "<inside the Files folder>"}: load that program in TNG.

        Loading only: the program is never started, and the bridge refuses while the machine runs.
        """
        data = self.json_body()
        if data is None:
            return
        rel = str(data.get("path") or "")
        full = self._files_path(rel) if rel else None
        if not full or not os.path.isfile(full):
            self._json(409, {"ok": False, "message": "file not found in the Files folder"})
            return
        result = self._open_in_tng(full)
        self._json(200 if result["ok"] else 409, result)

    def _dev_machine(self):
        """Dev mode only: what the operator would do at the machine. {"action": "stop" | "start" | "demo" |
        "zero", "z": mm}: stop the job and wait; start the loaded program; back to the demo part in a loop;
        move the Z zero by z mm (as if Z were set again: to try Surface more's check)."""
        data = self.json_body()
        if data is None:
            return
        try:
            action, z = str(data.get("action") or ""), float(data.get("z") or 0)
        except (ValueError, TypeError):
            self._json(400, {"ok": False, "message": "expected {action, z}"})
            return
        if action == "stop":
            DEMO["hold"] = True
            msg = "job stopped, the machine waits"
        elif action == "start":
            DEMO_START.set()
            DEMO["hold"] = False
            msg = "started: %s" % os.path.basename(DEMO["path"])
        elif action == "demo":
            demo_own()
            DEMO["hold"] = False
            DEMO_START.set()
            msg = "back to the demo part, in a loop"
        elif action == "zero" and math.isfinite(z) and z:
            DEMO_OFFSET[2] += z      # machine - work: the same machine height now reads z mm lower in work Z
            msg = "Z zero moved by %+.3f mm" % z
        else:
            self._json(400, {"ok": False, "message": "unknown action"})
            return
        app.HUB.log("info", "Dev machine: %s" % msg)
        self._json(200, {"ok": True, "message": msg, "file": DEMO["path"], "hold": DEMO["hold"],
                         "zOffset": -DEMO_OFFSET[2]})

    def _tng_send(self):
        """POST /api/tng/send {"name": "surface.nc", "text": "<G-code>"}: load a program in TNG without
        saving it in the Files folder.

        The text goes to a working file in SENT_DIR (only the latest one is kept), which TNG opens.
        Loading only, as /api/tng/open.
        """
        data = self.json_body(2 * MAX_SEND_BYTES)   # the limit below is for the text; JSON escapes some of it
        if data is None:
            return
        text = str(data.get("text") or "")
        name = os.path.basename(str(data.get("name") or "").replace("\\", "/")).strip()
        surf = data.get("surfacing")
        # From the /surfacing page: what the program was made from, kept for Surface more
        if surf is not None:
            try:
                if not isinstance(surf.get("params"), dict) or len(json.dumps(surf["params"])) > 8000:
                    raise ValueError
                final_top, top = float(surf["finalTop"]), float(surf["top"])
                if not (math.isfinite(final_top) and math.isfinite(top)):
                    raise ValueError
            except (ValueError, TypeError, KeyError, AttributeError):
                self._json(400, {"ok": False, "message": "surfacing: expected params, finalTop and top"})
                return
        if not text.strip():
            self._json(400, {"ok": False, "message": "empty program"})
            return
        if len(text) > MAX_SEND_BYTES:
            self._json(413, {"ok": False, "message": "program larger than %d MB" % (MAX_SEND_BYTES // 2**20)})
            return
        name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name).lstrip(".") or "program.nc"
        if not name.lower().endswith(GCODE_EXTS):
            name += ".nc"
        state = app.HUB.machine()
        if state.get("running"):
            # Never touch the file of a program that may be running
            self._json(409, {"ok": False, "message": "the machine is running - send it when it has stopped"})
            return
        z_offset = work_z_offset(state)
        last = app.SURF_LAST.get() if surf is not None and surf.get("more") else None
        if surf is not None and surf.get("more"):
            # Surface more continues from where the last program ended, from the same Z zero: refuse if Z was
            # set again since (it would cut from the wrong height), or if it doesn't go deeper than before
            why = ("there is no earlier surfacing program to continue from" if not last
                   else "TNG doesn't report the machine's position: can't check the Z zero" if z_offset is None
                   or last.get("zOffset") is None
                   else "Z zero is %.3g mm %s than when %s was loaded (Z was set again): Surface more would cut "
                        "from the wrong height - make a new program with the form instead"
                        % (abs(z_offset - last["zOffset"]), "lower" if z_offset > last["zOffset"] else "higher",
                           last.get("name"))
                   if abs(z_offset - last["zOffset"]) > 0.005
                   else "it must go deeper than the last program (Z%s)" % last.get("finalTop")
                   if final_top >= float(last.get("finalTop", 0)) - 1e-6 else "")
            if why:
                log_files.warning("Surface more refused: %s", why)
                self._json(409, {"ok": False, "message": why})
                return
        full = os.path.join(SENT_DIR, name)
        try:
            os.makedirs(SENT_DIR, exist_ok=True)
            for old in os.listdir(SENT_DIR):      # keep only the program just sent
                if old != name:
                    try:
                        os.remove(os.path.join(SENT_DIR, old))
                    except OSError:
                        pass
            tmp = full + ".part"
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            os.replace(tmp, full)
        except OSError as e:
            self._json(500, {"ok": False, "message": "could not write the program: %s" % e})
            return
        result = self._open_in_tng(full)
        if result["ok"] and surf is not None:
            more = bool(surf.get("more"))
            record = {"name": name, "time": time.time(), "params": surf["params"], "top": top, "finalTop": final_top,
                      "zOffset": z_offset, "tool": state.get("tool"),
                      "first": last.get("first") or last.get("name") if more else name,
                      "more": (int(last.get("more") or 0) + 1) if more else 0}
            try:
                result["surfacing_last"] = app.SURF_LAST.set(record)
            except OSError as e:
                log_files.error("cannot save %s: %s", SURF_LAST_FILE, e)
            log_files.info("surfacing program loaded: %s, last pass at Z%s%s", name, final_top,
                           " (Surface more, from Z%s)" % last.get("finalTop") if more else "")
        self._json(200 if result["ok"] else 409, result)

    def _open_in_tng(self, full):
        """Ask TNG to load `full` (a G-code file on this machine); the result for the page."""
        state = app.HUB.machine()
        if not full.lower().endswith(GCODE_EXTS):
            result = {"ok": False, "message": "not a G-code file"}
        elif not state["bridge_online"]:
            result = {"ok": False, "message": "TNG bridge is offline"}
        elif (state.get("bridge_protocol") or 1) < OPEN_PROTOCOL:
            result = {"ok": False, "message": "the bridge running in TNG is too old to load programs - "
                                              "install the update, or restart TNG"}
        elif state.get("running"):
            result = {"ok": False, "message": "the machine is running - load it when it has stopped"}
        else:
            who = "%s %s" % (self.client_address[0], short_agent(self.headers.get("User-Agent", "")))
            result = app.HUB.wait_result(app.HUB.queue_command({"op": "open", "path": full}))
            app.HUB.log("info" if result["ok"] else "err", "Load in TNG: %s - %s (%s)" % (
                os.path.basename(full), result.get("message") or ("done" if result["ok"] else "failed"), who))
            if result["ok"]:
                result["loaded"] = self._wait_loaded(full)
                if not result["loaded"]:
                    result["message"] = "Asked TNG to open it, but TNG doesn't show it as loaded yet"
        return result

    @staticmethod
    def _wait_loaded(full, timeout=4.0):
        """True once TNG reports `full` as its loaded program (TNG may open it a moment later)."""
        end = time.time() + timeout
        while True:
            if norm_path(app.HUB.machine().get("file")) == norm_path(full):
                return True
            if time.time() >= end:
                return False
            time.sleep(0.25)

    # ---------- System window: OS packages, reboot / shut down ----------

    def _system_action(self, action):
        data = self.json_body()
        if data is None:
            return
        if not app.OS_PACKAGES:
            self._json(409, {"ok": False, "message": "only available on a Linux computer with apt"})
            return
        if action == "check":
            self._json(200, dict(app.OS_PACKAGES.check(), ok=True))
            return
        if app.HUB.machine().get("running"):
            self._json(409, {"ok": False, "message": "A program is running - do this afterwards"})
            return
        who = "%s %s" % (self.client_address[0], short_agent(self.headers.get("User-Agent", "")))
        if action == "upgrade":
            result = app.OS_PACKAGES.upgrade(who)
        else:
            result = power_action(str(data.get("action", "")), who)
        self._json(200 if result["ok"] else 409, result)

    # ---------- software update ----------

    def _update(self, action):
        if not self._require_writer():
            return
        if not app.UPDATER:
            self._json(409, {"ok": False, "message": app.UPDATES_OFF_REASON})
            return
        if action == "check":
            self._json(200, app.UPDATER.check())
            return
        if app.HUB.machine().get("running"):
            self._json(409, {"ok": False, "message": "A program is running - update afterwards"})
            return
        app.HUB.log("cmd", "software %s" % action)
        result = app.UPDATER.apply(action)
        app.HUB.log("ok" if result["ok"] else "err", (result.get("output") or result.get("message", "")).strip()[-300:])
        self._json(200 if result["ok"] else 409, result)
        if result.get("restarting"):
            # systemd (Restart=always) starts the new version a few seconds after we exit.
            LOG.info("restarting to run the new version")
            threading.Timer(1.0, lambda: (logging.shutdown(), os._exit(0))).start()

    # ---------- settings ----------

    # ---------- shop devices (Home Assistant) ----------

    def _shop_choices(self):
        if not app.SHOP or not ha_configured():
            self._json(409, {"ok": False, "message": "set up the Home Assistant address and token first"})
            return
        try:
            self._json(200, {"ok": True, "entities": app.SHOP.choices()})
        except RuntimeError as e:
            self._json(502, {"ok": False, "message": str(e)})

    def _shop_icon(self):
        """?name=mdi:saw-blade (or saw-blade): that icon's drawing, for the preview in Settings."""
        icon = self._query("name").strip().lower()
        icon = icon if icon.startswith("mdi:") else "mdi:" + icon
        try:
            self._json(200, {"ok": True, "icon": icon, "path": mdi_path(icon)})
        except ValueError as e:
            self._json(404, {"ok": False, "message": str(e)})
        except RuntimeError as e:
            self._json(502, {"ok": False, "message": str(e)})

    def _shop_switch(self):
        data = self.json_body()
        if data is None:
            return
        entity, on = str(data.get("entity") or ""), bool(data.get("on"))
        try:
            name = app.SHOP.switch(entity, on) if app.SHOP else None
        except ValueError as e:
            self._json(400, {"ok": False, "message": str(e)})
            return
        except RuntimeError as e:
            log_shop.warning("%s %s: %s", "turn on" if on else "turn off", entity, e)
            self._json(502, {"ok": False, "message": str(e)})
            return
        log_shop.info("%s turned %s from %s", entity, "on" if on else "off", self.client_address[0])
        app.HUB.log("info", "%s turned %s" % (name, "on" if on else "off"))
        self._json(200, {"ok": True, "message": "%s turned %s" % (name, "on" if on else "off")})

    def _shop_preset(self):
        data = self.json_body()
        if data is None:
            return
        entity, preset = str(data.get("entity") or ""), str(data.get("preset") or "")
        try:
            name = app.SHOP.set_preset(entity, preset) if app.SHOP else None
        except ValueError as e:
            self._json(400, {"ok": False, "message": str(e)})
            return
        except RuntimeError as e:
            log_shop.warning("preset %s %s: %s", entity, preset, e)
            self._json(502, {"ok": False, "message": str(e)})
            return
        log_shop.info("%s set to %s from %s", entity, preset, self.client_address[0])
        app.HUB.log("info", "%s set to %s" % (name, preset))
        self._json(200, {"ok": True, "message": "%s set to %s" % (name, preset)})

    def _settings_view(self):
        return {"ok": True, "name": SETTINGS["name"], "settings_rev": SETTINGS_REV[0],
                "camera": app.CAMERA.choice if app.CAMERA else "none", "camera_cmd": bool(app.CAMERA and app.CAMERA.command),
                "camera_view": bool(SETTINGS["camera_view"]),
                "camera_note": CONFIG.camera_note, "cameras": list_cameras() if app.CAMERA else [],
                "camera_list": self._camera_list(), "camera_photos": photo_camera().number if app.CAMERA else 1,
                "camera_sizes": CAMERA_SIZES, "camera_fps": CAMERA_FPS, "camera_max": MAX_CAMERAS,
                "camera_default": {"size": CAMERA_DEFAULTS["size"], "fps": CAMERA_DEFAULTS["fps"]},
                "files_dir": CONFIG.files_dir, "files_dir_set": bool(SETTINGS["files_dir"]),
                "files_default": CONFIG.files_default,
                "tool_shape": bool(SETTINGS["tool_shape"]), "tool_cam": SETTINGS["tool_cam"],
                "tool_cams": [{"id": k, "label": v} for k, v in TOOL_CAMS.items()],
                "telegram": app.NOTIFY.view() if app.NOTIFY else None,
                "notify_progress": SETTINGS["notify_progress"], "notify_minutes": SETTINGS["notify_minutes"],
                "notify_photos": bool(SETTINGS["notify_photos"]),
                "notify_replace": bool(SETTINGS["notify_replace"]),
                "notify_events": [dict(zip(("kind", "label", "send", "silent"), (kind, label) + notify_rule(kind)))
                                  for kind, label, _ in NOTIFY_EVENTS],
                "timelapse": bool(SETTINGS["timelapse"]),
                "timelapse_interval": SETTINGS["timelapse_interval"],
                "has_camera": bool(app.CAMERA),
                "mqtt": app.HA.view() if app.HA else None, "air": app.AIR.settings_view() if app.AIR else None,
                "shop_devices": SETTINGS["shop_devices"], "shop_max": SHOP_MAX}

    def _settings_change(self):
        data = self.json_body()
        if data is None:
            return
        changes = {}
        if "name" in data:
            name = " ".join(str(data["name"]).split())[:MAX_NAME_LENGTH]
            changes["name"] = name or DEFAULT_NAME
        try:
            changes.update(self._camera_changes(data))
        except ValueError as e:
            self._json(409 if app.CAMERA is None else 400, {"ok": False, "message": str(e)})
            return
        if "files_dir" in data:
            folder = str(data["files_dir"] or "").strip()
            if folder:
                folder = os.path.realpath(os.path.expanduser(folder))
                if not os.path.isdir(folder):
                    self._json(400, {"ok": False, "message": "folder not found: %s" % folder})
                    return
                refused = files_dir_refusal(folder)
                if refused:
                    log_files.warning("refused %s as the Files folder (asked by %s): %s", folder, self.client_address[0],
                                      refused)
                    self._json(400, {"ok": False, "message": "%s: %s" % (folder, refused)})
                    return
            changes["files_dir"] = folder or None  # empty: back to --files-dir
        if "tool_shape" in data:
            changes["tool_shape"] = bool(data["tool_shape"])
        if "tool_cam" in data:
            if data["tool_cam"] not in TOOL_CAMS:
                self._json(400, {"ok": False, "message": "unknown CAM program %s" % data["tool_cam"]})
                return
            changes["tool_cam"] = data["tool_cam"]
        if "telegram_token" in data:
            token = str(data["telegram_token"] or "").strip()
            if token and not re.match(r"^\d+:[\w-]{20,}$", token):
                self._json(400, {"ok": False, "message": "that doesn't look like a bot token (123456:ABC-...)"})
                return
            changes["telegram_token"] = token
        if "telegram_chat" in data:
            chat = str(data["telegram_chat"] or "").strip()
            if chat and not re.match(r"^-?\d+$", chat):
                self._json(400, {"ok": False, "message": "a chat id is a number"})
                return
            changes["telegram_chat"] = chat
        for key, allowed in (("notify_progress", NOTIFY_PROGRESS_STEPS), ("notify_minutes", NOTIFY_MINUTES),
                             ("timelapse_interval", TIMELAPSE_INTERVALS)):
            if key in data:
                try:
                    value = int(data[key])
                except (TypeError, ValueError):
                    value = None
                if value not in allowed:
                    self._json(400, {"ok": False, "message": "%s must be one of %s" % (key, allowed)})
                    return
                changes[key] = value
        for key in ("notify_photos", "notify_replace", "timelapse"):
            if key in data:
                changes[key] = bool(data[key])
        if "mqtt_enabled" in data:
            changes["mqtt_enabled"] = bool(data["mqtt_enabled"])
        if "mqtt_host" in data:
            host = str(data["mqtt_host"] or "").strip()
            if host.startswith(("mqtt://", "tcp://")):
                host = host.split("://", 1)[1].rstrip("/")
            if len(host) > 253 or not re.match(r"^[\w.:\[\]-]*$", host):
                self._json(400, {"ok": False, "message": "broker: a host name or IP address, e.g. 192.168.1.10"})
                return
            changes["mqtt_host"] = host
        if "mqtt_port" in data:
            try:
                port = int(data["mqtt_port"])
            except (TypeError, ValueError):
                port = 0
            if not 1 <= port <= 65535:
                self._json(400, {"ok": False, "message": "port: a number from 1 to 65535 (usually 1883)"})
                return
            changes["mqtt_port"] = port
        if "mqtt_user" in data:
            changes["mqtt_user"] = str(data["mqtt_user"] or "").strip()[:200]
        if "mqtt_password" in data:
            changes["mqtt_password"] = str(data["mqtt_password"] or "")[:200]
        for key, what in (("mqtt_prefix", "discovery prefix"), ("mqtt_base", "base topic")):
            if key in data:
                topic = str(data[key] or "").strip().strip("/")
                if len(topic) > 120 or any(c in topic for c in "+#") or " " in topic:
                    self._json(400, {"ok": False, "message": "%s: a topic without spaces, + or #" % what})
                    return
                changes[key] = topic or ("homeassistant" if key == "mqtt_prefix" else "")
        for key in ("mqtt_machine_every", "mqtt_system_every"):
            if key in data:
                try:
                    value = int(data[key])
                except (TypeError, ValueError):
                    value = None
                if value not in MQTT_EVERY:
                    self._json(400, {"ok": False, "message": "%s must be one of %s" % (key, MQTT_EVERY)})
                    return
                changes[key] = value
        if "ha_url" in data:
            url = str(data["ha_url"] or "").strip().rstrip("/")
            if url and not re.match(r"^https?://[^\s/]+(/\S*)?$", url):
                self._json(400, {"ok": False, "message": "the address starts with http:// or https://, "
                                                         "e.g. http://homeassistant.local:8123"})
                return
            changes["ha_url"] = url
        if "ha_token" in data:
            token = str(data["ha_token"] or "").strip()
            if token and not re.match(r"^[\w.-]{20,}$", token):
                self._json(400, {"ok": False, "message": "that doesn't look like a long-lived access token"})
                return
            changes["ha_token"] = token
        if "air_prefix" in data:
            prefix = str(data["air_prefix"] or "").strip().lower().rstrip("_") or AIR_DEFAULT_PREFIX
            if "." not in prefix:
                prefix = "sensor." + prefix
            if not re.match(r"^[a-z_]+\.[a-z0-9_]+$", prefix):
                self._json(400, {"ok": False, "message": "an entity id is like sensor.smart_sen55"})
                return
            changes["air_prefix"] = prefix
        if "shop_devices" in data:
            try:
                changes["shop_devices"] = shop_devices_clean(data["shop_devices"], fetch=True)
            except ValueError as e:
                self._json(400, {"ok": False, "message": str(e)})
                return
        if "notify_events" in data:  # {kind: {"send": bool, "silent": bool}}, only the kinds that changed
            asked = data["notify_events"]
            kinds = {kind for kind, _, _ in NOTIFY_EVENTS}
            if not isinstance(asked, dict) or any(k not in kinds or not isinstance(v, dict) for k, v in asked.items()):
                self._json(400, {"ok": False, "message": "notify_events: unknown message kind"})
                return
            events = {k: dict(v) for k, v in (SETTINGS["notify_events"] or {}).items()}
            for kind, rule in asked.items():
                events.setdefault(kind, {}).update({f: bool(rule[f]) for f in ("send", "silent") if f in rule})
            changes["notify_events"] = events
        # A saved secret must not follow a changed address: it would be sent to whatever answers there now (anyone
        # on the network could point it at their own computer). Type it again with the new address.
        removed = []
        if ("ha_url" in changes and changes["ha_url"].lower() != SETTINGS["ha_url"].lower() and SETTINGS["ha_token"]
                and "ha_token" not in changes):
            changes["ha_token"] = ""
            removed.append("Home Assistant token")
        if ("mqtt_host" in changes and changes["mqtt_host"].lower() != SETTINGS["mqtt_host"].lower()
                and SETTINGS["mqtt_password"] and "mqtt_password" not in changes):
            changes["mqtt_password"] = ""
            removed.append("MQTT password")
        # Where the app sends its secrets, and who it answers to: logged as a warning, and the Telegram chat that
        # was in use hears of it (sent now: it needs the bot and chat that are saved now)
        moved = [k for k in ("ha_url", "mqtt_host", "telegram_chat", "telegram_token")
                 if k in changes and changes[k] != SETTINGS[k]]
        if app.NOTIFY and app.NOTIFY.configured() and {"telegram_chat", "telegram_token"} & set(moved):
            app.NOTIFY.send("\U000026a0 <b>The Telegram settings were changed</b> from %s (%s): %s. If this was not you, "
                            "someone on your network changed them." % (
                                html_escape(self.client_address[0]), html_escape(short_agent(self.headers.get("User-Agent"))),
                                " and ".join({"telegram_chat": "the chat", "telegram_token": "the bot token"}[k]
                                             for k in moved if k.startswith("telegram_"))),
                            timeout=5)
        try:
            save_settings(changes)
        except OSError as e:
            self._json(500, {"ok": False, "message": "could not save settings: %s" % e})
            return
        (LOG.warning if moved else LOG.info)(
            "settings changed from %s: %s", self.client_address[0],
            {k: ("***" if k in ("telegram_token", "mqtt_password", "ha_token") and v else v) for k, v in changes.items()})
        if removed:
            LOG.warning("the %s was removed: its address changed", " and ".join(removed))
        if "telegram_token" in changes and app.NOTIFY:
            app.NOTIFY.connect()
            v = app.NOTIFY.view()
            app.HUB.log("info" if v["bot"] or not v["token_set"] else "warn", "Telegram: %s" % (
                "connected as @%s" % v["bot"] if v["bot"] else v["error"] or "off"))
        if app.HA and any(k in changes for k in ("mqtt_enabled", "mqtt_host", "mqtt_port", "mqtt_user", "mqtt_password",
                                              "mqtt_prefix", "mqtt_base")):
            app.HA.settings_changed()
            app.HUB.log("info", "Home Assistant (MQTT): %s" % ("connecting to %s" % SETTINGS["mqtt_host"] if app.HA.enabled()
                                                            else "off"))
        if app.SHOP and changes.keys() & {"ha_url", "ha_token", "shop_devices"}:
            app.SHOP.reconfigure()
            if "shop_devices" in changes:
                app.HUB.log("info", "Shop devices: %s" % (", ".join(d["name"] or d["entity"] for d in changes["shop_devices"])
                                                      or "none"))
        if app.AIR and changes.keys() & {"ha_url", "ha_token", "air_prefix"}:
            app.AIR.reconfigure()
            app.HUB.log("info", "Air quality: %s" % ("reading %s from %s" % (SETTINGS["air_prefix"], SETTINGS["ha_url"])
                                                 if app.AIR.configured() else "off"))
        if "cameras" in changes:
            self._cameras_changed(changes)
        if "name" in changes:
            app.HUB.log("info", "Machine name: %s" % changes["name"])
        if "tool_shape" in changes or "tool_cam" in changes:
            app.HUB.log("info", "Tool in 3D view: %s" % (
                "from %s tool comments" % TOOL_CAMS[SETTINGS["tool_cam"]] if SETTINGS["tool_shape"] else "standard"))
        if "files_dir" in changes:
            apply_files_dir()
            app.HUB.log("info", "Files folder: %s" % (CONFIG.files_dir or "none"))
        with app.HUB.cond:
            app.HUB.state_seq += 1  # push the change to every open dashboard
            app.HUB.cond.notify_all()
        self._json(200, dict(self._settings_view(), message="Saved" if not removed else
                             "Saved. The address changed, so the saved %s was removed: enter it again." % " and ".join(removed)))

    # ---------- cameras (Settings → Camera) ----------

    def _camera_list(self):
        """The cameras for Settings: what Settings keeps, with the device each one really uses."""
        if not app.CAMERA:
            return []
        out = []
        for i, e in enumerate(camera_entries()):
            cam = app.CAMERAS[i] if i < len(app.CAMERAS) else None
            out.append(dict(e, n=i + 1, device=cam.choice if cam else e["device"] or "auto",
                            command=bool(cam and cam.command)))
        return out

    def _camera_changes(self, data):
        """The camera settings asked for: "camera_list" (every camera, as Settings shows them) and
        "camera_photos" (1, 2...). Returns the settings to save; raises ValueError with what is wrong."""
        if not data.keys() & {"camera_list", "camera_photos"}:
            return {}
        if not app.CAMERA:
            raise ValueError(CONFIG.camera_note or "camera disabled")
        current = camera_entries()
        entries = current
        if "camera_list" in data:
            asked = data["camera_list"]
            if not isinstance(asked, list) or not 1 <= len(asked) <= MAX_CAMERAS or \
                    not all(isinstance(c, dict) for c in asked):
                raise ValueError("between 1 and %d cameras" % MAX_CAMERAS)
            if len(asked) < len(current) and any(cam.command for cam in app.CAMERAS[len(asked):]):
                raise ValueError("a camera with a custom command on the server can't be removed")
            for c in asked:
                if c.get("size") not in (None, "") + CAMERA_SIZES or c.get("fps") not in (None, 0, "") + CAMERA_FPS:
                    raise ValueError("size: one of %s; frame rate: one of %s" % (", ".join(CAMERA_SIZES), CAMERA_FPS))
            entries = [clean_entry(c, i) for i, c in enumerate(asked)]
        # A device must be one found now, or one already chosen (unplugged for the moment)
        found = {c["path"] for c in list_cameras()} | {e["device"] for e in current} | {c.choice for c in app.CAMERAS}
        for e in entries:
            if e["device"] and e["device"] not in ("auto", "none") and e["device"] not in found:
                raise ValueError("no camera %s" % e["device"])
        # Camera 1 keeps following --camera as long as its device isn't changed here
        if current[0]["device"] is None and entries[0]["device"] == app.CAMERA.choice:
            entries[0]["device"] = None
        photos = data.get("camera_photos", SETTINGS["camera_photos"])
        try:
            photos = int(photos)
        except (TypeError, ValueError):
            photos = 0
        if "camera_photos" in data and not 1 <= photos <= len(entries):
            raise ValueError("the camera for photos is 1 to %d" % len(entries))
        return {"cameras": entries, "camera": entries[0]["device"], "camera_view": any(e["view"] for e in entries),
                "camera_photos": min(max(photos, 1), len(entries))}

    def _cameras_changed(self, changes):
        """Apply the saved camera settings: start, change or stop cameras, and say what changed in the console."""
        def summary():
            many = len(app.CAMERAS) > 1
            return "; ".join("%s: %s%s%s" % (c.name, "custom command" if c.command else c.choice,
                                              "" if c.view else ", not on the dashboard",
                                              ", photos" if many and c is photo_camera() else "") for c in app.CAMERAS)
        before = summary()
        sync_cameras()
        after = summary()
        if after != before:
            app.HUB.log("info", "Camera%s: %s" % ("s" if len(app.CAMERAS) > 1 else "", after))

    # ---------- file folder (--files-dir) ----------

    def _query(self, name):
        return parse_qs(urlparse(self.path).query).get(name, [""])[0]

    def _files_path(self, rel):
        """Absolute path for `rel` inside the files folder, or None if it would leave it or reach a hidden entry."""
        return files_path(rel)

    def _folders(self):
        """The folders (names only, never files) in a folder anywhere on the Pi: the folder
        picker of Settings > Files. Starts in the Files folder; shortcuts to home, USB drives
        and the root."""
        start = CONFIG.files_dir or os.path.expanduser("~")
        full = os.path.realpath(os.path.expanduser(self._query("path") or start))
        if not os.path.isdir(full):
            self._json(404, {"ok": False, "message": "folder not found: %s" % full})
            return
        try:
            with os.scandir(full) as it:
                dirs = sorted((e.name for e in it if not e.name.startswith(".") and e.is_dir()), key=str.lower)
        except OSError as e:
            self._json(403, {"ok": False, "path": full, "message": "cannot open %s: %s" % (full, e.strerror or e)})
            return
        parent = os.path.dirname(full)
        home = os.path.realpath(os.path.expanduser("~"))
        places = [{"name": "Home", "path": home}]
        for usb in ("/media/" + os.path.basename(home), "/media", "/mnt"):
            if os.path.isdir(usb):
                places.append({"name": "USB drives", "path": usb})
                break
        places.append({"name": "Whole disk", "path": os.path.abspath(os.sep)})
        self._json(200, {"ok": True, "path": full, "parent": parent if parent != full else None,
                         "dirs": dirs, "places": places})

    def _files_list(self):
        rel = self._query("path")
        full = self._files_path(rel)
        if not full or not os.path.isdir(full):
            self._json(404, {"ok": False, "message": "folder not found"})
            return
        entries = []
        with os.scandir(full) as it:
            for e in it:
                if e.name.startswith("."):
                    continue
                try:
                    st = e.stat()
                    entries.append({"name": e.name, "dir": e.is_dir(), "size": st.st_size, "mtime": st.st_mtime})
                except OSError:
                    pass
        entries.sort(key=lambda e: (not e["dir"], e["name"].lower()))
        root = os.path.realpath(CONFIG.files_dir)
        rel = "" if full == root else os.path.relpath(full, root).replace(os.sep, "/")
        self._json(200, {"ok": True, "root": os.path.basename(root) or root, "path": rel, "abs": full,
                         "entries": entries})

    def _files_download(self):
        full = self._files_path(self._query("path"))
        if not full or not os.path.isfile(full):
            self._send(404, "Not found", "text/plain")
            return
        name = os.path.basename(full)
        disposition = "inline" if self._query("inline") else "attachment"
        # Streamed, not read whole: a file can be up to MAX_UPLOAD_BYTES. G-code goes out gzipped (in chunks: its
        # compressed size isn't known beforehand) to browsers that take it: it shrinks to about a third.
        with open(full, "rb") as f:
            st = os.fstat(f.fileno())
            zipped = (name.lower().endswith(GCODE_EXTS) and st.st_size >= GZIP_MIN_BYTES
                      and self.request_version == "HTTP/1.1" and self._accepts_gzip())
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Last-Modified", self.date_time_string(st.st_mtime))
            self.send_header("Content-Disposition", "%s; filename*=UTF-8''%s" % (disposition, quote(name)))
            if zipped:
                self.send_header("Vary", "Accept-Encoding")
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Transfer-Encoding", "chunked")
            else:
                self.send_header("Content-Length", str(st.st_size))
            self.end_headers()
            if self.command == "HEAD":
                return
            if zipped:
                packer = zlib.compressobj(6, zlib.DEFLATED, 31)
                while True:
                    chunk = f.read(SEND_CHUNK)
                    out = packer.compress(chunk) if chunk else packer.flush()
                    if out:   # (an empty chunk would end the body)
                        self.wfile.write(b"%x\r\n%s\r\n" % (len(out), out))
                    if not chunk:
                        break
                self.wfile.write(b"0\r\n\r\n")
                return
            left = st.st_size
            while left > 0:
                chunk = f.read(min(SEND_CHUNK, left))
                if not chunk:   # the file got shorter while it was sent: the length promised can't be kept
                    self.close_connection = True
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    def _files_zip(self):
        """A folder of the files folder, with everything in it, as one zip (built in a temporary
        file and streamed, so a big folder doesn't have to fit in memory). Hidden files are left out."""
        full = self._files_path(self._query("path"))
        if not full or not os.path.isdir(full):
            self._send(404, "Not found", "text/plain")
            return
        name = (os.path.basename(full) or "files") + ".zip"
        root = os.path.realpath(CONFIG.files_dir)
        count = 0
        with tempfile.TemporaryFile() as tmp:
            try:
                # Level 1: G-code still shrinks a lot, and this runs on the request thread while TNG may be cutting
                with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
                    for folder, dirs, files in os.walk(full):
                        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                        rel_dir = os.path.relpath(folder, full)
                        if not files and not dirs and rel_dir != ".":
                            z.writestr(rel_dir.replace(os.sep, "/") + "/", "")   # keep empty folders
                        for f in sorted(files):
                            if f.startswith("."):
                                continue
                            src = os.path.join(folder, f)
                            if os.path.islink(src) and not self._files_path(os.path.relpath(src, root)):
                                continue   # a link out of the Files folder: the download refuses it too
                            try:
                                z.write(src, os.path.normpath(os.path.join(rel_dir, f)))
                                count += 1
                            except OSError as e:
                                log_files.warning("zip of %s: skipped %s: %s", full, f, e)
            except OSError as e:
                log_files.error("zip of %s failed: %s", full, e)
                self._send(500, "could not make the zip: %s" % e, "text/plain")
                return
            size = tmp.tell()
            tmp.seek(0)
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''%s" % quote(name))
            self.end_headers()
            if self.command != "HEAD":
                shutil.copyfileobj(tmp, self.wfile, 1 << 20)
        log_files.info("zip of %s: %d files, %d bytes (to %s)", full, count, size, self.client_address[0])

    def _files_upload(self):
        folder = self._files_path(self._query("path"))
        name = os.path.basename(self._query("name").replace("\\", "/")).strip()
        if not folder or not os.path.isdir(folder):
            self._json(404, {"ok": False, "message": "folder not found"})
            return
        if not name or len(name) > 100 or name.startswith(".") or any(c in name for c in '<>:"|?*\0'):
            self._json(400, {"ok": False, "message": "invalid file name"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length <= 0:   # a missing or empty body must not replace a program with an empty file
            self._json(400, {"ok": False, "message": "invalid or missing Content-Length"})
            return
        if length > MAX_UPLOAD_BYTES:
            self._json(413, {"ok": False, "message": "file larger than %d MB" % (MAX_UPLOAD_BYTES // 2**20)})
            return
        target = os.path.join(folder, name)
        if os.path.exists(target) and self._query("overwrite") != "1":
            self._json(409, {"ok": False, "exists": True, "message": "%s already exists" % name})
            return
        # Write to a temporary file first so a broken upload never leaves half a file behind.
        # (mkstemp: two uploads of one name at once must not write into the same temporary file)
        try:
            fd, tmp = tempfile.mkstemp(dir=folder, prefix=".upload-")
        except OSError as e:
            log_files.error("upload of %s from %s failed: %s", target, self.client_address[0], e)
            self._json(500, {"ok": False, "message": "could not save: %s" % e})
            return
        try:
            with os.fdopen(fd, "wb") as f:
                left = length
                while left > 0:
                    chunk = self.rfile.read(min(left, 1 << 20))
                    if not chunk:
                        raise OSError("upload interrupted")
                    f.write(chunk)
                    left -= len(chunk)
            os.replace(tmp, target)
        except OSError as e:
            try:
                os.remove(tmp)
            except OSError:
                pass
            log_files.error("upload of %s from %s failed: %s", target, self.client_address[0], e)
            self._json(500, {"ok": False, "message": "could not save: %s" % e})
            return
        log_files.info("uploaded %s (%d bytes, from %s)", target, length, self.client_address[0])
        self._json(200, {"ok": True, "message": "uploaded %s" % name})

    def _files_delete(self):
        data = self.json_body()
        if data is None:
            return
        full = self._files_path(str(data.get("path", "")))
        if not full or full == os.path.realpath(CONFIG.files_dir) or not os.path.isfile(full):
            self._json(404, {"ok": False, "message": "file not found (only files can be deleted)"})
            return
        try:
            os.remove(full)
        except OSError as e:
            log_files.error("deleting %s failed: %s", full, e)
            self._json(500, {"ok": False, "message": "could not delete: %s" % e})
            return
        log_files.info("deleted %s (from %s)", full, self.client_address[0])
        self._json(200, {"ok": True, "message": "deleted %s" % os.path.basename(full)})

    def _files_mkdir(self):
        """Make a new folder inside a folder of the files folder (New folder in the Files tab)."""
        data = self.json_body()
        if data is None:
            return
        rel, name = str(data.get("path", "")), str(data.get("name", "")).strip()
        parent = self._files_path(rel)
        if not parent or not os.path.isdir(parent):
            self._json(404, {"ok": False, "message": "folder not found"})
            return
        if (not name or name in (".", "..") or name.startswith(".") or len(name) > 100
                or any(c in name for c in '/\\<>:"|?*\0')):
            self._json(400, {"ok": False, "message": "invalid folder name"})
            return
        target = os.path.join(parent, name)
        if os.path.exists(target):
            self._json(409, {"ok": False, "message": "%s already exists" % name})
            return
        try:
            os.mkdir(target)
        except OSError as e:
            log_files.error("making folder %s failed: %s", target, e)
            self._json(500, {"ok": False, "message": "could not make the folder: %s" % e})
            return
        log_files.info("made folder %s (from %s)", target, self.client_address[0])
        self._json(200, {"ok": True, "message": "made folder %s" % name})

    def _files_rename(self):
        """Rename a folder of the files folder (the pencil in the Files tab). Not one holding the
        file loaded in TNG: TNG would lose it."""
        data = self.json_body()
        if data is None:
            return
        rel, name = str(data.get("path", "")), str(data.get("name", "")).strip()
        full = self._files_path(rel)
        if not full or full == os.path.realpath(CONFIG.files_dir) or not os.path.isdir(full):
            self._json(404, {"ok": False, "message": "folder not found"})
            return
        if (not name or name in (".", "..") or name.startswith(".") or len(name) > 100
                or any(c in name for c in '/\\<>:"|?*\0')):
            self._json(400, {"ok": False, "message": "invalid folder name"})
            return
        old = os.path.basename(full)
        if name == old:
            self._json(200, {"ok": True, "message": "%s keeps its name" % old})
            return
        loaded = app.HUB.machine().get("file")
        if loaded and norm_path(loaded).startswith(norm_path(full) + os.sep):
            self._json(409, {"ok": False, "message": "%s holds the file loaded in TNG: it cannot be renamed" % old})
            return
        target = os.path.join(os.path.dirname(full), name)
        # A case-only change on Windows is the same folder: allowed
        if os.path.exists(target) and os.path.normcase(target) != os.path.normcase(full):
            self._json(409, {"ok": False, "message": "%s already exists" % name})
            return
        try:
            os.rename(full, target)
        except OSError as e:
            log_files.error("renaming %s to %s failed: %s", full, name, e)
            self._json(500, {"ok": False, "message": "could not rename: %s" % (e.strerror or e)})
            return
        log_files.info("renamed folder %s to %s (from %s)", full, name, self.client_address[0])
        self._json(200, {"ok": True, "message": "renamed %s to %s" % (old, name)})

    def _files_move(self):
        """Move a file into another folder of the files folder (drag and drop in the Files tab).
        Never the file loaded in TNG: TNG would lose it."""
        data = self.json_body()
        if data is None:
            return
        rel, to = str(data.get("path", "")), str(data.get("to", ""))
        overwrite = bool(data.get("overwrite"))
        full = self._files_path(rel)
        folder = self._files_path(to)
        if not full or full == os.path.realpath(CONFIG.files_dir) or not os.path.isfile(full):
            self._json(404, {"ok": False, "message": "file not found (only files can be moved)"})
            return
        if not folder or not os.path.isdir(folder):
            self._json(404, {"ok": False, "message": "folder not found"})
            return
        name = os.path.basename(full)
        if os.path.dirname(full) == folder:
            self._json(200, {"ok": True, "message": "%s is already there" % name})
            return
        loaded = app.HUB.machine().get("file")
        if loaded and norm_path(loaded) == norm_path(full):
            self._json(409, {"ok": False, "message": "%s is loaded in TNG: it cannot be moved" % name})
            return
        target = os.path.join(folder, name)
        if os.path.exists(target) and not overwrite:
            self._json(409, {"ok": False, "exists": True, "message": "%s already exists there" % name})
            return
        try:
            os.replace(full, target)
        except OSError as e:
            log_files.error("moving %s to %s failed: %s", full, folder, e)
            self._json(500, {"ok": False, "message": "could not move: %s" % e})
            return
        log_files.info("moved %s to %s (from %s)", full, folder, self.client_address[0])
        root = os.path.realpath(CONFIG.files_dir)
        where = os.path.basename(root) if folder == root else os.path.relpath(folder, root).replace(os.sep, "/")
        self._json(200, {"ok": True, "message": "moved %s to %s" % (name, where)})

    # ---------- feeds log (Feeds & steps window, Feeds tab) ----------

    def _tuning_change(self):
        data = self.json_body()
        if data is None:
            return
        action = data.get("action")
        try:
            if action == "add":
                rel = str(data.get("path", ""))
                full = self._files_path(rel)
                if not full or not os.path.isfile(full):
                    self._json(404, {"ok": False, "message": "file not found"})
                    return
                ops = data.get("ops")
                if not isinstance(ops, list) or len(json.dumps(ops)) > 200000:
                    self._json(400, {"ok": False, "message": "invalid operations"})
                    return
                entry = app.TUNING.add({"time": time.time(), "name": os.path.basename(full), "path": rel, "abs": full,
                                    "source": str(data.get("source", ""))[:300], "base": str(data.get("base", ""))[:300],
                                    "units": "in" if data.get("units") == "in" else "mm", "ops": TuningLog.clean_ops(ops),
                                    "status": "", "note": str(data.get("note", ""))[:1000], "runs": []})
                log_files.info("feeds log: %s adjusted from %s (from %s)", rel, entry["source"], self.client_address[0])
                result = (200, {"ok": True, "entry": entry})
            elif action == "update":
                changes = {}
                if "status" in data:
                    if data["status"] not in TuningLog.STATUSES:
                        self._json(400, {"ok": False, "message": "invalid status"})
                        return
                    changes["status"] = data["status"]
                if "note" in data:
                    changes["note"] = str(data["note"])[:1000]
                e = app.TUNING.update(str(data.get("id", "")), changes)
                result = (200 if e else 404, {"ok": bool(e), "entry": e, "message": "" if e else "entry not found"})
            elif action == "delete":
                ok = app.TUNING.delete(str(data.get("id", "")))
                result = (200 if ok else 404, {"ok": ok, "message": "deleted" if ok else "entry not found"})
            else:
                self._json(400, {"ok": False, "message": "unknown action"})
                return
        except OSError as e:
            log_files.error("cannot save the feeds log: %s", e)
            self._json(500, {"ok": False, "message": "could not save: %s" % e})
            return
        with app.HUB.cond:
            app.HUB.state_seq += 1  # every open dashboard reloads the log
            app.HUB.cond.notify_all()
        self._json(*result)

    # ---------- material presets of the /surfacing page ----------

    def _surf_defaults_change(self):
        """Save the /surfacing page's "More settings": {"values": {key: value, ...}}, any of them."""
        data = self.json_body()
        if data is None:
            return
        try:
            values = app.SURF_DEFAULTS.clean(data.get("values"))
        except (ValueError, AttributeError) as e:
            self._json(400, {"ok": False, "message": str(e) if isinstance(e, ValueError) else "invalid values"})
            return
        try:
            saved = app.SURF_DEFAULTS.update(values)
        except OSError as e:
            log_files.error("cannot save the surfacing defaults: %s", e)
            self._json(500, {"ok": False, "message": "could not save: %s" % e})
            return
        log_files.info("surfacing defaults saved: %s (from %s)", values, self.client_address[0])
        self._json(200, {"ok": True, "values": saved})

    def _presets_change(self, store):
        """Save, import or delete a material or a bit (store: PRESETS or BITS)."""
        data = self.json_body()
        if data is None:
            return
        action = data.get("action")
        try:
            if action == "save":
                name, values = store.clean(data.get("name"), data.get("values"))
                replaces = data.get("replaces")   # a rename: the old name goes in the same write
                store.save(name, values, replaces if isinstance(replaces, str) else None)
                log_files.info("surfacing %s %s saved: %s (from %s)", store.what, name, values, self.client_address[0])
                result = {"ok": True, "name": name, "message": "Saved %s" % name}
            elif action == "import":   # many at once, one write of the file
                added, errors = store.import_many(data.get("presets"), data.get("replace") is True)
                log_files.info("surfacing %s imported: %d saved, %d refused (from %s)", store.what_plural, len(added), len(errors),
                               self.client_address[0])
                result = {"ok": True, "added": len(added), "errors": errors, "message": "Imported %d" % len(added)}
            elif action == "delete":
                name = str(data.get("name", ""))
                if not store.delete(name):
                    self._json(404, {"ok": False, "message": "no %s called %s" % (store.what, name)})
                    return
                log_files.info("surfacing %s %s deleted (from %s)", store.what, name, self.client_address[0])
                result = {"ok": True, "message": "Deleted %s" % name}
            else:
                self._json(400, {"ok": False, "message": "unknown action"})
                return
        except ValueError as e:
            self._json(400, {"ok": False, "message": str(e)})
            return
        except OSError as e:
            log_files.error("cannot save the surfacing %s: %s", store.what_plural, e)
            self._json(500, {"ok": False, "message": "could not save: %s" % e})
            return
        self._json(200, dict(result, presets=store.list()))

    def _static(self, path):
        if path in ("/planing", "/planing.html"):   # the page's old name: bookmarks keep working
            self.send_response(301)
            self.send_header("Location", "/surfacing")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path in ("", "/"):
            path = "/index.html"
        elif path == "/camera":
            path = "/camera.html"  # the camera on its own, without the dashboard
        elif path == "/surfacing":
            path = "/surfacing.html"  # program for surfacing rough stock
        elif path == "/materials":
            path = "/materials.html"  # the surfacing page's materials: see, change, add, import, export
        elif path == "/system":
            path = "/system.html"  # versions, updates, reboot / shut down
        elif path == "/history":
            path = "/history.html"  # jobs, statistics, maintenance
        elif path == "/settings":
            path = "/settings.html"  # name, camera, Files folder, Telegram, timelapse, logs
        # realpath + commonpath: a plain startswith(WEB_DIR) also lets a sibling like web-old/ through
        web = os.path.realpath(WEB_DIR)
        full = os.path.realpath(os.path.join(web, path.lstrip("/")))
        try:
            inside = os.path.commonpath([web, full]) == web
        except ValueError:   # another drive on Windows
            inside = False
        if not inside or not os.path.isfile(full):
            self._send(404, "Not found", "text/plain")
            return
        # A fixed table for what web/ holds: guess_type reads the host's mime.types (or the Windows registry)
        ext = os.path.splitext(full)[1].lower()
        ctype = STATIC_TYPES.get(ext) or mimetypes.guess_type(full)[0] or "application/octet-stream"
        # Browsers keep every file but ask each time whether it changed (an update changes the files' dates), and
        # get "304 Not Modified" if not. Text files go out gzipped to those that accept it, compressed once.
        st = os.stat(full)
        packed = ctype.startswith(GZIP_TYPES)
        use_gzip = packed and st.st_size >= GZIP_MIN_BYTES and self._accepts_gzip()
        etag = '"%x-%x%s"' % (st.st_mtime_ns, st.st_size, "-gz" if use_gzip else "")
        headers = {"Cache-Control": "no-cache", "ETag": etag, "X-Content-Type-Options": "nosniff"}
        if packed:
            headers["Vary"] = "Accept-Encoding"
        if use_gzip:
            headers["Content-Encoding"] = "gzip"
        asked = [t.strip() for t in self.headers.get("If-None-Match", "").split(",")]
        if etag in asked or "W/" + etag in asked or "*" in asked:
            self.send_response(304)
            for k, v in headers.items():
                if k != "Content-Encoding":
                    self.send_header(k, v)
            self.end_headers()
            return
        body = None
        cached = STATIC_GZIP.get(full) if use_gzip else None
        if cached and cached[:2] == (st.st_mtime_ns, st.st_size):
            body = cached[2]
        if body is None:
            with open(full, "rb") as f:
                body = f.read()
            if use_gzip:
                body = gzip.compress(body, 6, mtime=0)
                STATIC_GZIP[full] = (st.st_mtime_ns, st.st_size, body)
        self._send(200, body, ctype, headers)

    def _program(self):
        """GET /api/program: the loaded program as {"id", "name", "text"}. Every browser that opens a page wants the
        same JSON, which for a big program takes a while to make and send, so it is gzipped once per program id
        (not rebuilt for each request), and the id is its ETag: a browser that already has it gets a 304."""
        with app.HUB.cond:
            prog = app.HUB.program   # set_program replaces it as a whole and never changes it
        zipped = len(prog["text"]) >= GZIP_MIN_BYTES and self._accepts_gzip()
        etag = '"%s%s"' % (prog["id"], "-gz" if zipped else "")
        headers = {"Cache-Control": "no-cache", "ETag": etag, "Vary": "Accept-Encoding"}
        asked = [t.strip() for t in self.headers.get("If-None-Match", "").split(",")]
        if etag in asked or "W/" + etag in asked:
            self.send_response(304)
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            return
        if zipped:
            headers["Content-Encoding"] = "gzip"
            with PROGRAM_GZIP_LOCK:
                if PROGRAM_GZIP["id"] != prog["id"]:
                    PROGRAM_GZIP["id"] = PROGRAM_GZIP["body"] = None   # the old one goes before the new one is made
                    PROGRAM_GZIP["body"] = gzip.compress(
                        json.dumps(prog, separators=(",", ":")).encode("utf-8"), 6, mtime=0)
                    PROGRAM_GZIP["id"] = prog["id"]
                body = PROGRAM_GZIP["body"]
        else:
            body = json.dumps(prog, separators=(",", ":"))
        self._send(200, body, "application/json", headers)

    def _accepts_gzip(self):
        """Does the browser take gzip (Accept-Encoding)?"""
        for part in self.headers.get("Accept-Encoding", "").split(","):
            coding, _, params = part.partition(";")
            if coding.strip().lower() == "gzip":
                return params.replace(" ", "").rstrip("0.") != "q="   # gzip;q=0: not wanted
        return False

    def _viewer(self, page=None):
        """Count this browser as active (see viewers.py): ?v=<its id>&p=<page>."""
        VIEWERS.touch(self._query("v"), self.client_address[0], self.headers.get("User-Agent", ""),
                      page or self._query("p"))

    def _sse(self):
        # Consecutive snapshots are nearly the same, so a gzip stream (one compressor for the whole connection,
        # flushed after each message) is about 5% of their size
        packer = zlib.compressobj(6, zlib.DEFLATED, 31) if self._accepts_gzip() else None
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Vary", "Accept-Encoding")
        if packer:
            self.send_header("Content-Encoding", "gzip")
        self.end_headers()
        self.close_connection = True
        # Without a timeout, a browser that vanished without closing the connection (Wi-Fi dropped,
        # laptop asleep) would keep this thread blocked forever.
        self.connection.settimeout(STREAM_WRITE_TIMEOUT)
        who = "%s %s" % (self.client_address[0], short_agent(self.headers.get("User-Agent")))
        log_http.info("dashboard connected: %s (%d open)", who, STREAMS.change("dashboard", 1))
        started, sent, reason = time.time(), 0, "?"
        last_seq, last_stable, last_sent, last_touch = -1, None, 0.0, 0.0
        delta = {} if self._query("delta") == "1" else None   # a page that merges (older pages get the whole state)
        try:
            while True:
                with app.HUB.cond:
                    # Wake on change, or every second so 'bridge offline' gets noticed.
                    app.HUB.cond.wait_for(lambda: app.HUB.state_seq != last_seq, timeout=1.0)
                now = time.time()
                if now - last_touch >= SSE_TOUCH_EVERY:
                    self._viewer("dashboard")
                    last_touch = now
                # The first message is built fresh, so it already lists this browser among the viewers
                last_seq, stable, message, parts, at = sse_entry(fresh=not sent)
                if stable == last_stable and now - last_sent < 0.9:
                    continue   # only the clock changed: once a second is enough
                last_stable, last_sent = stable, now
                if delta is not None:
                    message = sse_delta(parts, at, delta)
                if packer:
                    message = packer.compress(message) + packer.flush(zlib.Z_SYNC_FLUSH)
                self.wfile.write(message)
                self.wfile.flush()
                sent += 1
        except socket.timeout:
            reason = "browser stopped reading for %.0f s" % STREAM_WRITE_TIMEOUT
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError) as e:
            reason = "closed by the browser" if isinstance(e, (BrokenPipeError, ConnectionResetError,
                                                               ConnectionAbortedError)) else str(e)
        finally:
            log_http.info("dashboard disconnected: %s after %s, %d updates sent (%s; %d still open)", who,
                          fmt_duration(time.time() - started), sent, reason, STREAMS.change("dashboard", -1))

    def _camera(self):
        """The camera asked for with ?cam=N (1, 2...; none: camera 1), or None after answering 404."""
        cam = camera_by_number(self._query("cam"))
        if cam is None:
            self._send(404, "Camera disabled" if app.CAMERA is None else "No camera %s" % self._query("cam"),
                       "text/plain")
        return cam

    def _send_parts(self, parts):
        """Send byte strings as one write without joining them: a camera frame is shared by every viewer,
        and joining would copy it twice per viewer and frame. sendmsg() is missing on Windows (dev): there
        the parts are joined."""
        if not hasattr(self.connection, "sendmsg"):
            self.wfile.write(b"".join(parts))
            return
        views = [memoryview(p) for p in parts]
        while views:
            sent = self.connection.sendmsg(views)
            while views and sent >= len(views[0]):
                sent -= len(views[0])
                views.pop(0)
            if views and sent:
                views[0] = views[0][sent:]

    def _camera_stream(self):
        cam = self._camera()
        if cam is None:
            return
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        if self.command == "HEAD":
            return
        self.connection.settimeout(STREAM_WRITE_TIMEOUT)
        who = "%s %s" % (self.client_address[0], short_agent(self.headers.get("User-Agent")))
        log_camera.info("camera %d viewer connected: %s (%d open)", cam.number, who, STREAMS.change("camera", 1))
        started, sent, reason = time.time(), 0, "?"
        # ?fps=N: at most N frames a second to this viewer (a small panel or a phone needs fewer than the
        # camera makes). The pause comes before taking the latest frame, so nothing is re-encoded or queued.
        try:
            fps = int(self._query("fps"))
        except ValueError:
            fps = 0
        gap = 1.0 / min(fps, 60) if fps > 0 else 0.0   # no or a wrong ?fps=: every frame
        cam.add_client()
        try:
            seq, next_at = -1, 0.0
            while not cam.closed:
                if gap:
                    time.sleep(max(0.0, next_at - time.monotonic()))
                jpeg, seq = cam.wait_frame(seq, CAMERA_KEEPALIVE)
                next_at = time.monotonic() + gap
                self._send_parts((b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(jpeg),
                                  jpeg, b"\r\n"))
                sent += 1
            reason = "the camera was removed in Settings"
        except socket.timeout:
            reason = "browser stopped reading for %.0f s" % STREAM_WRITE_TIMEOUT
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError) as e:
            reason = "closed by the browser" if isinstance(e, (BrokenPipeError, ConnectionResetError,
                                                               ConnectionAbortedError)) else str(e)
        finally:
            cam.remove_client()
            log_camera.info("camera %d viewer disconnected: %s after %s, %d frames sent (%s; %d still open)",
                            cam.number, who, fmt_duration(time.time() - started), sent, reason, STREAMS.change("camera", -1))

    def _camera_still(self):
        """One JPEG from the camera, for bookmarks, other programs (home automation,
        OBS) and anything that can't show an MJPEG stream."""
        cam = self._camera()
        if cam is None:
            return
        if not cam.enabled():
            self._send(404, "No camera", "text/plain")
            return
        if self.command == "HEAD":
            self._send(200, b"", "image/jpeg")
            return
        cam.hold.touch()             # the camera stays on a while, for the next request
        jpeg = camera_snapshot(cam)  # starts the camera when nobody is watching
        if jpeg is None:
            self._send(503, "No camera signal", "text/plain", {"Retry-After": "5"})
            return
        self._send(200, jpeg, "image/jpeg")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # Connections waiting to be accepted. The default (5) is too few for a page that loads a dozen files at
    # once while live streams are open: the browser then gets "connection refused" for some of them.
    request_queue_size = 64

    def handle_error(self, request, client_address):
        """An exception in a request handler: log it with its traceback (default: stderr only)."""
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, socket.timeout)):
            log_http.debug("connection from %s ended: %s", client_address[0], exc)
        else:
            log_http.error("error while answering %s", client_address[0], exc_info=True)
