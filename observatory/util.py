"""Small helpers used all over the server: reading a system file, durations and HTML for messages,
numbers from the bridge, the address on the local network."""

import math
import os
import socket
import time


def to_float(v, default=0.0):
    """A value from the bridge or a request as a number, or `default` (also for NaN and infinity: they would
    break int() and are not valid JSON)."""
    try:
        v = float(v)
    except (TypeError, ValueError, OverflowError):
        return default
    return v if math.isfinite(v) else default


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
    return "%d:%02d:%02d" % (sec // 3600, sec // 60 % 60, sec % 60) if sec >= 3600 else "%d:%02d" % (sec // 60, sec % 60)


def lan_address():
    """This machine's address on the local network, i.e. what other computers should open."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # UDP connect sends nothing; it just picks the outgoing interface
            return s.getsockname()[0]
    except OSError:
        return "localhost"
