"""The Settings window: what it shows and what it may change (settings.py keeps the values), plus its test buttons.

    GET  /api/settings              every setting as Settings shows it (_view), and what the server found
    POST /api/settings {key: value, ...}    change any of them (below), save, and tell what needs telling
    POST /api/air/check             read the air quality sensors now (Settings > Home Assistant)
    POST /api/telegram/test         send a test message to the Telegram chat

A change is checked key by key, in the order of STEPS: the first bad value is the answer (400, with what to enter), and
nothing is saved. Only then are the secrets that belonged to a moved address dropped, the settings saved, and each
part told that its settings changed (_apply)."""

import os
import re

from observatory import app, routes
from observatory.app import CONFIG
from observatory.camera import (CAMERA_FPS, CAMERA_SIZES, DEFAULTS as CAMERA_DEFAULTS, MAX_CAMERAS, camera_entries,
                                clean_entry, list_cameras, photo_camera, sync_cameras)
from observatory.logs import LOG, log_files, short_agent
from observatory.mqtt import MQTT_EVERY
from observatory.settings import (AIR_DEFAULT_PREFIX, DEFAULT_NAME, MAX_NAME_LENGTH, NOTIFY_EVENTS, NOTIFY_MINUTES,
                                  NOTIFY_PROGRESS_STEPS, SETTINGS, SETTINGS_REV, TIMELAPSE_INTERVALS, TOOL_CAMS,
                                  apply_files_dir, files_dir_refusal, notify_rule, save_settings)
from observatory.shop import SHOP_MAX, shop_devices_clean
from observatory.util import html_escape

SECRETS = ("telegram_token", "mqtt_password", "ha_token")   # shown as *** in the log
MAX_MQTT_TEXT = 200       # characters of the MQTT user and password
MAX_TOPIC = 120           # ... of an MQTT topic
MAX_HOST = 253            # ... of a host name


class Refused(Exception):
    """A change the server won't make: `message` is for the page, with the HTTP status."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


# ----- what Settings shows -----

def _camera_list():
    """The cameras for Settings: what Settings keeps, with the device each one really uses."""
    if not app.CAMERA:
        return []
    out = []
    for i, e in enumerate(camera_entries()):
        cam = app.CAMERAS[i] if i < len(app.CAMERAS) else None
        out.append(dict(e, n=i + 1, device=cam.choice if cam else e["device"] or "auto",
                        command=bool(cam and cam.command)))
    return out


def _view():
    return {"ok": True, "name": SETTINGS["name"], "settings_rev": SETTINGS_REV[0],
            "camera": app.CAMERA.choice if app.CAMERA else "none",
            "camera_cmd": bool(app.CAMERA and app.CAMERA.command),
            "camera_view": bool(SETTINGS["camera_view"]),
            "camera_note": CONFIG.camera_note, "cameras": list_cameras() if app.CAMERA else [],
            "camera_list": _camera_list(), "camera_photos": photo_camera().number if app.CAMERA else 1,
            "camera_sizes": CAMERA_SIZES, "camera_fps": CAMERA_FPS, "camera_max": MAX_CAMERAS,
            "camera_default": {"size": CAMERA_DEFAULTS["size"], "fps": CAMERA_DEFAULTS["fps"]},
            "files_dir": CONFIG.files_dir, "files_dir_set": bool(SETTINGS["files_dir"]),
            "files_default": CONFIG.files_default,
            "tool_shape": bool(SETTINGS["tool_shape"]), "tool_cam": SETTINGS["tool_cam"],
            "tool_cams": [{"id": k, "label": v} for k, v in TOOL_CAMS.items()],
            "telegram": app.NOTIFY.view() if app.NOTIFY else None,
            "notify_progress": SETTINGS["notify_progress"], "notify_minutes": SETTINGS["notify_minutes"],
            "notify_photos": bool(SETTINGS["notify_photos"]),
            "notify_replace": bool(SETTINGS["notify_replace"]),
            "notify_events": [dict(zip(("kind", "label", "send", "silent"), (kind, label) + notify_rule(kind)))
                              for kind, label, _ in NOTIFY_EVENTS],
            "timelapse": bool(SETTINGS["timelapse"]),
            "timelapse_interval": SETTINGS["timelapse_interval"],
            "has_camera": bool(app.CAMERA),
            "mqtt": app.HA.view() if app.HA else None, "air": app.AIR.settings_view() if app.AIR else None,
            "shop_devices": SETTINGS["shop_devices"], "shop_max": SHOP_MAX}


# ----- checking a change: each step returns the settings to change for the keys of `data` it is for, or raises Refused

def _one(key, clean):
    """The step for one key: clean(value) is the value to keep, or raises ValueError with what is wrong."""
    def step(data, h):
        if key not in data:
            return {}
        try:
            return {key: clean(data[key])}
        except ValueError as e:
            raise Refused(str(e))
    return step


def _one_of_numbers(key, allowed):
    def clean(v):
        try:
            value = int(v)
        except (TypeError, ValueError):
            value = None
        if value not in allowed:
            raise ValueError("%s must be one of %s" % (key, allowed))
        return value
    return clean


def _topic(what, default):
    def clean(v):
        topic = str(v or "").strip().strip("/")
        if len(topic) > MAX_TOPIC or any(c in topic for c in "+#") or " " in topic:
            raise ValueError("%s: a topic without spaces, + or #" % what)
        return topic or default
    return clean


def _name(v):
    return " ".join(str(v).split())[:MAX_NAME_LENGTH] or DEFAULT_NAME


def _tool_cam(v):
    if v not in TOOL_CAMS:
        raise ValueError("unknown CAM program %s" % v)
    return v


def _telegram_token(v):
    token = str(v or "").strip()
    if token and not re.match(r"^\d+:[\w-]{20,}$", token):
        raise ValueError("that doesn't look like a bot token (123456:ABC-...)")
    return token


def _telegram_chat(v):
    chat = str(v or "").strip()
    if chat and not re.match(r"^-?\d+$", chat):
        raise ValueError("a chat id is a number")
    return chat


def _mqtt_host(v):
    host = str(v or "").strip()
    if host.startswith(("mqtt://", "tcp://")):
        host = host.split("://", 1)[1].rstrip("/")
    if len(host) > MAX_HOST or not re.match(r"^[\w.:\[\]-]*$", host):
        raise ValueError("broker: a host name or IP address, e.g. 192.168.1.10")
    return host


def _mqtt_port(v):
    try:
        port = int(v)
    except (TypeError, ValueError):
        port = 0
    if not 1 <= port <= 65535:
        raise ValueError("port: a number from 1 to 65535 (usually 1883)")
    return port


def _ha_url(v):
    url = str(v or "").strip().rstrip("/")
    if url and not re.match(r"^https?://[^\s/]+(/\S*)?$", url):
        raise ValueError("the address starts with http:// or https://, e.g. http://homeassistant.local:8123")
    return url


def _ha_token(v):
    token = str(v or "").strip()
    if token and not re.match(r"^[\w.-]{20,}$", token):
        raise ValueError("that doesn't look like a long-lived access token")
    return token


def _air_prefix(v):
    prefix = str(v or "").strip().lower().rstrip("_") or AIR_DEFAULT_PREFIX
    if "." not in prefix:
        prefix = "sensor." + prefix
    if not re.match(r"^[a-z_]+\.[a-z0-9_]+$", prefix):
        raise ValueError("an entity id is like sensor.smart_sen55")
    return prefix


def _notify_events(asked):
    """{kind: {"send": bool, "silent": bool}}, only the kinds that changed: merged by save_settings, under its lock."""
    kinds = {kind for kind, _, _ in NOTIFY_EVENTS}
    if not isinstance(asked, dict) or any(k not in kinds or not isinstance(v, dict) for k, v in asked.items()):
        raise ValueError("notify_events: unknown message kind")
    return {kind: {f: bool(rule[f]) for f in ("send", "silent") if f in rule} for kind, rule in asked.items()}


def _camera_changes(data):
    """The camera settings asked for: "camera_list" (every camera, as Settings shows them) and
    "camera_photos" (1, 2...). Returns the settings to save; raises ValueError with what is wrong."""
    if not data.keys() & {"camera_list", "camera_photos"}:
        return {}
    if not app.CAMERA:
        raise ValueError(CONFIG.camera_note or "camera disabled")
    current = camera_entries()
    entries = current
    if "camera_list" in data:
        asked = data["camera_list"]
        if not isinstance(asked, list) or not 1 <= len(asked) <= MAX_CAMERAS or \
                not all(isinstance(c, dict) for c in asked):
            raise ValueError("between 1 and %d cameras" % MAX_CAMERAS)
        if len(asked) < len(current) and any(cam.command for cam in app.CAMERAS[len(asked):]):
            raise ValueError("a camera with a custom command on the server can't be removed")
        for c in asked:
            if c.get("size") not in (None, "") + CAMERA_SIZES or c.get("fps") not in (None, 0, "") + CAMERA_FPS:
                raise ValueError("size: one of %s; frame rate: one of %s" % (", ".join(CAMERA_SIZES), CAMERA_FPS))
        entries = [clean_entry(c, i) for i, c in enumerate(asked)]
    # A device must be one found now, or one already chosen (unplugged for the moment)
    found = {c["path"] for c in list_cameras()} | {e["device"] for e in current} | {c.choice for c in app.CAMERAS}
    for e in entries:
        if e["device"] and e["device"] not in ("auto", "none") and e["device"] not in found:
            raise ValueError("no camera %s" % e["device"])
    # Camera 1 keeps following --camera as long as its device isn't changed here
    if current[0]["device"] is None and entries[0]["device"] == app.CAMERA.choice:
        entries[0]["device"] = None
    photos = data.get("camera_photos", SETTINGS["camera_photos"])
    try:
        photos = int(photos)
    except (TypeError, ValueError):
        photos = 0
    if "camera_photos" in data and not 1 <= photos <= len(entries):
        raise ValueError("the camera for photos is 1 to %d" % len(entries))
    return {"cameras": entries, "camera": entries[0]["device"], "camera_view": any(e["view"] for e in entries),
            "camera_photos": min(max(photos, 1), len(entries))}


def _camera_step(data, h):
    try:
        return _camera_changes(data)
    except ValueError as e:
        raise Refused(str(e), 409 if app.CAMERA is None else 400)


def _files_dir_step(data, h):
    if "files_dir" not in data:
        return {}
    folder = str(data["files_dir"] or "").strip()
    if folder:
        folder = os.path.realpath(os.path.expanduser(folder))
        if not os.path.isdir(folder):
            raise Refused("folder not found: %s" % folder)
        refused = files_dir_refusal(folder)
        if refused:
            log_files.warning("refused %s as the Files folder (asked by %s): %s", folder, h.client_address[0], refused)
            raise Refused("%s: %s" % (folder, refused))
    return {"files_dir": folder or None}   # empty: back to --files-dir


def _topics_step(data, h):
    changes = {}
    for key, what, default in (("mqtt_prefix", "discovery prefix", "homeassistant"), ("mqtt_base", "base topic", "")):
        changes.update(_one(key, _topic(what, default))(data, h))
    return changes


def _steps(*items):
    """Steps from (key, clean) pairs, and steps as they are."""
    return tuple(_one(*item) if isinstance(item, tuple) else item for item in items)


def _shop_devices(v):
    return shop_devices_clean(v, fetch=True)


# In this order the first bad value is the answer, and the settings are saved in this order
STEPS = _steps(
    ("name", _name), _camera_step, _files_dir_step,
    ("tool_shape", bool), ("tool_cam", _tool_cam),
    ("telegram_token", _telegram_token), ("telegram_chat", _telegram_chat),
    ("notify_progress", _one_of_numbers("notify_progress", NOTIFY_PROGRESS_STEPS)),
    ("notify_minutes", _one_of_numbers("notify_minutes", NOTIFY_MINUTES)),
    ("timelapse_interval", _one_of_numbers("timelapse_interval", TIMELAPSE_INTERVALS)),
    ("notify_photos", bool), ("notify_replace", bool), ("timelapse", bool),
    ("mqtt_enabled", bool), ("mqtt_host", _mqtt_host), ("mqtt_port", _mqtt_port),
    ("mqtt_user", lambda v: str(v or "").strip()[:MAX_MQTT_TEXT]),
    ("mqtt_password", lambda v: str(v or "")[:MAX_MQTT_TEXT]),
    _topics_step,
    ("mqtt_machine_every", _one_of_numbers("mqtt_machine_every", MQTT_EVERY)),
    ("mqtt_system_every", _one_of_numbers("mqtt_system_every", MQTT_EVERY)),
    ("ha_url", _ha_url), ("ha_token", _ha_token), ("air_prefix", _air_prefix),
    ("shop_devices", _shop_devices), ("notify_events", _notify_events),
)


def _forget_secrets(changes):
    """A saved secret must not follow a changed address: it would be sent to whatever answers there now (anyone
    on the network could point it at their own computer). Type it again with the new address. Returns what was
    dropped, for the message."""
    removed = []
    if ("ha_url" in changes and changes["ha_url"].lower() != SETTINGS["ha_url"].lower() and SETTINGS["ha_token"]
            and "ha_token" not in changes):
        changes["ha_token"] = ""
        removed.append("Home Assistant token")
    if ("mqtt_host" in changes and changes["mqtt_host"].lower() != SETTINGS["mqtt_host"].lower()
            and SETTINGS["mqtt_password"] and "mqtt_password" not in changes):
        changes["mqtt_password"] = ""
        removed.append("MQTT password")
    return removed


def _tell_telegram(h, moved):
    """The Telegram chat that was in use hears that where the app sends its secrets, or who it answers to, was changed
    (sent now: it needs the bot and chat that are saved now)."""
    if app.NOTIFY and app.NOTIFY.configured() and {"telegram_chat", "telegram_token"} & set(moved):
        app.NOTIFY.send("\U000026a0 <b>The Telegram settings were changed</b> from %s (%s): %s. "
                        "If this was not you, someone on your network changed them." % (
                            html_escape(h.client_address[0]),
                            html_escape(short_agent(h.headers.get("User-Agent"))),
                            " and ".join({"telegram_chat": "the chat", "telegram_token": "the bot token"}[k]
                                         for k in moved if k.startswith("telegram_"))),
                        timeout=5)


def _apply(changes):
    """The settings were saved: each part that uses them starts using them, and says so in the console."""
    if "telegram_token" in changes and app.NOTIFY:
        app.NOTIFY.connect()
        v = app.NOTIFY.view()
        app.HUB.log("info" if v["bot"] or not v["token_set"] else "warn", "Telegram: %s" % (
            "connected as @%s" % v["bot"] if v["bot"] else v["error"] or "off"))
    if app.HA and any(k in changes for k in ("mqtt_enabled", "mqtt_host", "mqtt_port", "mqtt_user", "mqtt_password",
                                             "mqtt_prefix", "mqtt_base")):
        app.HA.settings_changed()
        app.HUB.log("info", "Home Assistant (MQTT): %s" % (
            "connecting to %s" % SETTINGS["mqtt_host"] if app.HA.enabled() else "off"))
    if app.SHOP and changes.keys() & {"ha_url", "ha_token", "shop_devices"}:
        app.SHOP.reconfigure()
        if "shop_devices" in changes:
            app.HUB.log("info", "Shop devices: %s" % (
                ", ".join(d["name"] or d["entity"] for d in changes["shop_devices"]) or "none"))
    if app.AIR and changes.keys() & {"ha_url", "ha_token", "air_prefix"}:
        app.AIR.reconfigure()
        app.HUB.log("info", "Air quality: %s" % ("reading %s from %s" % (SETTINGS["air_prefix"], SETTINGS["ha_url"])
                                                 if app.AIR.configured() else "off"))
    if "cameras" in changes:
        _cameras_changed()
    if "name" in changes:
        app.HUB.log("info", "Machine name: %s" % changes["name"])
    if "tool_shape" in changes or "tool_cam" in changes:
        app.HUB.log("info", "Tool in 3D view: %s" % (
            "from %s tool comments" % TOOL_CAMS[SETTINGS["tool_cam"]] if SETTINGS["tool_shape"] else "standard"))
    if "files_dir" in changes:
        apply_files_dir()
        app.HUB.log("info", "Files folder: %s" % (CONFIG.files_dir or "none"))


def _cameras_changed():
    """Apply the saved camera settings: start, change or stop cameras, and say what changed in the console."""
    def summary():
        many = len(app.CAMERAS) > 1
        return "; ".join("%s: %s%s%s" % (c.name, "custom command" if c.command else c.choice,
                                         "" if c.view else ", not on the dashboard",
                                         ", photos" if many and c is photo_camera() else "") for c in app.CAMERAS)
    before = summary()
    sync_cameras()
    after = summary()
    if after != before:
        app.HUB.log("info", "Camera%s: %s" % ("s" if len(app.CAMERAS) > 1 else "", after))


# ----- the routes -----

def _change(h):
    data = h.json_body()
    if data is None:
        return
    changes = {}
    try:
        for step in STEPS:
            changes.update(step(data, h))
    except Refused as e:
        h.send_json(e.status, {"ok": False, "message": str(e)})
        return
    removed = _forget_secrets(changes)
    # Where the app sends its secrets, and who it answers to: logged as a warning, and the Telegram chat that
    # was in use hears of it
    moved = [k for k in ("ha_url", "mqtt_host", "telegram_chat", "telegram_token")
             if k in changes and changes[k] != SETTINGS[k]]
    _tell_telegram(h, moved)
    try:
        save_settings(changes)
    except OSError as e:
        h.send_json(500, {"ok": False, "message": "could not save settings: %s" % e})
        return
    (LOG.warning if moved else LOG.info)(
        "settings changed from %s: %s", h.client_address[0],
        {k: ("***" if k in SECRETS and v else v) for k, v in changes.items()})
    if removed:
        LOG.warning("the %s was removed: its address changed", " and ".join(removed))
    _apply(changes)
    app.HUB.push()  # push the change to every open dashboard
    h.send_json(200, dict(_view(), message="Saved" if not removed else
                          "Saved. The address changed, so the saved %s was removed: enter it again."
                          % " and ".join(removed)))


def _air_check(h):
    app.AIR.poll()
    h.send_json(200, dict(_view(), message=(
        "Home Assistant: %d sensors read" % len(app.AIR.values) if not app.AIR.error else app.AIR.error)))


def _telegram_test(h):
    result = app.NOTIFY.test() if app.NOTIFY else {"ok": False, "message": "not available"}
    h.send_json(200 if result["ok"] else 409, result)


def setup():
    """Register this feature's routes (observatory/routes.py). Called by server.py."""
    routes.get("/api/settings", lambda h: h.send_json(200, _view()))
    routes.post("/api/settings", _change, slow_ok=True)
    routes.post("/api/air/check", _air_check)
    routes.post("/api/telegram/test", _telegram_test, slow_ok=True)
