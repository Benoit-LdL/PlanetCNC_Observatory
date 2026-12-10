"""Settings changed from the dashboard, kept in settings.json in the data folder (DATA_DIR), and the
Files folder they choose."""

import copy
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

NOTIFY_PROGRESS_STEPS = (0, 5, 10, 20, 25, 50)
NOTIFY_MINUTES = (0, 5, 10, 15, 30, 60)   # progress message at least this often (0 = only by percentage)
TIMELAPSE_INTERVALS = (1, 2, 5, 10, 20, 30, 60)


# The schema: every setting with its default and a clean function (value -> the value to keep, or ValueError).
# One table for the defaults (SETTINGS), for load_settings (a bad value from an old or hand-edited settings.json is
# dropped with a warning) and for the dashboard's checks (settings_api.py and the features call clean_setting(key, value)).
def _bool(v):
    return bool(v)


def _str(maxlen=200):
    def clean(v):
        if not isinstance(v, str):
            raise ValueError("not text")
        return v.strip()[:maxlen] if maxlen else v
    return clean


def _opt_str(v):
    return None if v is None else _str(1000)(v)


def _int_in(lo, hi):
    def clean(v):
        if isinstance(v, bool) or not isinstance(v, (int, float, str)):
            raise ValueError("not a number")
        n = int(v)
        if not lo <= n <= hi:
            raise ValueError("not from %d to %d" % (lo, hi))
        return n
    return clean


def numeric_choice(allowed, key):
    """A clean function for a number that must be one of `allowed` (a text such as "10" is read as a number); its
    ValueError says "<key> must be one of ..." (what Settings shows)."""
    def clean(v):
        try:
            n = int(v)
        except (TypeError, ValueError, OverflowError):
            n = None
        if n not in allowed:
            raise ValueError("%s must be one of %s" % (key, allowed))
        return n
    return clean


def _one_of(allowed):
    def clean(v):
        if v not in allowed:
            raise ValueError("not one of %s" % (tuple(allowed),))
        return v
    return clean


def _dict(v):
    if not isinstance(v, dict):
        raise ValueError("not an object")
    return v


def _list(v):
    if not isinstance(v, list):
        raise ValueError("not a list")
    return v


def _opt_list(v):
    return None if v is None else _list(v)


# camera / files_dir None: what --camera / --files-dir say.
# cameras: [{"name", "device", "size", "fps", "view"}], camera 1 first (None: only "camera" and "camera_view",
# from before several cameras: camera 1; see camera.py; the entries are cleaned there). "camera" and "camera_view" are
# still written: camera 1's device, and whether any camera is on the dashboard. camera_photos: the camera (1, 2...) for
# Telegram and timelapse. shop_devices entries are cleaned in shop.py. notify_events: per message kind
# {"send": bool, "silent": bool}, where it differs from NOTIFY_EVENTS. mqtt_base "" = planetcnc_observatory/<host name>;
# the mqtt_*_every choices are MQTT_EVERY in mqtt.py (checked by mqtt.clean_settings).
SCHEMA = {
    "name": (DEFAULT_NAME, _str(MAX_NAME_LENGTH)),
    "camera": (None, _opt_str), "camera_view": (True, _bool), "cameras": (None, _opt_list),
    "camera_photos": (1, _int_in(1, 99)),
    "log_debug": (False, _bool), "files_dir": (None, _opt_str),
    "tool_shape": (True, _bool), "tool_cam": ("fusion", _one_of(TOOL_CAMS)),
    # Telegram notifications and the job timelapse (see Notifier, Timelapse)
    "telegram_token": ("", _str()), "telegram_chat": ("", _str()),
    "notify_progress": (10, numeric_choice(NOTIFY_PROGRESS_STEPS, "notify_progress")),
    "notify_minutes": (0, numeric_choice(NOTIFY_MINUTES, "notify_minutes")),
    "notify_photos": (True, _bool), "notify_replace": (True, _bool), "notify_events": ({}, _dict),
    "timelapse": (True, _bool), "timelapse_interval": (2, numeric_choice(TIMELAPSE_INTERVALS, "timelapse_interval")),
    # Home Assistant over MQTT (see HomeAssistant)
    "mqtt_enabled": (False, _bool), "mqtt_host": ("", _str(253)), "mqtt_port": (1883, _int_in(1, 65535)),
    "mqtt_user": ("", _str()), "mqtt_password": ("", _str(None)),
    "mqtt_prefix": ("homeassistant", _str(120)), "mqtt_base": ("", _str(120)),
    "mqtt_machine_every": (5, _int_in(1, 3600)), "mqtt_system_every": (30, _int_in(1, 3600)),
    # Home Assistant's REST API: the air quality (see AirQuality) and the shop devices (see ShopDevices)
    "ha_url": ("", _str(1000)), "ha_token": ("", _str(1000)), "air_prefix": (AIR_DEFAULT_PREFIX, _str()),
    "shop_devices": ([], _list),
}
SETTINGS = {k: copy.deepcopy(default) for k, (default, _) in SCHEMA.items()}


def clean_setting(key, value):
    """`value` cleaned for setting `key` (see SCHEMA), or ValueError."""
    return SCHEMA[key][1](value)


def clean_keys(data, steps):
    """The changes from the keys of `data` that are in `steps`, a sequence of (key, clean function), checked in
    that order: {key: cleaned value}. Raises the first ValueError, which says what to enter."""
    changes = {}
    for key, clean in steps:
        if key in data:
            changes[key] = clean(data[key])
    return changes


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
    """Read settings.json into SETTINGS, keeping the default of a value that is missing or not valid (SCHEMA)."""
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            saved = json.load(f)
    except FileNotFoundError:
        return
    except (OSError, ValueError) as e:
        LOG.warning("cannot read %s: %s - using default settings", SETTINGS_FILE, e)
        return
    if isinstance(saved, dict):
        for k, v in saved.items():
            if k in SCHEMA:
                try:
                    SETTINGS[k] = clean_setting(k, v)
                except (ValueError, TypeError, OverflowError) as e:
                    LOG.warning("settings.json: ignoring %s=%r (%s), using the default", k, v, e)
        if "notify_events" not in saved:  # from before the per-message settings: keep what was chosen
            SETTINGS["notify_events"] = {kind: {"send": False}
                                         for kind, old in (("pi", "notify_pi"), ("system", "notify_system"))
                                         if saved.get(old) is False}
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
    _REL_CACHE.clear()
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


_REL_CACHE = {}   # (program path, Files folder) -> files_rel result: realpath() walks the disk, and this is per snapshot


def files_rel(p):
    """Path of `p` inside the Files folder, or "" when it's elsewhere."""
    if not p or not CONFIG.files_dir:
        return ""
    key = (p, CONFIG.files_dir)   # the Files folder is in the key, so choosing another one needs no clearing
    rel = _REL_CACHE.get(key)
    if rel is None:
        full, root = norm_path(p), norm_path(CONFIG.files_dir)
        rel = "" if full == root or not _inside(full, root) else os.path.relpath(full, root).replace(os.sep, "/")
        if len(_REL_CACHE) >= 16:
            _REL_CACHE.clear()
        _REL_CACHE[key] = rel
    return rel
