#!/usr/bin/env python3
"""PlanetCNC Observatory - server.

Receives machine state and the loaded G-code program from the bridge script
running inside PlanetCNC TNG (bridge/planetcnc_bridge.py) and serves a live
web dashboard to any browser.

Standard library only - no pip install required.

This file only starts the server: main() reads the options and creates the parts, which are in observatory/:
    app.py         shared paths, options, and the running objects (app.HUB, app.CAMERA...)
    bridge.py      what the bridge reads from TNG; the hub: machine state, program, commands, console
    handler.py     the web server: what every request goes through, the live streams, the pages, the bridge's posts
    routes.py      which path is answered by what: the table handler.py looks a request up in, and what the features
                   below add to the server: API paths, state fields, state hooks
    files_api.py   the Files tab: list, download, zip, upload, delete, move, new folder, rename
    settings_api.py  the Settings window: what it shows, checking and saving a change
    tng_api.py     the E-stop, and loading a program in TNG (open a file, send a program)
    programs.py    writing a program for TNG and loading it; the file-name rules
    shop_api.py    the shop devices' API
    system_api.py  the System page's and the updates' API
    logs_api.py    the log files and the browsers' log reports
    settings.py    the dashboard's settings (settings.json) and the Files folder
    camera.py      the USB cameras through ffmpeg (one or more), and still pictures from them
    logs.py        logging, live connection counts, the status line in the log
    pi.py          the Raspberry Pi's health and network
    system.py      the System page: OS packages, reboot / shut down, start-up notices
    updates.py     updates of the app from GitHub
    telegram.py    Telegram notifications and bot
    timelapse.py   the job timelapse
    ha_api.py      Home Assistant's REST API, used by air.py (air quality) and shop.py (shop devices)
    mqtt.py        Home Assistant over MQTT
    tuning.py      the feeds log of the Feeds & steps window, and its API
    surfacing.py   the Surfacing page's presets, bits, defaults, last program, and its API
    history.py     the job history and statistics (the History page)
    maintenance.py maintenance reminders: spindle hours, bits, lubrication, filters
    gcode_meta.py  G-code files' size, tools, extents and thumbnail, for the Files tab
    gcode_text.py  the G-code patterns gcode_meta, tuning and timelapse share
    air.py         the air quality sensor, read from Home Assistant
    shop.py        the shop devices (plugs, lights, fans) switched through Home Assistant
    outline.py     the trace outline: loads a short program that follows the job's edge in TNG
    viewers.py     who has the app open (one entry per browser)
    demo.py        the simulated machine of --demo and dev mode
    util.py        small shared helpers

    python server.py                      # listen on 0.0.0.0:8080
    python server.py --port 8090 --token secret
    python server.py --demo               # simulated machine, no PlanetCNC needed

Camera: a USB webcam is streamed to the dashboard through ffmpeg
(`sudo apt install ffmpeg`). By default /dev/video0 is used if it exists;
ffmpeg only runs while someone is watching. The picture is also reachable on
its own, without the dashboard: /camera (a full-window page), /api/camera.mjpg
(the MJPEG stream) and /api/camera.jpg (one still picture). More cameras are added in Settings → Camera;
?cam=2 picks camera 2 on those three addresses (without it: camera 1).

    python server.py --camera /dev/video1 --camera-size 1280x720 --camera-fps 15
    python server.py --camera none        # disable the camera panel
    python server.py --camera-cmd "rpicam-vid -t 0 -n --codec mjpeg -o -"   # any MJPEG-on-stdout source
"""

import argparse
import os
import shutil
import signal
import subprocess
import sys
import threading

from observatory import (app, files_api, gcode_meta, history, logs_api, maintenance, outline, settings_api, shop_api,
                         surfacing, system, system_api, tng_api, tuning)
from observatory.air import AirQuality
from observatory.app import APP_DIR, CONFIG, DATA_DIR, DEV_MODE
from observatory.bridge import Hub, watch_bridge
from observatory.camera import setup_cameras
from observatory.demo import demo_commands, run_demo, setup as demo_setup
from observatory.handler import Handler, Server
from observatory.logs import LOG, LOGS, heartbeat, log_files, log_update
from observatory.mqtt import HomeAssistant
from observatory.pi import DemoStats, SystemStats
from observatory.settings import SETTINGS, apply_files_dir, load_settings
from observatory.shop import ShopDevices, load_shop_devices
from observatory.system import OsPackages, startup_notices
from observatory.telegram import Notifier
from observatory.timelapse import Timelapse
from observatory.updates import Updater
from observatory.util import lan_address


def main():
    app.HUB = Hub()
    ap = argparse.ArgumentParser(description="PlanetCNC Observatory server")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--token", default=os.environ.get("PCNC_TOKEN", ""),
                    help="shared secret the bridge must send (X-Bridge-Token)")
    ap.add_argument("--viewer-password", help=argparse.SUPPRESS)  # no longer used; old service files still start
    ap.add_argument("--demo", action="store_true", help="simulate a running machine")
    ap.add_argument("--camera", default=os.environ.get("PCNC_CAMERA", "auto"),
                    help="V4L2 camera device, 'auto' (first camera found) or 'none'; "
                         "a camera chosen in the dashboard's settings takes precedence")
    ap.add_argument("--camera-size", default="1280x720", help="requested resolution, e.g. 640x480")
    ap.add_argument("--camera-fps", type=int, default=15, help="requested frame rate")
    ap.add_argument("--camera-cmd", default=os.environ.get("PCNC_CAMERA_CMD", ""),
                    help="custom command that writes MJPEG to stdout (overrides --camera)")
    ap.add_argument("--more-camera-cmd", action="append", metavar="CMD",
                    help="custom command of another camera (camera 2, then 3...; may be given several times)")
    ap.add_argument("--line-offset", type=int, default=0,
                    help="add to TNG's line number if the highlighted G-code line is off by one")
    ap.add_argument("--files-dir", default=os.environ.get("PCNC_FILES_DIR", "auto"),
                    help="folder shown in the Files tab ('auto' = ~/Desktop, else home; 'none' to disable); "
                         "a folder chosen in the dashboard's settings takes precedence")
    ap.add_argument("--log-dir", default=os.environ.get("PCNC_LOG_DIR", os.path.join(APP_DIR, "logs")),
                    help="folder for the log files (default: logs/ next to server.py; 'none' = console only)")
    ap.add_argument("--log-max-mb", type=int, default=50, help="most disk space the log files may use (MB)")
    ap.add_argument("--log-keep-days", type=int, default=30, help="delete log files older than this")
    ap.add_argument("--debug", action="store_true", help="detailed logging (also switchable in Settings)")
    ap.add_argument("--allow-host", action="append", default=[], metavar="NAME",
                    help="another name this server is opened by (DNS name, not an IP number); may be given several "
                         "times. Names other than IP numbers, localhost, this computer's name and *.local are refused")
    args = ap.parse_args()
    sys.stdout.reconfigure(line_buffering=True)  # show messages in journalctl right away, not when a buffer fills
    CONFIG.token = args.token
    CONFIG.allow_hosts = tuple(h.strip().lower().rstrip(".") for h in args.allow_host)
    load_settings()
    load_shop_devices()
    LOGS.setup(args.log_dir, args.log_max_mb, args.log_keep_days, args.debug or SETTINGS["log_debug"])
    try:
        version = subprocess.run(["git", "log", "-1", "--format=%h %s"], cwd=APP_DIR, capture_output=True,
                                 text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        version = ""
    CONFIG.version = version.split(" ", 1)[0]
    LOG.info("starting: version %s, Python %s, pid %d%s", version or "unknown", sys.version.split()[0], os.getpid(),
             ", under systemd" if os.environ.get("INVOCATION_ID") else "")
    LOG.info("logs: %s (at most %d MB, kept %d days%s)", LOGS.dir or "console only", args.log_max_mb,
             args.log_keep_days, ", detailed" if LOGS.debug_enabled() else "")
    if DATA_DIR != APP_DIR or DEV_MODE:
        LOG.info("data: %s%s", DATA_DIR, " (dev mode: no updates, no reboot or shut down)" if DEV_MODE else "")
    LOG.debug("options: %s", {k: ("***" if k == "token" and v else v) for k, v in vars(args).items()})
    CONFIG.line_offset = args.line_offset
    files_dir = args.files_dir
    if files_dir == "auto":
        desktop = os.path.expanduser("~/Desktop")
        files_dir = desktop if os.path.isdir(desktop) else os.path.expanduser("~")
    if files_dir != "none":
        if os.path.isdir(files_dir):
            CONFIG.files_default = os.path.realpath(files_dir)
        else:
            log_files.warning("folder %s not found, file view disabled", files_dir)
    apply_files_dir()

    tuning.setup()      # their stores and routes: before the bridge's thread, which reads app.TUNING
    surfacing.setup()
    threading.Thread(target=watch_bridge, name="watch-bridge", daemon=True).start()
    threading.Thread(target=heartbeat, name="heartbeat", daemon=True).start()
    if SystemStats.available():
        app.SYSTEM = SystemStats()
        app.SYSTEM.start()
    if Updater.available() and not DEV_MODE:
        app.UPDATER = Updater()
        app.UPDATER.refresh(fetch=False)
        app.UPDATER.start()
    else:
        app.UPDATES_OFF_REASON = ("off in dev mode: the app folder is a working copy" if DEV_MODE else
                                  "git is not installed (sudo apt install git)" if not shutil.which("git") else
                                  "%s is not a git clone - see README" % APP_DIR)
        log_update.warning(app.UPDATES_OFF_REASON)
    if OsPackages.available() and not args.demo:
        app.OS_PACKAGES = OsPackages()
        app.OS_PACKAGES.start()
    # The cameras of Settings (camera 1 is --camera unless Settings chose one); a custom command makes
    # camera 1, and each --more-camera-cmd the next camera
    setup_cameras(args.camera, args.camera_size, args.camera_fps, [args.camera_cmd] + (args.more_camera_cmd or []))

    app.TIMELAPSE = Timelapse()
    app.NOTIFY = Notifier()
    app.NOTIFY.start()
    startup_notices()
    app.HA = HomeAssistant(args.port)
    app.HA.start()
    app.AIR = AirQuality()
    app.AIR.start()
    app.SHOP = ShopDevices()
    app.SHOP.start()
    # What serves the dashboard's API, and the features that add paths and state fields (observatory/routes.py)
    shop_api.setup()   # also its job automations (turn on at a job, off after)
    files_api.setup()
    settings_api.setup()
    tng_api.setup()
    system_api.setup()
    logs_api.setup()
    gcode_meta.setup()
    history.setup()
    maintenance.setup()
    outline.setup()
    if DEV_MODE:
        demo_setup()   # dev mode's page and endpoint for the simulated machine

    if args.demo:
        if not app.SYSTEM:
            app.SYSTEM = DemoStats()
        # dev/run.py --idle: the machine waits instead of cutting its demo part
        threading.Thread(target=run_demo, args=(os.environ.get("PCNC_DEMO_IDLE") == "1",), name="demo",
                         daemon=True).start()
        threading.Thread(target=demo_commands, name="demo-commands", daemon=True).start()

    try:
        httpd = Server((args.host, args.port), Handler)
    except OSError as e:
        LOG.critical("cannot listen on %s:%d: %s (is another copy already running?)", args.host, args.port, e)
        sys.exit(1)
    address = lan_address() if args.host == "0.0.0.0" else args.host
    LOG.info("Observatory on http://%s:%d%s", address, args.port, "  (demo mode)" if args.demo else "")
    if sys.stdout.isatty():  # started by hand: say plainly which address to open
        print("\n  Open the dashboard%s:\n"
              "    from another device on your network:  http://%s:%d\n"
              "    on this computer:                     http://localhost:%d\n"
              "  Press Ctrl+C to stop.\n" % (" (demo)" if args.demo else "", address, args.port, args.port))
    # systemd stops the service with SIGTERM (the Pi shutting down or rebooting, or the service
    # being stopped): tell Telegram, unless the System page already did, and exit normally so it
    # gets logged. An update's restart doesn't come this way.

    def on_term(*_):
        if app.NOTIFY and not system.STOP_ANNOUNCED:
            app.NOTIFY.system("\U0001f534 <b>Observatory is stopping</b>: the Raspberry Pi is shutting down or "
                              "rebooting, or the service was stopped.", now=True)
        sys.exit(0)
    signal.signal(signal.SIGTERM, on_term)
    try:
        httpd.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        LOG.info("stopping")
    except Exception:
        LOG.critical("server stopped by an error", exc_info=True)
        raise


if __name__ == "__main__":
    main()
