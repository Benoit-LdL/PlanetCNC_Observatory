"""The bridge inside PlanetCNC TNG (bridge/planetcnc_bridge.py): what it reads from TNG and how that
becomes the dashboard's state, and the hub that holds that state, the loaded program, the commands
waiting for TNG and the console. Changing what is read needs no bridge update: the bridge receives
BRIDGE_SPEC."""

import hashlib
import json
import logging
import threading
import time
from collections import deque

from observatory import app, routes
from observatory.app import CONFIG
from observatory.camera import camera_state
from observatory.logs import LOGS, log_bridge, log_machine
from observatory.settings import SETTINGS, files_rel
from observatory.util import to_float
from observatory.viewers import VIEWERS


BRIDGE_TIMEOUT = 3.0  # seconds without an update before the bridge is reported offline
COMMAND_TTL = 2.0      # a command the bridge hasn't picked up by then is dropped, never run late
COMMAND_WAIT = 10.0    # how long a browser request waits for TNG's answer
ESTOP_PROTOCOL = 3     # first bridge version that accepts the E-stop request
OPEN_PROTOCOL = 4      # first bridge version that can open a program in TNG
CONSOLE_LINES = 500      # console history kept in memory
JOB_CONFIRM_LINES = 2    # a run is a job (not homing or a jog) once the program line has gone up this much
BRIDGE_GAP_WARN = 1.5          # bridge updates normally come every 0.2 s

TNG_TOOL_DIAMETER_PARAMS = ("_current_tooldiameter", "_current_tool_diameter", "_current_tooldia", "_tool_diameter")
# Spindle load for the History page's charts (history.py). TNG has no documented one: the first is a
# parameter your own TNG expression can set (e.g. from the VFD over Modbus), the others are guesses.
TNG_SPINDLE_LOAD_PARAMS = ("_observatory_spindle_load", "_hw_spindle_load", "_spindle_load")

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
    # anywhere we could check, so a few likely spellings are tried; unknown ones read as nothing.
    ["tool_dia_%d" % i, "p", name] for i, name in enumerate(TNG_TOOL_DIAMETER_PARAMS)
] + [
    ["spindle_load_%d" % i, "p", name] for i, name in enumerate(TNG_SPINDLE_LOAD_PARAMS)
] + [
    ["coordsys", "p", "_coordsys_name"], ["units", "p", "_units"],
    # Fallbacks: with tool changes that TNG doesn't track (e.g. done by hand) _current_tool stays 0
    # while _selected_tool has the program's T word; _coordsys_name can be empty while _coordsys
    # has the number (1 = G54).
    ["tool_sel", "p", "_selected_tool"], ["coordsys_num", "p", "_coordsys"],
    ["run", "p", "_hw_run"], ["pause", "p", "_hw_pause"], ["estop", "p", "_hw_estop"], ["idle", "p", "_hw_idle"],
    ["file", "p", "_prog_file"], ["time_to_end", "p", "_progress_timetoend"],
] + [["lim_%s%s" % (a, d), "p", "_motorlimit_%s%s" % (a, d)] for a in "xyz" for d in "np"]

BRIDGE_SPEC = {
    "items": _ITEMS,
    "program_key": "file",                          # value holding the loaded program's path
}
BRIDGE_SPEC["id"] = hashlib.sha1(json.dumps(BRIDGE_SPEC, sort_keys=True).encode()).hexdigest()[:12]

# planetcnc functions anyone with dashboard access may call through /api/tng/call (reading only)
TNG_READ_PREFIXES = ("hw_", "is_", "get_", "gcode_is_", "cmd_get_", "cmd_is_")
TNG_READ_FUNCS = {"param_get", "cmd_list", "cmd_count", "msg_count", "msg_is_active", "starttime"}

def coordsys_name(n):
    """TNG's coordinate system number -> its G code: 1-6 = G54-G59, 7-9 = G59.1-G59.3."""
    n = int(n)
    if 1 <= n <= 6:
        return "G%d" % (53 + n)
    if 7 <= n <= 9:
        return "G59.%d" % (n - 6)
    return ""


def spindle_load(v):
    """The first load parameter that isn't 0 (an unknown one may read as 0 or nothing); 0 when they all
    read 0, None when none reads as a number."""
    vals = [to_float(v.get("spindle_load_%d" % i), None) for i in range(len(TNG_SPINDLE_LOAD_PARAMS))]
    vals = [x for x in vals if x is not None]
    return next((x for x in vals if x), 0.0 if vals else None)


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
        "tool_diameter": next((d for d in (to_float(v.get("tool_dia_%d" % i)) for i in range(len(TNG_TOOL_DIAMETER_PARAMS)))
                               if 0 < d < 1000), 0.0),
        "spindle_load": spindle_load(v),
        "coordsys": str(v.get("coordsys") or "") or coordsys_name(to_float(v.get("coordsys_num"))),
        "units": "in" if to_float(v.get("units")) == 20 else "mm",
        "running": bool(to_float(v.get("run"))),        # _hw_run: executing the NC program
        "paused": bool(to_float(v.get("pause"))),
        "estop": bool(to_float(v.get("estop"))),
        "idle": bool(to_float(v.get("idle"))),          # _hw_idle: on, connected, not moving
        "file": str(v.get("file") or ""),
        "time_to_end": to_float(v.get("time_to_end"), -1),
        "limits": {"min": lo, "max": hi} if all(h > l for l, h in zip(lo, hi)) else None,
    }


class Hub:
    """Holds the latest machine state and program, and wakes SSE listeners on change."""

    def __init__(self):
        self.cond = threading.Condition()
        self.state = {}
        self.state_seq = 0
        self.last_update = 0.0
        self.last_state_time = 0.0
        self.program = {"id": "", "name": "", "text": ""}
        self.commands = []   # (queued_at, command) waiting for the bridge
        self.results = {}    # command id -> {"ok": bool, "message": str}
        self.next_cmd_id = 1
        self.console = deque(maxlen=CONSOLE_LINES)
        self.console_seq = 0
        self.cmd_info = {}   # command id -> (queued_at, description), for the log
        self.bridge_updates = 0
        self.offline_since = None
        self.job_started = None      # time.time() when the running job started (None when no job runs)
        self.run_since = None        # time.time() when _hw_run last went on (a job, or homing, a jog, MDI...)
        self.run_low_line = None     # lowest program line seen since then
        self.run_late = False        # that run was already going when the server first heard from TNG

    # ----- machine commands: browser -> server -> bridge (in its /api/state reply) -----

    def queue_command(self, cmd, first=False):
        with self.cond:
            cmd = dict(cmd, id=self.next_cmd_id)
            self.next_cmd_id += 1
            self.commands.insert(0 if first else len(self.commands), (time.time(), cmd))
            desc = cmd.get("f") or cmd.get("name") or cmd.get("op")
            self.cmd_info[cmd["id"]] = (time.time(), desc)
            log_bridge.debug("command #%d queued: %s %s", cmd["id"], cmd.get("op"), desc)
            return cmd["id"]

    def take_commands(self):
        """Hand the fresh commands to the bridge; expire the stale ones."""
        with self.cond:
            now = time.time()
            fresh = []
            for queued_at, cmd in self.commands:
                if now - queued_at <= COMMAND_TTL:
                    fresh.append(cmd)
                else:
                    self.results[cmd["id"]] = {"ok": False, "message": "TNG did not pick up the command in time"}
                    log_bridge.warning("command #%d (%s) expired: the bridge did not pick it up within %.0f s",
                                       cmd["id"], cmd.get("op"), COMMAND_TTL)
            if fresh:
                log_bridge.debug("handing %d command(s) to the bridge: %s", len(fresh),
                                 ", ".join("#%d" % c["id"] for c in fresh))
            self.commands = []
            self.cond.notify_all()
            return fresh

    def add_results(self, results):
        with self.cond:
            for r in results:
                if isinstance(r, dict) and "id" in r:
                    self.results[r["id"]] = {"ok": bool(r.get("ok")), "message": str(r.get("message") or ""),
                                             "value": r.get("value")}
                    queued_at, desc = self.cmd_info.pop(r["id"], (None, "?"))
                    took = " in %d ms" % ((time.time() - queued_at) * 1000) if queued_at else ""
                    (log_bridge.debug if r.get("ok") else log_bridge.warning)(
                        "command #%s (%s) %s%s%s", r["id"], desc, "ok" if r.get("ok") else "FAILED", took,
                        (": " + str(r.get("message"))) if r.get("message") else "")
            self.cond.notify_all()

    def wait_result(self, cmd_id):
        end = time.time() + COMMAND_WAIT
        with self.cond:
            while cmd_id not in self.results:
                for queued_at, cmd in self.commands:
                    if cmd["id"] == cmd_id and time.time() - queued_at > COMMAND_TTL:
                        self.commands.remove((queued_at, cmd))
                        log_bridge.warning("command #%d dropped: the bridge is not responding", cmd_id)
                        return {"ok": False, "message": "TNG bridge is not responding - command dropped"}
                remaining = end - time.time()
                if remaining <= 0:
                    log_bridge.warning("command #%d: no answer from TNG within %.0f s", cmd_id, COMMAND_WAIT)
                    self.cmd_info.pop(cmd_id, None)
                    return {"ok": False, "message": "No answer from TNG"}
                self.cond.wait(min(remaining, 0.5))
            return self.results.pop(cmd_id)

    # ----- console: what happened, for the dashboard's Console tab -----

    def log(self, kind, text):
        """A line for the dashboard's Console tab (also written to the log). kind: info | ok | warn | err | cmd | tng"""
        level = logging.ERROR if kind == "err" else logging.WARNING if kind == "warn" else logging.INFO
        log_machine.log(level, "%s%s", "command: " if kind == "cmd" else "", text)
        with self.cond:
            self.console_seq += 1
            self.console.append({"seq": self.console_seq, "t": time.time(), "kind": kind, "text": text})
            self.cond.notify_all()

    def console_since(self, after):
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
                    app.TUNING.job_started(new.get("file"))
            else:
                took = ""
                if self.job_started:
                    secs = int(time.time() - self.job_started)
                    took = " after %d:%02d:%02d" % (secs // 3600, secs // 60 % 60, secs % 60)
                self.log("info", "Job ended at line %s of %s%s" % (new.get("line", "?"), new.get("line_count", "?"), took))
                name = app.TUNING.job_ended(int(old.get("line") or 0), int(old.get("line_count") or 0)) if app.TUNING else None
                if name is not None:
                    self.log("ok", "%s has adjusted feeds: mark in the Feeds tab whether they worked" % name)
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

    def _mark_job(self, state):
        """Set state["job"]: is the machine running the loaded program, not just moving?

        TNG's _hw_run is on for every motion it executes: homing, jogging and MDI as well as
        a program. So a run only counts as a job once a program is loaded and its line number
        moves up by JOB_CONFIRM_LINES from the lowest it was during the run; from then on it
        stays a job until _hw_run goes off. The job start time is when _hw_run went on, kept
        here so a dashboard opened mid-job still shows the real elapsed time.
        """
        if not state.get("running"):
            self.run_since = self.run_low_line = self.job_started = None
            state["job"] = False
            return
        line = int(state.get("line") or 0)
        if self.run_since is None:
            self.run_since, self.run_low_line = time.time(), line
            self.run_late = not self.state
        self.run_low_line = min(self.run_low_line, line)
        if self.job_started is None and state.get("line_count") and state.get("file") \
                and line >= self.run_low_line + JOB_CONFIRM_LINES:
            self.job_started = self.run_since
            log_machine.info("job confirmed: line %d of %d, %.1f s after the run started",
                             line, state["line_count"], time.time() - self.run_since)
        state["job"] = self.job_started is not None
        state["job_late"] = state["job"] and self.run_late

    def set_state(self, state, source=""):
        with self.cond:
            was_running = bool(self.state.get("running"))
            self._mark_job(state)
            if state.get("running") != was_running and self.state:
                log_machine.debug("_hw_run %s at line %s of %s", "on" if state.get("running") else "off",
                                  state.get("line"), state.get("line_count"))
            gap = time.time() - self.last_state_time
            if source and gap >= BRIDGE_TIMEOUT:
                if self.offline_since:
                    log_bridge.info("connected from %s (protocol %s) after %.0f s offline",
                                    source, state.get("bridge_protocol"), time.time() - self.offline_since)
                else:
                    log_bridge.info("connected from %s (protocol %s)", source, state.get("bridge_protocol"))
                self.offline_since = None
                self.log("ok", "TNG bridge connected")
            else:
                if source and gap > BRIDGE_GAP_WARN:
                    log_bridge.warning("no update from the bridge for %.1f s (TNG busy, or the Pi overloaded?)", gap)
                if self.state:
                    self._log_changes(self.state, state)
            if app.NOTIFY:  # also after a reconnect, so a job that ended meanwhile is noticed
                app.NOTIFY.on_state(self.state, state)
            for hook in routes.STATE_HOOKS:   # history, maintenance... (observatory/routes.py)
                try:
                    hook(self.state, state)
                except Exception:
                    log_bridge.exception("state hook %s failed", getattr(hook, "__qualname__", hook))
            self.bridge_updates += 1
            self.last_state_time = time.time()
            self.state = state
            self.state_seq += 1
            self.last_update = time.time()
            self.cond.notify_all()

    def set_program(self, name, text):
        pid = hashlib.sha1((name + "\0" + text).encode("utf-8", "replace")).hexdigest()[:16]
        with self.cond:
            self.program = {"id": pid, "name": name, "text": text}
            self.last_update = time.time()
            self.cond.notify_all()
        return pid

    def snapshot(self):
        with self.cond:
            s = dict(self.state)
            s["program_id"] = self.program["id"]
            s["program_name"] = self.program["name"]
            s["bridge_online"] = (time.time() - self.last_update) < BRIDGE_TIMEOUT
            s["server_time"] = time.time()
            s["job_started"] = self.job_started
            seq = self.state_seq
        s["camera"], s["camera_problem"] = camera_state()
        s["camera_view"] = bool(SETTINGS["camera_view"])
        s["machine_name"] = SETTINGS["name"]
        s["tool_view"] = {"enabled": bool(SETTINGS["tool_shape"]), "cam": SETTINGS["tool_cam"]}
        s["log_debug"] = LOGS.debug_enabled()
        s["files_enabled"] = bool(CONFIG.files_dir)
        s["system"] = app.SYSTEM.latest if app.SYSTEM else None
        s["air"] = app.AIR.view() if app.AIR else None
        s["shop"] = app.SHOP.view() if app.SHOP else None
        s["console_seq"] = app.HUB.console_seq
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
    online = False
    while True:
        time.sleep(1.0)
        with app.HUB.cond:
            now_online = app.HUB.last_state_time > 0 and time.time() - app.HUB.last_state_time < BRIDGE_TIMEOUT
        if online and not now_online:
            with app.HUB.cond:
                app.HUB.offline_since = app.HUB.last_state_time
            app.HUB.log("warn", "TNG bridge lost - no updates for %d s" % BRIDGE_TIMEOUT)
            if app.NOTIFY and app.HUB.state.get("job"):
                app.NOTIFY.event("bridge_lost")
        online = now_online
