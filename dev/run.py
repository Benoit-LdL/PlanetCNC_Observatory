"""Run the app in dev mode: the whole dashboard without TNG or a machine, to try the interface.

    python dev/run.py              start (Ctrl+C stops everything)
    python dev/run.py --reset      start from fresh dev settings (deletes dev/data first)
    python dev/run.py --port 8190  another port (the fakes take the next two)
    python dev/run.py --idle       the machine waits instead of cutting its demo part
    python dev/run.py --data DIR   keep what it saves in DIR instead of dev/data (a second dev mode, tests)
    python dev/run.py --no-camera  no test-picture camera (also when ffmpeg is missing)
    python dev/run.py --two-cameras   a second test-picture camera, to try switching between cameras

What runs:
  - server.py --demo: a simulated machine running a job in a loop (the E-stop works too), on port 8090 (--port),
    with a page for what you'd do at the machine (http://localhost:8090/dev): start a program loaded from
    the dashboard, stop the job, set the Z zero again;
  - a fake Home Assistant (dev/fake_ha.py, port 8091) with a SEN55 air-quality sensor and a few shop devices,
    and a page to change them: air readings, a device unavailable, Home Assistant offline;
  - a fake Telegram (dev/fake_telegram.py, port 8092): the bot's messages in a chat page, where you can type
    /status, /devices... and press its buttons;
  - a test-picture camera when ffmpeg is installed (ffmpeg's own test pattern), for the camera panel, the
    Telegram photos and the timelapse; with --two-cameras a second one with another pattern.

Everything it saves (settings, presets, the feeds log, timelapses, logs, the Files folder) goes in dev/data,
never in the real files next to server.py. The dashboard can't update the app folder (it is your working copy)
or reboot or shut down this computer. MQTT stays off: set it up in Settings if you have a broker to try.
Python standard library only.
"""
import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request

DEV = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(DEV)
DATA = os.path.join(DEV, "data")
MARK = ".dev-running"   # in the data folder while dev mode runs on it: {"port"}
sys.path.insert(0, DEV)
from fake_ha import TOKEN as HA_TOKEN   # noqa: E402  (the fakes are next to this file)
from fake_telegram import CHAT_ID       # noqa: E402


# The dev settings, written at the first start (and after --reset); what you change in Settings is kept
def first_settings(ha_port):
    return {
        "name": "Dev machine",
        "ha_url": "http://127.0.0.1:%d" % ha_port, "ha_token": HA_TOKEN, "air_prefix": "sensor.smart_sen55",
        "shop_devices": [{"entity": "fan.air_filter", "name": "Air filter", "icon": "air"},
                         {"entity": "switch.dust_extractor_plug", "name": "Dust extraction", "icon": "vacuum"},
                         {"entity": "light.shop_ceiling", "name": "Shop ceiling", "icon": "light"},
                         {"entity": "switch.compressor", "name": "Compressor", "icon": "plug"}],
        "telegram_token": "123456:dev-fake-telegram-bot", "telegram_chat": str(CHAT_ID),
        "timelapse_interval": 2,
    }


SAMPLE = """(A sample program in dev/data/files: a square pocket, 2 passes)
G21 G90 G17
T1 M6
S12000 M3
G0 Z5
G0 X0 Y0
G1 Z-1 F300
G1 X40 F1200
G1 Y40
G1 X0
G1 Y0
G1 Z-2 F300
G1 X40 F1200
G1 Y40
G1 X0
G1 Y0
G0 Z25
M5
M30
"""


def port_in_use(port):
    """True when something already listens on this port (a connect is the test that works the same on every
    system: a second bind can succeed on Windows because the servers set SO_REUSEADDR)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def wait_for(url, proc, seconds=20):
    """True when the server answers; False when it didn't in time or its process ended (a port it could not
    bind: whatever else answers on that port is not it)."""
    end = time.time() + seconds
    while time.time() < end and proc.poll() is None:
        try:
            urllib.request.urlopen(url, timeout=1).read()
            return True
        except OSError:
            time.sleep(0.3)
    return False


def running_on(data):
    """The port of a dev mode already running with this data folder, or None."""
    try:
        with open(os.path.join(data, MARK), encoding="utf-8") as f:
            port = int(json.load(f)["port"])
        urllib.request.urlopen("http://127.0.0.1:%d/api/state" % port, timeout=2).read()
        return port
    except (OSError, ValueError, KeyError, TypeError):
        return None


def main():
    ap = argparse.ArgumentParser(description="Run the app in dev mode (no TNG, no machine)")
    ap.add_argument("--port", type=int, default=8090, help="the dashboard's port (the fakes use the next two)")
    ap.add_argument("--reset", action="store_true", help="delete dev/data first: fresh dev settings")
    ap.add_argument("--no-camera", action="store_true", help="no test-picture camera")
    ap.add_argument("--two-cameras", action="store_true", help="a second test-picture camera (another pattern)")
    ap.add_argument("--idle", action="store_true", help="the machine waits instead of cutting its demo part")
    ap.add_argument("--data", default=DATA, help="folder for what dev mode saves (default: dev/data)")
    args = ap.parse_args()
    ha_port, tg_port = args.port + 1, args.port + 2
    data = os.path.abspath(args.data)

    # Never two at once on the same folder, and never --reset under a running one (it would delete its files)
    other = running_on(data)
    if other:
        print("Dev mode is already running with %s (http://localhost:%d): stop it first (Ctrl+C in its window),"
              " or use another folder (--data)." % (data, other))
        return 1
    busy = [p for p in (args.port, ha_port, tg_port) if port_in_use(p)]
    if busy:
        print("Port %s already in use (the dashboard takes %d, the fakes %d and %d): stop what uses it, or pick"
              " another --port." % (", ".join(map(str, busy)), args.port, ha_port, tg_port))
        return 1
    if args.reset and os.path.isdir(data):
        shutil.rmtree(data)
        print("%s deleted" % data)
    files = os.path.join(data, "files")
    os.makedirs(files, exist_ok=True)
    if not os.listdir(files):
        with open(os.path.join(files, "square_pocket.nc"), "w", encoding="utf-8") as f:
            f.write(SAMPLE)
    settings = os.path.join(data, "settings.json")
    if not os.path.exists(settings):
        with open(settings, "w", encoding="utf-8") as f:
            json.dump(first_settings(ha_port), f, indent=2)
    else:   # another --port: the fakes moved with it
        with open(settings, encoding="utf-8") as f:
            s = json.load(f)
        if s.get("ha_token") == HA_TOKEN and s.get("ha_url") != "http://127.0.0.1:%d" % ha_port:
            s["ha_url"] = "http://127.0.0.1:%d" % ha_port
            with open(settings, "w", encoding="utf-8") as f:
                json.dump(s, f, indent=2)

    env = dict(os.environ, PCNC_DEV="1", PCNC_DATA_DIR=data, PCNC_TELEGRAM_API="http://127.0.0.1:%d" % tg_port,
               PYTHONIOENCODING="utf-8", PCNC_DEMO_IDLE="1" if args.idle else "0")
    cmd = [sys.executable, os.path.join(APP, "server.py"), "--demo", "--port", str(args.port),
           "--log-dir", os.path.join(data, "logs"), "--files-dir", files]
    camera = "none"
    if not args.no_camera and shutil.which("ffmpeg"):
        # ffmpeg's test pattern as MJPEG, in real time (-re), like a webcam would send it
        cmd += ["--camera-cmd", "ffmpeg -hide_banner -loglevel error -re -f lavfi -i testsrc2=size=1280x720:rate=10 "
                                "-f mjpeg -q:v 7 -"]
        camera = "ffmpeg test picture"
        if args.two_cameras:   # camera 2: the older test pattern, smaller, as a second USB camera might be
            cmd += ["--more-camera-cmd", "ffmpeg -hide_banner -loglevel error -re -f lavfi "
                                         "-i testsrc=size=800x600:rate=10 -f mjpeg -q:v 7 -"]
            camera = "two ffmpeg test pictures"
    elif not args.no_camera:
        cmd += ["--camera", "none"]
        camera = "none (ffmpeg not installed)"
    else:
        cmd += ["--camera", "none"]

    procs = []
    names = ["the fake Home Assistant", "the fake Telegram", "the server"]
    try:
        procs.append(subprocess.Popen([sys.executable, os.path.join(DEV, "fake_ha.py"), str(ha_port)], env=env))
        procs.append(subprocess.Popen([sys.executable, os.path.join(DEV, "fake_telegram.py"), str(tg_port)], env=env))
        procs.append(subprocess.Popen(cmd, cwd=APP, env=env, stdin=subprocess.DEVNULL))
        if not wait_for("http://127.0.0.1:%d/api/state" % args.port, procs[2]):
            print("The server didn't start: see the messages above (is port %d free?)" % args.port)
            return 1
        with open(os.path.join(data, MARK), "w", encoding="utf-8") as f:
            json.dump({"port": args.port, "pid": os.getpid()}, f)
        print("\n  Dev mode: no TNG, a simulated machine. Your real settings are not used (%s).\n"
              "    Dashboard:            http://localhost:%d\n"
              "    The machine:          http://localhost:%d/dev   (start a loaded program, stop it, set Z again)\n"
              "    Fake Home Assistant:  http://localhost:%d   (air readings, devices, offline)\n"
              "    Fake Telegram:        http://localhost:%d   (the bot's chat: /status, /devices...)\n"
              "    Camera:               %s\n"
              "  Ctrl+C stops everything.\n" % (os.path.relpath(data, APP), args.port, args.port, ha_port, tg_port, camera),
              flush=True)
        while all(p.poll() is None for p in procs):
            time.sleep(0.5)
        ended = [n for n, p in zip(names, procs) if p.poll() is not None]
        print("%s stopped: stopping the others." % ", ".join(ended).capitalize())
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        try:
            os.remove(os.path.join(data, MARK))
        except OSError:
            pass
        for p in procs:
            if p.poll() is None:
                if os.name != "nt":
                    p.send_signal(signal.SIGINT)
                else:
                    p.terminate()
        for p in procs:
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()


if __name__ == "__main__":
    sys.exit(main())
