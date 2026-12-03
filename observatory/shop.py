"""Shop devices: switches, lights and fans that Home Assistant knows (a smart plug for the dust extraction,
the lights, an air filter), chosen in Settings > Home Assistant and switched from the dashboard. The app
only switches the devices chosen there, on or off, and sets a fan's preset (an air purifier's Auto, Sleep...)
among those Home Assistant offers: automations belong in Home Assistant."""

import re
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import quote

from observatory import app
from observatory.air import AIR_RETRY
from observatory.ha_api import ha_configured, ha_request
from observatory.logs import LOG, log_shop
from observatory.settings import MAX_NAME_LENGTH, SETTINGS, SETTINGS_FILE


SHOP_DOMAINS = ("switch", "light", "fan", "input_boolean")
SHOP_ICONS = ("plug", "fan", "light", "air", "vacuum")   # web/topbar-boot.js SHOP_ICONS draws them
# ...or any Material Design Icon, named as in Home Assistant ("mdi:saw-blade"). Its drawing (the SVG path) is
# downloaded once from the icon set's npm package and saved with the device ("path"), so the pages need neither
# the internet nor the whole set: state.shop and Settings send it along, and the pages draw it filled.
SHOP_MDI = re.compile(r"^mdi:[a-z0-9]+(?:-[a-z0-9]+)*$")
SHOP_PATH = re.compile(r"^[MmLlHhVvCcSsQqTtAaZz0-9 .,eE+-]{1,12000}$")   # SVG path data, nothing else
MDI_SOURCES = ("https://cdn.jsdelivr.net/npm/@mdi/svg/svg/%s.svg", "https://unpkg.com/@mdi/svg/svg/%s.svg")
MDI_CACHE = {}           # "mdi:saw-blade" -> its path, downloaded since the server started
SHOP_MAX = 12
SHOP_POLL = 5.0          # the devices' state is read this often
SHOP_FAST = 1.0          # ...and this often for SHOP_FAST_FOR seconds after a switch, until it shows
SHOP_FAST_FOR = 8.0
SHOP_ENTITY = re.compile(r"^(%s)\.[a-z0-9_]+$" % "|".join(SHOP_DOMAINS))
SHOP_PRESETS_MAX = 12    # a fan's preset modes shown (attribute preset_modes), each at most SHOP_PRESET_LEN long
SHOP_PRESET_LEN = 40


def fan_presets(attrs):
    """A fan's preset modes and the current one, from its Home Assistant attributes: ([str], str or None)."""
    modes = attrs.get("preset_modes")
    modes = [m for m in modes if isinstance(m, str) and 0 < len(m) <= SHOP_PRESET_LEN][:SHOP_PRESETS_MAX] \
        if isinstance(modes, list) else []
    mode = attrs.get("preset_mode")
    return modes, mode if isinstance(mode, str) and mode in modes else None


def mdi_path(icon):
    """The drawing (SVG path data, on a 24 x 24 grid) of a Material Design Icon such as "mdi:saw-blade".
    Raises ValueError (no such icon) or RuntimeError (can't download it)."""
    if not SHOP_MDI.match(icon):
        raise ValueError("an icon is named like mdi:saw-blade")
    if icon in MDI_CACHE:
        return MDI_CACHE[icon]
    error = None
    for source in MDI_SOURCES:
        req = urllib.request.Request(source % icon[4:], headers={"User-Agent": "PlanetCNC-Observatory"})
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                svg = r.read(65536).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise ValueError("there is no icon called %s (see pictogrammers.com/library/mdi)" % icon)
            error = "HTTP %d" % e.code
            continue
        except (urllib.error.URLError, OSError) as e:
            error = getattr(e, "reason", e)
            continue
        m = re.search(r'<path[^>]*\sd="([^"]+)"', svg)
        if not m or not SHOP_PATH.match(m.group(1)):
            error = "not an icon"
            continue
        MDI_CACHE[icon] = m.group(1)
        return m.group(1)
    raise RuntimeError("cannot download the icon %s (%s): is the Pi online?" % (icon, error))


def load_shop_devices():
    """Check the shop devices just loaded from settings.json (after load_settings)."""
    try:
        SETTINGS["shop_devices"] = shop_devices_clean(SETTINGS["shop_devices"])
    except ValueError as e:
        LOG.warning("shop devices in %s: %s - none used", SETTINGS_FILE, e)
        SETTINGS["shop_devices"] = []


def shop_devices_clean(value, fetch=False):
    """The device list from Settings, checked: [{"entity", "name", "icon"}, plus "path" for an mdi: icon].
    The drawing of an mdi: icon is the one saved before for it, else (with `fetch`, when saving Settings)
    downloaded; a device loaded from the file whose drawing is missing gets the plug. Raises ValueError."""
    if not isinstance(value, list):
        raise ValueError("shop_devices: a list")
    known = dict(MDI_CACHE)   # the drawings at hand: downloaded, or saved with a device
    for d in value if not fetch else SETTINGS["shop_devices"] or []:
        if isinstance(d, dict) and SHOP_MDI.match(str(d.get("icon") or "")) and SHOP_PATH.match(str(d.get("path") or "")):
            known.setdefault(d["icon"], d["path"])
    out, seen = [], set()
    for d in value:
        if not isinstance(d, dict):
            raise ValueError("shop_devices: a list of devices")
        entity = str(d.get("entity") or "").strip().lower()
        if not SHOP_ENTITY.match(entity):
            raise ValueError("%s: only a switch, light, fan or input_boolean can be a shop device" % (entity or "?"))
        if entity in seen:
            continue
        seen.add(entity)
        icon, path = str(d.get("icon") or "").strip().lower(), ""
        if SHOP_MDI.match(icon):
            path = known.get(icon, "")
            if not path and fetch:
                try:
                    path = known[icon] = mdi_path(icon)
                except RuntimeError as e:
                    raise ValueError(str(e))
            if not path:
                icon = "plug"
        elif icon not in SHOP_ICONS:
            icon = "plug"
        out.append(dict({"entity": entity, "name": " ".join(str(d.get("name") or "").split())[:MAX_NAME_LENGTH],
                         "icon": icon}, **({"path": path} if path else {})))
    if len(out) > SHOP_MAX:
        raise ValueError("at most %d shop devices" % SHOP_MAX)
    return out


class ShopDevices:
    """Reads the shop devices' state from Home Assistant (`view()` goes with every state update) and switches
    them on and off."""

    def __init__(self):
        # entity id -> {"state": "on"/"off"/"unavailable"/..., "name": str, "pct": int or None,
        #               "presets": [str] (a fan's preset modes, else []), "preset": str or None}
        self.states = {}
        self.updated = 0.0
        self.error = ""
        self.fast_until = 0.0
        self.gen = 0
        self.lock = threading.Lock()
        self.wake = threading.Event()
        threading.Thread(target=self._run, name="shop", daemon=True).start()

    @staticmethod
    def devices():
        return SETTINGS["shop_devices"] or []

    def reconfigure(self):
        self.gen += 1
        self.states, self.updated, self.error = {}, 0.0, ""
        self.wake.set()

    def poll(self):
        with self.lock:
            gen, devices = self.gen, self.devices()
            if not ha_configured() or not devices:
                self.states, self.error = {}, ""
                return False
            try:
                states = {}
                for d in devices:
                    eid = d["entity"]
                    try:
                        st = ha_request("/api/states/" + quote(eid)) or {}
                    except RuntimeError as e:
                        if "HTTP 404" not in str(e):
                            raise
                        states[eid] = {"state": "missing", "name": "", "pct": None, "presets": [], "preset": None}
                        continue
                    attrs = st.get("attributes") or {}
                    fan = eid.startswith("fan.")
                    pct = attrs.get("percentage") if fan else None
                    presets, preset = fan_presets(attrs) if fan else ([], None)
                    states[eid] = {"state": str(st.get("state") or "unknown"),
                                   "name": str(attrs.get("friendly_name") or ""),
                                   "pct": round(pct) if isinstance(pct, (int, float)) else None,
                                   "presets": presets, "preset": preset}
                if gen != self.gen:
                    return False
                changed = states != self.states or self.error
                self.states, self.updated = states, time.time()
                if self.error:
                    log_shop.info("Home Assistant: reading again")
                self.error = ""
            except RuntimeError as e:
                if gen != self.gen:
                    return False
                changed = str(e) != self.error
                if changed:
                    log_shop.warning("%s", e)
                self.error = str(e)
        if changed:
            with app.HUB.cond:
                app.HUB.state_seq += 1   # show it on every open dashboard now, not with the next update
                app.HUB.cond.notify_all()
        return not self.error

    def _run(self):
        while True:
            try:
                ok = self.poll()
            except Exception:  # never let a hiccup stop the polling
                log_shop.exception("shop devices poll failed")
                ok = False
            fast = time.time() < self.fast_until
            self.wake.wait(SHOP_FAST if fast else SHOP_POLL if ok or not self.devices() else AIR_RETRY)
            self.wake.clear()

    def switch(self, entity, on):
        """Turn a shop device on or off. Raises ValueError (not a shop device) or RuntimeError (Home Assistant)."""
        device = next((d for d in self.devices() if d["entity"] == entity), None)
        if not device:
            raise ValueError("%s isn't a shop device (Settings > Home Assistant)" % entity)
        if not ha_configured():
            raise RuntimeError("Home Assistant isn't set up")
        domain = entity.split(".", 1)[0]
        ha_request("/api/services/%s/%s" % (domain, "turn_on" if on else "turn_off"), {"entity_id": entity})
        self.fast_until = time.time() + SHOP_FAST_FOR
        self.wake.set()
        return device["name"] or self.states.get(entity, {}).get("name") or entity

    def set_preset(self, entity, preset):
        """Set a shop fan's preset mode (one of those Home Assistant lists for it); a fan that is off is turned on
        in it. Raises ValueError (not a shop fan, or not one of its presets) or RuntimeError (Home Assistant).
        Returns the device's name."""
        device = next((d for d in self.devices() if d["entity"] == entity), None)
        if not device:
            raise ValueError("%s isn't a shop device (Settings > Home Assistant)" % entity)
        if not ha_configured():
            raise RuntimeError("Home Assistant isn't set up")
        presets = self.states.get(entity, {}).get("presets") or []
        if not presets:
            raise ValueError("%s has no presets in Home Assistant" % entity)
        if preset not in presets:
            raise ValueError("%s has no preset %s (it has: %s)" % (entity, preset or '""', ", ".join(presets)))
        service = "turn_on" if self.states.get(entity, {}).get("state") == "off" else "set_preset_mode"
        ha_request("/api/services/fan/" + service, {"entity_id": entity, "preset_mode": preset})
        self.fast_until = time.time() + SHOP_FAST_FOR
        self.wake.set()
        return device["name"] or self.states.get(entity, {}).get("name") or entity

    def view(self):
        """For the dashboard; None when there are no devices or no Home Assistant."""
        devices = self.devices()
        if not ha_configured() or not devices:
            return None
        blank = {"presets": []}
        return {"devices": [dict(d, name=d["name"] or self.states.get(d["entity"], {}).get("name") or d["entity"],
                                 **{k: self.states.get(d["entity"], blank).get(k)
                                    for k in ("state", "pct", "presets", "preset")})
                            for d in devices],
                "error": self.error, "read": bool(self.updated)}

    @staticmethod
    def choices():
        """The switches, lights and fans Home Assistant has, for Settings. Raises RuntimeError."""
        states = ha_request("/api/states")
        if not isinstance(states, list):
            raise RuntimeError("unexpected answer from Home Assistant")
        out = []
        for st in states:
            eid = st.get("entity_id", "") if isinstance(st, dict) else ""
            if SHOP_ENTITY.match(eid):
                attrs = st.get("attributes") or {}
                icon = str(attrs.get("icon") or "")   # the icon chosen for it in Home Assistant, if any
                out.append({"entity": eid, "name": str(attrs.get("friendly_name") or ""),
                            "state": str(st.get("state") or ""), "icon": icon if SHOP_MDI.match(icon) else ""})
        return sorted(out, key=lambda e: (e["name"] or e["entity"]).lower())   # Settings groups them by kind
