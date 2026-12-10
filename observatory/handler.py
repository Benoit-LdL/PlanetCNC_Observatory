"""The web server's requests: what every request goes through, and the parts that are the server itself. Which
path is answered by what is in routes.py: do_GET / do_POST look the path up there, and the features register their
routes (files_api.py, settings_api.py, tng_api.py, history.py...). This file registers what is not a feature: the
bridge's updates (/api/state, /api/program, with their token), the dashboard's state and the live streams (state,
camera), and the pages (web/). It also holds what the features use to answer: send_json, send_body, query, json_body,
read_body, who and accepts_gzip."""

import base64
import functools
import gzip
import hashlib
import hmac
import ipaddress
import json
import logging
import mimetypes
import os
import re
import socket
import sys
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from observatory import app, routes
from observatory.app import CONFIG, WEB_DIR
from observatory.bridge import BRIDGE_SPEC, ESTOP_PROTOCOL, derive_state
from observatory.camera import CAMERA_KEEPALIVE, camera_by_number, camera_snapshot
from observatory.logs import STREAMS, log_bridge, log_camera, log_http, short_agent
from observatory.util import fmt_duration, to_float
from observatory.viewers import VIEWERS


MAX_BODY_BYTES = 1 * 2**20     # a JSON request body (the pages send a few KB); a bigger one gets a 413 unread
MAX_BRIDGE_STATE_BYTES = 8 * 2**20      # the bridge's /api/state: values, log lines, command results
MAX_BRIDGE_PROGRAM_BYTES = 101 * 2**20  # its /api/program: the bridge's 50 MB limit (MAX_PROGRAM_BYTES), as JSON
SLOW_REQUEST = 3.0             # requests taking longer than this are logged as warnings (unless routes.SLOW_OK)
IDLE_TIMEOUT = 60.0            # a connection that sends nothing for this long is closed (see Handler.timeout)
STREAM_WRITE_TIMEOUT = 20.0    # a browser that stops reading a live stream for this long is dropped
SSE_TOUCH_EVERY = 5.0          # a live connection tells VIEWERS it is there this often (they expire after 15 s)
SSE_FEED = {"key": None, "entry": None}   # the last state built for the live streams: see sse_entry
AIR_AGES = ("age", "reading_age", "down_for")   # the air quality's fields that change with the clock (air.py view)
SSE_FEED_LOCK = threading.Lock()
MAX_LOG_ENTRIES = 200          # log lines taken from one bridge update or browser report
MAX_LOG_MSG = 4000             # characters kept of each
SEND_CHUNK = 1 << 20           # send_body writes this much at a time: IDLE_TIMEOUT applies to each write
GZIP_MIN_BYTES = 600           # smaller files are sent as they are
# What is worth compressing (the machine model, a .glb, shrinks by half)
GZIP_TYPES = ("text/", "application/json", "application/javascript", "image/svg+xml", "model/gltf-binary")
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
                ".json": "application/json; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png",
                ".webp": "image/webp", ".woff2": "font/woff2", ".glb": "model/gltf-binary"}
# The pages' short addresses: path -> its file in web/. Everything else under web/ is served by its own name.
PAGE_ALIASES = {"": "/index.html", "/": "/index.html",
                "/camera": "/camera.html",         # the camera on its own, without the dashboard
                "/surfacing": "/surfacing.html",   # program for surfacing rough stock
                "/materials": "/materials.html",   # the surfacing page's materials: see, change, add, import, export
                "/system": "/system.html",         # versions, updates, reboot / shut down
                "/history": "/history.html",       # jobs, statistics, maintenance
                "/settings": "/settings.html"}     # name, camera, Files folder, Telegram, timelapse, logs
MOVED_PAGES = {"/planing": "/surfacing", "/planing.html": "/surfacing"}   # a page's old name: bookmarks keep working
# What a page may load (Content-Security-Policy): its own files, and three.js from jsDelivr (script-src). The only
# inline scripts are the pages' import maps, allowed by their hash (html_csp). A script someone manages to inject
# into a page therefore does not run. (Framing is handled in end_headers: the camera page may be framed.)
CSP_BASE = ("default-src 'self'; script-src 'self' https://cdn.jsdelivr.net%s; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; worker-src 'self' blob:; "
            "object-src 'none'; base-uri 'self'; form-action 'self'")
INLINE_SCRIPT = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.S | re.I)
HTML_CSP = {}                  # file path -> (mtime_ns, size, the policy for it)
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
# HEAD would stream, build a zip or queue a TNG call: these (and everything under /api/tng/) answer it with a 405
NO_HEAD_PATHS = ("/api/events", "/api/camera.mjpg", "/api/files/zip")
REJECTED_BRIDGES = {}     # address -> when it was last reported for a wrong token (again after REJECTED_REPORT_EVERY)
REJECTED_REPORT_EVERY = 600   # s; so a token broken again later is logged again without a restart
REJECTED_LOCK = threading.Lock()


MAX_BRIDGE_PROTOCOL = 1000   # the bridge's protocol is a small whole number (bridge.py); anything else is not kept


def bridge_protocol(value):
    """The protocol number the bridge reported, as a small whole number; None when it sent anything else (the
    page prints it, so only a number is kept)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        n = int(value)
    except (ValueError, OverflowError):
        return None
    return n if 0 <= n <= MAX_BRIDGE_PROTOCOL else None


def html_csp(full, st):
    """The Content-Security-Policy for a page: CSP_BASE with the hash of each inline script of the file (made once
    per version of the file). The browser hashes the script's text with line breaks as LF."""
    cached = HTML_CSP.get(full)
    if cached and cached[:2] == (st.st_mtime_ns, st.st_size):
        return cached[2]
    with open(full, encoding="utf-8") as f:
        text = f.read().replace("\r\n", "\n")
    hashes = "".join(
        " 'sha256-%s'" % base64.b64encode(hashlib.sha256(m.encode("utf-8")).digest()).decode()
        for m in INLINE_SCRIPT.findall(text) if m.strip())
    policy = CSP_BASE % hashes
    HTML_CSP[full] = (st.st_mtime_ns, st.st_size, policy)
    return policy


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
            self.send_json(500, {"ok": False, "message": "server error: see the log"})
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
    """One web request: the dashboard's pages and API, the bridge's posts, the live streams, files, settings and logs.
    A thread of Server runs one per connection; do_GET / do_POST route by path (routes.py)."""
    server_version = "PlanetCNCWeb/1.0"
    protocol_version = "HTTP/1.1"
    # The stdlib default (None) waits for ever: a phone that left the Wi-Fi without closing its connection would hold
    # a thread for good, and so would an upload cut off half way. This covers the wait for the next request, the
    # request body, and each write of a response (not the live streams: they set STREAM_WRITE_TIMEOUT).
    timeout = IDLE_TIMEOUT
    _responded = False   # the response headers are out (set by end_headers)

    def log_request(self, code="-", size="-"):
        """Log a request at DEBUG (not the bridge's 5-a-second state posts)."""
        if self.command == "POST" and self.path == "/api/state":
            return  # the bridge posts 5 times a second
        log_http.debug("%s %s -> %s", self.client_address[0], self.requestline, code)

    def log_error(self, fmt, *args):
        """Log a protocol error as a warning (an idle keep-alive connection that ended only at DEBUG)."""
        if fmt.startswith("Request timed out"):   # an idle keep-alive connection ended: nothing to warn about
            log_http.debug("%s: %s", self.client_address[0], fmt % args)
            return
        log_http.warning("%s: %s", self.client_address[0], fmt % args)

    def parse_request(self):
        """Read the request line and headers, and note when the request started (for the slow-request log)."""
        self._started = time.monotonic()
        if not super().parse_request():
            return False
        name = self._refused_host()
        if name:
            self.close_connection = True
            self.send_body(421, "This server does not answer to the name %s. Open it by its IP number or a name "
                                "without a dot (the computer's name), or start server.py with --allow-host %s\n"
                                % (name, name), "text/plain; charset=utf-8")
            return False
        return True

    def _refused_host(self):
        """The Host name of this request if this server doesn't answer to it, else "". A page on another site
        can point its own name at this server's address (DNS rebinding) and then read the server as if it were
        its own, with the browser's checks gone: refuse names that are not an IP number, a name without
        a dot, a private name (PRIVATE_SUFFIXES), or one of --allow-host. The bridge's posts are not from a browser,
        and have the token: any name will do for them."""
        host = (self.headers.get("Host") or "").strip().lower()
        if not host or (self.command == "POST" and urlparse(self.path).path in BRIDGE_PATHS):
            return ""
        if host.startswith("["):
            name = host[1:].split("]")[0]
        elif host.count(":") == 1:
            name = host.rsplit(":", 1)[0]
        else:
            name = host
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
        """Finish the headers, adding the anti-framing ones (except for the camera page) and noting they are out."""
        if urlparse(self.path).path not in FRAMEABLE_PATHS:
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self._responded = True
        super().end_headers()

    def handle_one_request(self):
        """Answer one request, and log it when it took longer than SLOW_REQUEST (unless its route is in SLOW_OK)."""
        self._started = None
        self._responded = False
        super().handle_one_request()
        if self._started:
            took = time.monotonic() - self._started
            path = urlparse(getattr(self, "path", "")).path
            if took > SLOW_REQUEST and path not in routes.SLOW_OK:
                log_http.warning("slow request: %s %s from %s took %.1f s", self.command, path,
                                 self.client_address[0], took)

    # ---------- what the routes use ----------

    def send_body(self, code, body=b"", ctype="application/json", extra=None):
        """Send a whole response: `body` (bytes or text) with its type and `extra` headers, in chunks."""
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

    def send_json(self, code, obj):
        """Send `obj` as the JSON body of a response with status `code`."""
        self.send_body(code, json.dumps(obj, separators=(",", ":")))

    def query(self, name):
        """The query string's value for `name` ("" if it has none)."""
        return parse_qs(urlparse(self.path).query).get(name, [""])[0]

    def who(self):
        """Who is asking, for the log: the address and the browser."""
        return "%s %s" % (self.client_address[0], short_agent(self.headers.get("User-Agent")))

    # The names the features that were written first (gcode_meta, history, maintenance, demo) call
    _send, _json, _query = send_body, send_json, query

    def read_body(self, max_bytes=MAX_BODY_BYTES):
        """The request body (b"" if there is none), or None after answering 400 for a Content-Length that is not
        a number, or 413 for a body over max_bytes (which is then not read)."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > max_bytes:
            self.close_connection = True   # the body stays unread
            if length < 0:
                self.send_json(400, {"ok": False, "message": "invalid Content-Length"})
            else:
                self.send_json(413, {"ok": False, "message": "request larger than %.3g MB" % (max_bytes / 2**20)})
            return None
        return self.rfile.read(length) if length else b""

    _read_body = read_body

    def json_body(self, max_bytes=MAX_BODY_BYTES):
        """The request body as a dict (a missing body is {}), or None after answering 400 (not a JSON object) or
        413 (over max_bytes) itself: the caller just returns."""
        raw = self.read_body(max_bytes)
        if raw is None:
            return None
        try:
            data = json.loads(raw or b"{}")
        except (ValueError, RecursionError):   # ValueError also covers a UnicodeDecodeError
            data = None
        if not isinstance(data, dict):
            self.send_json(400, {"ok": False, "message": "expected a JSON object"})
            return None
        return data

    def require_writer(self):
        """Check for anything that changes the machine or the Pi (E-stop, uploads, settings, updates): do_POST
        does it for every route of routes.POST."""
        self.close_connection = True  # error replies may leave the request body unread
        # A custom header can't be sent by another website without CORS approval, so a
        # page elsewhere can't make the visitor's browser act on the machine.
        if self.headers.get("X-CNC-Control") != "1":
            log_http.warning("refused %s %s from %s: missing X-CNC-Control header", self.command, self.path,
                             self.client_address[0])
            self.send_json(403, {"ok": False, "message": "missing X-CNC-Control header"})
            return False
        return True

    # ---------- routing ----------

    def do_HEAD(self):
        # HEAD is answered by the GET handler, which would stream a live body, build a whole zip or queue a TNG
        # call just to throw the body away: only the cheap routes (pages, files, JSON) answer it.
        """Answer HEAD like GET for the cheap routes; refuse the streaming ones with 405."""
        path = urlparse(self.path).path
        if path in NO_HEAD_PATHS or path.startswith("/api/tng/"):
            self.send_response(405)
            self.send_header("Allow", "GET, POST")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.do_GET()

    @answers_errors
    def do_GET(self):
        """Answer a GET: the route registered for the path (routes.py), else a static file."""
        path = urlparse(self.path).path
        route = routes.GET.get(path)   # routes.py: the features' and this file's
        if route:
            route(self)
        elif path.startswith("/api/"):   # a typo in a page's API path: JSON like every other answer, not the static 404
            self.send_json(404, {"ok": False, "message": "unknown endpoint"})
        else:
            self._static(path)

    @answers_errors
    def do_POST(self):
        """Answer a POST: the route registered for the path, after the CSRF check (require_writer)."""
        path = urlparse(self.path).path
        route = routes.POST.get(path)
        if route:
            if self.require_writer():   # once, for every route here: none can forget the CSRF defence
                route(self)
            return
        if path not in BRIDGE_PATHS:   # not a route: a page's typo is a 404, not a bridge with a wrong token
            self.close_connection = True  # the request body was not read
            self.send_json(404, {"ok": False, "message": "unknown endpoint"})
            return
        self._bridge_post(path)

    def _bridge_post(self, path):
        """The bridge's posts, /api/state and /api/program: its token, not X-CNC-Control."""
        if not self._bridge_authorized():
            client = self.client_address[0]
            with REJECTED_LOCK:
                now = time.monotonic()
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
            self.send_json(403, {"ok": False, "message": "bad token"})
            return
        data = self.json_body(MAX_BRIDGE_PROGRAM_BYTES if path == "/api/program" else MAX_BRIDGE_STATE_BYTES)
        if data is None:
            return
        if path == "/api/state":
            self._bridge_log(data.pop("log", None) or [])
            app.HUB.add_results(data.pop("results", None) or [])
            values = data.get("values")
            if not isinstance(values, dict):
                self.send_json(400, {"ok": False, "message": "no values: this bridge is too old for this server"})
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
                state["bridge_protocol"] = bridge_protocol(data.get("protocol"))
                state["estop_ok"] = (state["bridge_protocol"] or 0) >= ESTOP_PROTOCOL   # the page's E-stop button
                app.HUB.set_state(state, source=self.client_address[0])
            reply["program_id"] = app.HUB.get_program()["id"]
            # The program id lets the bridge resend the program after a server restart.
            reply["commands"] = app.HUB.take_commands()
            self.send_json(200, reply)
        elif path == "/api/program":
            name, text = str(data.get("name", "")), str(data.get("text", ""))
            pid = app.HUB.set_program(name, text)
            log_bridge.info("program received: %s (%d lines, %.0f KB, id %s)", name or "(none)",
                            text.count("\n") + (1 if text and not text.endswith("\n") else 0), len(text) / 1024, pid)
            self.send_json(200, {"ok": True, "program_id": pid})

    def _bridge_authorized(self):
        if not CONFIG.token:
            # The bridge receives machine commands, so without a token only TNG on this machine may act as one.
            return self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")
        return hmac.compare_digest(self.headers.get("X-Bridge-Token", ""), CONFIG.token)

    def _bridge_log(self, entries):
        """Log lines the bridge collected in TNG (sent with its next update, so also those from
        while it couldn't reach the server)."""
        for e in entries[:MAX_LOG_ENTRIES]:
            if not isinstance(e, dict):
                continue
            level = {"debug": logging.DEBUG, "warn": logging.WARNING, "error": logging.ERROR}.get(e.get("level"),
                                                                                                  logging.INFO)
            late = time.time() - to_float(e.get("t"), time.time())
            log_bridge.log(level, "[TNG] %s%s", str(e.get("msg", ""))[:MAX_LOG_MSG],
                           " (at %s)" % time.strftime("%H:%M:%S", time.localtime(e["t"])) if late > 3 else "")

    # ---------- the dashboard's state, and the pages ----------

    def _api_state(self):
        """GET /api/state: the whole state, or only the keys of ?only=a,b (for a page that reads a few). ?quiet=1
        does not count the caller as a viewer (a script or dev page, not a browser someone is looking at)."""
        if self.query("quiet") != "1":
            self._viewer()
        state = app.HUB.snapshot()[1]
        only = [k for k in self.query("only").split(",") if k]
        self.send_json(200, {k: state[k] for k in only if k in state} if only else state)

    def _api_console(self):
        try:
            after = int(self.query("after") or 0)
        except ValueError:
            after = 0
        self.send_json(200, {"lines": app.HUB.console_since(after)})

    def _static(self, path):
        if path in MOVED_PAGES:
            self.send_response(301)
            self.send_header("Location", MOVED_PAGES[path])
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        path = PAGE_ALIASES.get(path, path)
        # realpath + commonpath: a plain startswith(WEB_DIR) also lets a sibling like web-old/ through
        web = os.path.realpath(WEB_DIR)
        full = os.path.realpath(os.path.join(web, path.lstrip("/")))
        try:
            inside = os.path.commonpath([web, full]) == web
        except ValueError:   # another drive on Windows
            inside = False
        if not inside or not os.path.isfile(full):
            self.send_body(404, "Not found", "text/plain")
            return
        # A fixed table for what web/ holds: guess_type reads the host's mime.types (or the Windows registry)
        ext = os.path.splitext(full)[1].lower()
        ctype = STATIC_TYPES.get(ext) or mimetypes.guess_type(full)[0] or "application/octet-stream"
        # Browsers keep every file but ask each time whether it changed (an update changes the files' dates), and
        # get "304 Not Modified" if not. Text files go out gzipped to those that accept it, compressed once.
        st = os.stat(full)
        packed = ctype.startswith(GZIP_TYPES)
        use_gzip = packed and st.st_size >= GZIP_MIN_BYTES and self.accepts_gzip()
        etag = '"%x-%x%s"' % (st.st_mtime_ns, st.st_size, "-gz" if use_gzip else "")
        headers = {"Cache-Control": "no-cache", "ETag": etag, "X-Content-Type-Options": "nosniff"}
        if ext == ".html":
            headers["Content-Security-Policy"] = html_csp(full, st)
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
        self.send_body(200, body, ctype, headers)

    def _program(self):
        """GET /api/program: the loaded program as {"id", "name", "text"}. Every browser that opens a page wants the
        same JSON, which for a big program takes a while to make and send, so it is gzipped once per program id
        (not rebuilt for each request), and the id is its ETag: a browser that already has it gets a 304."""
        prog = app.HUB.get_program()   # set_program replaces it as a whole and never changes it
        zipped = len(prog["text"]) >= GZIP_MIN_BYTES and self.accepts_gzip()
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
        self.send_body(200, body, "application/json", headers)

    def accepts_gzip(self):
        """Does the browser take gzip (Accept-Encoding)?"""
        for part in self.headers.get("Accept-Encoding", "").split(","):
            coding, _, params = part.partition(";")
            if coding.strip().lower() == "gzip":
                return params.replace(" ", "").rstrip("0.") != "q="   # gzip;q=0: not wanted
        return False

    def _viewer(self, page=None):
        """Count this browser as active (see viewers.py): ?v=<its id>&p=<page>."""
        VIEWERS.touch(self.query("v"), self.client_address[0], self.headers.get("User-Agent", ""),
                      page or self.query("p"))

    def _sse(self):
        # Consecutive snapshots are nearly the same, so a gzip stream (one compressor for the whole connection,
        # flushed after each message) is about 5% of their size
        packer = zlib.compressobj(6, zlib.DEFLATED, 31) if self.accepts_gzip() else None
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
        who = self.who()
        log_http.info("dashboard connected: %s (%d open)", who, STREAMS.change("dashboard", 1))
        started, sent, reason = time.monotonic(), 0, "?"
        last_seq, last_stable, last_sent, last_touch = -1, None, 0.0, 0.0
        delta = {} if self.query("delta") == "1" else None   # a page that merges (older pages get the whole state)
        try:
            while True:
                # Wake on change, or every second so 'bridge offline' gets noticed.
                app.HUB.wait_change(last_seq, timeout=1.0)
                now = time.monotonic()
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
                          fmt_duration(time.monotonic() - started), sent, reason, STREAMS.change("dashboard", -1))

    def _camera(self):
        """The camera asked for with ?cam=N (1, 2...; none: camera 1), or None after answering 404."""
        cam = camera_by_number(self.query("cam"))
        if cam is None:
            self.send_body(404, "Camera disabled" if app.CAMERA is None else "No camera %s" % self.query("cam"),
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
        who = self.who()
        log_camera.info("camera %d viewer connected: %s (%d open)", cam.number, who, STREAMS.change("camera", 1))
        started, sent, reason = time.monotonic(), 0, "?"
        # ?fps=N: at most N frames a second to this viewer (a small panel or a phone needs fewer than the
        # camera makes). The pause comes before taking the latest frame, so nothing is re-encoded or queued.
        try:
            fps = int(self.query("fps"))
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
                            cam.number, who, fmt_duration(time.monotonic() - started), sent, reason,
                            STREAMS.change("camera", -1))

    def _camera_still(self):
        """One JPEG from the camera, for bookmarks, other programs (home automation,
        OBS) and anything that can't show an MJPEG stream."""
        cam = self._camera()
        if cam is None:
            return
        if not cam.enabled():
            self.send_body(404, "No camera", "text/plain")
            return
        if self.command == "HEAD":
            self.send_body(200, b"", "image/jpeg")
            return
        cam.hold.touch()             # the camera stays on a while, for the next request
        jpeg = camera_snapshot(cam)  # starts the camera when nobody is watching
        if jpeg is None:
            self.send_body(503, "No camera signal", "text/plain", {"Retry-After": "5"})
            return
        self.send_body(200, jpeg, "image/jpeg")


class Server(ThreadingHTTPServer):
    """The HTTP server: a thread per connection, each running a Handler."""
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


def register_routes():
    """What this file answers itself, in routes.py (the features register theirs from their setup())."""
    routes.get("/api/state", Handler._api_state)
    routes.get("/api/program", Handler._program)
    routes.get("/api/console", Handler._api_console)
    routes.get("/api/events", Handler._sse, slow_ok=True)
    routes.get("/api/camera.mjpg", Handler._camera_stream, slow_ok=True)
    routes.get("/api/camera.jpg", Handler._camera_still, slow_ok=True)


register_routes()
