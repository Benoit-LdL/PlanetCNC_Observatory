"""Small helpers used all over the server: reading a system file, JSON data files (read, write atomically),
durations and HTML for messages, numbers from the bridge, the address on the local network."""

import json
import math
import os
import socket
import tempfile
import threading
import time

# What the Files tab and the bridge treat as a G-code program (the bridge has its own copy: it runs in TNG's process)
GCODE_EXTS = (".nc", ".ngc", ".gcode", ".gc", ".tap", ".cnc", ".txt")


def to_float(v, default=0.0):
    """A value from the bridge or a request as a number, or `default` (also for NaN and infinity: they would
    break int() and are not valid JSON)."""
    try:
        v = float(v)
    except (TypeError, ValueError, OverflowError):
        return default
    return v if math.isfinite(v) else default


def finite_float(v, default=None):
    """`v` as a finite number, or `default` (None unless said: a missing value is not 0)."""
    return to_float(v, default)


def read_text(path, default=""):
    """A small text file (/proc, /sys...), stripped, or `default` when it can't be read."""
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def set_aside_corrupt(path, error, outcome):
    """A data file that cannot be read: rename it to <name>.corrupt-<date and time>, so that the next save
    doesn't overwrite it, and say so in the log and the dashboard's console. `outcome` tells what happens
    now ("starting an empty feeds log"). Returns the new path, or None when it could not be renamed."""
    from observatory import app
    from observatory.logs import LOG   # here: logs.py imports this module
    new = "%s.corrupt-%s" % (path, time.strftime("%Y%m%d-%H%M%S"))
    name = os.path.basename(path)
    try:
        os.replace(path, new)
        text = "%s cannot be read (%s): kept as %s, %s" % (name, error, os.path.basename(new), outcome)
    except OSError as e:
        new = None
        text = "%s cannot be read (%s) and cannot be renamed aside (%s): %s" % (name, error, e, outcome)
    if app.HUB:
        app.HUB.log("err", text)   # the console, and the log at ERROR
    else:
        LOG.error(text)
    return new


def remove_file(path):
    """Delete a file, quietly when it is already gone or can't be deleted."""
    try:
        os.remove(path)
    except OSError:
        pass


def write_text(path, text, mode=0o644, sync=True):
    """Write `text` to `path` atomically: a crash leaves the old file or the new one, never half of one. Each
    write has its own temporary file in the same folder (so two writers of one path can't mix their bytes),
    flushed and, with `sync`, fsynced before it replaces the file. Raises OSError (the temporary file is gone)."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=os.path.basename(path) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            if sync:
                os.fsync(f.fileno())
        os.chmod(tmp, mode)   # mkstemp makes the file private (0600)
        os.replace(tmp, path)
    except BaseException:
        remove_file(tmp)
        raise


def write_json(path, obj, mode=0o644, sync=True, **dump_args):
    """`obj` as JSON in `path`, atomically (write_text). dump_args go to json.dumps: indent, sort_keys, separators.
    The text is made first (the C encoder, about 5 times faster than json.dump's), so a value that can't be
    encoded raises before anything is written."""
    write_text(path, json.dumps(obj, **dump_args), mode, sync)


def read_json(path, default=None, log=None):
    """The JSON in `path`; `default` when the file is not there, and also (with a warning in `log`, if given)
    when it can't be read or isn't JSON. For files that are only looked at: see load_json for the stores."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as e:
        if log:
            log.warning("cannot read %s: %s", path, e)
        return default


def load_json(path, outcome, parse=None):
    """The JSON of a store's data file (`parse` applied to it, when given: whatever it raises as ValueError,
    TypeError or AttributeError means the file isn't what it should be), or None when there is none yet. A file
    that can't be read or isn't valid is set aside (set_aside_corrupt, `outcome` says what happens now), so the
    next save can't overwrite it; None then too, and the file is no longer at `path` unless it couldn't be renamed."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if parse is None else parse(data)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, AttributeError) as e:
        set_aside_corrupt(path, e, outcome)
        return None


def expect_dict(data):
    """For load_json(parse=...): the JSON must be an object."""
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data


def single_slash(p):
    """TNG writes paths as //home/...: on Linux that is /home/..."""
    if p.startswith("//") and os.sep == "/":
        return "/" + p.lstrip("/")
    return p


def plain_path(p):
    """A file path made comparable without asking the file system (TNG writes //home/...): settings.norm_path
    also resolves links, which is slow and not for the state hooks."""
    return os.path.normcase(os.path.normpath(single_slash(p)))


class SingleFlight:
    """One run of a slow job at a time (apt-get update, a GitHub check): a caller that finds one running waits
    for it to end and takes its answer instead of starting another."""

    def __init__(self):
        self.lock = threading.Lock()

    def call(self, run, answer):
        """run() unless another call is running: then wait for it and return answer()."""
        if not self.lock.acquire(blocking=False):
            with self.lock:
                pass
            return answer()
        try:
            return run()
        finally:
            self.lock.release()

    def running(self):
        """Is a call running now?"""
        return self.lock.locked()


def html_escape(text):
    """Text made safe for a Telegram message in HTML."""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def job_name(path):
    """A program's file name without its folder (TNG's paths can use either slash)."""
    return os.path.basename(str(path or "").replace("\\", "/")) or "program"


def job_finished(line, total):
    """Whether a job that ended at program line `line` of `total` ran to the end.

    The last lines of a program don't move the machine (M5, M30, "%", an empty line), so the
    line TNG reports when the job ends stays on the last move, 3 lines short in practice.
    """
    return bool(total) and line >= total - 3


# Time accounting from the bridge's state updates (History and Maintenance): the time since the previous update
# belongs to the previous state, and a longer gap (bridge lost, server stopped) is not counted.
MAX_GAP = 5.0   # s


def spindle_turning(state):
    """Is the spindle turning in this state? (not during an e-stop, whatever speed was last reported)"""
    return (to_float(state.get("spindle"), 0.0) or 0.0) > 0 and not state.get("estop")


def fmt_duration(sec):
    """Seconds as m:ss, or h:mm:ss from an hour."""
    sec = int(sec)
    if sec >= 3600:
        return "%d:%02d:%02d" % (sec // 3600, sec // 60 % 60, sec % 60)
    return "%d:%02d" % (sec // 60, sec % 60)


def lan_address():
    """This machine's address on the local network, i.e. what other computers should open."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # UDP connect sends nothing; it just picks the outgoing interface
            return s.getsockname()[0]
    except OSError:
        return "localhost"
