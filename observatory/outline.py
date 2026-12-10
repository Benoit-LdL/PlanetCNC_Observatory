"""Trace outline: a short program that follows the outer edge of the loaded job in X and Y only (no Z moves: at
the height the machine is at), spindle off, so the machine shows where the job will cut on the stock before anything
is cut. The dashboard works the outline out (web/outline.js) and sends the program here; this loads it in TNG and
remembers which job was loaded before, so "Back to the job" loads that one again.

    POST /api/outline/load {"text": "<G-code>"}    write the trace to outline/ in the data folder, load it in TNG
    POST /api/outline/back                         load again the job that was loaded before the trace
    state["outline"]                               {"name", "of"} while the trace is TNG's loaded program, else None

Loading only, as /api/tng/open: TNG never starts a program from here, and the bridge refuses while it runs.
The job to go back to is the file TNG itself had loaded (never a path from the page), and only the latest
trace is kept. A trace run isn't a job: History and Telegram leave it out (is_trace).
"""

import json
import os
import threading
import time

from observatory import app, routes
from observatory.app import DATA_DIR
from observatory.logs import log_files
from observatory.programs import open_in_tng, safe_name, write_program
from observatory.settings import norm_path

OUTLINE_DIR = os.path.join(DATA_DIR, "outline")          # the trace program (only the latest)
LAST_FILE = os.path.join(DATA_DIR, "outline_last.json")  # {"file": the trace, "of": the job before it, "time"}
MAX_BYTES = 2 * 2**20                                    # a trace is a few hundred lines
MAX_NAME = 80                                            # characters of the job's name kept in the trace's

_lock = threading.Lock()
_last = None          # as LAST_FILE
_norm_cache = {}      # raw path -> norm_path(raw): state["outline"] is read in every snapshot


def setup():
    global _last
    try:
        with open(LAST_FILE, encoding="utf-8") as f:
            last = json.load(f)
        if isinstance(last, dict) and last.get("file") and last.get("of"):
            _last = last
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        log_files.warning("cannot read %s: %s - Back to the job starts with the next trace", LAST_FILE, e)
    routes.post("/api/outline/load", _api_load, slow_ok=True)
    routes.post("/api/outline/back", _api_back, slow_ok=True)
    routes.STATE["outline"] = _state


def _norm(p):
    """norm_path, remembered for the last few paths (it asks the file system)."""
    v = _norm_cache.get(p)
    if v is None:
        v = norm_path(p)
        if len(_norm_cache) > 8:
            _norm_cache.clear()
        _norm_cache[p] = v
    return v


def _plain(p):
    """norm_path without asking the file system (TNG writes //home/...)."""
    if p.startswith("//") and os.sep == "/":
        p = "/" + p.lstrip("/")
    return os.path.normcase(os.path.normpath(p))


# The trace folder as written, and with its links resolved (TNG may report either)
_TRACE_DIRS = {_plain(OUTLINE_DIR), os.path.normcase(os.path.realpath(OUTLINE_DIR))}


def is_trace(p):
    """Is `p` (a path as TNG reports it) a trace program written here? No file system access, so the state
    hooks can ask it with the hub's lock held: History and Telegram leave trace runs out."""
    return bool(p) and os.path.dirname(_plain(str(p))) in _TRACE_DIRS


def _state():
    last = _last
    loaded = app.HUB.get("file") if app.HUB else None
    if not last or not loaded or _norm(loaded) != _norm(last["file"]):
        return None
    return {"name": os.path.basename(last["file"]), "of": os.path.basename(last["of"])}


def _api_load(h):
    global _last
    data = h.json_body(2 * MAX_BYTES)   # the limit below is for the text; JSON escapes some of it
    if data is None:
        return
    text = str(data.get("text") or "")
    if not text.strip():
        h.send_json(400, {"ok": False, "message": "empty program"})
        return
    if len(text.encode("utf-8")) > MAX_BYTES:
        h.send_json(413, {"ok": False, "message": "a trace program larger than %d MB" % (MAX_BYTES // 2**20)})
        return
    state = app.HUB.machine()
    job = state.get("file") or ""
    if state.get("running"):
        h.send_json(409, {"ok": False, "message": "the machine is running - trace it when it has stopped"})
        return
    if not job:
        h.send_json(409, {"ok": False, "message": "TNG has no program loaded"})
        return
    if is_trace(job):
        h.send_json(409, {"ok": False, "message": "the outline is already loaded - load the job again first"})
        return
    stem = os.path.splitext(os.path.basename(job.replace("\\", "/")))[0]
    name = safe_name(stem, "job", MAX_NAME)
    with _lock:
        try:
            full = write_program(OUTLINE_DIR, name + "-outline.nc", text)   # the only trace kept
        except OSError as e:
            h.send_json(500, {"ok": False, "message": "could not write the trace: %s" % e})
            return
        result = open_in_tng(h, full)
        if result["ok"]:
            last = {"file": full, "of": job, "time": time.time()}
            try:
                tmp = LAST_FILE + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(last, f, indent=1)
                os.replace(tmp, LAST_FILE)
            except OSError as e:
                log_files.error("cannot save %s: %s", LAST_FILE, e)
            _last = last
            log_files.info("outline of %s loaded: %s", job, full)
    result["name"] = os.path.basename(full)
    result["of"] = os.path.basename(job)
    h.send_json(200 if result["ok"] else 409, result)


def _api_back(h):
    if h.read_body() is None:   # the body isn't used; this answers a bad Content-Length or a huge body
        return
    last = _last
    if not last:
        h.send_json(409, {"ok": False, "message": "no outline was loaded: no job to go back to"})
        return
    if not os.path.isfile(last["of"]):
        h.send_json(409, {"ok": False, "message": "%s is no longer there - load it at the machine"
                                                  % os.path.basename(last["of"])})
        return
    result = open_in_tng(h, last["of"])
    result["name"] = os.path.basename(last["of"])
    h.send_json(200 if result["ok"] else 409, result)
