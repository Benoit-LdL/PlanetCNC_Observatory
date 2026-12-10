"""Demo mode (server.py --demo, and dev/run.py): a simulated machine running a generated program, or one
loaded from the dashboard, answering the commands the bridge would. It is a bridge of its own: every 0.2 s it
posts what the bridge would read from TNG (the keys of BRIDGE_SPEC) to the server's /api/state over HTTP, and the
server's reply (commands, program id) is handled as the bridge does, so the same code runs as with TNG."""

import http.client
import json
import math
import os
import threading
import time

from observatory import app, routes
from observatory.app import CONFIG
from observatory.bridge import BRIDGE_SPEC, OPEN_PROTOCOL
from observatory.logs import log_machine, run_loop


def demo_program():
    lines = ["(PlanetCNC Observatory - demo program)", "G21 G90 G17", "G54", "T1 M6", "S12000 M3",
             "G0 Z5", "G0 X0 Y0"]
    # Facing / pocket raster in two depth passes
    for depth in (-1.0, -2.0):
        lines.append("G0 X10 Y10")
        lines.append("G1 Z%.3f F300" % depth)
        y = 10.0
        forward = True
        while y <= 60.0:
            lines.append("G1 X%.3f Y%.3f F1500" % (90.0 if forward else 10.0, y))
            y += 4.0
            if y <= 60.0:
                lines.append("G1 Y%.3f" % y)
            forward = not forward
        lines.append("G0 Z5")
    # Circular boss contour with arcs
    lines += ["G0 X70 Y80", "G1 Z-3 F300", "G2 X70 Y80 I-20 J0 F1200", "G0 Z5"]
    # Spiral of small holes
    for i in range(12):
        a = i * math.pi / 6
        x, y = 50 + 25 * math.cos(a), 80 + 25 * math.sin(a) * 0.4
        lines += ["G0 X%.3f Y%.3f" % (x, y), "G1 Z-4 F200", "G0 Z5"]
    # Rounded rectangle outline (G3 corners)
    lines += ["G0 X5 Y0", "G1 Z-2 F300", "G1 X95 F1500", "G3 X100 Y5 I0 J5", "G1 Y105",
              "G3 X95 Y110 I-5 J0", "G1 X5", "G3 X0 Y105 I0 J-5", "G1 Y5", "G3 X5 Y0 I5 J0",
              "G0 Z25", "M5", "G0 X0 Y0", "M30"]
    return "\n".join(lines) + "\n"


def demo_moves(text):
    """Very small interpreter for the demo program -> list of (line_no, x, y, z, rapid)."""
    pos = [0.0, 0.0, 25.0]
    pts = []
    motion = 0
    for n, raw in enumerate(text.splitlines(), start=1):
        code = raw.split("(")[0].upper()
        words = {}
        tok = ""
        for ch in code + " ":
            if ch.isalpha():
                if tok:
                    words.setdefault(tok[0], []).append(float(tok[1:]))
                tok = ch
            elif ch in "0123456789.-+" and tok:
                tok += ch
        if tok and len(tok) > 1:
            words.setdefault(tok[0], []).append(float(tok[1:]))
        for g in words.get("G", []):
            if g in (0, 1, 2, 3):
                motion = int(g)
        if not any(k in words for k in "XYZ"):
            continue
        tgt = [words.get(a, [p])[0] for a, p in zip("XYZ", pos)]
        if motion in (2, 3):
            cx, cy = pos[0] + words.get("I", [0])[0], pos[1] + words.get("J", [0])[0]
            a0 = math.atan2(pos[1] - cy, pos[0] - cx)
            a1 = math.atan2(tgt[1] - cy, tgt[0] - cx)
            r = math.hypot(pos[0] - cx, pos[1] - cy)
            sweep = a1 - a0
            if motion == 2:
                sweep = sweep if sweep < 0 else sweep - 2 * math.pi
            else:
                sweep = sweep if sweep > 0 else sweep + 2 * math.pi
            steps = max(8, int(abs(sweep) * r / 1.0))
            for i in range(1, steps + 1):
                a = a0 + sweep * i / steps
                pts.append((n, cx + r * math.cos(a), cy + r * math.sin(a),
                            pos[2] + (tgt[2] - pos[2]) * i / steps, False))
        else:
            pts.append((n, tgt[0], tgt[1], tgt[2], motion == 0))
        pos = tgt
    return pts


DEMO_ESTOP = threading.Event()   # the dashboard's E-stop in demo mode
# The demo machine's program, as TNG's: its own demo part, or one loaded from the dashboard (Files, Surfacing).
# hold: stopped, waiting idle with it (after a program was loaded, or when dev mode stops the job) until started
# (dev mode: /api/dev/machine, the dev page /dev); demo: back to its own part, in a loop.
DEMO = {"path": "C:/CNC/demo_part.nc", "text": "", "hold": False, "own": True}
DEMO_START = threading.Event()
DEMO_ESTOP_HOLD = 8.0            # seconds before the simulated operator releases it "at the machine"
DEMO_INTERVAL = 0.2              # seconds between updates: the bridge's INTERVAL
DEMO_LINK = {"address": None, "conn": None, "spec_id": None, "program_id": None, "results": []}


def demo_connect(host, port):
    """Where the demo posts its updates: this server. (The address of a bridge on this machine.)"""
    DEMO_LINK["address"] = ("127.0.0.1" if host in ("", "0.0.0.0", "::") else host, port)


def demo_post(path, payload):
    """POST JSON to this server as the bridge does (its token) and return the reply, None when it fails."""
    for attempt in (1, 2):
        try:
            if DEMO_LINK["conn"] is None:
                DEMO_LINK["conn"] = http.client.HTTPConnection(*DEMO_LINK["address"], timeout=5)
            DEMO_LINK["conn"].request("POST", path, json.dumps(payload).encode("utf-8"), {
                "Content-Type": "application/json", "X-Bridge-Token": CONFIG.token or ""})
            resp = DEMO_LINK["conn"].getresponse()
            body = resp.read()
            if resp.status != 200:
                raise OSError("HTTP %d: %s" % (resp.status, body[:200]))
            return json.loads(body)
        except (OSError, http.client.HTTPException, ValueError) as e:
            DEMO_LINK["conn"] = None      # the next try opens a new connection (also: the server isn't up yet)
            if attempt == 2:
                log_machine.debug("demo: the update to the server failed: %s", e)
    return None


def demo_send(values):
    """One update, as the bridge sends it; then what the server asks for: the spec, the commands, the program."""
    reply = demo_post("/api/state", {"protocol": OPEN_PROTOCOL, "spec_id": DEMO_LINK["spec_id"], "values": values,
                                     "results": DEMO_LINK["results"], "log": []})
    if reply is None:
        return
    DEMO_LINK["results"] = _demo_answer(reply.get("commands") or [])
    # The spec is the server's (BRIDGE_SPEC): the demo knows it already, a different id only means a first update
    DEMO_LINK["spec_id"] = BRIDGE_SPEC["id"]
    if reply.get("program_id") != DEMO_LINK["program_id"]:   # the server (re)started or has another program
        sent = demo_post("/api/program", {"name": DEMO["path"], "text": DEMO["text"]})
        if sent:
            DEMO_LINK["program_id"] = sent.get("program_id")


def _demo_answer(commands):
    results = []
    for c in commands:
        if c.get("op") == "estop":
            DEMO_ESTOP.set()
            results.append({"id": c["id"], "ok": True, "message": "E-stop engaged (demo)"})
        elif c.get("op") == "open":
            # As TNG: the program is loaded and the machine waits with it, until it is started
            try:
                with open(c.get("path") or "", encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError as e:
                results.append({"id": c["id"], "ok": False, "message": "demo: cannot read it: %s" % e})
                continue
            DEMO.update(path=c["path"], text=text, hold=True, own=False)
            DEMO_LINK["program_id"] = None     # sent to the server with this update's reply
            results.append({"id": c["id"], "ok": True, "message": "loaded (demo)"})
        else:
            results.append({"id": c["id"], "ok": True, "message": "demo: %s accepted" % c.get("op")})
    return results


def demo_estop(pos, line_no, line_count):
    """Hold the demo machine in E-stop for a while, as if someone then released it at the machine."""
    end = time.monotonic() + DEMO_ESTOP_HOLD
    while time.monotonic() < end:
        demo_report(pos, line_no, line_count, estop=True)
        time.sleep(DEMO_INTERVAL)
    DEMO_ESTOP.clear()


# The demo machine's travel, in machine coordinates (work = machine - DEMO_OFFSET)
DEMO_LIMITS = {"min": [0.0, 0.0, -110.0], "max": [800.0, 600.0, 0.0]}
DEMO_OFFSET = [120.0, 80.0, -40.0]   # machine - work; dev mode can move the Z zero (/api/dev/machine, action zero)
DEMO_RUNNING = False


def demo_machine(pos):
    return [pos[k] + DEMO_OFFSET[k] for k in range(3)] + [0.0] * 6


def demo_own():
    """Back to the demo's own part, run in a loop."""
    text = demo_program()
    DEMO.update(path="C:/CNC/demo_part.nc", text=text, own=True)
    DEMO_LINK["program_id"] = None   # sent to the server with the next update's reply


def demo_values(pos, line, line_count, running=False, estop=False, feed=0.0, spindle=0.0):
    """What the bridge would read from TNG for the simulated machine: raw values keyed as BRIDGE_SPEC."""
    values = {
        "work": pos + [0.0] * 6, "machine": demo_machine(pos),
        "linenum": line - CONFIG.line_offset, "prog_line": line - CONFIG.line_offset, "line_count": line_count,
        "speed": feed, "spindle": spindle, "tool": 1, "units": 21, "coordsys": "G54",
        "run": int(running), "pause": 0, "estop": int(estop), "idle": int(not running and not estop),
        "file": DEMO["path"],
    }
    for k, a in enumerate("xyz"):
        values["lim_%sn" % a], values["lim_%sp" % a] = DEMO_LIMITS["min"][k], DEMO_LIMITS["max"][k]
    return values


def demo_report(pos, line, line_count, **kw):
    """The simulated machine's update to the server."""
    demo_send(demo_values(pos, line, line_count, **kw))


def demo_idle(pos, line, line_count):
    demo_report(pos, line, line_count)


def run_demo(idle=False, host="127.0.0.1", port=8080):
    """The demo machine: its own part in a loop, a few seconds idle between runs. A program loaded from the
    dashboard is shown and waited with, as TNG does, until started (dev mode: the dev page /dev); it runs
    once, then waits again. idle: start waiting instead of cutting (dev/run.py --idle)."""
    global DEMO_RUNNING
    DEMO_RUNNING = True
    demo_connect(host, port)
    demo_own()
    DEMO["hold"] = idle
    # An error in the simulation is logged and the machine starts over at its home position
    run_loop("demo", _demo_machine, 1.0, log=log_machine)


def _demo_machine():
    pos, line = [0.0, 0.0, 25.0], 0
    while True:
        text = DEMO["text"]
        while DEMO["hold"] and not DEMO_START.is_set():     # waiting to be started
            if DEMO["text"] is not text:                     # another program loaded: at its start
                text, line = DEMO["text"], 0
            if DEMO_ESTOP.is_set():
                demo_estop(pos, line, len(text.splitlines()))
            demo_idle(pos, line, len(text.splitlines()))
            time.sleep(DEMO_INTERVAL)
        DEMO_START.clear()
        DEMO["hold"] = False
        text = DEMO["text"]
        moves = demo_moves(text)
        line_count = len(text.splitlines())
        if DEMO["own"]:
            pos = [0.0, 0.0, 25.0]
        line = 0
        for line_no, x, y, z, rapid in moves:
            if DEMO_ESTOP.is_set():
                demo_estop(pos, line_no, line_count)
                break
            if DEMO["hold"] or DEMO["text"] is not text:   # stopped, or another program (dev page)
                break
            feed = 5000.0 if rapid else 1500.0
            dist = math.dist(pos, (x, y, z))
            steps = max(1, int(dist / (feed / 60.0) / DEMO_INTERVAL))
            p, target = pos, [x, y, z]
            for i in range(1, steps + 1):
                if DEMO_ESTOP.is_set() or DEMO["hold"] or DEMO["text"] is not text:
                    target = p  # stopped mid-move: the next round sees why
                    break
                p = [pos[k] + ((x, y, z)[k] - pos[k]) * i / steps for k in range(3)]
                demo_report(p, line_no, line_count, running=True, feed=feed, spindle=12000.0)
                time.sleep(DEMO_INTERVAL)
            pos, line = target, line_no
        else:
            line = line_count
            if DEMO_ESTOP.is_set():  # pressed during the last move
                demo_estop(pos, line_count, line_count)
        if not DEMO["own"]:
            DEMO["hold"] = True      # a loaded program runs once, then waits to be started again
            continue
        for _ in range(int(3 / DEMO_INTERVAL)):   # the demo part: idle a few seconds between runs
            if DEMO["hold"] or DEMO["text"] is not text:
                break
            if DEMO_ESTOP.is_set():
                demo_estop(pos, line_count, line_count)
                break
            demo_idle(pos, line_count, line_count)
            time.sleep(DEMO_INTERVAL)


def _api_dev_page(h):
    """Dev mode's page for the simulated machine (dev/machine.html): stop, start, move the Z zero."""
    try:
        with open(os.path.join(app.APP_DIR, "dev", "machine.html"), "rb") as f:
            h._send(200, f.read(), "text/html; charset=utf-8")
    except OSError:
        h._send(404, "dev/machine.html not found", "text/plain")


def _api_dev_machine(h):
    """Dev mode only: what the operator would do at the machine. {"action": "stop" | "start" | "demo" |
    "zero", "z": mm}: stop the job and wait; start the loaded program; back to the demo part in a loop;
    move the Z zero by z mm (as if Z were set again: to try Surface more's check)."""
    if not DEMO_RUNNING:
        h._json(404, {"ok": False, "message": "not found"})
        return
    data = h.json_body()
    if data is None:
        return
    try:
        action, z = str(data.get("action") or ""), float(data.get("z") or 0)
    except (ValueError, TypeError):
        h._json(400, {"ok": False, "message": "expected {action, z}"})
        return
    if action == "stop":
        DEMO["hold"] = True
        msg = "job stopped, the machine waits"
    elif action == "start":
        DEMO_START.set()
        DEMO["hold"] = False
        msg = "started: %s" % os.path.basename(DEMO["path"])
    elif action == "demo":
        demo_own()
        DEMO["hold"] = False
        DEMO_START.set()
        msg = "back to the demo part, in a loop"
    elif action == "zero" and math.isfinite(z) and z:
        DEMO_OFFSET[2] += z      # machine - work: the same machine height now reads z mm lower in work Z
        msg = "Z zero moved by %+.3f mm" % z
    else:
        h._json(400, {"ok": False, "message": "unknown action"})
        return
    app.HUB.log("info", "Dev machine: %s" % msg)
    h._json(200, {"ok": True, "message": msg, "file": DEMO["path"], "hold": DEMO["hold"], "zOffset": -DEMO_OFFSET[2]})


def setup():
    """Dev mode only (server.py): the page and the endpoint that drive the simulated machine."""
    routes.GET["/dev"] = _api_dev_page
    routes.POST["/api/dev/machine"] = _api_dev_machine
