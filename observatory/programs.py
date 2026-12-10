"""Programs the server writes for TNG and has TNG load: the Rotate and Surfacing pages' (/api/tng/send, in
SENT_DIR) and the trace outline's (outline.py), and loading any G-code file of this machine in TNG. Also the file-name
rules that the Files tab's uploads and folders and these programs share.

Loading only, never starting: the bridge refuses a load while the machine runs, and no route here runs a program."""

import os
import re
import time

from observatory import app
from observatory.app import DATA_DIR
from observatory.bridge import OPEN_PROTOCOL
from observatory.settings import norm_path


GCODE_EXTS = (".nc", ".ngc", ".gcode", ".gc", ".tap", ".cnc", ".txt")  # as the Files tab and the bridge
SENT_DIR = os.path.join(DATA_DIR, "sent")    # programs loaded in TNG without being saved (/api/tng/send)
MAX_SEND_BYTES = 20 * 2**20
MAX_FILE_NAME = 100       # a file or folder name made in the Files tab: at most this long...
NAME_REFUSED = '<>:"|?*\0'   # ...and without these (Windows' rules, so a folder can be zipped and copied there)
LOAD_WAIT = 4.0           # s: how long TNG gets to show a program it was asked to open


def valid_name(name):
    """Is `name` fine for a file or folder made in the Files tab (upload, new folder, rename)? Not empty, not hidden
    (a dot first: nor "." or ".."), at most MAX_FILE_NAME characters, no slash and none of NAME_REFUSED."""
    return bool(name) and len(name) <= MAX_FILE_NAME and not name.startswith(".") and not any(
        c in name for c in "/\\" + NAME_REFUSED)


def safe_name(name, default, limit=None):
    """`name` made into a file name that is safe on every system: what NAME_REFUSED and control characters were
    become _, no dot first, cut at `limit` characters; `default` if nothing is left."""
    return re.sub(r'[<>:"|?*\x00-\x1f]', "_", name).lstrip(".")[:limit] or default


def write_program(folder, name, text):
    """Write `text` as `name` in `folder` (made if needed), where it is the only program kept: whatever else
    the folder holds is removed. Written under a temporary name and moved, so a failure never leaves half a
    program. Returns the full path; raises OSError when it can't be written."""
    full = os.path.join(folder, name)
    os.makedirs(folder, exist_ok=True)
    for old in os.listdir(folder):      # keep only the program just written
        if old != name:
            try:
                os.remove(os.path.join(folder, old))
            except OSError:
                pass
    tmp = full + ".part"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, full)
    return full


def open_in_tng(h, full):
    """Ask TNG to load `full` (a G-code file on this machine); the result for the page. `h` is the request's
    handler: who asked is logged."""
    state = app.HUB.machine()
    if not full.lower().endswith(GCODE_EXTS):
        result = {"ok": False, "message": "not a G-code file"}
    elif not state["bridge_online"]:
        result = {"ok": False, "message": "TNG bridge is offline"}
    elif (state.get("bridge_protocol") or 1) < OPEN_PROTOCOL:
        result = {"ok": False, "message": "the bridge running in TNG is too old to load programs - "
                                          "install the update, or restart TNG"}
    elif state.get("running"):
        result = {"ok": False, "message": "the machine is running - load it when it has stopped"}
    else:
        result = app.HUB.wait_result(app.HUB.queue_command({"op": "open", "path": full}))
        app.HUB.log("info" if result["ok"] else "err", "Load in TNG: %s - %s (%s)" % (
            os.path.basename(full), result.get("message") or ("done" if result["ok"] else "failed"), h.who()))
        if result["ok"]:
            result["loaded"] = wait_loaded(full)
            if not result["loaded"]:
                result["message"] = "Asked TNG to open it, but TNG doesn't show it as loaded yet"
    return result


def wait_loaded(full, timeout=LOAD_WAIT):
    """True once TNG reports `full` as its loaded program (TNG may open it a moment later)."""
    end = time.time() + timeout
    while True:
        if norm_path(app.HUB.machine().get("file")) == norm_path(full):
            return True
        if time.time() >= end:
            return False
        time.sleep(0.25)
