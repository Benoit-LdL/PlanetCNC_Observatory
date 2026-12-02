"""The job history and statistics (the History page, web/history.js).

Every job (Hub._mark_job: the loaded program running, not homing or a jog) is recorded: its file, start
and end, paused time, how it ended, the tools used, the G-code's details (gcode_meta.py) and, about once a
second, the spindle speed, feed, spindle load and Z, averaged down so a long job stays small.

Kept in the data folder's history/:
    jobs.json         {"version": 1, "jobs": [job, ...]}, oldest first (see _summary for a job's fields)
    job-<id>.json     a job's samples: {"id", "fields": ["t", "rpm", "feed", "load", "z"], "rows": [[...], ...]}
                      t = seconds since the job started; load None when there was no reading
    current.json      the running job, saved every minute: recorded as "interrupted" if the server stops
    settings.json     where the spindle load comes from: {"load_source": "tng" | "ha" | "none", "ha_entity"}

The state hook only looks and keeps a few numbers in memory: every file is read and written by the
worker thread or by the API's requests.
"""

import calendar
import json
import math
import os
import queue
import re
import threading
import time
from datetime import date, datetime, timedelta
from urllib.parse import quote

from observatory import app, gcode_meta, routes
from observatory.app import DATA_DIR
from observatory.ha_api import ha_configured, ha_request
from observatory.logs import LOG
from observatory.settings import files_rel
from observatory.util import job_name


HISTORY_DIR = os.path.join(DATA_DIR, "history")
INDEX_FILE = os.path.join(HISTORY_DIR, "jobs.json")
CURRENT_FILE = os.path.join(HISTORY_DIR, "current.json")
SETTINGS_FILE = os.path.join(HISTORY_DIR, "settings.json")

SAMPLE_EVERY = 1.0        # seconds between samples at the start of a job
MAX_SAMPLES = 2000        # more: neighbours are averaged in pairs and the interval doubled
SAMPLE_FIELDS = ["t", "rpm", "feed", "load", "z"]
KEEP_JOBS = 10000         # jobs kept in the list
KEEP_SAMPLES = 500        # the newest jobs keep their samples (about 60 KB each at most)
CHECKPOINT_EVERY = 60.0   # the running job is saved this often, in case the server stops
MAX_GAP = 2.0             # longer between two state updates (bridge lost): not counted as spindle or paused time
META_RETRY = 5.0          # gcode_meta still parsing the file: ask again after this many seconds...
META_TRIES = 12           # ... this many times
HA_POLL = 2.0             # Home Assistant load sensor: read this often while a job runs
HA_FRESH = 10.0           # a reading older than this is not used
TIMELAPSE_WAIT = 3600     # a job's timelapse is looked for until this long after its end (ffmpeg takes a while)
LOAD_SOURCES = ("tng", "ha", "none")
ENTITY_RE = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")
META_KEYS = ("size", "mtime", "lines", "units", "tools", "extents", "est_seconds")


def _write_json(path, obj):
    """Write atomically: a crash leaves the old file or the new one, never half of one."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, separators=(",", ":"))
    os.replace(tmp, path)


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as e:
        LOG.warning("history: cannot read %s: %s", path, e)
        return default


def _num(v):
    """A finite float, or None."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _meta(path):
    """The G-code's details from gcode_meta.py, or None (not parsed yet, or that module isn't there)."""
    fn = getattr(gcode_meta, "meta_for", None)
    if not fn or not path:
        return None
    try:
        m = fn(path)
    except Exception:
        LOG.exception("history: gcode_meta.meta_for failed")
        return None
    return {k: m[k] for k in META_KEYS if k in m} if isinstance(m, dict) else None


class History:
    def __init__(self):
        self.lock = threading.Lock()   # self.cur, self.jobs, self.settings
        self.q = queue.Queue()         # work for the worker: ("start", path), ("end", job)
        self.cur = None                # the running job (see _begin)
        self.jobs = []                 # the summaries, oldest first
        self.seq = 0                   # +1 on every change of the list, so open pages reload it
        self.settings = {"load_source": "tng", "ha_entity": ""}
        self.ha = {"v": None, "unit": "", "t": 0.0, "error": ""}   # last load read from Home Assistant
        self.ha_wake = threading.Event()
        self.meta_wait = []            # [(job id, path, tries)] waiting for gcode_meta
        try:
            os.makedirs(HISTORY_DIR, exist_ok=True)
        except OSError as e:
            LOG.warning("history: cannot create %s: %s", HISTORY_DIR, e)
        data = _read_json(INDEX_FILE, {})
        self.jobs = [j for j in (data.get("jobs") or []) if isinstance(j, dict) and j.get("id")] if isinstance(data, dict) else []
        saved = _read_json(SETTINGS_FILE, {})
        if isinstance(saved, dict):
            self.settings.update({k: saved[k] for k in self.settings if isinstance(saved.get(k), str)})
        self._recover()
        threading.Thread(target=self._work, name="history", daemon=True).start()
        threading.Thread(target=self._poll_ha, name="history-load", daemon=True).start()

    # ----- the state hook: with the hub's lock held, so only memory -----

    def on_state(self, old, new):
        if not old:
            return
        now = time.time()
        running, was = bool(new.get("job")), bool(old.get("job"))
        with self.lock:
            if running and not was:
                self._begin(new, now)
            cur = self.cur
            if not cur:
                return
            if running:
                self._follow(cur, new, now)
            elif was:
                self.cur = None
                self._end(cur, old, new, now)

    def _begin(self, s, now):
        start = (app.HUB.job_started if app.HUB else None) or now
        jid = time.strftime("%Y%m%d-%H%M%S", time.localtime(start))
        if any(j["id"] == jid for j in self.jobs[-5:]):
            jid += "-%d" % (int(now * 1000) % 1000)
        self.cur = {
            "id": jid, "file": s.get("file") or "", "name": job_name(s.get("file")), "rel": files_rel(s.get("file")),
            "start": start, "late": bool(s.get("job_late")), "paused": 0.0, "spindle_s": 0.0,
            "line": int(s.get("line") or 0), "line_count": int(s.get("line_count") or 0),
            "tools": [], "coordsys": s.get("coordsys") or "", "units": s.get("units") or "",
            "load_source": self.settings["load_source"], "load_unit": "%" if self.settings["load_source"] == "tng" else "",
            "rows": [], "interval": SAMPLE_EVERY, "next": now + SAMPLE_EVERY, "acc": None, "last": now,
        }
        self.q.put(("start", self.cur["file"]))   # gcode_meta starts parsing it, if it hasn't already
        self.ha_wake.set()

    def _follow(self, cur, s, now):
        dt = now - cur["last"]
        cur["last"] = now
        if dt <= MAX_GAP:
            if s.get("paused"):
                cur["paused"] += dt
            if (_num(s.get("spindle")) or 0) > 0:
                cur["spindle_s"] += dt
        cur["line"] = int(s.get("line") or cur["line"])
        cur["line_count"] = int(s.get("line_count") or cur["line_count"])
        tool = (int(s.get("tool") or 0), str(s.get("tool_name") or ""))
        if tool[0] and not any(t["t"] == tool[0] for t in cur["tools"]):
            cur["tools"].append({"t": tool[0], "name": tool[1]})
        cur["coordsys"] = s.get("coordsys") or cur["coordsys"]
        cur["units"] = s.get("units") or cur["units"]
        # Average everything seen during the sample's interval (Z: the deepest)
        acc = cur["acc"] or {"n": 0, "rpm": 0.0, "feed": 0.0, "load": 0.0, "ln": 0, "z": None}
        cur["acc"] = acc
        acc["n"] += 1
        acc["rpm"] += _num(s.get("spindle")) or 0.0
        acc["feed"] += _num(s.get("feed")) or 0.0
        load = self._load(s, cur)
        if load is not None:
            acc["load"] += load
            acc["ln"] += 1
        work = s.get("work") or []
        z = _num(work[2]) if len(work) > 2 else None
        if z is not None:
            acc["z"] = z if acc["z"] is None else min(acc["z"], z)
        if now >= cur["next"]:
            self._sample(cur, now)

    def _load(self, s, cur):
        src = cur["load_source"]
        if src == "tng":
            return _num(s.get("spindle_load"))
        if src == "ha" and self.ha["v"] is not None and time.time() - self.ha["t"] < HA_FRESH:
            cur["load_unit"] = self.ha["unit"]
            return self.ha["v"]
        return None

    def _sample(self, cur, now):
        acc, cur["acc"] = cur["acc"], None
        n = acc["n"] or 1
        cur["rows"].append([round(now - cur["start"], 1), round(acc["rpm"] / n), round(acc["feed"] / n, 1),
                            round(acc["load"] / acc["ln"], 1) if acc["ln"] else None,
                            round(acc["z"], 3) if acc["z"] is not None else None])
        cur["next"] = now + cur["interval"]
        if len(cur["rows"]) >= MAX_SAMPLES:
            cur["rows"] = _halve(cur["rows"])
            cur["interval"] *= 2

    def _end(self, cur, old, new, now):
        if cur["acc"]:
            self._sample(cur, now)
        line, total = int(old.get("line") or 0), int(old.get("line_count") or 0)
        cur["line"], cur["line_count"] = line or cur["line"], total or cur["line_count"]
        # As the Telegram message says it (telegram.py): finished once it reached the last lines
        if total and line >= total - 2:
            cur["outcome"] = "finished"
        else:
            cur["outcome"] = "estop" if new.get("estop") else "stopped"
        cur["end"] = now
        self.q.put(("end", cur))

    # ----- the worker: files -----

    def _work(self):
        last_checkpoint = 0.0
        while True:
            try:
                kind, data = self.q.get(timeout=META_RETRY)
            except queue.Empty:
                kind, data = None, None
            try:
                if kind == "start":
                    _meta(data)
                elif kind == "end":
                    self._finish(data)
                elif kind == "save":
                    self._save_index()
                self._retry_meta()
                if time.time() - last_checkpoint >= CHECKPOINT_EVERY:
                    last_checkpoint = time.time()
                    self._checkpoint()
            except Exception:
                LOG.exception("history: %s failed", kind or "background work")

    def _finish(self, cur, outcome=None):
        """Record a job that has ended: its samples, then its summary in the list."""
        meta = _meta(cur["file"])
        job = _summary(cur, meta)
        if outcome:
            job["outcome"] = outcome
        try:
            _write_json(os.path.join(HISTORY_DIR, "job-%s.json" % job["id"]),
                        {"id": job["id"], "fields": SAMPLE_FIELDS, "interval": cur["interval"], "rows": cur["rows"]})
        except OSError as e:
            LOG.error("history: cannot save the samples of job %s: %s", job["id"], e)
            job["samples"] = 0
        with self.lock:
            self.jobs.append(job)
            dropped = self.jobs[:-KEEP_JOBS]
            self.jobs = self.jobs[-KEEP_JOBS:]
            old_samples = [j for j in self.jobs[:-KEEP_SAMPLES] if j.get("samples")]
            for j in old_samples:
                j["samples"] = 0
        for j in dropped + old_samples:
            _remove(os.path.join(HISTORY_DIR, "job-%s.json" % j["id"]))
        if meta is None and cur["file"]:
            self.meta_wait.append((job["id"], cur["file"], 0))
        self._save_index()
        _remove(CURRENT_FILE)
        LOG.info("history: job %s recorded: %s, %s, %d samples", job["id"], job["name"], job["outcome"], job["samples"])

    def _retry_meta(self):
        waiting, self.meta_wait = self.meta_wait, []
        changed = False
        for jid, path, tries in waiting:
            meta = _meta(path)
            if meta is not None:
                with self.lock:
                    for j in self.jobs:
                        if j["id"] == jid:
                            j["meta"] = meta
                            changed = True
            elif tries + 1 < META_TRIES:
                self.meta_wait.append((jid, path, tries + 1))
        if changed:
            self._save_index()

    def _checkpoint(self):
        """Save the running job, so a server stopped mid-job still records it (see _recover)."""
        with self.lock:
            cur = self.cur and {k: (list(v) if isinstance(v, list) else v) for k, v in self.cur.items() if k != "acc"}
        if cur:
            _write_json(CURRENT_FILE, cur)

    def _recover(self):
        """A job that was running when the server stopped: recorded as interrupted, up to its last sample."""
        cur = _read_json(CURRENT_FILE)
        if not isinstance(cur, dict) or not cur.get("id"):
            return
        rows = cur.get("rows") or []
        cur["end"] = cur.get("start", 0) + (rows[-1][0] if rows else 0)
        cur.setdefault("interval", SAMPLE_EVERY)
        try:
            self._finish(cur, outcome="interrupted")
        except (OSError, KeyError, TypeError, IndexError) as e:
            LOG.warning("history: cannot recover the interrupted job: %s", e)
            _remove(CURRENT_FILE)

    def _save_index(self):
        with self.lock:
            data = {"version": 1, "jobs": list(self.jobs)}
            self.seq += 1
        try:
            _write_json(INDEX_FILE, data)
        except OSError as e:
            LOG.error("history: cannot save %s: %s", INDEX_FILE, e)

    # ----- spindle load from Home Assistant -----

    def _poll_ha(self):
        """Read the load sensor every HA_POLL seconds, only while a job runs and it is the chosen source."""
        while True:
            with self.lock:
                entity = self.settings["ha_entity"] if self.cur and self.settings["load_source"] == "ha" else ""
            if not entity or not ha_configured():
                self.ha_wake.wait(30)
                self.ha_wake.clear()
                continue
            self.read_ha(entity)
            time.sleep(HA_POLL)

    def read_ha(self, entity):
        """Read the sensor once; returns self.ha's new value."""
        try:
            st = ha_request("/api/states/" + quote(entity))
            v = _num((st or {}).get("state"))
            unit = ((st or {}).get("attributes") or {}).get("unit_of_measurement") or ""
            self.ha = {"v": v, "unit": unit, "t": time.time(),
                       "error": "" if v is not None else "the sensor reads %s" % (st or {}).get("state")}
        except RuntimeError as e:
            err = "Home Assistant has no %s" % entity if "HTTP 404" in str(e) else str(e)
            if err != self.ha.get("error"):
                LOG.warning("history: load sensor: %s", err)
            self.ha = {"v": None, "unit": "", "t": time.time(), "error": err}
        return self.ha

    # ----- what the API shows -----

    def running(self):
        """The running job, small (for every state update), or None."""
        with self.lock:
            c = self.cur
            if not c:
                return None
            return {"id": c["id"], "name": c["name"], "file": c["file"], "start": c["start"], "late": c["late"],
                    "line": c["line"], "line_count": c["line_count"], "paused": round(c["paused"]),
                    "tools": list(c["tools"]), "samples": len(c["rows"])}

    def current_detail(self):
        """The running job with its samples so far, as job_detail gives an ended one."""
        with self.lock:
            c = self.cur
            if not c:
                return None
            job = _summary(dict(c, end=time.time(), outcome="running"), None)
            rows = list(c["rows"])
        job["rows"], job["fields"] = rows, SAMPLE_FIELDS
        return job

    def find(self, jid):
        with self.lock:
            return next((dict(j) for j in self.jobs if j["id"] == jid), None)

    def link_timelapses(self):
        """Give the jobs their timelapse: it is made after the job ends (telegram.py, timelapse.py), named
        after the minute it started and the program."""
        if not app.TIMELAPSE:
            return
        now, changed = time.time(), False
        videos = None
        with self.lock:
            todo = [j for j in self.jobs[-50:] if "timelapse" not in j]
        for j in todo:
            if videos is None:
                videos = app.TIMELAPSE.list()
            name = _match_timelapse(j, videos)
            if name or now - j.get("end", 0) > TIMELAPSE_WAIT:
                j_name = name or None
                with self.lock:
                    for real in self.jobs:
                        if real["id"] == j["id"]:
                            real["timelapse"] = j_name
                            changed = True
        if changed:
            self.q.put(("save", None))

    def set_note(self, jid, note):
        with self.lock:
            job = next((j for j in self.jobs if j["id"] == jid), None)
            if job:
                job["note"] = note
        if job:
            self._save_index()
        return job is not None

    def delete(self, jid):
        with self.lock:
            n = len(self.jobs)
            self.jobs = [j for j in self.jobs if j["id"] != jid]
            found = len(self.jobs) != n
        if found:
            _remove(os.path.join(HISTORY_DIR, "job-%s.json" % jid))
            self._save_index()
        return found

    def save_settings(self, changes):
        with self.lock:
            self.settings.update(changes)
            data = dict(self.settings)
        _write_json(SETTINGS_FILE, data)
        self.ha_wake.set()

    def stats(self):
        with self.lock:
            jobs = list(self.jobs)
        return _stats(jobs)


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _halve(rows):
    """Average neighbouring samples in pairs (Z: the deepest of the two)."""
    out = []
    for a, b in zip(rows[0::2], rows[1::2] + [None]):
        if b is None:
            out.append(a)
            continue
        def mean(i, nd):
            vals = [x for x in (a[i], b[i]) if x is not None]
            return round(sum(vals) / len(vals), nd) if vals else None
        zs = [x for x in (a[4], b[4]) if x is not None]
        out.append([a[0], round(mean(1, 0) or 0), mean(2, 1), mean(3, 1), min(zs) if zs else None])
    return out


def _summary(cur, meta):
    """A job as kept in jobs.json and shown in the list."""
    start, end = cur.get("start") or 0, cur.get("end") or cur.get("start") or 0
    duration = max(0.0, end - start)
    paused = min(duration, cur.get("paused") or 0)
    rows = cur.get("rows") or []
    loads = [r[3] for r in rows if r[3] is not None]
    return {
        "id": cur["id"], "file": cur.get("file") or "", "name": cur.get("name") or job_name(cur.get("file")),
        "rel": cur.get("rel") or "", "start": round(start, 1), "end": round(end, 1), "duration": round(duration),
        "paused": round(paused), "active": round(duration - paused), "spindle_s": round(cur.get("spindle_s") or 0),
        "outcome": cur.get("outcome") or "stopped", "late": bool(cur.get("late")),
        "line": cur.get("line") or 0, "line_count": cur.get("line_count") or 0,
        "tools": cur.get("tools") or [], "coordsys": cur.get("coordsys") or "", "units": cur.get("units") or "",
        "load_unit": (cur.get("load_unit") or "") if loads else "", "has_load": any(x > 0 for x in loads),
        "max_rpm": max((r[1] or 0 for r in rows), default=0), "samples": len(rows), "meta": meta, "note": cur.get("note") or "",
    }


def _match_timelapse(job, videos):
    """The timelapse of `job` among timelapse.list(): named "<start minute>_<program>", started a few seconds
    after the job (when its start was confirmed), and finished after the job ended."""
    stem = re.sub(r"[^\w.-]+", "_", os.path.splitext(job.get("name") or "")[0] or "job")[:60]
    start, end = job.get("start") or 0, job.get("end") or 0
    minutes = {time.strftime("%Y-%m-%d_%H%M", time.localtime(start + d)) for d in (-60, 0, 60, 120)}
    for v in videos:
        base = os.path.splitext(v["name"])[0]
        if base[:15] in minutes and base[16:] == stem and end - 5 <= v["mtime"] <= end + TIMELAPSE_WAIT:
            return v["name"]
    return None


# ----- statistics -----

def _week_start(d):
    return d - timedelta(days=d.weekday())


def _month_add(d, n):
    m = d.month - 1 + n
    return date(d.year + m // 12, m % 12 + 1, 1)


def _stats(jobs, weeks=12, months=12):
    today = date.today()
    week0 = _week_start(today) - timedelta(weeks=weeks - 1)
    month0 = _month_add(today.replace(day=1), -(months - 1))
    week_rows = [{"key": (week0 + timedelta(weeks=i)).isoformat(), "label": (week0 + timedelta(weeks=i)).strftime("%d %b"),
                  "jobs": 0, "hours": 0.0, "spindle_hours": 0.0} for i in range(weeks)]
    month_rows = [{"key": _month_add(month0, i).strftime("%Y-%m"), "label": calendar.month_abbr[_month_add(month0, i).month],
                   "jobs": 0, "hours": 0.0, "spindle_hours": 0.0} for i in range(months)]
    totals = {"jobs": 0, "hours": 0.0, "spindle_hours": 0.0, "finished": 0, "stopped": 0, "estop": 0, "interrupted": 0}
    files = {}
    for j in jobs:
        hours, spindle = (j.get("active") or 0) / 3600.0, (j.get("spindle_s") or 0) / 3600.0
        totals["jobs"] += 1
        totals["hours"] += hours
        totals["spindle_hours"] += spindle
        outcome = j.get("outcome") or "stopped"
        totals[outcome] = totals.get(outcome, 0) + 1
        d = datetime.fromtimestamp(j.get("start") or 0).date()
        wi = (_week_start(d) - week0).days // 7
        mi = (d.year - month0.year) * 12 + d.month - month0.month
        for rows, i in ((week_rows, wi), (month_rows, mi)):
            if 0 <= i < len(rows):
                rows[i]["jobs"] += 1
                rows[i]["hours"] += hours
                rows[i]["spindle_hours"] += spindle
        f = files.setdefault(j.get("file") or j.get("name"), {"name": j.get("name"), "file": j.get("file"),
                                                                "jobs": 0, "finished": 0, "hours": 0.0, "last": 0})
        f["jobs"] += 1
        f["finished"] += outcome == "finished"
        f["hours"] += hours
        f["last"] = max(f["last"], j.get("start") or 0)
    for row in week_rows + month_rows + [totals] + list(files.values()):
        for k in ("hours", "spindle_hours"):
            if k in row:
                row[k] = round(row[k], 3)
    top = sorted(files.values(), key=lambda f: (-f["jobs"], -f["last"]))[:8]
    return {"totals": totals, "weeks": week_rows, "months": month_rows, "files": top,
            "this_week": week_rows[-1], "this_month": month_rows[-1]}


# ----- the API (observatory/routes.py) -----

def _body(h):
    try:
        data = json.loads(h._read_body() or b"{}")
    except ValueError:
        data = None
    if not isinstance(data, dict):
        h._json(400, {"ok": False, "message": "expected a JSON object"})
        return None
    return data


def _int_query(h, name, default, lo, hi):
    try:
        return max(lo, min(hi, int(h._query(name) or default)))
    except ValueError:
        return default


def api_list(h):
    hist = app.HISTORY
    hist.link_timelapses()
    limit, offset = _int_query(h, "limit", 50, 1, 500), _int_query(h, "offset", 0, 0, 10 ** 6)
    with hist.lock:
        jobs = hist.jobs[::-1][offset:offset + limit]
        total, seq = len(hist.jobs), hist.seq
    h._json(200, {"ok": True, "jobs": jobs, "total": total, "offset": offset, "seq": seq, "running": hist.running()})


def api_job(h):
    hist, jid = app.HISTORY, h._query("id")
    if jid == "current":
        job = hist.current_detail()
        if not job:
            h._json(404, {"ok": False, "message": "no job is running"})
            return
        h._json(200, {"ok": True, "job": job})
        return
    hist.link_timelapses()
    job = hist.find(jid)
    if not job:
        h._json(404, {"ok": False, "message": "no such job"})
        return
    data = _read_json(os.path.join(HISTORY_DIR, "job-%s.json" % jid), {}) if job.get("samples") else {}
    job["fields"], job["rows"] = SAMPLE_FIELDS, (data or {}).get("rows") or []
    tl = job.get("timelapse")
    job["timelapse_ok"] = bool(tl) and app.TIMELAPSE is not None and os.path.isfile(_timelapse_path(tl))
    h._json(200, {"ok": True, "job": job})


def _timelapse_path(name):
    from observatory.timelapse import TIMELAPSE_DIR
    return os.path.join(TIMELAPSE_DIR, os.path.basename(name))


def api_timelapse(h):
    """A job's timelapse video, with byte ranges (phones' video players ask for them)."""
    job = app.HISTORY.find(h._query("id"))
    path = _timelapse_path(job["timelapse"]) if job and job.get("timelapse") else ""
    try:
        size = os.path.getsize(path) if path else -1
    except OSError:
        size = -1
    if size < 0:
        h._json(404, {"ok": False, "message": "no timelapse for this job (they are kept for the last 20 jobs)"})
        return
    ctype = "image/gif" if path.endswith(".gif") else "video/mp4"
    start, end, code = 0, size - 1, 200
    m = re.match(r"bytes=(\d*)-(\d*)$", h.headers.get("Range") or "")
    if m and (m.group(1) or m.group(2)):
        if m.group(1):
            start, end = int(m.group(1)), min(size - 1, int(m.group(2) or size - 1))
        else:
            start = max(0, size - int(m.group(2)))
        if start > end:
            h._send(416, b"", ctype, {"Content-Range": "bytes */%d" % size})
            return
        code = 206
    with open(path, "rb") as f:
        f.seek(start)
        body = f.read(end - start + 1)
    extra = {"Accept-Ranges": "bytes", "Content-Disposition": 'inline; filename="%s"' % os.path.basename(path)}
    if code == 206:
        extra["Content-Range"] = "bytes %d-%d/%d" % (start, end, size)
    h._send(code, body, ctype, extra)


def api_stats(h):
    h._json(200, dict(app.HISTORY.stats(), ok=True))


def api_note(h):
    data = _body(h)
    if data is None:
        return
    note = str(data.get("note") or "").strip()[:2000]
    if not app.HISTORY.set_note(str(data.get("id") or ""), note):
        h._json(404, {"ok": False, "message": "no such job"})
        return
    h._json(200, {"ok": True, "message": "note saved" if note else "note removed", "note": note})


def api_delete(h):
    data = _body(h)
    if data is None:
        return
    if not app.HISTORY.delete(str(data.get("id") or "")):
        h._json(404, {"ok": False, "message": "no such job"})
        return
    h._json(200, {"ok": True, "message": "job deleted"})


def _settings_view(hist, reading=None):
    with app.HUB.cond:
        tng = _num(app.HUB.state.get("spindle_load"))
    ha = reading or hist.ha
    return {"ok": True, "load_source": hist.settings["load_source"], "ha_entity": hist.settings["ha_entity"],
            "ha_configured": ha_configured(), "tng_value": tng,
            "ha_value": ha.get("v"), "ha_unit": ha.get("unit"), "ha_error": ha.get("error"),
            "ha_read": ha.get("t") or None}


def api_settings(h):
    h._json(200, _settings_view(app.HISTORY))


def api_settings_change(h):
    data = _body(h)
    if data is None:
        return
    hist = app.HISTORY
    source = str(data.get("load_source", hist.settings["load_source"]))
    entity = str(data.get("ha_entity", hist.settings["ha_entity"])).strip().lower()
    if source not in LOAD_SOURCES:
        h._json(400, {"ok": False, "message": "the source must be one of %s" % ", ".join(LOAD_SOURCES)})
        return
    if entity and not ENTITY_RE.match(entity):
        h._json(400, {"ok": False, "message": "an entity id looks like sensor.spindle_power"})
        return
    if source == "ha" and not entity:
        h._json(400, {"ok": False, "message": "enter the Home Assistant sensor's entity id"})
        return
    try:
        hist.save_settings({"load_source": source, "ha_entity": entity})
    except OSError as e:
        h._json(500, {"ok": False, "message": "cannot save: %s" % e})
        return
    # Read the sensor once now, so the page can say whether it works
    reading = hist.read_ha(entity) if source == "ha" and ha_configured() else None
    msg = "saved"
    if source == "ha" and not ha_configured():
        msg = "saved, but Home Assistant is not set up: add its address and token in Settings"
    elif reading and reading.get("error"):
        msg = "saved, but %s" % reading["error"]
    elif reading:
        msg = "saved: it reads %g %s" % (reading["v"], reading["unit"])
    h._json(200, dict(_settings_view(hist, reading), message=msg.strip()))


def setup():
    """Create this feature's objects and register its routes (observatory/routes.py). Called by server.py."""
    app.HISTORY = History()
    routes.STATE_HOOKS.append(app.HISTORY.on_state)
    routes.STATE["history"] = lambda: {"seq": app.HISTORY.seq, "running": app.HISTORY.running()}
    routes.GET["/api/history"] = api_list
    routes.GET["/api/history/job"] = api_job
    routes.GET["/api/history/stats"] = api_stats
    routes.GET["/api/history/settings"] = api_settings
    routes.GET["/api/history/timelapse"] = api_timelapse
    routes.POST["/api/history/note"] = api_note
    routes.POST["/api/history/delete"] = api_delete
    routes.POST["/api/history/settings"] = api_settings_change
