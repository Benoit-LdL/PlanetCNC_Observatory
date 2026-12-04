"""Settings changed from the dashboard, kept in settings.json in the data folder (DATA_DIR), and the
Files folder they choose."""

import json
import os
import threading

from observatory.app import CONFIG, DATA_DIR
from observatory.logs import LOG, log_files


SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
DEFAULT_NAME = "PlanetCNC"
OLD_DEFAULT_NAMES = ("CNC Monitor",)   # earlier defaults, saved in settings.json: shown as the new one
MAX_NAME_LENGTH = 40
AIR_DEFAULT_PREFIX = "sensor.smart_sen55"   # the air sensors' entity ids start with this (see AirQuality)
# Which CAM program wrote the G-code, for reading the tool sizes from its comments (see gcode.js).
TOOL_CAMS = {"fusion": "Autodesk Fusion"}

# camera / files_dir None: what --camera / --files-dir say.
# cameras: [{"name", "device", "size", "fps", "view"}], camera 1 first (None: only "camera" and "camera_view",
# from before several cameras: camera 1; see camera.py). "camera" and "camera_view" are still written: camera 1's
# device, and whether any camera is on the dashboard. camera_photos: the camera (1, 2...) for Telegram and timelapse.
SETTINGS = {"name": DEFAULT_NAME, "camera": None, "camera_view": True, "cameras": None, "camera_photos": 1,
            "log_debug": False, "files_dir": None,
            "tool_shape": True, "tool_cam": "fusion",
            # Telegram notifications and the job timelapse (see Notifier, Timelapse)
            "telegram_token": "", "telegram_chat": "", "notify_progress": 10, "notify_minutes": 0,
            "notify_photos": True, "notify_replace": True,
            "notify_events": {},   # per message kind: {"send": bool, "silent": bool}, where it differs from NOTIFY_EVENTS
            "timelapse": True, "timelapse_interval": 2,
            # Home Assistant over MQTT (see HomeAssistant); mqtt_base "" = planetcnc_observatory/<host name>
            "mqtt_enabled": False, "mqtt_host": "", "mqtt_port": 1883, "mqtt_user": "", "mqtt_password": "",
            "mqtt_prefix": "homeassistant", "mqtt_base": "", "mqtt_machine_every": 5, "mqtt_system_every": 30,
            # Home Assistant's REST API: the air quality (see AirQuality) and the shop devices (see ShopDevices)
            "ha_url": "", "ha_token": "", "air_prefix": AIR_DEFAULT_PREFIX, "shop_devices": []}
NOTIFY_PROGRESS_STEPS = (0, 5, 10, 20, 25, 50)
NOTIFY_MINUTES = (0, 5, 10, 15, 30, 60)   # progress message at least this often (0 = only by percentage)
TIMELAPSE_INTERVALS = (1, 2, 5, 10, 20, 30, 60)
SETTINGS_LOCK = threading.Lock()
# The Telegram messages, in the order Settings shows them: (kind, label, silent by default).
# All are sent by default. A silent message arrives without sound or vibration.
NOTIFY_EVENTS = (
    ("job_start", "Job started", False),
    ("progress", "Progress", True),
    ("paused", "Paused", False),
    ("resumed", "Resumed", True),
    ("estop", "E-stop", False),
    ("job_end", "Job finished or stopped", False),
    ("bridge_lost", "TNG not reachable during a job", False),
    ("pi", "Raspberry Pi warnings (under-voltage, heat)", False),
    ("air", "Air quality high (dust, VOC, NOx)", False),
    ("disk", "Disk space low on the Pi", False),
    ("maintenance", "Maintenance due", False),
    ("system", "Updates, start-up and shut-down of the Pi", False),
)


def notify_rule(kind):
    """(send, silent) for a kind of Telegram message, from Settings."""
    default = next((silent for k, _, silent in NOTIFY_EVENTS if k == kind), False)
    rule = (SETTINGS["notify_events"] or {}).get(kind) or {}
    return bool(rule.get("send", True)), bool(rule.get("silent", default))


def load_settings():
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            saved = json.load(f)
    except FileNotFoundError:
        return
    except (OSError, ValueError) as e:
        LOG.warning("cannot read %s: %s - using default settings", SETTINGS_FILE, e)
        return
    if isinstance(saved, dict):
        SETTINGS.update({k: v for k, v in saved.items() if k in SETTINGS})
        if "notify_events" not in saved:  # from before the per-message settings: keep what was chosen
            SETTINGS["notify_events"] = {kind: {"send": False} for kind, old in (("pi", "notify_pi"), ("system", "notify_system"))
                                         if saved.get(old) is False}
    if not isinstance(SETTINGS["notify_events"], dict):
        SETTINGS["notify_events"] = {}
    if SETTINGS["name"] in OLD_DEFAULT_NAMES:
        SETTINGS["name"] = DEFAULT_NAME


def save_settings(changes):
    with SETTINGS_LOCK:
        SETTINGS.update(changes)
        tmp = SETTINGS_FILE + ".tmp"
        # Only this user may read it: it holds the Telegram bot token, the MQTT password and the Home Assistant token.
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            json.dump(SETTINGS, f, indent=2)
        try:
            os.chmod(tmp, 0o600)  # also when the file existed with wider rights
        except OSError:
            pass
        os.replace(tmp, SETTINGS_FILE)


def apply_files_dir():
    """Use the folder chosen in Settings, or --files-dir if none is chosen or it is gone."""
    choice = SETTINGS["files_dir"]
    if choice and os.path.isdir(choice):
        CONFIG.files_dir = os.path.realpath(choice)
    else:
        if choice:
            log_files.warning("folder %s (from Settings) not found, using %s", choice, CONFIG.files_default or "none")
        CONFIG.files_dir = CONFIG.files_default
    if CONFIG.files_dir:
        log_files.info("folder %s", CONFIG.files_dir)


def norm_path(p):
    """A file path as TNG or this server writes it, made comparable (TNG writes //home/...)."""
    if not p:
        return ""
    if p.startswith("//") and os.sep == "/":
        p = "/" + p.lstrip("/")
    return os.path.normcase(os.path.realpath(p))


def files_rel(p):
    """Path of `p` inside the Files folder, or "" when it's elsewhere."""
    if not p or not CONFIG.files_dir:
        return ""
    full, root = norm_path(p), norm_path(CONFIG.files_dir)
    if not full.startswith(root + os.sep):
        return ""
    return os.path.relpath(full, root).replace(os.sep, "/")
