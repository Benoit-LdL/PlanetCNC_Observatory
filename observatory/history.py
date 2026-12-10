"""The job history and statistics (the History page, web/history.js).

Every job (Hub._mark_job: the loaded program running, not homing or a jog) is recorded: its file, start
and end, paused time, how it ended, the tools used, the G-code's details (gcode_meta.py) and, about once a
second, the feed and Z, averaged down so a long job stays small.

Kept in the data folder's history/:
    jobs.json         {"version": 1, "jobs": [job, ...]}, oldest first (see _summary for a job's fields)
    job-<id>.json     a job's samples: {"id", "fields": ["t", "feed", "z"], "rows": [[...], ...]}
                      t = seconds since the job started
    current.json      the running job, saved every minute: recorded as "interrupted" if the server stops

The state hook only looks and keeps a few numbers in memory: every file is read and written by the
worker thread or by the API's requests.
"""

import calendar
import json
import math
import os
import queue
import re
import tempfile
import threading
import time
from datetime import date, datetime, timedelta

from observatory import app, gcode_meta, routes
from observatory.outline import is_trace
from observatory.app import DATA_DIR
from observatory.logs import LOG
from observatory.settings import files_rel
from observatory.timelapse import TIMELAPSE_DIR
from observatory.util import MAX_GAP, job_finished, job_name, set_aside_corrupt, spindle_turning

log_history = LOG.getChild("history")


HISTORY_DIR = os.path.join(DATA_DIR, "history")
INDEX_FILE = os.path.join(HISTORY_DIR, "jobs.json")
CURRENT_FILE = os.path.join(HISTORY_DIR, "current.json")

SAMPLE_EVERY = 1.0        # seconds between samples at the start of a job
MAX_SAMPLES = 2000        # more: neighbours are averaged in pairs and the interval doubled
SAMPLE_FIELDS = ["t", "feed", "z"]
KEEP_JOBS = 2000          # jobs kept in the list (the index is rewritten whole and held in memory)
KEEP_SAMPLES = 500        # the newest jobs keep their samples (about 60 KB each at most)
CHECKPOINT_EVERY = 300.0  # the running job is saved this often, in case the server stops (SD card wear)
META_RETRY = 5.0          # gcode_meta still parsing the file: ask again after this many seconds...
META_TRIES = 12           # ... this many times
TIMELAPSE_WAIT = 3600     # a job's timelapse is looked for until this long after its end (ffmpeg takes a while)
META_KEYS = ("size", "mtime", "lines", "units", "tools", "extents", "est_seconds")


def _write_text(path, text):
    """Write atomically: a crash leaves the old file or the new one, never half of one. Each write has its own
    temporary file, so two writers of the same path can't mix their bytes."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=os.path.basename(path) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        _remove(tmp)
        raise


def _write_json(path, obj):
    # dumps, not dump: the C encoder, about 5 times faster than json.dump's
    _write_text(path, json.dumps(obj, separators=(",", ":")))


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as e:
        log_history.warning("cannot read %s: %s", path, e)
        return default


def _num(v):
    """A finite float, or None."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _meta(path):
    """The G-code's details from gcode_meta.py, or None (not parsed yet)."""
    if not path:
        return None
    try:
        m = gcode_meta.meta_for(path)
    except Exception:
        log_history.exception("gcode_meta.meta_for failed")
        return None
    return {k: m[k] for k in META_KEYS if k in m} if isinstance(m, dict) else None


class History:
    """Job history (the History page): follows each job from the machine state, keeps its samples, note and
    timelapse link in the history files, and works out the statistics. self.lock guards the running job and the list."""

    def __init__(self):
        self.lock = threading.Lock()   # self.cur, self.jobs
        self.save_lock = threading.Lock()   # one write of jobs.json at a time (taken before self.lock)
        self.q = queue.Queue()         # work for the worker: ("start", path), ("end", job)
        self.cur = None                # the running job (see _begin)
        self.jobs = []                 # the summaries, oldest first
        self.seq = 0                   # +1 on every change of the list, so open pages reload it
        self.meta_wait = []            # [(job id, path, tries)] waiting for gcode_meta
        try:
            os.makedirs(HISTORY_DIR, exist_ok=True)
            for name in os.listdir(HISTORY_DIR):   # a write cut short by a crash or a power cut
                if name.endswith(".tmp"):
                    _remove(os.path.join(HISTORY_DIR, name))
        except OSError as e:
            log_history.warning("cannot create %s: %s", HISTORY_DIR, e)
        self.jobs = self._load_index()
        self._recover()
        threading.Thread(target=self._work, name="history", daemon=True).start()

    def _load_index(self):
        """The saved jobs. A jobs.json that can't be read is renamed aside, not overwritten by the next save."""
        try:
            with open(INDEX_FILE, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("not a JSON object")
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as e:
            set_aside_corrupt(INDEX_FILE, e, "starting with an empty job history")
            return []
        return [j for j in (data.get("jobs") or []) if isinstance(j, dict) and j.get("id")]

    # ----- the state hook: with the hub's lock held, so only memory -----

    def on_state(self, old, new):
        if not old:
            return
        now, mono = time.time(), time.monotonic()
        running, was = bool(new.get("job")), bool(old.get("job"))
        with self.lock:
            if running and not was and not is_trace(new.get("file")):   # a Trace outline run is no job
                self._begin(new, now, mono)
            cur = self.cur
            if not cur:
                return
            if running:
                self._follow(cur, old, new, now, mono)
            elif was:
                self.cur = None
                self._end(cur, old, new, now)

    def _begin(self, s, now, mono):
        start = (app.HUB.job_started if app.HUB else None) or now
        jid = time.strftime("%Y%m%d-%H%M%S", time.localtime(start))
        if any(j["id"] == jid for j in self.jobs[-5:]):
            jid += "-%d" % (int(now * 1000) % 1000)
        self.cur = {
            "id": jid, "file": s.get("file") or "", "name": job_name(s.get("file")), "rel": files_rel(s.get("file")),
            "start": start, "late": bool(s.get("job_late")), "paused": 0.0, "spindle_s": 0.0,
            "line": int(s.get("line") or 0), "line_count": int(s.get("line_count") or 0),
            "tools": [], "coordsys": s.get("coordsys") or "", "units": s.get("units") or "",
            "rows": [], "interval": SAMPLE_EVERY, "next": now + SAMPLE_EVERY, "acc": None, "last": mono,
        }
        self.q.put(("start", self.cur["file"]))   # gcode_meta starts parsing it, if it hasn't already

    def _follow(self, cur, old, s, now, mono):
        # Counted as Maintenance does (util.MAX_GAP, spindle_turning): the time since the previous update belongs
        # to the previous state, measured on the monotonic clock (the wall clock jumps when NTP sets it)
        dt = mono - cur["last"]
        cur["last"] = mono
        if 0 <= dt <= MAX_GAP:
            if old.get("paused"):
                cur["paused"] += dt
            if spindle_turning(old):
                cur["spindle_s"] += dt
        cur["line"] = int(s.get("line") or cur["line"])
        cur["line_count"] = int(s.get("line_count") or cur["line_count"])
        tool = (int(s.get("tool") or 0), str(s.get("tool_name") or ""))
        if tool[0] and not any(t["t"] == tool[0] for t in cur["tools"]):
            cur["tools"].append({"t": tool[0], "name": tool[1]})
        cur["coordsys"] = s.get("coordsys") or cur["coordsys"]
        cur["units"] = s.get("units") or cur["units"]
        # Average everything seen during the sample's interval (Z: the deepest)
        acc = cur["acc"] or {"n": 0, "feed": 0.0, "z": None}
        cur["acc"] = acc
        acc["n"] += 1
        acc["feed"] += _num(s.get("feed")) or 0.0
        work = s.get("work") or []
        z = _num(work[2]) if len(work) > 2 else None
        if z is not None:
            acc["z"] = z if acc["z"] is None else min(acc["z"], z)
        if now >= cur["next"]:
            self._sample(cur, now)

    def _sample(self, cur, now):
        acc, cur["acc"] = cur["acc"], None
        n = acc["n"] or 1
        cur["rows"].append([round(now - cur["start"], 1), round(acc["feed"] / n, 1),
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
        # As the Telegram message says it (telegram.py)
        if job_finished(line, total):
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
                log_history.exception("%s failed", kind or "background work")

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
            log_history.error("cannot save the samples of job %s: %s", job["id"], e)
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
        log_history.info("job %s recorded: %s, %s, %d samples", job["id"], job["name"], job["outcome"], job["samples"])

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
            log_history.warning("cannot recover the interrupted job: %s", e)
            _remove(CURRENT_FILE)

    def _save_index(self):
        with self.save_lock:   # so the newest list is also the last one written
            with self.lock:
                # Serialized here: request threads add keys to these dicts (link_timelapses, set_note)
                text = json.dumps({"version": 1, "jobs": self.jobs}, separators=(",", ":"))
                self.seq += 1
            try:
                _write_text(INDEX_FILE, text)
            except OSError as e:
                log_history.error("cannot save %s: %s", INDEX_FILE, e)

    # ----- what the API shows -----

    def running(self, full=False):
        """The running job, small, or None. For every state update: only what the page shows (history.js
        drawRunning). full: the rest too (the list in /api/history)."""
        with self.lock:
            c = self.cur
            if not c:
                return None
            job = {"id": c["id"], "name": c["name"], "start": c["start"], "line_count": c["line_count"],
                   "tools": list(c["tools"])}
            if full:
                job.update(file=c["file"], late=c["late"], line=c["line"], paused=round(c["paused"]),
                           samples=len(c["rows"]))
            return job

    def current_detail(self, after=None):
        """The running job with its samples so far, as job_detail gives an ended one. after: only the samples
        taken later than that many seconds into the job (the page asks again and again). The sampling
        interval comes with them: when it changes the older samples were averaged in pairs (_halve), so the
        page asks for all of them again."""
        with self.lock:
            c = self.cur
            if not c:
                return None
            job = _summary(dict(c, end=time.time(), outcome="running"), None)
            rows = list(c["rows"])
            job["interval"] = c["interval"]
        if after is not None:
            rows = [r for r in rows if r[0] > after]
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
    def mean(a, b, i, nd):
        vals = [x for x in (a[i], b[i]) if x is not None]
        return round(sum(vals) / len(vals), nd) if vals else None

    for a, b in zip(rows[0::2], rows[1::2] + [None]):
        if b is None:
            out.append(a)
            continue
        zs = [x for x in (a[2], b[2]) if x is not None]
        out.append([a[0], mean(a, b, 1, 1), min(zs) if zs else None])
    return out


def _summary(cur, meta):
    """A job as kept in jobs.json and shown in the list."""
    start, end = cur.get("start") or 0, cur.get("end") or cur.get("start") or 0
    duration = max(0.0, end - start)
    paused = min(duration, cur.get("paused") or 0)
    rows = cur.get("rows") or []
    return {
        "id": cur["id"], "file": cur.get("file") or "", "name": cur.get("name") or job_name(cur.get("file")),
        "rel": cur.get("rel") or "", "start": round(start, 1), "end": round(end, 1), "duration": round(duration),
        "paused": round(paused), "active": round(duration - paused), "spindle_s": round(cur.get("spindle_s") or 0),
        "outcome": cur.get("outcome") or "stopped", "late": bool(cur.get("late")),
        "line": cur.get("line") or 0, "line_count": cur.get("line_count") or 0,
        "tools": cur.get("tools") or [], "coordsys": cur.get("coordsys") or "", "units": cur.get("units") or "",
        "samples": len(rows), "meta": meta, "note": cur.get("note") or "",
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
    week_rows = [{"key": (week0 + timedelta(weeks=i)).isoformat(),
                  "label": (week0 + timedelta(weeks=i)).strftime("%d %b"),
                  "jobs": 0, "hours": 0.0, "spindle_hours": 0.0} for i in range(weeks)]
    month_rows = [{"key": _month_add(month0, i).strftime("%Y-%m"),
                   "label": calendar.month_abbr[_month_add(month0, i).month],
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
        total, seq = len(hist.jobs), hist.seq
        top = total - offset   # newest first: slice the page from the end, without copying the whole list
        jobs = hist.jobs[max(0, top - limit):top][::-1] if top > 0 else []
    h._json(200, {"ok": True, "jobs": jobs, "total": total, "offset": offset, "seq": seq,
                  "running": hist.running(full=True)})


def api_job(h):
    hist, jid = app.HISTORY, h._query("id")
    if jid == "current":
        try:
            after = float(h._query("after")) if h._query("after") else None
        except ValueError:
            after = None
        job = hist.current_detail(after)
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
    job["fields"], job["rows"] = (data or {}).get("fields") or SAMPLE_FIELDS, (data or {}).get("rows") or []
    tl = job.get("timelapse")
    job["timelapse_ok"] = bool(tl) and app.TIMELAPSE is not None and os.path.isfile(_timelapse_path(tl))
    h._json(200, {"ok": True, "job": job})


def _timelapse_path(name):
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
    extra = {"Accept-Ranges": "bytes", "Content-Disposition": 'inline; filename="%s"' % os.path.basename(path)}
    if code == 206:
        extra["Content-Range"] = "bytes %d-%d/%d" % (start, end, size)
    # Streamed in pieces (a phone asking 'bytes=0-' wants the whole video), and not read at all for HEAD
    h.send_response(code)
    h.send_header("Content-Type", ctype)
    h.send_header("Content-Length", str(end - start + 1))
    h.send_header("Cache-Control", "no-store")
    for k, v in extra.items():
        h.send_header(k, v)
    if h.close_connection:
        h.send_header("Connection", "close")
    h.end_headers()
    if h.command == "HEAD":
        return
    with open(path, "rb") as f:
        f.seek(start)
        left = end - start + 1
        while left > 0:
            chunk = f.read(min(left, 1 << 18))
            if not chunk:
                break
            h.wfile.write(chunk)
            left -= len(chunk)


def api_stats(h):
    h._json(200, dict(app.HISTORY.stats(), ok=True))


def api_note(h):
    data = h.json_body()
    if data is None:
        return
    note = str(data.get("note") or "").strip()[:2000]
    if not app.HISTORY.set_note(str(data.get("id") or ""), note):
        h._json(404, {"ok": False, "message": "no such job"})
        return
    h._json(200, {"ok": True, "message": "note saved" if note else "note removed", "note": note,
                  "seq": app.HISTORY.seq})


def api_delete(h):
    data = h.json_body()
    if data is None:
        return
    if not app.HISTORY.delete(str(data.get("id") or "")):
        h._json(404, {"ok": False, "message": "no such job"})
        return
    h._json(200, {"ok": True, "message": "job deleted", "seq": app.HISTORY.seq})


def setup():
    """Create this feature's objects and register its routes (observatory/routes.py). Called by server.py."""
    app.HISTORY = History()
    routes.STATE_HOOKS.append(app.HISTORY.on_state)
    routes.STATE["history"] = lambda: {"seq": app.HISTORY.seq, "running": app.HISTORY.running()}
    routes.GET["/api/history"] = api_list
    routes.GET["/api/history/job"] = api_job
    routes.GET["/api/history/stats"] = api_stats
    routes.GET["/api/history/timelapse"] = api_timelapse
    routes.POST["/api/history/note"] = api_note
    routes.POST["/api/history/delete"] = api_delete
