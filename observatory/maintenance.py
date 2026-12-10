"""Maintenance reminders (the History page): what the machine has done, and what needs doing.

Counters follow the machine state from the bridge: hours running, hours in a job, spindle hours
(the spindle turning, in a program or switched on by hand in TNG), the number of jobs, and spindle
hours per tool number (to follow a bit's wear). Each task counts one of them, or days, from when it was last done;
it is "soon" when little is left (its warn share of the interval) and "due" once the interval is reached. A task that
becomes due goes to Telegram and the dashboard's console once, then again at most once a day while
still due, never during a job (after it instead).

The state hook only adds up time in memory (it runs with the hub's lock held); this module's thread
checks the tasks and saves maintenance.json (in app.DATA_DIR) every 5 minutes while the counters move,
at the end of a job, and at exit (not when the server restarts after an update: it ends without running exit hooks).
"""

import atexit
import json
import os
import secrets
import threading
import time

from observatory import app, routes
from observatory.logs import LOG
from observatory.outline import is_trace
from observatory.util import MAX_GAP, set_aside_corrupt, spindle_turning

log_maint = LOG.getChild("maint")

MAINT_FILE = "maintenance.json"   # in app.DATA_DIR
SAVE_EVERY = 300       # s: how often the counters are saved while they move (a crash loses at most this much)
REMIND_EVERY = 86400   # s: a task still due is reminded again after this long
LOG_KEEP = 20          # done-log entries kept per task

# What a task can count: (key, label, unit)
MAX_TASKS = 100
KINDS = (
    ("spindle", "Spindle hours", "h"),
    ("job", "Job hours", "h"),
    ("running", "Running hours", "h"),
    ("jobs", "Jobs", "jobs"),
    ("days", "Days", "days"),
    ("tool", "Hours on a tool", "h"),
)
KIND_KEYS = [k for k, _, _ in KINDS]
UNITS = {k: u for k, _, u in KINDS}

# The tasks of a new install: common care for a hobby / small shop CNC router
DEFAULT_TASKS = (
    ("Lubricate rails and ball screws", "job", 40, "Wipe the rails and screws clean first, then a thin coat of "
     "grease or way oil. Move each axis end to end to spread it."),
    ("Empty and clean the dust collector", "jobs", 10, "Empty the bin or bag, knock the filter clean, check the "
     "hose for clogs."),
    ("Check the spindle: clean collet and nut", "spindle", 20, "Blow out and wipe the collet, the nut and the taper; "
     "a dirty collet makes runout and lets bits slip. Replace a worn collet."),
    ("Clean the air-quality sensor and air filter", "days", 90, "Blow the dust off the sensor's inlet; clean or "
     "replace the air filter."),
    ("Check bolts, belts and gantry square", "days", 180, "Tighten the frame and gantry bolts, check belt or coupler "
     "tension and that the gantry is still square."),
)


def _num(v, default=None):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return f if f == f and abs(f) != float("inf") else default


class Maintenance:
    """Maintenance reminders: tasks counted in spindle, job or running hours, days or hours per bit, the counters that
    on_state advances from the machine state, and the log of what was done. Saved in the maintenance file."""

    def __init__(self, path=None):
        self.path = path or os.path.join(app.DATA_DIR, MAINT_FILE)
        self.lock = threading.Lock()       # the data; the state hook takes it too, so never hold it for I/O
        self.save_lock = threading.Lock()  # one write of the file at a time
        self.wake = threading.Event()      # a job ended, or a task changed: check now
        self.counters = {"running_s": 0.0, "job_s": 0.0, "spindle_s": 0.0, "jobs": 0, "since": time.time()}
        self.tools = {}      # "3": {"s": cutting seconds, "name": tool name, "t": last used}
        self.tasks = []
        self.dirty = False   # counters changed since the last save
        self.last_mono = None
        self.in_job = False
        self.summary = {"due": 0, "soon": 0}
        self._load()

    # ----- the file -----

    def _load(self):
        write_defaults = True   # not when the file that can't be read is still in place: it isn't overwritten
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("not a JSON object")
        except FileNotFoundError:
            data = None
        except (OSError, ValueError) as e:
            write_defaults = set_aside_corrupt(
                self.path, e, "starting from the default tasks and zero counters") is not None
            data = None
        if data is None:
            now = time.time()
            self.tasks = [self._new_task(name, kind, interval, notes, now=now)
                          for name, kind, interval, notes in DEFAULT_TASKS]
            if write_defaults:
                self.save()
            return
        c = data.get("counters") or {}
        for key in ("running_s", "job_s", "spindle_s"):
            self.counters[key] = max(0.0, _num(c.get(key), 0.0))
        self.counters["jobs"] = int(max(0, _num(c.get("jobs"), 0)))
        self.counters["since"] = _num(c.get("since"), time.time())
        for n, t in (data.get("tools") or {}).items():
            if isinstance(t, dict) and str(n).isdigit():
                self.tools[str(int(n))] = {"s": max(0.0, _num(t.get("s"), 0.0)), "name": str(t.get("name") or ""),
                                           "t": _num(t.get("t"), 0)}
        self.tasks = [t for t in data.get("tasks") or []
                      if isinstance(t, dict) and t.get("id") and t.get("counts") in KIND_KEYS]
        self._summarize()

    def _snapshot(self):
        return {"version": 1, "counters": dict(self.counters), "tools": {k: dict(v) for k, v in self.tools.items()},
                "tasks": json.loads(json.dumps(self.tasks))}

    def save(self):
        """Write maintenance.json (atomically: a crash mid-write leaves the previous file)."""
        with self.lock:
            data = self._snapshot()
            self.dirty = False
        with self.save_lock:
            tmp = self.path + ".tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f, separators=(",", ":"))
                os.replace(tmp, self.path)
            except OSError as e:
                log_maint.error("could not save %s: %s", self.path, e)
                with self.lock:
                    self.dirty = True

    # ----- counting (the state hook: in memory only) -----

    def on_state(self, old, new):
        now = time.monotonic()
        last, self.last_mono = self.last_mono, now
        dt = now - last if last is not None else 0.0
        with self.lock:
            # The time since the previous update was spent in the previous state
            counting = old and 0 < dt <= MAX_GAP
            if counting and old.get("running") and not old.get("paused"):
                self.counters["running_s"] += dt
                if old.get("job") and not is_trace(old.get("file")):   # a Trace outline run is no job
                    self.counters["job_s"] += dt
                self.dirty = True
            # The spindle counts whenever it turns: in a program, or switched on by hand in TNG while idle
            if counting and spindle_turning(old):
                self.counters["spindle_s"] += dt
                tool = int(_num(old.get("tool"), 0) or 0)
                if tool > 0:
                    t = self.tools.setdefault(str(tool), {"s": 0.0, "name": "", "t": 0})
                    t["s"] += dt
                    t["t"] = time.time()
                    if old.get("tool_name"):
                        t["name"] = str(old["tool_name"])[:60]
                self.dirty = True
            if old and new.get("job") and not old.get("job") and not is_trace(new.get("file")):
                self.counters["jobs"] += 1
                self.dirty = True
        was, self.in_job = self.in_job, bool(new.get("job"))
        if was and not self.in_job:
            self.wake.set()   # save, and send the reminders held back during the job

    # ----- tasks -----

    def _value(self, kind, tool=None):
        """The counter a kind of task follows, now: hours, jobs or days."""
        c = self.counters
        if kind == "spindle":
            return c["spindle_s"] / 3600
        if kind == "job":
            return c["job_s"] / 3600
        if kind == "running":
            return c["running_s"] / 3600
        if kind == "jobs":
            return float(c["jobs"])
        if kind == "days":
            return time.time() / 86400
        if kind == "tool":
            return (self.tools.get(str(tool)) or {}).get("s", 0.0) / 3600
        return 0.0

    def _new_task(self, name, kind, interval, notes="", tool=None, warn=10, now=None):
        task = {"id": secrets.token_hex(4), "name": name, "counts": kind, "tool": tool, "interval": interval,
                "warn": warn, "notes": notes, "last": None, "log": [], "notified": 0}
        task["last"] = {"t": now or time.time(), "value": self._value(kind, tool), "note": "", "start": True}
        return task

    def _progress(self, task):
        """(since last done, share of the interval, ok | soon | due)"""
        since = max(0.0, self._value(task["counts"], task.get("tool")) - (task.get("last") or {}).get("value", 0.0))
        interval = max(1e-9, _num(task.get("interval"), 1))
        share = since / interval
        warn = min(90, max(0, _num(task.get("warn"), 10))) / 100
        status = "due" if share >= 1 else "soon" if warn and share >= 1 - warn else "ok"
        return since, share, status

    def _summarize(self):
        """The count of due and soon tasks for the state (the menu's dot)."""
        due = soon = 0
        for t in self.tasks:
            status = self._progress(t)[2]
            due += status == "due"
            soon += status == "soon"
        self.summary = {"due": due, "soon": soon}

    def _find(self, task_id):
        return next((t for t in self.tasks if t["id"] == task_id), None)

    def view(self):
        """Everything the page shows (GET /api/maintenance)."""
        with self.lock:
            tasks = []
            for t in self.tasks:
                since, share, status = self._progress(t)
                tasks.append({**{k: t.get(k) for k in ("id", "name", "counts", "tool", "interval", "warn", "notes",
                                                       "last", "log")},
                              "unit": UNITS[t["counts"]], "since": round(since, 3), "progress": round(share, 4),
                              "left": round(t["interval"] - since, 3), "status": status,
                              "tool_name": (self.tools.get(str(t.get("tool"))) or {}).get("name", "")})
            c = self.counters
            return {
                "counters": {"spindle": round(c["spindle_s"] / 3600, 3), "job": round(c["job_s"] / 3600, 3),
                             "running": round(c["running_s"] / 3600, 3), "jobs": c["jobs"], "since": c["since"]},
                "tools": sorted(({"tool": int(n), "name": t["name"], "hours": round(t["s"] / 3600, 3), "t": t["t"]}
                                 for n, t in self.tools.items()), key=lambda x: x["tool"]),
                "tasks": tasks,
                "kinds": [{"id": k, "label": label, "unit": unit} for k, label, unit in KINDS],
                "in_job": self.in_job,
                **self.summary,
            }

    def put_task(self, data):
        """Add a task, or edit one (data["id"]). Returns (task id, error)."""
        name = str(data.get("name") or "").strip()[:80]
        kind = data.get("counts")
        interval = _num(data.get("interval"))
        warn = _num(data.get("warn"), 10)
        notes = str(data.get("notes") or "").strip()[:1000]
        tool = int(_num(data.get("tool"), 0) or 0) if kind == "tool" else None
        if not name:
            return None, "a name is needed"
        if kind not in KIND_KEYS:
            return None, "unknown counter %r" % kind
        if interval is None or interval <= 0:
            return None, "the interval must be more than 0"
        if kind == "tool" and tool < 1:
            return None, "a tool number (1 or more) is needed"
        warn = min(90, max(0, warn if warn is not None else 10))
        with self.lock:
            task = self._find(data.get("id")) if data.get("id") else None
            if task is None and data.get("id"):
                return None, "no such task"
            if task is None:
                if len(self.tasks) >= MAX_TASKS:
                    return None, "at most %d tasks" % MAX_TASKS
                task = self._new_task(name, kind, interval, notes, tool, warn)
                self.tasks.append(task)
            else:
                if task["counts"] != kind or task.get("tool") != tool:
                    # Another counter: what was counted so far means nothing for it, so count from now
                    task["last"] = {"t": time.time(), "value": self._value(kind, tool), "note": "", "start": True}
                task.update(name=name, counts=kind, tool=tool, interval=interval, warn=warn, notes=notes)
            # Due again (or still) after the change: a fresh first reminder
            if self._progress(task)[2] != "due":
                task["notified"] = 0
            self._summarize()
        self.save()
        self.wake.set()
        return task["id"], None

    def delete_task(self, task_id):
        with self.lock:
            task = self._find(task_id)
            if task:
                self.tasks.remove(task)
                self._summarize()
        if task:
            self.save()
        return bool(task)

    def mark_done(self, task_id, note=""):
        with self.lock:
            task = self._find(task_id)
            if not task:
                return False
            since = self._progress(task)[0]
            done = {"t": time.time(), "value": self._value(task["counts"], task.get("tool")),
                    "note": str(note or "").strip()[:300], "after": round(since, 3)}
            task["last"] = done
            task["log"] = ([dict(done)] + (task.get("log") or []))[:LOG_KEEP]   # a copy: _shift moves "last" only
            task["notified"] = 0
            self._summarize()
        log_maint.info("done: %s%s", task["name"], " (%s)" % done["note"] if done["note"] else "")
        self.save()
        return True

    def set_counter(self, data):
        """Set a counter by hand (e.g. the spindle hours from before the app). Tasks counting it keep
        what they had counted since last done. Returns an error, or None."""
        which = data.get("counter")
        value = _num(data.get("value"))
        with self.lock:
            if which == "tool":
                tool = int(_num(data.get("tool"), 0) or 0)
                if tool < 1:
                    return "a tool number (1 or more) is needed"
                if data.get("remove"):
                    old = self._value("tool", tool)
                    self.tools.pop(str(tool), None)
                    value = 0.0
                else:
                    if value is None or value < 0:
                        return "the value must be 0 or more"
                    old = self._value("tool", tool)
                    t = self.tools.setdefault(str(tool), {"s": 0.0, "name": "", "t": 0})
                    t["s"] = value * 3600
                    if "name" in data:
                        t["name"] = str(data.get("name") or "").strip()[:60]
                self._shift("tool", value - old, tool)
            elif which in ("spindle", "job", "running", "jobs"):
                if value is None or value < 0:
                    return "the value must be 0 or more"
                old = self._value(which)
                if which == "jobs":
                    self.counters["jobs"] = int(round(value))
                    value = float(self.counters["jobs"])
                else:
                    self.counters[which + "_s"] = value * 3600
                self._shift(which, value - old)
            else:
                return "unknown counter %r" % which
            self._summarize()
        log_maint.info("counter %s%s set to %s", which, " T%s" % data.get("tool") if which == "tool" else "", value)
        self.save()
        return None

    def _shift(self, kind, delta, tool=None):
        for t in self.tasks:
            if t["counts"] == kind and (kind != "tool" or t.get("tool") == tool) and t.get("last"):
                t["last"]["value"] += delta

    # ----- the thread: reminders and saving -----

    def start(self):
        threading.Thread(target=self._run, name="maintenance", daemon=True).start()
        atexit.register(self._at_exit)

    def _at_exit(self):
        if self.dirty:
            self.save()

    def _run(self):
        last_save = time.monotonic()
        while True:
            woken = self.wake.wait(10)
            self.wake.clear()
            try:
                self._remind()
                if self.dirty and (woken or time.monotonic() - last_save >= SAVE_EVERY):
                    self.save()
                    last_save = time.monotonic()
            except Exception:
                log_maint.exception("maintenance check failed")

    def _remind(self):
        """Tell Telegram and the console about due tasks: when they become due, then once a day."""
        now = time.time()
        send = []
        with self.lock:
            self._summarize()
            if self.in_job:   # not during a job: after it
                return
            for t in self.tasks:
                since, _, status = self._progress(t)
                if status == "due" and now - (t.get("notified") or 0) >= REMIND_EVERY:
                    t["notified"] = now
                    send.append("%s: %s since %s (every %s)" % (
                        t["name"], fmt_amount(since, t["counts"], t.get("tool")),
                        "it was added" if (t.get("last") or {}).get("start") else "last done",
                        fmt_amount(t["interval"], t["counts"], t.get("tool"))))
        if not send:
            return
        self.save()   # keeps "notified", so a restart doesn't send them again
        for text in send:
            app.HUB.log("warn", "Maintenance due: " + text)
            if app.NOTIFY:
                app.NOTIFY.event("maintenance", text=text)


def fmt_amount(value, kind, tool=None):
    """12.5 spindle hours, 3 jobs, 91 days, 4.2 h on T3."""
    if kind == "jobs":
        n = int(round(value))
        return "%d job%s" % (n, "" if n == 1 else "s")
    if kind == "days":
        n = int(value)
        return "%d day%s" % (n, "" if n == 1 else "s")
    hours = "%d" % round(value) if value >= 100 else "%.1f" % value if value >= 1 else "%.2g" % value
    hours = hours.rstrip("0").rstrip(".") if "." in hours and "e" not in hours else hours
    if kind == "tool":
        return "%s h on T%s" % (hours, tool)
    return "%s %s hours" % (hours, {"spindle": "spindle", "job": "job", "running": "running"}[kind])


# ----- the API (observatory/routes.py) -----

def api_get(handler):
    handler._json(200, app.MAINTENANCE.view())


def api_task(handler):
    data = handler.json_body()
    if data is None:
        return
    task_id, error = app.MAINTENANCE.put_task(data)
    handler._json((404 if error == "no such task" else 400) if error else 200, {"ok": False, "error": error} if error else {"ok": True, "id": task_id})


def api_delete(handler):
    data = handler.json_body()
    if data is not None:
        ok = app.MAINTENANCE.delete_task(data.get("id"))
        handler._json(200 if ok else 404, {"ok": ok} if ok else {"ok": False, "error": "no such task"})


def api_done(handler):
    data = handler.json_body()
    if data is not None:
        ok = app.MAINTENANCE.mark_done(data.get("id"), data.get("note"))
        handler._json(200 if ok else 404, {"ok": ok} if ok else {"ok": False, "error": "no such task"})


def api_counter(handler):
    data = handler.json_body()
    if data is None:
        return
    error = app.MAINTENANCE.set_counter(data)
    handler._json((404 if error == "no such task" else 400) if error else 200, {"ok": False, "error": error} if error else {"ok": True})


def setup():
    """Create this feature's objects and register its routes (observatory/routes.py). Called by server.py."""
    app.MAINTENANCE = Maintenance()
    app.MAINTENANCE.start()
    routes.GET["/api/maintenance"] = api_get
    routes.POST["/api/maintenance/task"] = api_task
    routes.POST["/api/maintenance/delete"] = api_delete
    routes.POST["/api/maintenance/done"] = api_done
    routes.POST["/api/maintenance/counter"] = api_counter
    routes.STATE["maintenance"] = lambda: app.MAINTENANCE.summary
    routes.STATE_HOOKS.append(app.MAINTENANCE.on_state)
