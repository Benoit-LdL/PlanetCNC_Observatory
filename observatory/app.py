"""What every part of the server shares: where the app and its data are, the options it was started
with (CONFIG), and the running objects that main() creates.

The running objects are read as app.HUB, app.CAMERA..., never imported by name: they are None until
main() sets them, and a name imported before that would stay None.
"""

import argparse
import os
import sys

# The app folder: server.py, web/, update.sh (this file is in its observatory/ folder)
APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(APP_DIR, "web")
# Where the settings, the logs of feeds, the presets, the timelapses... are kept: next to server.py, or
# elsewhere for a trial run (dev/run.py keeps them in dev/data, away from the real ones). `server.py --demo`
# without PCNC_DATA_DIR keeps them in demo-data/: its simulated jobs must not reach the real history,
# maintenance counters and Telegram chat. (Read here because the other modules take DATA_DIR when imported.)
DATA_DIR = os.environ.get("PCNC_DATA_DIR") or (
    os.path.join(APP_DIR, "demo-data") if "--demo" in sys.argv[1:] else APP_DIR)
if DATA_DIR != APP_DIR:
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
    except OSError:
        pass   # whoever writes there says so
# Dev mode (dev/run.py): the app folder is someone's working copy, so the dashboard must not update it
# (update.sh merges and rolls back with git) nor reboot or shut down the computer
DEV_MODE = os.environ.get("PCNC_DEV") == "1"

# What server.py was started with (main() fills it in), and the Files folder in use
CONFIG = argparse.Namespace(token="", files_dir="", files_default="", line_offset=0, camera_note="", version="",
                            allow_hosts=())

# The running objects, created by main(). None: not created (yet), or not available on this computer.
HUB = None             # the machine's state from the bridge, the program, the commands for TNG, the console
TUNING = None          # the log of adjusted feeds and steps
PRESETS = None         # the Surfacing page's material presets
BITS = None            # ... and its bits
SURF_DEFAULTS = None   # ... and its "More settings"
SURF_LAST = None       # ... and the last program it loaded (Surface more)
CAMERA = None          # the USB camera, through ffmpeg: camera 1 (the first of CAMERAS)
CAMERAS = []           # every camera, camera 1 first (camera.py; several when Settings has more than one)
SYSTEM = None          # the Raspberry Pi's health (CPU, temperature, power)
UPDATER = None         # updates of the app from GitHub
OS_PACKAGES = None     # updates of the Pi's OS packages
NOTIFY = None          # Telegram notifications
TIMELAPSE = None       # the job timelapse
HA = None              # Home Assistant over MQTT
AIR = None             # the air quality, from Home Assistant
SHOP = None            # the shop devices (plugs, lights, fans), from Home Assistant
HISTORY = None         # the job history and statistics (history.py)
MAINTENANCE = None     # the maintenance reminders (maintenance.py)
UPDATES_OFF_REASON = "updates are not available"   # why UPDATER is None
