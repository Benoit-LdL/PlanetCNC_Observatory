"""The logs: the browsers' own reports (/api/log) and the log files Settings lists, shows and downloads.

    POST /api/log {"entries": [{"level", "msg", "t"}], "dropped"}     errors and events from a dashboard in a browser
    POST /api/logs/level {"debug"}                                    detailed (debug) logging on or off
    GET  /api/logs                  the log files          GET /api/logs/tail?lines=&level=warn      the end of the log
    GET  /api/logs/download?name=   one log file
The bridge's own log lines come with its state updates (handler.py)."""

import logging
import os
import threading
import time
from urllib.parse import quote

from observatory import app, routes
from observatory.handler import MAX_LOG_MSG
from observatory.logs import LOG, LOGS, LOG_FILE, log_client
from observatory.settings import save_settings
from observatory.util import to_float

LOG_TAIL_LINES = (10, 300, 2000)   # fewest, default and most lines /api/logs/tail gives
CLIENT_LOG_LIMIT = 120         # lines per minute a browser may send to the log
CLIENT_LOG_RATE = {}      # browser address -> (minute started, lines received), for CLIENT_LOG_LIMIT
CLIENT_LOG_LOCK = threading.Lock()


def _client_log(h):
    """Errors and events from a dashboard in a browser."""
    data = h.json_body()
    if data is None:
        return
    ip = h.client_address[0]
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
    who = h.who()
    for e in entries[:allowed]:
        if isinstance(e, dict):
            level = {"debug": logging.DEBUG, "warn": logging.WARNING,
                     "error": logging.ERROR}.get(e.get("level"), logging.INFO)
            late = now - to_float(e.get("t"), now)  # sent later, e.g. after the connection came back
            page_time = time.strftime("%H:%M:%S", time.localtime(e["t"])) if late > 5 else ""
            log_client.log(level, "[%s] %s%s", who, str(e.get("msg", ""))[:MAX_LOG_MSG],
                           " (page time %s)" % page_time if page_time else "")
    if len(entries) > allowed:
        log_client.warning("[%s] %d log lines dropped (more than %d per minute)", who,
                           len(entries) - allowed, CLIENT_LOG_LIMIT)
    if data.get("dropped"):
        log_client.warning("[%s] the page dropped %d log lines it could not send", who, data["dropped"])
    h.send_json(200, {"ok": True})


def _list(h):
    files = LOGS.files()
    h.send_json(200, {"ok": True, "dir": LOGS.dir, "files": files, "total": sum(f["size"] for f in files),
                      "max": LOGS.max_bytes, "keep_days": LOGS.keep_days, "debug": LOGS.debug_enabled()})


def _tail(h):
    """The end of the current log, optionally only warnings and errors."""
    try:
        lines = max(LOG_TAIL_LINES[0], min(LOG_TAIL_LINES[2], int(h.query("lines") or LOG_TAIL_LINES[1])))
    except ValueError:
        lines = LOG_TAIL_LINES[1]
    full = LOGS.path(LOG_FILE)
    if not full:
        h.send_body(200, "No log file (the server was started with --log-dir none).", "text/plain; charset=utf-8")
        return
    with open(full, "rb") as f:
        f.seek(0, os.SEEK_END)
        f.seek(max(0, f.tell() - 2 * 2**20))  # the last 2 MB is plenty
        text = f.read().decode("utf-8", "replace").splitlines()
    if h.query("level") == "warn":
        text = [t for t in text if " WARNING " in t or " ERROR " in t or " CRITICAL " in t]
    h.send_body(200, "\n".join(text[-lines:]), "text/plain; charset=utf-8")


def _download(h):
    full = LOGS.path(h.query("name"))
    if not full:
        h.send_body(404, "Not found", "text/plain")
        return
    with open(full, "rb") as f:
        h.send_body(200, f.read(), "text/plain; charset=utf-8",
                    {"Content-Disposition": "attachment; filename*=UTF-8''%s" % quote(os.path.basename(full))})


def _level(h):
    data = h.json_body()
    if data is None:
        return
    debug = bool(data.get("debug"))
    LOGS.set_debug(debug)
    try:
        save_settings({"log_debug": debug})
    except OSError as e:
        LOG.warning("could not save the log level: %s", e)
    LOG.info("detailed (debug) logging %s from %s", "on" if debug else "off", h.client_address[0])
    app.HUB.push()  # tell the dashboards, so they send their debug lines too
    h.send_json(200, {"ok": True, "debug": debug})


def setup():
    """Register this feature's routes (observatory/routes.py). Called by server.py."""
    routes.get("/api/logs", _list)
    routes.get("/api/logs/tail", _tail)
    routes.get("/api/logs/download", _download)
    routes.post("/api/log", _client_log)
    routes.post("/api/logs/level", _level)
