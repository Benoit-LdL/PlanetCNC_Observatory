"""What the dashboard asks of TNG, the one program that runs the machine: the E-stop, and loading a program.

    POST /api/estop                                  switch TNG's E-stop on
    POST /api/tng/open {"path": "<in the Files folder>"}     load that program in TNG
    POST /api/tng/send {"name", "text", "surfacing"} load a program in TNG without saving it in the Files folder

Loading only: a program is never started from here, and the bridge refuses while the machine runs. The writing and the
loading are in programs.py, the Surface more rules in surfacing.py. The commands go to TNG through the hub and the
bridge (bridge.py)."""

import os

from observatory import app, routes
from observatory.bridge import ESTOP_PROTOCOL
from observatory.logs import log_files
from observatory.programs import GCODE_EXTS, MAX_SEND_BYTES, SENT_DIR, open_in_tng, safe_name, write_program
from observatory.settings import files_path
from observatory.surfacing import check_send, more_refusal, remember_loaded, work_z_offset


def _estop(h):
    """Switch TNG's E-stop on. The bridge only ever engages it; releasing happens at the machine."""
    who = h.who()
    state = app.HUB.machine()
    if not state["bridge_online"]:
        result = {"ok": False, "message": "TNG bridge is offline - the dashboard cannot reach the machine"}
    elif (state.get("bridge_protocol") or 1) < ESTOP_PROTOCOL:
        result = {"ok": False, "message": "the bridge running in TNG is too old for the E-stop - "
                                          "install the update, or restart TNG"}
    else:
        app.HUB.log("err", "E-STOP pressed on the dashboard (%s)" % who)
        result = app.HUB.wait_result(app.HUB.queue_command({"op": "estop"}, first=True))
    app.HUB.log("ok" if result["ok"] else "err",
                "E-stop: %s" % (result.get("message") or ("done" if result["ok"] else "failed")))
    h.send_json(200 if result["ok"] else 409, result)


def _open(h):
    """POST /api/tng/open {"path": "<inside the Files folder>"}: load that program in TNG.

    Loading only: the program is never started, and the bridge refuses while the machine runs.
    """
    data = h.json_body()
    if data is None:
        return
    rel = str(data.get("path") or "")
    full = files_path(rel) if rel else None
    if not full or not os.path.isfile(full):
        h.send_json(409, {"ok": False, "message": "file not found in the Files folder"})
        return
    result = open_in_tng(h, full)
    h.send_json(200 if result["ok"] else 409, result)


def _send(h):
    """POST /api/tng/send {"name": "surface.nc", "text": "<G-code>"}: load a program in TNG without
    saving it in the Files folder.

    The text goes to a working file in SENT_DIR (only the latest one is kept), which TNG opens.
    Loading only, as /api/tng/open.
    """
    data = h.json_body(2 * MAX_SEND_BYTES)   # the limit below is for the text; JSON escapes some of it
    if data is None:
        return
    text = str(data.get("text") or "")
    name = os.path.basename(str(data.get("name") or "").replace("\\", "/")).strip()
    surf = data.get("surfacing")
    # From the /surfacing page: what the program was made from, kept for Surface more
    if surf is not None:
        try:
            final_top, top = check_send(surf)
        except ValueError as e:
            h.send_json(400, {"ok": False, "message": str(e)})
            return
    if not text.strip():
        h.send_json(400, {"ok": False, "message": "empty program"})
        return
    if len(text) > MAX_SEND_BYTES:
        h.send_json(413, {"ok": False, "message": "program larger than %d MB" % (MAX_SEND_BYTES // 2**20)})
        return
    name = safe_name(name, "program.nc")
    if not name.lower().endswith(GCODE_EXTS):
        name += ".nc"
    state = app.HUB.machine()
    if state.get("running"):
        # Never touch the file of a program that may be running
        h.send_json(409, {"ok": False, "message": "the machine is running - send it when it has stopped"})
        return
    z_offset = work_z_offset(state)
    more = surf is not None and surf.get("more")
    last = app.SURF_LAST.get() if more else None
    if more:
        why = more_refusal(last, z_offset, final_top)
        if why:
            log_files.warning("Surface more refused: %s", why)
            h.send_json(409, {"ok": False, "message": why})
            return
    try:
        full = write_program(SENT_DIR, name, text)   # the only program kept there
    except OSError as e:
        h.send_json(500, {"ok": False, "message": "could not write the program: %s" % e})
        return
    result = open_in_tng(h, full)
    if result["ok"] and surf is not None:
        remember_loaded(result, name, surf, final_top, top, z_offset, state, last)
    h.send_json(200 if result["ok"] else 409, result)


def setup():
    """Register this feature's routes (observatory/routes.py). Called by server.py."""
    routes.post("/api/estop", _estop, slow_ok=True)
    routes.post("/api/tng/open", _open, slow_ok=True)
    routes.post("/api/tng/send", _send, slow_ok=True)
