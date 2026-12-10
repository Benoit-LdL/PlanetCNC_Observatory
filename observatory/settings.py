"""Settings changed from the dashboard, kept in settings.json in the data folder (DATA_DIR), and the
Files folder they choose."""

import json
import os
import threading

from observatory.app import APP_DIR, CONFIG, DATA_DIR
from observatory.logs import LOG, log_files


SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
TNG_PROFILE = os.environ.get("PCNC_PROFILE", os.path.expanduser("~/PlanetCNC/Profiles/Default"))   # the bridge TNG runs
# Where Settings may put the Files folder (besides --files-dir)
FILES_DIR_ROOTS = ("~", "/media", "/mnt", "/run/media")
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
            # per message kind: {"send": bool, "silent": bool}, where it differs from NOTIFY_EVENTS
            "notify_events": {},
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
SETTINGS_REV = [0]   # counts the saves: in the state as settings_rev, so Settings reloads after a change made elsewhere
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
            SETTINGS["notify_events"] = {kind: {"send": False}
                                         for kind, old in (("pi", "notify_pi"), ("system", "notify_system"))
                                         if saved.get(old) is False}
    if not isinstance(SETTINGS["notify_events"], dict):
        SETTINGS["notify_events"] = {}
    if SETTINGS["name"] in OLD_DEFAULT_NAMES:
        SETTINGS["name"] = DEFAULT_NAME


def save_settings(changes):
    """Write the settings with `changes`; memory changes only once the file is written. A "notify_events"
    change is {kind: {"send"/"silent": bool}}: merged here, under the lock, into the saved rules."""
    with SETTINGS_LOCK:
        new = dict(SETTINGS, **changes)
        if "notify_events" in changes:
            events = {k: dict(v) for k, v in (SETTINGS["notify_events"] or {}).items()}
            for kind, rule in changes["notify_events"].items():
                events.setdefault(kind, {}).update(rule)
            new["notify_events"] = events
        tmp = SETTINGS_FILE + ".tmp"
        try:
            # Only this user may read it: it holds the Telegram bot token, the MQTT password and the Home Assistant
            # token.
            with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
                json.dump(new, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            try:
                os.chmod(tmp, 0o600)  # also when the file existed with wider rights
            except OSError:
                pass
            os.replace(tmp, SETTINGS_FILE)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        SETTINGS.update(new)
        SETTINGS_REV[0] += 1


def _real(p):
    return os.path.normcase(os.path.realpath(os.path.expanduser(p)))


def _within(path, root):
    """Is `path` the folder `root` or inside it? (both from _real)"""
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def files_dir_refusal(folder):
    """Why `folder` may not be the Files folder chosen in Settings, or "" if it may. Anyone who can open the dashboard
    can read, replace and zip what is in that folder, so it must not hold this app's passwords (settings.json) or the
    bridge TNG runs, nor be the home folder or a hidden one (.ssh). Allowed: the --files-dir folder and what is below
    it, and what is below the home folder or a drive (FILES_DIR_ROOTS)."""
    path = _real(folder)
    default = _real(CONFIG.files_default) if CONFIG.files_default else ""
    in_default = bool(default) and _within(path, default)
    for what, root in (("the app's folder", APP_DIR), ("its data folder", DATA_DIR),
                       ("TNG's profile folder", TNG_PROFILE)):
        root = _real(root)
        # --files-dir may itself be in one of them (dev mode keeps it in the data folder): then it is the owner's choice
        if ((_within(path, root) and not (in_default and _within(default, root)))
                or (_within(root, path) and path != default)):
            return ("that folder is inside or holds %s, which has passwords and scripts: choose a folder just for "
                    "G-code" % what)
    below = os.path.relpath(path, default) if in_default else path
    if any(part.startswith(".") and part != "." for part in below.split(os.sep)):
        return "that is a hidden folder: choose a folder just for G-code"
    if not in_default and (path == _real("~") or not any(_within(path, _real(r)) for r in FILES_DIR_ROOTS)):
        return ("choose a folder below the home folder or on a USB drive, not the home folder itself or the system's "
                "folders (to use any other, start server.py with --files-dir)")
    return ""


def _inside(full, root):
    """Is `full` the folder `root` or inside it? (commonpath, so a drive root such as C:\\ or / works too)"""
    try:
        return os.path.commonpath([os.path.normcase(full), os.path.normcase(root)]) == os.path.normcase(root)
    except ValueError:  # another drive
        return False


def files_path(rel):
    """Absolute path for `rel` inside the Files folder, or None if it would leave it or reach a hidden file or folder
    (.ssh...): the Files tab never lists those either."""
    if not CONFIG.files_dir:
        return None
    root = os.path.realpath(CONFIG.files_dir)
    full = os.path.realpath(os.path.join(root, rel.strip("/\\")))
    if not _inside(full, root):
        return None  # "..", absolute paths or links pointing outside
    if full != root and any(part.startswith(".") for part in os.path.relpath(full, root).split(os.sep)):
        return None
    return full


def apply_files_dir():
    """Use the folder chosen in Settings, or --files-dir if none is chosen, it is gone or it is not allowed."""
    choice = SETTINGS["files_dir"]
    refused = files_dir_refusal(choice) if choice and os.path.isdir(choice) else ""
    if choice and os.path.isdir(choice) and not refused:
        CONFIG.files_dir = os.path.realpath(choice)
    else:
        if choice:
            log_files.warning("folder %s (from Settings) %s, using %s", choice, refused or "not found",
                              CONFIG.files_default or "none")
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
    if full == root or not _inside(full, root):
        return ""
    return os.path.relpath(full, root).replace(os.sep, "/")
