"""PlanetCNC Observatory - bridge.

Runs INSIDE PlanetCNC TNG's Python interpreter (it needs the `planetcnc` module)
and connects TNG to server.py.

The bridge is deliberately generic, so new dashboard features don't need a new
bridge:
  - The server sends a "spec": which TNG parameters / functions to read. The
    bridge reads them and sends the raw values with every update (5x/s).
  - The server can ask the bridge to call a planetcnc function, but only
    reading functions are allowed.
  - The dashboard's E-stop button: the bridge switches TNG's E-stop ON. It
    never releases it, so restarting the machine always happens at the machine.
  - Loading a program: the bridge opens a G-code file in TNG, only while the
    machine isn't running, and never starts it.
  Otherwise the bridge never moves, starts, homes or changes the machine.

When this file changes on disk (e.g. after update.sh), the bridge reloads
itself within a few seconds - no TNG restart needed.

What the bridge does and every problem it meets is sent to the server with the
next update and ends up in the server's log (logs/server.log, marked [TNG]).
Lines from while the server was unreachable are kept and sent once it is back.

TNG needs Python enabled first: Settings -> Python Library must point to the
Python shared library (on the Mekanika Pi it is /usr/local/lib/libpython3.11.so.1.0;
find yours with `ls /usr/local/lib/libpython3* /usr/lib/*/libpython3*`); press "Check", then restart TNG.
It's started by TNG through Expr_WebMonitor.txt + bridge_autostart.py, or by hand
with File -> Run Python Script. It prints "connected" / the reason it can't
connect in TNG's output window.

Settings of this installation (another server address, a token) go in
observatory_bridge.json next to this file, never in this file: update.sh replaces this
file on every update but leaves the settings file alone. It is read at start and again
when it changes, e.g.
    {"server_url": "http://192.168.1.20:8080", "token": "the same as server.py --token"}

Only the Python standard library is used.
"""

import http.client
import json
import os
import runpy
import sys
import time
import traceback
import urllib.error
import urllib.parse
from collections import deque

import planetcnc

# ---------------- configuration ----------------
# The defaults; observatory_bridge.json (see above) overrides SERVER_URL and TOKEN.
SERVER_URL = "http://127.0.0.1:8080"  # where server.py runs; use the Pi's IP if TNG runs on another PC
TOKEN = ""                            # must match server.py --token (empty = none)
INTERVAL = 0.2                        # seconds between state updates (5 Hz)
MAX_PROGRAM_BYTES = 50 * 1024 * 1024  # don't upload programs bigger than this
SETTINGS_FILE = "observatory_bridge.json"   # next to this file; keys server_url, token
# ------------------------------------------------

PROTOCOL = 4          # 3: the E-stop request; 4: opening a program
SLOW_LOOP = 1.0       # an update round taking longer than this (s) is logged
PROGRAM_RETRY = 5.0   # seconds to wait after a failed program upload before trying it again
LOG_KEEP = 300        # log lines kept while the server can't be reached

# Intervals in this file (the update rhythm, retries, "s without connection") use time.monotonic(): the Pi
# has no clock of its own and its time steps when the network time arrives. time.time() is only for the
# time stamps of log lines.

LOG_LINES = deque(maxlen=LOG_KEEP)   # sent to the server with the next update
log_dropped = [0]


def log(level, msg, show=False):
    """Log for the server (level debug | info | warn | error). Warnings, errors and `show`
    lines also appear in TNG's output window."""
    if len(LOG_LINES) == LOG_LINES.maxlen:
        log_dropped[0] += 1
    LOG_LINES.append({"t": time.time(), "level": level, "msg": msg})
    if show or level in ("warn", "error"):
        planetcnc.print("PlanetCNC web bridge: " + msg)


def take_log():
    """The collected log lines for the next update (put back with put_back_log if sending fails)."""
    lines = list(LOG_LINES)
    if log_dropped[0]:
        lines.insert(0, {"t": time.time(), "level": "warn",
                         "msg": "%d log lines lost while the server was unreachable" % log_dropped[0]})
    LOG_LINES.clear()
    log_dropped[0] = 0
    return lines


def put_back_log(lines):
    for line in reversed(lines):
        if len(LOG_LINES) < LOG_LINES.maxlen:
            LOG_LINES.appendleft(line)


# ---------------- settings of this installation ----------------

DEFAULT_SETTINGS = (SERVER_URL, TOKEN)


def settings_path():
    here = globals().get("__file__")
    return os.path.join(os.path.dirname(os.path.abspath(here)), SETTINGS_FILE) if here else None


def settings_stamp(path):
    """Changes whenever the settings file is created, edited or removed."""
    try:
        st = os.stat(path)
        return (st.st_mtime, st.st_size)
    except OSError:
        return None


def load_settings(path):
    """Set SERVER_URL and TOKEN from the settings file; without the file they are the defaults above.
    A file that can't be used is reported and the settings stay as they were."""
    global SERVER_URL, TOKEN
    url, token = DEFAULT_SETTINGS
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object like {\"server_url\": \"http://...\", \"token\": \"...\"}")
        url = str(data.get("server_url") or url).strip().rstrip("/")
        token = str(data.get("token") if data.get("token") is not None else token)
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("server_url must look like http://192.168.1.20:8080, not %r" % url)
        parts.port  # raises ValueError for a bad port
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        log("error", "can't use %s, keeping the current settings: %s" % (path, e))
        return False
    changed = (url, token) != (SERVER_URL, TOKEN)
    SERVER_URL, TOKEN = url, token
    return changed

# planetcnc functions the server may call: reading only.
READ_PREFIXES = ("hw_", "is_", "get_", "gcode_is_", "cmd_get_", "cmd_is_")
READ_FUNCS = {"param_get", "cmd_list", "cmd_count", "msg_count", "msg_is_active", "starttime"}


def readable(fn_name):
    return fn_name in READ_FUNCS or fn_name.startswith(READ_PREFIXES)


def jsonable(v):
    """`v` as something json can carry: lists and dicts recursively, anything else odd as a string."""
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, (list, tuple)):
        return [jsonable(x) for x in v]
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    return str(v)


def tng(fn_name, *args):
    """Call planetcnc.<fn_name>(*args); AttributeError when this TNG version doesn't have it."""
    fn = getattr(planetcnc, fn_name, None)
    if fn is None:
        raise AttributeError("TNG has no function planetcnc.%s" % fn_name)
    return fn(*args)


NETWORK_ERRORS = (urllib.error.URLError, OSError, http.client.HTTPException)
CONNECTION = {"url": None, "conn": None}   # the one keep-alive connection to the server


def close_connection():
    conn, CONNECTION["conn"] = CONNECTION["conn"], None
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass


def post(path, payload, timeout=2.0):
    """POST JSON to the server and return its JSON reply. All posts share one keep-alive connection (the
    server speaks HTTP/1.1): a new one for every update, 5 a second, would cost a TCP handshake and a server
    thread each time. Any error closes it, and the next post opens a new one."""
    parts = urllib.parse.urlsplit(SERVER_URL)
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json", "X-Bridge-Token": TOKEN}
    for attempt in (1, 2):
        reused = CONNECTION["conn"] is not None and CONNECTION["url"] == SERVER_URL
        if not reused:
            close_connection()
            cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
            CONNECTION["conn"], CONNECTION["url"] = cls(parts.hostname, parts.port, timeout=timeout), SERVER_URL
        conn = CONNECTION["conn"]
        conn.timeout = timeout                 # applies when the connection is opened by the request below
        if conn.sock is not None:
            conn.sock.settimeout(timeout)
        try:
            conn.request("POST", parts.path.rstrip("/") + path, body, headers)
            resp = conn.getresponse()
            data = resp.read()
            if not 200 <= resp.status < 300:   # as urlopen: HTTPError carries the status for describe_error
                raise urllib.error.HTTPError(SERVER_URL + path, resp.status, resp.reason, resp.msg, None)
            return json.loads(data or b"{}")
        except BaseException as e:
            close_connection()
            # The server may have closed a connection that sat idle: try once more on a new one.
            if reused and attempt == 1 and isinstance(e, (http.client.RemoteDisconnected, ConnectionError)):
                continue
            raise


# ---------------- reading: what the spec asks for ----------------

def read_item(kind, name):
    """kind p = parameter, f = function without arguments, c = command id (None if TNG lacks it)."""
    try:
        if kind == "p":
            return jsonable(planetcnc.param_get(name))
        if kind == "f":
            return jsonable(tng(name)) if readable(name) else None
        if kind == "c":
            i = planetcnc.cmd_get_id(name)
            return i if isinstance(i, int) and i >= 0 else None
    except Exception:
        pass
    return None


def satisfied(value, mode):
    """Is `value` one the server's derive_state would use (so a fallback for it needn't be read)?
    The tests are those of derive_state (observatory/bridge.py)."""
    if mode == "list":
        return isinstance(value, list) and bool(value)
    if mode == "text":
        return bool(value)
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return False
    if number - number != 0:   # NaN or infinity: derive_state counts those as 0
        return False
    return 0 < number < 1000 if mode == "dia" else number != 0


READ_STATE = {"spec": None, "round": 0, "last": {}}   # the rounds of this spec, and the values read last


def read_values(spec):
    """Read the items of the server's spec: {key: value}. What the spec calls a fallback is not read while the
    value it stands in for is usable (sent as null), and what it gives a period is read only every that many
    rounds (the last value is sent in between); a spec without these reads everything every time."""
    fallbacks = spec.get("fallbacks") or {}
    periods = spec.get("periods") or {}
    state = READ_STATE
    if state["spec"] != spec.get("id"):
        state["spec"], state["round"], state["last"] = spec.get("id"), 0, {}
    rnd, last = state["round"], state["last"]
    state["round"] = rnd + 1
    values = {}
    for key, kind, name in spec.get("items", []):
        try:
            period = periods.get(key)
            if period and last.get(key) is not None and rnd % period:
                values[key] = last[key]
                continue
            if any(satisfied(values.get(primary), mode) for primary, mode in fallbacks.get(key, ())):
                values[key] = None
                continue
        except Exception:
            pass   # a spec this bridge doesn't understand: read the item as always
        values[key] = last[key] = read_item(kind, name)
    return values


# ---------------- requests from the server ----------------

def estop_active():
    try:
        return bool(float(planetcnc.param_get("_hw_estop") or 0))
    except (TypeError, ValueError):
        return False


def engage_estop():
    """Switch TNG's E-stop on (the dashboard's E-stop button).

    Only ever switches it ON: when TNG already reports E-stop, nothing is called, so a
    second press can never release it. Releasing happens at the machine.
    """
    if estop_active():
        return True, "E-stop was already active", None
    fn = getattr(planetcnc, "estop", None)
    if fn is None:
        return False, "this TNG has no planetcnc.estop()", None
    fn()
    log("warn", "E-STOP engaged from the web dashboard", show=True)
    return True, "E-stop engaged", None


# Opening a program. TNG's Python function for it isn't documented anywhere we could check,
# so the likely names are tried in order; when none exists, the answer lists what TNG has.
OPEN_FUNCS = ("open_file", "file_open", "program_open", "prog_open", "gcode_open", "load_file")
GCODE_EXTS = (".nc", ".ngc", ".gcode", ".gc", ".tap", ".cnc", ".txt")


def machine_running():
    try:
        return bool(float(planetcnc.param_get("_hw_run") or 0))
    except (TypeError, ValueError):
        return False


def open_program(path):
    """Load a G-code file in TNG, as File -> Open does. Only when nothing runs: it never
    starts the program or moves the machine."""
    path = str(path or "")
    if not path.lower().endswith(GCODE_EXTS):
        return False, "not a G-code file: %s" % os.path.basename(path), None
    if not os.path.isfile(path):
        return False, "file not found: %s" % path, None
    if machine_running():
        return False, "the machine is running - load it when it has stopped", None
    for name in OPEN_FUNCS:
        fn = getattr(planetcnc, name, None)
        if callable(fn):
            fn(path)
            log("info", "opened %s from the web dashboard (planetcnc.%s)" % (path, name), show=True)
            return True, "Loaded in TNG", None
    have = sorted(n for n in dir(planetcnc)
                  if not n.startswith("_") and any(w in n.lower() for w in ("open", "load", "file", "prog")))
    log("warn", "no function to open a file; planetcnc has: %s" % (", ".join(have) or "nothing similar"), show=True)
    return False, "this TNG has no function to open a file (looked for %s; it has: %s)" % (
        ", ".join(OPEN_FUNCS), ", ".join(have) or "nothing similar"), None


def run_command(cmd):
    """Answer one request from the server. Returns (ok, message, value).

    Only three kinds of request are accepted, whatever the server asks:
      - "call": a reading planetcnc function;
      - "estop": switch E-stop on (never off);
      - "open": load a G-code file in TNG while nothing runs (never starts it).
    The bridge never moves, starts, homes or otherwise changes the machine.
    """
    op = cmd.get("op")
    if op == "estop":
        return engage_estop()
    if op == "open":
        return open_program(cmd.get("path"))
    if op != "call":
        return False, "the bridge only reads, engages E-stop and opens programs: '%s' is not allowed" % op, None
    fn_name = str(cmd.get("f", ""))
    if not readable(fn_name):
        return False, "the bridge only reads: planetcnc.%s is not allowed" % fn_name, None
    return True, "", jsonable(tng(fn_name, *(cmd.get("args") or [])))


# ---------------- program sync ----------------

def file_signature(path):
    try:
        st = os.stat(path)
        return (path, st.st_mtime, st.st_size)
    except OSError:
        return (path, None, None)


def read_program_file(path):
    if path and os.path.isfile(path):
        size = os.path.getsize(path)
        if size > MAX_PROGRAM_BYTES:
            log("warn", "loaded program %s is %.1f MB, over the %d MB limit: it is not sent to the server" % (
                path, size / 2**20, MAX_PROGRAM_BYTES // 2**20))
            return ""
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    return ""


# ---------------- main loop ----------------

def describe_error(e):
    if isinstance(e, urllib.error.HTTPError) and e.code == 403:
        return ("server rejected the bridge - TOKEN must match server.py --token "
                "(without a token, server and TNG must be on the same machine)")
    if isinstance(e, urllib.error.HTTPError) and e.code == 401:
        return "server asked for a password - the bridge must not go through --viewer-password auth"
    if isinstance(e, NETWORK_ERRORS):
        reason = getattr(e, "reason", e)
        return "cannot reach %s (%s) - is server.py running there and SERVER_URL right?" % (SERVER_URL, reason)
    return "error %s: %s" % (type(e).__name__, e)


def source_changed(path, mtime):
    """True if this file was replaced by a version that compiles (a broken one is ignored)."""
    try:
        if os.path.getmtime(path) == mtime:
            return False
        with open(path, "r", encoding="utf-8") as f:
            compile(f.read(), path, "exec")
        return True
    except SyntaxError as e:
        log("error", "new version has an error, keeping the running one: %s" % e)
        return None
    except OSError:
        return False


def main():
    settings_file = settings_path()
    settings_seen = settings_stamp(settings_file) if settings_file else None
    if settings_seen:
        load_settings(settings_file)
    planetcnc.print("PlanetCNC web bridge -> " + SERVER_URL)
    me = globals().get("__file__")
    log("info", "started: protocol %d, Python %s, %s, file from %s, server %s%s" % (
        PROTOCOL, sys.version.split()[0], globals().get("__name__"),
        time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(me))) if me and os.path.isfile(me) else "?",
        SERVER_URL, " (from %s)" % SETTINGS_FILE if settings_seen else ""))
    crash = globals().get("BRIDGE_CRASH")  # set by bridge_autostart.py when the previous run crashed
    if crash:
        log("error", "restarted after a crash:\n" + crash)
    my_mtime = os.path.getmtime(me) if me and os.path.isfile(me) else None
    spec = {}          # what to read; sent by the server on the first update
    sent_sig = None
    server_pid = None
    program_retry = 0.0     # after a failed program upload, not before this time
    program_problem = None  # what the last failed upload said (logged once)
    backoff = INTERVAL
    last_error = None  # only print when the situation changes, not on every retry
    results = []       # answers to commands, sent with the next update
    last_ok = time.monotonic()
    offline_since = None
    while True:
        started = time.monotonic()
        timing = {}
        lines = []
        try:
            values = read_values(spec)
            timing["read TNG"] = time.monotonic() - started
            path = str(values.get(spec.get("program_key")) or "")
            sync_program = bool(spec)   # the first round has no spec yet, so nothing was read

            t0 = time.monotonic()
            lines = take_log()
            reply = post("/api/state", {"protocol": PROTOCOL, "spec_id": spec.get("id"),
                                        "values": values, "results": results, "log": lines})
            lines = []
            timing["send update"] = time.monotonic() - t0
            results = []
            if reply.get("spec"):
                spec = reply["spec"]
                log("info", "received reading spec %s (%d items)" % (spec.get("id"), len(spec.get("items", []))))
            for cmd in reply.get("commands") or []:
                t0 = time.monotonic()
                try:
                    ok, msg, value = run_command(cmd)
                except Exception as e:
                    ok, msg, value = False, "%s: %s" % (type(e).__name__, e), None
                    log("error", "command #%s %s crashed:\n%s" % (cmd.get("id"), cmd.get("op"), traceback.format_exc()))
                took = time.monotonic() - t0
                timing["command #%s" % cmd.get("id")] = took
                if cmd.get("op") != "call" or not ok:
                    log("info" if ok else "warn", "command #%s %s %s %s in %.2f s - %s" % (
                        cmd.get("id"), cmd.get("op"), cmd.get("name") or cmd.get("f") or "",
                        "ok" if ok else "FAILED", took, msg), show=True)
                else:
                    log("debug", "command #%s call %s ok in %.2f s" % (cmd.get("id"), cmd.get("f"), took))
                results.append({"id": cmd.get("id"), "ok": ok, "message": msg, "value": value})
            if reply.get("program_id") != server_pid:
                sent_sig = None  # server restarted / lost the program: resend it
            if last_error != "":
                log("info", "connected to %s%s" % (SERVER_URL, " after %.0f s without connection" % (
                    time.monotonic() - offline_since) if offline_since else ""), show=True)
                last_error = ""
                offline_since = None
            gap = time.monotonic() - last_ok
            if gap > 2.0:
                log("warn", "%.1f s since the previous update reached the server" % gap)
            last_ok = time.monotonic()
            backoff = 0.02 if results else INTERVAL  # report command results right away
            wake = started + backoff  # a steady rate: the next round starts INTERVAL after this one did

            # Keep the server's copy of the loaded program up to date. This comes after the update and the
            # commands, so a slow upload never holds those back, and an upload that fails is retried a little
            # later without stopping the updates. (A server that restarted is noticed through its program_id.)
            if sync_program and time.monotonic() >= program_retry:
                sig = file_signature(path)
                if sig != sent_sig or not server_pid:
                    t0 = time.monotonic()
                    try:
                        if path and not os.path.isfile(path):
                            log("warn", "loaded program %s not found on disk" % path)
                        text = read_program_file(path)
                        server_pid = post("/api/program", {"name": path, "text": text}, timeout=30.0).get("program_id")
                    except Exception as e:
                        program_retry = time.monotonic() + PROGRAM_RETRY
                        problem = "could not send the loaded program to the server: " + describe_error(e)
                        if problem != program_problem:   # once, not on every retry
                            log("warn", problem + " (retrying)")
                            program_problem = problem
                    else:
                        sent_sig, program_problem = sig, None
                        timing["send program"] = time.monotonic() - t0
                        log("info", "sent program %s (%.0f KB) in %.1f s" % (path or "(none)", len(text) / 1024,
                                                                              time.monotonic() - t0))
        except Exception as e:
            put_back_log(lines)  # not delivered: try again with the next update
            # Keep trying, slowly. Report the reason once so problems are visible in TNG.
            msg = describe_error(e)
            if msg != last_error:
                unexpected = not isinstance(e, NETWORK_ERRORS)
                log("error" if unexpected else "warn", msg + " (retrying)" + (
                    "\n" + traceback.format_exc() if unexpected else ""))
                last_error = msg
                offline_since = offline_since or time.monotonic()
            # sent_sig stays: a failed round doesn't mean the server lost the program (a restart shows in its program_id)
            backoff = min(backoff * 2, 5.0)
            wake = time.monotonic() + backoff  # after a failure wait the full time

        took = time.monotonic() - started
        if took > SLOW_LOOP and not last_error:
            log("warn", "slow update round: %.1f s (%s)" % (took, ", ".join(
                "%s %.2f s" % (k, v) for k, v in timing.items())))

        if my_mtime is not None:
            changed = source_changed(me, my_mtime)
            if changed:
                planetcnc.print("PlanetCNC web bridge: new version found, reloading")
                close_connection()
                return "reload"  # the new version logs its start
            if changed is None:
                my_mtime = os.path.getmtime(me)  # don't report the same broken file again
        if settings_file and settings_stamp(settings_file) != settings_seen:
            settings_seen = settings_stamp(settings_file)
            if load_settings(settings_file):
                log("info", "settings changed: server %s%s" % (SERVER_URL, ", with a token" if TOKEN else ""), show=True)
                spec, sent_sig, server_pid, program_retry = {}, None, None, 0.0  # perhaps another server: start over
                last_error, wake = None, time.monotonic()
        time.sleep(max(0.0, wake - time.monotonic()))


_outcome = main()
RELOAD = _outcome == "reload"  # bridge_autostart.py runs the new version when it sees this
if RELOAD and __name__ != "__planetcnc_bridge__":
    # Started some other way (File -> Run Python Script): run the new version in place.
    runpy.run_path(__file__, run_name="__planetcnc_bridge_reloaded__")
