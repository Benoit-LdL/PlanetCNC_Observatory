"""Demo mode (server.py --demo, and dev/run.py): a simulated machine running a generated program, or one
loaded from the dashboard, answering the commands the bridge would."""

import math
import random
import threading
import time

from observatory import app
from observatory.bridge import OPEN_PROTOCOL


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


def demo_commands():
    """Answer the server's requests (reads, E-stop) in demo mode."""
    while True:
        time.sleep(0.2)
        results = []
        for c in app.HUB.take_commands():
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
                app.HUB.set_program(c["path"], text)
                results.append({"id": c["id"], "ok": True, "message": "loaded (demo)"})
            else:
                results.append({"id": c["id"], "ok": True, "message": "demo: %s accepted" % c.get("op")})
        app.HUB.add_results(results)


def demo_estop(pos, line_no, line_count):
    """Hold the demo machine in E-stop for a while, as if someone then released it at the machine."""
    end = time.time() + DEMO_ESTOP_HOLD
    while time.time() < end:
        app.HUB.set_state({"work": pos + [0.0] * 6, "machine": demo_machine(pos),
                       "line": line_no, "line_count": line_count, "feed": 0.0, "spindle": 0.0, "tool": 1,
                       "units": "mm", "coordsys": "G54", "running": False, "paused": False, "estop": True,
                       "idle": False, "limits": DEMO_LIMITS, "file": DEMO["path"], "bridge_protocol": OPEN_PROTOCOL})
        time.sleep(0.1)
    DEMO_ESTOP.clear()


# The demo machine's travel, in machine coordinates (work = machine - DEMO_OFFSET)
DEMO_LIMITS = {"min": [0.0, 0.0, -110.0], "max": [800.0, 600.0, 0.0]}
DEMO_OFFSET = [120.0, 80.0, -40.0]   # machine - work; dev mode can move the Z zero (/api/dev/rezero)
DEMO_RUNNING = False


def demo_load(rapid, z):
    """A plausible spindle load in % (as TNG's _observatory_spindle_load would give, history.py): a few % running
    free above the work, more the deeper it cuts, with some noise."""
    if rapid or z >= 0:
        return round(6.0 + random.uniform(0, 3), 1)
    return round(min(95.0, 22.0 + 9.0 * -z + 6.0 * math.sin(time.time() / 3.0) + random.uniform(-4, 4)), 1)


def demo_machine(pos):
    return [pos[k] + DEMO_OFFSET[k] for k in range(3)] + [0.0] * 6


def demo_own():
    """Back to the demo's own part, run in a loop."""
    text = demo_program()
    DEMO.update(path="C:/CNC/demo_part.nc", text=text, own=True)
    app.HUB.set_program(DEMO["path"], text)


def demo_idle(pos, line, line_count):
    app.HUB.set_state({"work": pos + [0.0] * 6, "machine": demo_machine(pos),
                   "line": line, "line_count": line_count, "feed": 0.0,
                   "spindle": 0.0, "tool": 1, "units": "mm", "coordsys": "G54",
                   "running": False, "paused": False, "estop": False, "idle": True,
                   "limits": DEMO_LIMITS, "file": DEMO["path"], "bridge_protocol": OPEN_PROTOCOL})


def run_demo(idle=False):
    """The demo machine: its own part in a loop, a few seconds idle between runs. A program loaded from the
    dashboard is shown and waited with, as TNG does, until started (dev mode: the dev page /dev); it runs
    once, then waits again. idle: start waiting instead of cutting (dev/run.py --idle)."""
    global DEMO_RUNNING
    DEMO_RUNNING = True
    demo_own()
    DEMO["hold"] = idle
    pos, line = [0.0, 0.0, 25.0], 0
    while True:
        text = DEMO["text"]
        while DEMO["hold"] and not DEMO_START.is_set():     # waiting to be started
            if DEMO["text"] is not text:                     # another program loaded: at its start
                text, line = DEMO["text"], 0
            if DEMO_ESTOP.is_set():
                demo_estop(pos, line, len(text.splitlines()))
            demo_idle(pos, line, len(text.splitlines()))
            time.sleep(0.1)
        DEMO_START.clear()
        DEMO["hold"] = False
        text = DEMO["text"]
        moves = demo_moves(text)
        line_count = len(text.splitlines())
        if DEMO["own"]:
            pos = [0.0, 0.0, 25.0]
        start = time.time()
        line = 0
        for line_no, x, y, z, rapid in moves:
            if DEMO_ESTOP.is_set():
                demo_estop(pos, line_no, line_count)
                break
            if DEMO["hold"] or DEMO["text"] is not text:   # stopped, or another program (dev page)
                break
            feed = 5000.0 if rapid else 1500.0
            dist = math.dist(pos, (x, y, z))
            steps = max(1, int(dist / (feed / 60.0) / 0.1))
            p, target = pos, [x, y, z]
            for i in range(1, steps + 1):
                if DEMO_ESTOP.is_set() or DEMO["hold"] or DEMO["text"] is not text:
                    target = p  # stopped mid-move: the next round sees why
                    break
                p = [pos[k] + ((x, y, z)[k] - pos[k]) * i / steps for k in range(3)]
                app.HUB.set_state({
                    "work": p + [0.0] * 6,
                    "machine": demo_machine(p),
                    "line": line_no, "line_count": line_count,
                    "feed": feed, "spindle": 12000.0, "spindle_load": demo_load(rapid, p[2]), "tool": 1, "units": "mm",
                    "coordsys": "G54", "running": True, "paused": False, "limits": DEMO_LIMITS,
                    "estop": False, "idle": False, "file": DEMO["path"],
                    "elapsed": time.time() - start, "time_to_end": None, "bridge_protocol": OPEN_PROTOCOL,
                })
                time.sleep(0.1)
            pos, line = target, line_no
        else:
            line = line_count
            if DEMO_ESTOP.is_set():  # pressed during the last move
                demo_estop(pos, line_count, line_count)
        if not DEMO["own"]:
            DEMO["hold"] = True      # a loaded program runs once, then waits to be started again
            continue
        for _ in range(30):          # the demo part: idle a few seconds between runs
            if DEMO["hold"] or DEMO["text"] is not text:
                break
            if DEMO_ESTOP.is_set():
                demo_estop(pos, line_count, line_count)
                break
            demo_idle(pos, line_count, line_count)
            time.sleep(0.1)
