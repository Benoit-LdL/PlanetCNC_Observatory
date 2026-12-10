"""Feeds and steps: the log of programs adjusted in the dashboard's Feeds & steps window (tuning.json in
the data folder), its API (/api/tuning, at the end of the file), and reading a program's operations as that window
does."""

import json
import math
import os
import re
import threading
import time

from observatory import app, routes
from observatory.app import DATA_DIR
from observatory.gcode_text import FUSION_TOOL_RE, WORD_STR_RE
from observatory.logs import log_files
from observatory.settings import files_path, norm_path
from observatory.util import job_finished, set_aside_corrupt


TUNING_FILE = os.path.join(DATA_DIR, "tuning.json")   # the feeds log, see TuningLog
# The comment block an adjusted file starts with (see web/tune.js): not an operation name.
TUNE_HEADER_START = "(--- Feeds and steps adjusted on the CNC dashboard"
TUNE_HEADER_END = "(--- end of adjustments ---)"
COMMENT_RE = re.compile(r"\(([^)]*)\)")
TUNE_PASS_RE = re.compile(r"(extra|original) pass ", re.I)   # comments the Feeds & steps window adds: not operations
MAX_OPS_JSON = 200000    # characters of the operations of one 'add' request
MAX_SOURCE = 300         # characters kept of an entry's source and base (the CAM program it came from)
MAX_NOTE = 1000          # ... and of its note


def program_operations(text):
    """The operations of a program, read as the Feeds & steps window does (web/tune.js): CAM
    programs such as Fusion write each operation's name, e.g. (2D Adaptive1), on a comment line
    before it. An operation starts at a comment line once the previous one has moved; of
    several comment lines before the first move, the last one names it. Operations that don't
    cut (setup, the end of the program) are left out.
    Returns [(first line, name)], line numbers from 1 as the dashboard counts them."""
    lines = text.splitlines()
    skip = range(0)
    start = next((i for i, line in enumerate(lines[:400]) if line.strip().startswith(TUNE_HEADER_START)), None)
    if start is not None:
        end = next((i for i in range(start, len(lines)) if lines[i].strip() == TUNE_HEADER_END), None)
        if end is not None:
            skip = range(start, end + 1)
    ops, op, moved, motion = [], None, True, 0
    for i, line in enumerate(lines):
        if i in skip:
            continue
        comments = [c.strip() for c in COMMENT_RE.findall(line)]
        code = COMMENT_RE.sub(" ", line)
        if ";" in code:
            code, _, rest = code.partition(";")
            comments.append(rest.strip())
        words = WORD_STR_RE.findall(code.upper())
        if not words and any(comments) and not any(
                FUSION_TOOL_RE.match(c) or TUNE_PASS_RE.match(c) for c in comments):
            name = " ".join(" ".join(c for c in comments if c).replace("(", " ").replace(")", " ").split())
            if moved:
                op = {"line": i + 1, "name": name or "Operation %d" % (len(ops) + 1), "cuts": False}
                ops.append(op)
                moved = False
            elif name:
                op["name"], op["line"] = name, i + 1   # it starts at the comment that names it
            continue
        if op is None:
            op = {"line": i + 1, "name": "Operation 1", "cuts": False}
            ops.append(op)
        homing = False
        for letter, value in words:
            if letter != "G":
                continue
            g = round(float(value) * 10)
            if g in (0, 10, 20, 30) or (730 <= g <= 890 and g % 10 == 0):
                motion = g // 10
            elif g in (280, 300, 530):   # G28 / G30 home, G53 machine coordinates: not part of the cut
                homing = True
        if homing or not any(letter in "XYZ" for letter, _ in words):
            continue
        moved = True
        if motion:
            op["cuts"] = True
    return [(o["line"], o["name"]) for o in ops if o["cuts"]]


class TuningLog:
    """Feeds and steps changed in the dashboard's Feeds & steps window: one entry per saved file,
    with how each job with that file went. Kept in tuning.json in the data folder, so the values
    that worked can be copied back into the CAM program later."""

    MAX_ENTRIES = 500
    STATUSES = ("", "good", "bad")

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.entries = []
        self.seq = 0
        self.job = None   # (entry id, start time) while a job with an adjusted file runs
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            self.entries = [e for e in data.get("entries", []) if isinstance(e, dict) and e.get("id")]
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError) as e:
            set_aside_corrupt(path, e, "starting an empty feeds log")

    @staticmethod
    def clean_ops(ops):
        """The operations of an 'add' request cut down to what the Feeds tab shows, each field checked
        for its type (the page builds HTML from them): [{op, name, tool, skipped, values: [{what,
        unit, fusion, now}]}]."""
        def num(v):
            return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else 0

        def text(v, n):
            return v[:n] if isinstance(v, str) else ""

        out = []
        for op in ops:
            if not isinstance(op, dict):
                continue
            values = op.get("values")
            out.append({"op": int(num(op.get("op"))), "name": text(op.get("name"), 200),
                        "tool": text(op.get("tool"), 200),
                        "skipped": op.get("skipped") is True,
                        "values": [{"what": text(v.get("what"), 100), "unit": text(v.get("unit"), 20),
                                    "fusion": num(v.get("fusion")), "now": num(v.get("now"))}
                                   for v in (values if isinstance(values, list) else []) if isinstance(v, dict)]})
        return out

    def _save(self, entries=None):
        """Write `entries` (default: the current ones); they replace the current ones only once written."""
        entries = self.entries if entries is None else entries
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"entries": entries}, f, indent=1)
        os.replace(tmp, self.path)
        self.entries = entries
        self.seq += 1

    def list(self):
        with self.lock:
            return [dict(e) for e in self.entries], self.seq

    def add(self, entry):
        with self.lock:
            entry["id"] = "%x" % int(time.time() * 1000)
            while any(e["id"] == entry["id"] for e in self.entries):
                entry["id"] += "x"
            self._save((self.entries + [entry])[-self.MAX_ENTRIES:])
            return entry

    def update(self, entry_id, changes):
        with self.lock:
            for e in self.entries:
                if e["id"] == entry_id:
                    new = dict(e, **changes)
                    self._save([new if x is e else x for x in self.entries])
                    return dict(new)
        return None

    def delete(self, entry_id):
        with self.lock:
            kept = [e for e in self.entries if e["id"] != entry_id]
            if len(kept) == len(self.entries):
                return False
            self._save(kept)
            return True

    def job_started(self, path):
        key = norm_path(path) if path else None
        self.job = None
        with self.lock:
            for e in reversed(self.entries):
                if key and e.get("abs") and norm_path(e["abs"]) == key:
                    self.job = (e["id"], time.time())
                    break

    def job_ended(self, line, line_count):
        """Record how the job went; returns the file name when it was an adjusted file."""
        if not self.job:
            return None
        entry_id, started = self.job
        self.job = None
        run = {"start": started, "end": time.time(), "line": line, "lines": line_count,
               "done": job_finished(line, line_count)}
        with self.lock:
            for e in self.entries:
                if e["id"] == entry_id:
                    e.setdefault("runs", []).append(run)
                    del e["runs"][:-20]
                    try:
                        self._save()
                    except OSError as err:
                        log_files.error("cannot save the feeds log: %s", err)
                    return e.get("name", "")
        return None


# ----- the API (observatory/routes.py) -----

def _api_list(h):
    entries, seq = app.TUNING.list()
    h.send_json(200, {"ok": True, "entries": entries, "seq": seq})


def _api_change(h):
    data = h.json_body()
    if data is None:
        return
    action = data.get("action")
    try:
        if action == "add":
            rel = str(data.get("path", ""))
            full = files_path(rel)
            if not full or not os.path.isfile(full):
                h.send_json(404, {"ok": False, "message": "file not found"})
                return
            ops = data.get("ops")
            if not isinstance(ops, list) or len(json.dumps(ops)) > MAX_OPS_JSON:
                h.send_json(400, {"ok": False, "message": "invalid operations"})
                return
            entry = app.TUNING.add({"time": time.time(), "name": os.path.basename(full), "path": rel, "abs": full,
                                    "source": str(data.get("source", ""))[:MAX_SOURCE],
                                    "base": str(data.get("base", ""))[:MAX_SOURCE],
                                    "units": "in" if data.get("units") == "in" else "mm",
                                    "ops": TuningLog.clean_ops(ops),
                                    "status": "", "note": str(data.get("note", ""))[:MAX_NOTE], "runs": []})
            log_files.info("feeds log: %s adjusted from %s (from %s)", rel, entry["source"], h.client_address[0])
            result = (200, {"ok": True, "entry": entry})
        elif action == "update":
            changes = {}
            if "status" in data:
                if data["status"] not in TuningLog.STATUSES:
                    h.send_json(400, {"ok": False, "message": "invalid status"})
                    return
                changes["status"] = data["status"]
            if "note" in data:
                changes["note"] = str(data["note"])[:MAX_NOTE]
            e = app.TUNING.update(str(data.get("id", "")), changes)
            result = (200 if e else 404, {"ok": bool(e), "entry": e, "message": "" if e else "entry not found"})
        elif action == "delete":
            ok = app.TUNING.delete(str(data.get("id", "")))
            result = (200 if ok else 404, {"ok": ok, "message": "deleted" if ok else "entry not found"})
        else:
            h.send_json(400, {"ok": False, "message": "unknown action"})
            return
    except OSError as e:
        log_files.error("cannot save the feeds log: %s", e)
        h.send_json(500, {"ok": False, "message": "could not save: %s" % e})
        return
    app.HUB.push()  # every open dashboard reloads the log
    h.send_json(*result)


def setup():
    """Create this feature's log (app.TUNING) and register its routes (observatory/routes.py). Called by server.py."""
    app.TUNING = TuningLog(TUNING_FILE)
    routes.STATE["tuning_seq"] = lambda: app.TUNING.seq if app.TUNING else 0
    routes.get("/api/tuning", _api_list)
    routes.post("/api/tuning", _api_change)
