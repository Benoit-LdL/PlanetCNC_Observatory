"""The bridge inside PlanetCNC TNG (bridge/planetcnc_bridge.py): what it reads from TNG and how that
becomes the dashboard's state, and the hub that holds that state, the loaded program, the commands
waiting for TNG and the console. Changing what is read needs no bridge update: the bridge receives
BRIDGE_SPEC."""

import hashlib
import json
import logging
import queue
import threading
import time
from collections import deque

from observatory import app, routes
from observatory.app import CONFIG
from observatory.camera import camera_state
from observatory.logs import LOGS, log_bridge, log_machine, run_loop
from observatory.settings import SETTINGS, SETTINGS_REV, files_rel
from observatory.util import to_float
from observatory.viewers import VIEWERS


BRIDGE_TIMEOUT = 3.0  # seconds without an update before the bridge is reported offline
COMMAND_TTL = 2.0      # a command the bridge hasn't picked up by then is dropped, never run late
COMMAND_WAIT = 10.0    # how long a browser request waits for TNG's answer
BRIDGE_PROTOCOL = 4    # the bridge version this app comes with: keep equal to PROTOCOL in bridge/planetcnc_bridge.py
ESTOP_PROTOCOL = 3     # first bridge version that accepts the E-stop request
OPEN_PROTOCOL = 4      # first bridge version that can open a program in TNG
CONSOLE_LINES = 500      # console history kept in memory
JOB_CONFIRM_LINES = 2    # a run is a job (not homing or a jog) once the program line has gone up this much
BRIDGE_GAP_WARN = 1.5          # bridge updates normally come every 0.2 s

TNG_TOOL_DIAMETER_PARAMS = ("_current_tooldiameter", "_current_tool_diameter", "_current_tooldia", "_tool_diameter")

# Each item: [key, kind, name] - kind p = TNG parameter, f = planetcnc function
# without arguments, c = command id (to know whether TNG has that command).
_ITEMS = [
    ["work", "f", "hw_work"], ["machine", "f", "hw_motor"],
    ["x", "p", "_x"], ["y", "p", "_y"], ["z", "p", "_z"],
    ["mx", "p", "_machine_x"], ["my", "p", "_machine_y"], ["mz", "p", "_machine_z"],
    ["linenum", "p", "_hw_linenum"], ["prog_line", "p", "_prog_line"], ["line_count", "p", "_prog_linecnt"],
    ["speed", "f", "hw_speed"], ["speed_p", "p", "_hw_speed"],
    ["spindle", "f", "hw_spindle"], ["spindle_p", "p", "_hw_spindle"],
    ["tool", "p", "_current_tool"], ["tool_name", "p", "_current_toolname"],
] + [
    # Diameter of the loaded tool from TNG's tool table. The parameter name isn't documented
    # anywhere we could check, so a few likely spellings are tried, until one gives a diameter (BRIDGE_SPEC
    # fallbacks); unknown ones read as nothing.
    ["tool_dia_%d" % i, "p", name] for i, name in enumerate(TNG_TOOL_DIAMETER_PARAMS)
] + [
    ["coordsys", "p", "_coordsys_name"], ["units", "p", "_units"],
    # Fallbacks: with tool changes that TNG doesn't track (e.g. done by hand) _current_tool stays 0
    # while _selected_tool has the program's T word; _coordsys_name can be empty while _coordsys
    # has the number (1 = G54).
    ["tool_sel", "p", "_selected_tool"], ["coordsys_num", "p", "_coordsys"],
    ["run", "p", "_hw_run"], ["pause", "p", "_hw_pause"], ["estop", "p", "_hw_estop"], ["idle", "p", "_hw_idle"],
    ["file", "p", "_prog_file"], ["time_to_end", "p", "_progress_timetoend"],
] + [["lim_%s%s" % (a, d), "p", "_motorlimit_%s%s" % (a, d)] for a in "xyz" for d in "np"]

# Reading less. Every read is a call inside TNG's own process, 5 times a second, so what derive_state would not use
# or what hardly ever changes is read less. Both extras are ignored by a bridge that doesn't know them (an older
# one reads everything every time), and the spec's id covers them.
#  fallbacks: key -> [[primary key, how to tell it is usable], ...]. The bridge skips reading `key` (it sends null)
#    when one of those primaries is usable, as derive_state would not look at `key` then. Modes (the same tests
#    derive_state makes): list = a non-empty list, num = a non-zero number, text = not empty, dia = a number
#    above 0 and below 1000. A primary must come before the key in _ITEMS.
#  periods: key -> read it only every N rounds (5 per second), the last value is sent in between. Only for what
#    changes when TNG's configuration is edited: the machine's travel. Units and the coordinate system change
#    with G20/G21 and G54-G59 inside a program, so they stay at every round.
_FALLBACKS = {
    "x": [["work", "list"]], "y": [["work", "list"]], "z": [["work", "list"]],
    "mx": [["machine", "list"]], "my": [["machine", "list"]], "mz": [["machine", "list"]],
    "speed_p": [["speed", "num"]], "spindle_p": [["spindle", "num"]],
    "tool_sel": [["tool", "num"]], "coordsys_num": [["coordsys", "text"]],
}
_FALLBACKS.update({"tool_dia_%d" % i: [["tool_dia_%d" % j, "dia"] for j in range(i)]
                   for i in range(1, len(TNG_TOOL_DIAMETER_PARAMS))})
LIMIT_PERIOD = 25   # rounds: 5 s

BRIDGE_SPEC = {
    "items": _ITEMS,
    "program_key": "file",                          # value holding the loaded program's path
    "fallbacks": _FALLBACKS,
    "periods": {item[0]: LIMIT_PERIOD for item in _ITEMS if item[0].startswith("lim_")},
}
BRIDGE_SPEC["id"] = hashlib.sha1(json.dumps(BRIDGE_SPEC, sort_keys=True).encode()).hexdigest()[:12]


def coordsys_name(n):
    """TNG's coordinate system number -> its G code: 1-6 = G54-G59, 7-9 = G59.1-G59.3."""
    n = int(n)
    if 1 <= n <= 6:
        return "G%d" % (53 + n)
    if 7 <= n <= 9:
        return "G59.%d" % (n - 6)
    return ""


def derive_state(v):
    """Raw values from the bridge -> the state the dashboard shows."""
    def axes(fn_key, param_keys):
        vals = v.get(fn_key)
        if isinstance(vals, list) and vals:
            return [to_float(x) for x in vals]
        return [to_float(v.get(k)) for k in param_keys]

    line = to_float(v.get("linenum"), -1)
    if line < 0:
        line = to_float(v.get("prog_line"))
    lo = [to_float(v.get("lim_%sn" % a)) for a in "xyz"]
    hi = [to_float(v.get("lim_%sp" % a)) for a in "xyz"]
    return {
        "work": axes("work", ("x", "y", "z")),
        "machine": axes("machine", ("mx", "my", "mz")),
        "line": int(line) + CONFIG.line_offset,
        "line_count": int(to_float(v.get("line_count"))),
        "feed": to_float(v.get("speed")) or to_float(v.get("speed_p")),
        "spindle": to_float(v.get("spindle")) or to_float(v.get("spindle_p")),
        "tool": int(to_float(v.get("tool")) or to_float(v.get("tool_sel"))),
        "tool_name": str(v.get("tool_name") or ""),
        # First likely tool-table parameter that gives a real diameter; 0 = TNG didn't tell us.
        "tool_diameter": next((d for d in (to_float(v.get("tool_dia_%d" % i))
                                           for i in range(len(TNG_TOOL_DIAMETER_PARAMS))) if 0 < d < 1000), 0.0),
        "coordsys": str(v.get("coordsys") or "") or coordsys_name(to_float(v.get("coordsys_num"))),
        "units": "in" if to_float(v.get("units")) == 20 else "mm",
        "running": bool(to_float(v.get("run"))),        # _hw_run: executing the NC program
        "paused": bool(to_float(v.get("pause"))),
        "estop": bool(to_float(v.get("estop"))),
        "idle": bool(to_float(v.get("idle"))),          # _hw_idle: on, connected, not moving
        "file": str(v.get("file") or ""),
        "time_to_end": to_float(v.get("time_to_end"), -1),
        "limits": {"min": lo, "max": hi} if all(h > low for low, h in zip(lo, hi)) else None,
    }


class Hub:
    """Holds the latest machine state and program, and wakes SSE listeners on change."""

    def __init__(self):
        self.cond = threading.Condition()
        self.state = {}
        self.state_seq = 0
        self.last_update = 0.0       # time.time() of the last state update, for display only
        self.last_state_mono = None  # time.monotonic() of it: every online check and gap uses this (the Pi's clock
                                     # steps at NTP sync); None until the bridge first reported
        self.program = {"id": "", "name": "", "text": ""}
        self.commands = []   # (queued_at, command) waiting for the bridge; queued_at is time.monotonic()
        self.results = {}    # command id -> {"ok": bool, "message": str}
        self.next_cmd_id = 1
        self.console = deque(maxlen=CONSOLE_LINES)
        self.console_seq = 0
        self.cmd_info = {}   # command id -> (queued_at (monotonic), description), for the log
        self.bridge_updates = 0
        self.offline_since = None    # time.monotonic() of the last update before the bridge went offline
        self.job_started = None      # time.time() when the running job started (None when no job runs)
        self.job_started_mono = None  # time.monotonic() of it, for the durations in the console
        self.run_since = None        # time.time() when _hw_run last went on (a job, or homing, a jog, MDI...)
        self.run_since_mono = None   # time.monotonic() of it
        self.run_low_line = None     # lowest program line seen since then
        self.run_late = False        # that run was already going when the server first heard from TNG
        self._hook_failed = {}       # hook name -> time.monotonic() its failure was last logged (see _run_hook)
        self._tuning_q = None        # feeds-log updates for the worker thread (started by _tuning_later)

    # ----- machine commands: browser -> server -> bridge (in its /api/state reply) -----

    def queue_command(self, cmd, first=False):
        with self.cond:
            cmd = dict(cmd, id=self.next_cmd_id)
            self.next_cmd_id += 1
            now = time.monotonic()
            self.commands.insert(0 if first else len(self.commands), (now, cmd))
            desc = cmd.get("f") or cmd.get("name") or cmd.get("op")
            self.cmd_info[cmd["id"]] = (now, desc)
            log_bridge.debug("command #%d queued: %s %s", cmd["id"], cmd.get("op"), desc)
            return cmd["id"]

    def take_commands(self):
        """Hand the fresh commands to the bridge; expire the stale ones."""
        with self.cond:
            now = time.monotonic()
            fresh = []
            expired = False
            for queued_at, cmd in self.commands:
                if now - queued_at <= COMMAND_TTL:
                    fresh.append(cmd)
                else:
                    expired = True
                    if self.cmd_info.pop(cmd["id"], None) is not None:   # None: nobody waits for it any more
                        self.results[cmd["id"]] = {"ok": False, "message": "TNG did not pick up the command in time"}
                    log_bridge.warning("command #%d (%s) expired: the bridge did not pick it up within %.0f s",
                                       cmd["id"], cmd.get("op"), COMMAND_TTL)
            if fresh:
                log_bridge.debug("handing %d command(s) to the bridge: %s", len(fresh),
                                 ", ".join("#%d" % c["id"] for c in fresh))
            self.commands = []
            if fresh or expired:   # nothing changed otherwise: don't wake the SSE threads for nothing
                self.cond.notify_all()
            return fresh

    def add_results(self, results):
        """Store the bridge's answers to commands for wait_result (late answers are ignored)."""
        stored = False
        with self.cond:
            for r in results:
                if isinstance(r, dict) and "id" in r:
                    if r["id"] not in self.cmd_info:   # answered too late: wait_result gave up, nobody will pick it up
                        log_bridge.debug("late answer to command #%s ignored", r["id"])
                        continue
                    self.results[r["id"]] = {"ok": bool(r.get("ok")), "message": str(r.get("message") or ""),
                                             "value": r.get("value")}
                    stored = True
                    queued_at, desc = self.cmd_info.pop(r["id"], (None, "?"))
                    took = " in %d ms" % ((time.monotonic() - queued_at) * 1000) if queued_at else ""
                    (log_bridge.debug if r.get("ok") else log_bridge.warning)(
                        "command #%s (%s) %s%s%s", r["id"], desc, "ok" if r.get("ok") else "FAILED", took,
                        (": " + str(r.get("message"))) if r.get("message") else "")
            if stored:
                self.cond.notify_all()

    def wait_result(self, cmd_id):
        """Block until the bridge answered command `cmd_id`, it expired or COMMAND_WAIT ran out; returns the result."""
        end = time.monotonic() + COMMAND_WAIT
        with self.cond:
            while cmd_id not in self.results:
                for queued_at, cmd in self.commands:
                    if cmd["id"] == cmd_id and time.monotonic() - queued_at > COMMAND_TTL:
                        self.commands.remove((queued_at, cmd))
                        self.cmd_info.pop(cmd_id, None)
                        log_bridge.warning("command #%d dropped: the bridge is not responding", cmd_id)
                        return {"ok": False, "message": "TNG bridge is not responding - command dropped"}
                remaining = end - time.monotonic()
                if remaining <= 0:
                    log_bridge.warning("command #%d: no answer from TNG within %.0f s", cmd_id, COMMAND_WAIT)
                    self.cmd_info.pop(cmd_id, None)
                    return {"ok": False, "message": "No answer from TNG"}
                self.cond.wait(min(remaining, 0.5))
            return self.results.pop(cmd_id)

    # ----- console: what happened, for the dashboard's Console tab -----

    def log(self, kind, text):
        """A line for the dashboard's Console tab (also written to the log). kind: info | ok | warn | err | cmd"""
        level = logging.ERROR if kind == "err" else logging.WARNING if kind == "warn" else logging.INFO
        log_machine.log(level, "%s%s", "command: " if kind == "cmd" else "", text)
        with self.cond:
            self.console_seq += 1
            self.console.append({"seq": self.console_seq, "t": time.time(), "kind": kind, "text": text})
            self.state_seq += 1   # console_seq is in the dashboard's state: the live streams send it now
            self.cond.notify_all()

    def console_since(self, after):
        """The console lines newer than sequence number `after`."""
        with self.cond:
            return [line for line in self.console if line["seq"] > after]

    def _log_changes(self, old, new):
        """Turn state changes reported by the bridge into console lines."""
        def changed(key):
            return bool(old.get(key)) != bool(new.get(key))
        if changed("estop"):
            self.log("err" if new.get("estop") else "info", "E-stop active" if new.get("estop") else "E-stop released")
        if new.get("file") != old.get("file") and new.get("file"):
            self.log("info", "Program loaded: %s" % new["file"])
        if changed("job"):
            if new.get("job"):
                self.log("info", "Job started: %s" % (new.get("file") or "program"))
                if app.TUNING:
                    self._tuning_later(app.TUNING.job_started, new.get("file"))
            else:
                took = ""
                if self.job_started_mono is not None:
                    secs = int(time.monotonic() - self.job_started_mono)
                    took = " after %d:%02d:%02d" % (secs // 3600, secs // 60 % 60, secs % 60)
                self.log("info", "Job ended at line %s of %s%s"
                         % (new.get("line", "?"), new.get("line_count", "?"), took))
                if app.TUNING:
                    self._tuning_later(self._tuning_job_ended,
                                       int(old.get("line") or 0), int(old.get("line_count") or 0))
        if changed("paused"):
            self.log("warn" if new.get("paused") else "info", "Paused" if new.get("paused") else "Resumed")
        # Only in the log: useful when reconstructing what happened.
        if new.get("tool") != old.get("tool") or new.get("tool_diameter") != old.get("tool_diameter"):
            log_machine.info("tool changed: T%s -> T%s %s (diameter from TNG: %s)", old.get("tool"), new.get("tool"),
                             new.get("tool_name") or "", new.get("tool_diameter") or "unknown")
        if new.get("units") != old.get("units") or new.get("coordsys") != old.get("coordsys"):
            log_machine.info("units %s, coordinate system %s", new.get("units"), new.get("coordsys") or "-")
        if changed("idle"):
            log_machine.debug("machine %s", "idle" if new.get("idle") else "busy")

    def _run_hook(self, hook, *args):
        """Call something that reacts to a state update (Telegram, the console lines, a feature's hook). Whatever it
        raises is logged, at most once a minute per hook, and never stops the update: a frozen state would make the
        bridge offline for the dashboard, and the E-stop is refused then."""
        try:
            hook(*args)
        except Exception:
            name, now = getattr(hook, "__qualname__", repr(hook)), time.monotonic()
            last = self._hook_failed.get(name)
            if last is None or now - last >= 60:
                self._hook_failed[name] = now
                log_bridge.exception("state hook %s failed (logged once a minute while it keeps failing)", name)

    def _tuning_later(self, fn, *args):
        """Run a feeds-log update on a worker thread (in order): at a job's end it writes tuning.json, and the hub's
        lock, which every dashboard and the bridge's posts wait for, must not wait for the disk."""
        if self._tuning_q is None:
            self._tuning_q = queue.Queue()
            threading.Thread(target=self._tuning_work, name="tuning-log", daemon=True).start()
        self._tuning_q.put((fn, args))

    def _tuning_work(self):
        while True:
            fn, args = self._tuning_q.get()
            try:
                fn(*args)
            except Exception:
                log_bridge.exception("feeds log update failed")

    def _tuning_job_ended(self, line, line_count):
        name = app.TUNING.job_ended(line, line_count) if app.TUNING else None
        if name is not None:
            self.log("ok", "%s has adjusted feeds: mark in the Feeds tab whether they worked" % name)

    def _mark_job(self, state):
        """Set state["job"]: is the machine running the loaded program, not just moving?

        TNG's _hw_run is on for every motion it executes: homing, jogging and MDI as well as
        a program. So a run only counts as a job once a program is loaded and its line number
        moves up by JOB_CONFIRM_LINES from the lowest it was during the run; from then on it
        stays a job until _hw_run goes off. The job start time is when _hw_run went on, kept
        here so a dashboard opened mid-job still shows the real elapsed time.
        """
        if not state.get("running"):
            self.run_since = self.run_since_mono = self.run_low_line = self.job_started = None
            self.job_started_mono = None
            state["job"] = False
            return
        line = int(state.get("line") or 0)
        if self.run_since is None:
            self.run_since, self.run_since_mono, self.run_low_line = time.time(), time.monotonic(), line
            self.run_late = not self.state
        self.run_low_line = min(self.run_low_line, line)
        if self.job_started is None and state.get("line_count") and state.get("file") \
                and line >= self.run_low_line + JOB_CONFIRM_LINES:
            self.job_started, self.job_started_mono = self.run_since, self.run_since_mono
            log_machine.info("job confirmed: line %d of %d, %.1f s after the run started",
                             line, state["line_count"], time.monotonic() - self.run_since_mono)
        state["job"] = self.job_started is not None
        state["job_late"] = state["job"] and self.run_late

    def push(self):
        """Show a change now on every open dashboard (bump state_seq and wake the live streams)."""
        with self.cond:
            self.state_seq += 1
            self.cond.notify_all()

    def wait_change(self, last_seq, timeout=1.0):
        """Block until state_seq differs from last_seq or the timeout passes (the live streams' wait)."""
        with self.cond:
            self.cond.wait_for(lambda: self.state_seq != last_seq, timeout=timeout)

    def get(self, key, default=None):
        """One value of the machine state, read under the lock."""
        with self.cond:
            return self.state.get(key, default)

    def set_state(self, state, source=""):
        """Take the bridge's new machine state: log the changes, run the hooks, wake the live streams."""
        with self.cond:
            was_running = bool(self.state.get("running"))
            self._mark_job(state)
            if state.get("running") != was_running and self.state:
                log_machine.debug("_hw_run %s at line %s of %s", "on" if state.get("running") else "off",
                                  state.get("line"), state.get("line_count"))
            now = time.monotonic()
            gap = float("inf") if self.last_state_mono is None else now - self.last_state_mono
            was_online = gap < BRIDGE_TIMEOUT
            if source and gap >= BRIDGE_TIMEOUT:
                if self.offline_since is not None:
                    log_bridge.info("connected from %s (protocol %s) after %.0f s offline",
                                    source, state.get("bridge_protocol"), now - self.offline_since)
                else:
                    log_bridge.info("connected from %s (protocol %s)", source, state.get("bridge_protocol"))
                self.offline_since = None
                self.log("ok", "TNG bridge connected")
            elif source and gap > BRIDGE_GAP_WARN:
                log_bridge.warning("no update from the bridge for %.1f s (TNG busy, or the Pi overloaded?)", gap)
            # Also after a reconnect: an E-stop or a job end that happened while the bridge was away is news
            # (a program that changed meanwhile is logged only if its file differs, as always)
            if self.state:
                self._run_hook(self._log_changes, self.state, state)
            if app.NOTIFY:  # also after a reconnect, so a job that ended meanwhile is noticed
                self._run_hook(app.NOTIFY.on_state, self.state, state)
            for hook in routes.STATE_HOOKS:   # history, maintenance... (observatory/routes.py)
                self._run_hook(hook, self.state, state)
            self.bridge_updates += 1
            self.last_state_mono = now
            # The live streams only need waking when what they send changed (the bridge posts 5 times a second,
            # mostly the same); they also look every second, which catches the bridge going offline
            if state != self.state or not was_online:
                self.state_seq += 1
            self.state = state
            self.last_update = time.time()
            self.cond.notify_all()

    def _online(self):
        """Has the bridge sent a state update within BRIDGE_TIMEOUT? (the caller holds self.cond)"""
        return self.last_state_mono is not None and time.monotonic() - self.last_state_mono < BRIDGE_TIMEOUT

    def set_program(self, name, text):
        """Remember the program TNG has loaded (name and G code) for the dashboard's viewer."""
        pid = hashlib.sha1((name + "\0" + text).encode("utf-8", "replace")).hexdigest()[:16]
        with self.cond:
            self.program = {"id": pid, "name": name, "text": text}
            self.state_seq += 1   # program_id is in the dashboard's state: the live streams send it now
            self.cond.notify_all()
        return pid

    def get_program(self):
        """The loaded program as {"id", "name", "text"}, read under the lock. set_program replaces the dict as a
        whole and never changes it, so the caller may keep it and must not change it."""
        with self.cond:
            return self.program

    def machine(self):
        """The machine state alone (a copy) with bridge_online, for requests that need a few of its fields.
        snapshot() also builds every feature's fields: it is for /api/state, the live streams, MQTT and the log."""
        with self.cond:
            s = dict(self.state)
            s["bridge_online"] = self._online()
            return s

    def snapshot(self):
        """The machine state plus the console position and bridge status, as the dashboard receives it."""
        with self.cond:
            s = dict(self.state)
            s["program_id"] = self.program["id"]
            s["program_name"] = self.program["name"]
            s["bridge_online"] = self._online()
            s["server_time"] = time.time()
            s["job_started"] = self.job_started
            seq = self.state_seq
        s["camera"], s["camera_problem"] = camera_state()
        s["camera_view"] = bool(SETTINGS["camera_view"])
        s["machine_name"] = SETTINGS["name"]
        s["settings_rev"] = SETTINGS_REV[0]
        s["tool_view"] = {"enabled": bool(SETTINGS["tool_shape"]), "cam": SETTINGS["tool_cam"]}
        s["log_debug"] = LOGS.debug_enabled()
        s["files_enabled"] = bool(CONFIG.files_dir)
        s["system"] = app.SYSTEM.latest if app.SYSTEM else None
        s["air"] = app.AIR.view() if app.AIR else None
        s["shop"] = app.SHOP.view() if app.SHOP else None
        s["console_seq"] = self.console_seq
        s["tuning_seq"] = app.TUNING.seq if app.TUNING else 0
        s["file_rel"] = files_rel(s.get("file"))
        s["update"] = app.UPDATER.summary() if app.UPDATER else None
        s["viewers"] = VIEWERS.view()
        s["os_updates"] = app.OS_PACKAGES.count() if app.OS_PACKAGES else None
        for key, fn in routes.STATE.items():   # what the features add (observatory/routes.py)
            try:
                s[key] = fn()
            except Exception:
                log_bridge.exception("state field %s failed", key)
        return seq, s


def watch_bridge():
    """Note in the console when the bridge stops sending (connecting is logged in set_state)."""
    online = [False]

    def check():
        with app.HUB.cond:
            now_online = app.HUB._online()
            if online[0] and not now_online:
                app.HUB.offline_since = app.HUB.last_state_mono
        if online[0] and not now_online:
            app.HUB.log("warn", "TNG bridge lost - no updates for %d s" % BRIDGE_TIMEOUT)
            if app.NOTIFY and app.HUB.get("job"):
                app.NOTIFY.event("bridge_lost")
        online[0] = now_online

    run_loop("watch-bridge", check, 1.0, log=log_bridge, first_wait=1.0)
