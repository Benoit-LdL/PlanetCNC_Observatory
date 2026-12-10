"""Shop devices: switches, lights and fans that Home Assistant knows (a smart plug for the dust extraction,
the lights, an air filter), chosen in Settings > Home Assistant and switched from the dashboard. The app
only switches the devices chosen there, on or off, and sets a fan's preset (an air purifier's Auto, Sleep...)
among those Home Assistant offers.

Each device can also follow the jobs (Settings): turned on (a fan in a chosen preset) when a job starts, and
turned off when it ends or some minutes after. A job is what Telegram reports as one (Hub._mark_job): homing,
jogging and MDI moves don't count. Switching a device by hand while it waits to be turned off cancels that.
The wait is kept in memory only: a restart of the server meanwhile forgets it. Anything more belongs in
Home Assistant (the machine's MQTT entities)."""

import queue
import re
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import quote

from observatory import app
from observatory.ha_api import HA_RETRY, ha_configured, ha_request
from observatory.logs import LOG, log_shop
from observatory.routes import error_changed, recovered
from observatory.settings import MAX_NAME_LENGTH, SETTINGS, SETTINGS_FILE, clean_keys, save_settings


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
JOB_OFF_MAX = 240        # minutes: the longest wait after a job before a device is turned off
JOB_OFF_RETRY = 60       # s: a turn-off Home Assistant refused is tried again this much later...
JOB_OFF_TRIES = 10       # ...this many times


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


def shop_devices_clean(value, fetch=False, wanted=None):
    """The device list from Settings, checked: [{"entity", "name", "icon"}, plus "path" for an mdi: icon].
    The drawing of an mdi: icon is the one saved before for it, else (with `fetch`, when saving Settings)
    downloaded; a device loaded from the file whose drawing is missing gets the plug. With `wanted` (a dict) the
    download is not done here: the device gets the plug for now and {entity: icon} says what to download later
    (see fill_icons). Raises ValueError."""
    if not isinstance(value, list):
        raise ValueError("shop_devices: a list")
    known = dict(MDI_CACHE)   # the drawings at hand: downloaded, or saved with a device
    for d in value if not fetch else SETTINGS["shop_devices"] or []:
        if (isinstance(d, dict) and SHOP_MDI.match(str(d.get("icon") or ""))
                and SHOP_PATH.match(str(d.get("path") or ""))):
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
            if not path and fetch and wanted is not None:
                wanted[entity] = icon
            elif not path and fetch:
                try:
                    path = known[icon] = mdi_path(icon)
                except RuntimeError as e:
                    raise ValueError(str(e))
            if not path:
                icon = "plug"
        elif icon not in SHOP_ICONS:
            icon = "plug"
        out.append(dict({"entity": entity, "name": " ".join(str(d.get("name") or "").split())[:MAX_NAME_LENGTH],
                         "icon": icon}, **({"path": path} if path else {}), **job_rule_clean(entity, d)))
    if len(out) > SHOP_MAX:
        raise ValueError("at most %d shop devices" % SHOP_MAX)
    return out


def fill_icons(wanted):
    """Download the drawings of the mdi: icons in `wanted` ({entity: icon}), which were saved with the plug for
    the time being (see shop_devices_clean), and save them with their devices. One that can't be downloaded stays
    the plug, and the console says why. Runs on its own thread (start_fill_icons)."""
    for entity, icon in wanted.items():
        try:
            path = mdi_path(icon)
        except (ValueError, RuntimeError) as e:
            log_shop.warning("icon %s for %s: %s", icon, entity, e)
            if app.HUB:
                app.HUB.log("warn", "Shop devices: %s (%s stays a plug)" % (e, entity))
            continue
        devices = [dict(d) for d in SETTINGS["shop_devices"]]
        for d in devices:
            if d.get("entity") == entity and d.get("icon") == "plug" and not d.get("path"):
                d["icon"], d["path"] = icon, path
                break
        else:
            continue   # the device is gone, or has another icon by now
        try:
            save_settings({"shop_devices": devices})
        except OSError as e:
            log_shop.warning("icon %s for %s: could not save: %s", icon, entity, e)
            continue
        log_shop.info("icon %s downloaded for %s", icon, entity)
        if app.HUB:
            app.HUB.push()   # the dashboard's top bar draws it now


def start_fill_icons(wanted):
    """fill_icons(wanted) on a new daemon thread, so that saving Settings doesn't wait for the icon downloads."""
    if wanted:
        threading.Thread(target=fill_icons, args=(dict(wanted),), name="shop-icons", daemon=True).start()


def job_rule_clean(entity, d):
    """A device's job automation, checked: {"job_on": bool, "job_preset": str (a fan's preset to turn on in, ""
    for none), "job_off": minutes after a job ends to turn it off (0: at once) or None (left as it is)}."""
    preset = str(d.get("job_preset") or "").strip() if entity.startswith("fan.") else ""
    if len(preset) > SHOP_PRESET_LEN:
        raise ValueError("%s: a preset name is at most %d characters" % (entity, SHOP_PRESET_LEN))
    off = d.get("job_off")
    if off is not None and off != "":
        try:
            off = int(off)
        except (TypeError, ValueError):
            raise ValueError("%s: minutes after the job, a whole number" % entity)
        if not 0 <= off <= JOB_OFF_MAX:
            raise ValueError("%s: turned off at most %d minutes after the job" % (entity, JOB_OFF_MAX))
    else:
        off = None
    return {"job_on": bool(d.get("job_on")), "job_preset": preset, "job_off": off}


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
        # The job automations: job starts and ends from the state hook, done by their own thread
        self.events = queue.Queue()
        self.off_at = {}   # entity -> {"t": time.time() to turn it off, "tries": failed tries so far}

    def start(self):
        """Start the polling and automation threads (the constructor starts none: server.py calls this once it
        is set up)."""
        threading.Thread(target=self._run, name="shop", daemon=True).start()
        threading.Thread(target=self._auto, name="shop-auto", daemon=True).start()

    @staticmethod
    def devices():
        """The shop devices chosen in Settings."""
        return SETTINGS["shop_devices"] or []

    def reconfigure(self):
        """The devices or the Home Assistant address changed: forget the read states and read them again."""
        self.gen += 1
        self.states, self.updated, self.error = {}, 0.0, ""
        self.wake.set()
        self.events.put("settings")   # a device waiting to be turned off may no longer be one

    def poll(self):
        """Read the devices' state from Home Assistant once; False when nothing is set up or it failed."""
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
                recovered(log_shop, self.error, "Home Assistant: reading again")
                self.error = ""
            except RuntimeError as e:
                if gen != self.gen:
                    return False
                changed = error_changed(log_shop, self.error, str(e))
                self.error = str(e)
        if changed:
            app.HUB.push()   # show it on every open dashboard now, not with the next update
        return not self.error

    def _run(self):
        while True:
            try:
                ok = self.poll()
            except Exception:  # never let a hiccup stop the polling
                log_shop.exception("shop devices poll failed")
                ok = False
            fast = time.time() < self.fast_until
            self.wake.wait(SHOP_FAST if fast else SHOP_POLL if ok or not self.devices() else HA_RETRY)
            self.wake.clear()

    def switch(self, entity, on):
        """Turn a shop device on or off. Raises ValueError (not a shop device) or RuntimeError (Home Assistant)."""
        device = next((d for d in self.devices() if d["entity"] == entity), None)
        if not device:
            raise ValueError("%s isn't a shop device (Settings > Home Assistant)" % entity)
        if not ha_configured():
            raise RuntimeError("Home Assistant isn't set up")
        self._call(entity, on)
        if self.off_at.pop(entity, None):   # switched by hand: the job automation leaves it to them
            log_shop.info("%s switched by hand: not turned off after the job", entity)
            self._kick_view()
        return self.name(device)

    def name(self, device):
        """The name to show for a device: the one chosen in Settings, else Home Assistant's, else its entity id."""
        return device["name"] or self.states.get(device["entity"], {}).get("name") or device["entity"]

    def _call(self, entity, on, preset=""):
        """Turn a device on (a fan in `preset`, if given) or off in Home Assistant. Raises RuntimeError."""
        domain = entity.split(".", 1)[0]
        if on and preset:
            service = "set_preset_mode" if self.states.get(entity, {}).get("state") == "on" else "turn_on"
            ha_request("/api/services/fan/" + service, {"entity_id": entity, "preset_mode": preset})
        else:
            ha_request("/api/services/%s/%s" % (domain, "turn_on" if on else "turn_off"), {"entity_id": entity})
        self.fast_until = time.time() + SHOP_FAST_FOR
        self.wake.set()

    # ----- the job automations -----

    def on_state(self, old, new):
        """State hook (observatory/routes.py), with the hub's lock held: only queue. A job already running when
        the server starts (old is {}) counts as starting: its devices are turned on."""
        job, was = bool(new.get("job")), bool(old.get("job"))
        if job != was:
            self.events.put("start" if job else "end")

    def _auto(self):
        while True:
            due = min((w["t"] for w in list(self.off_at.values())), default=None)
            try:
                kind = self.events.get(timeout=None if due is None else max(0.0, due - time.time()))
            except queue.Empty:
                kind = "timer"
            try:
                if kind == "start":
                    self._job_start()
                elif kind == "end":
                    self._job_end()
                elif kind == "settings":
                    rules = {d["entity"]: d for d in self.devices()}
                    for eid in list(self.off_at):
                        if rules.get(eid, {}).get("job_off") is None:
                            self.off_at.pop(eid, None)
                    self._kick_view()
                self._turn_off_due()
            except Exception:  # never let a hiccup stop the automations
                log_shop.exception("shop automation (%s) failed", kind)

    @staticmethod
    def _say(kind, text):
        """A line for the dashboard's Console (and the log)."""
        if app.HUB:
            app.HUB.log(kind, text)
        else:
            log_shop.info("%s", text)

    def _job_start(self):
        for d in self.devices():
            if self.off_at.pop(d["entity"], None) and not d.get("job_on"):
                self._say("info", "%s: another job started, left on" % self.name(d))
            if not d.get("job_on") or not ha_configured():
                continue
            preset = d.get("job_preset") or ""
            st = self.states.get(d["entity"], {})
            if preset and st.get("presets") and preset not in st["presets"]:
                self._say("warn", "%s has no preset %s in Home Assistant: turned on as it was" % (self.name(d), preset))
                preset = ""
            if st.get("state") == "on" and (not preset or st.get("preset") == preset):
                continue   # already as asked
            try:
                self._call(d["entity"], True, preset)
                self._say("info", "%s turned on%s: job started" % (self.name(d), " in " + preset if preset else ""))
            except RuntimeError as e:
                self._say("warn", "Could not turn %s on for the job: %s" % (self.name(d), e))
        self._kick_view()

    def _job_end(self):
        now = time.time()
        for d in self.devices():
            minutes = d.get("job_off")
            if minutes is None or not ha_configured() or self.states.get(d["entity"], {}).get("state") == "off":
                continue
            self.off_at[d["entity"]] = {"t": now + minutes * 60, "tries": 0}
            if minutes:
                self._say("info", "%s turns off in %d min: job ended" % (self.name(d), minutes))
        self._kick_view()

    def _turn_off_due(self):
        now, changed = time.time(), False
        rules = {d["entity"]: d for d in self.devices()}
        for eid, wait in list(self.off_at.items()):
            if wait["t"] > now:
                continue
            d = rules.get(eid)
            if not d or not ha_configured() or self.states.get(eid, {}).get("state") == "off":
                self.off_at.pop(eid, None)   # gone from Settings, or already off
                changed = True
                continue
            try:
                self._call(eid, False)
            except RuntimeError as e:
                wait["tries"] += 1
                if wait["tries"] >= JOB_OFF_TRIES:
                    self.off_at.pop(eid, None)
                    changed = True
                    self._say("err", "Could not turn %s off after the job: %s - gave up" % (self.name(d), e))
                else:
                    wait["t"] = now + JOB_OFF_RETRY
                    if wait["tries"] == 1:
                        self._say("warn", "Could not turn %s off after the job: %s - trying again every minute"
                                  % (self.name(d), e))
                continue
            if self.off_at.pop(eid, None) is not None:
                changed = True
                self._say("info", "%s turned off: %s" % (
                    self.name(d), "%d min after the job" % d["job_off"] if d.get("job_off") else "job ended"))
        if changed:
            self._kick_view()

    @staticmethod
    def _kick_view():
        """Show a change of the automations (a wait to turn off) on every open dashboard now."""
        if app.HUB:
            app.HUB.push()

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
        self._call(entity, True, preset)
        return self.name(device)

    def view(self):
        """For the dashboard; None when there are no devices or no Home Assistant."""
        devices = self.devices()
        if not ha_configured() or not devices:
            return None
        blank = {"presets": []}
        return {"devices": [dict(d, name=self.name(d),
                                 off_at=(self.off_at.get(d["entity"]) or {}).get("t"),   # turned off then (after a job)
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
                            "state": str(st.get("state") or ""), "icon": icon if SHOP_MDI.match(icon) else "",
                            "presets": fan_presets(attrs)[0] if eid.startswith("fan.") else []})
        return sorted(out, key=lambda e: (e["name"] or e["entity"]).lower())   # Settings groups them by kind


# ----- Settings: the check and what follows a change (called by settings_api.py) -----

_wanted = {}   # {entity: icon}: the mdi: icons the last check of Settings left to download (fill_icons)


def _devices(v):
    global _wanted
    _wanted = {}
    return shop_devices_clean(v, fetch=True, wanted=_wanted)


def clean_settings(data):
    """"shop_devices" in `data`, checked: {"shop_devices": [...]}. An mdi: icon whose drawing isn't known yet is
    saved as the plug and downloaded afterwards (on_settings_changed). Raises ValueError."""
    return clean_keys(data, (("shop_devices", _devices),))


def on_settings_changed(changes):
    """The settings in `changes` were saved: the devices read Home Assistant again, and the icons still missing
    are downloaded in the background."""
    global _wanted
    if app.SHOP and changes.keys() & {"ha_url", "ha_token", "shop_devices"}:
        app.SHOP.reconfigure()
        if "shop_devices" in changes:
            app.HUB.log("info", "Shop devices: %s" % (
                ", ".join(d["name"] or d["entity"] for d in changes["shop_devices"]) or "none"))
    if "shop_devices" in changes:
        wanted, _wanted = _wanted, {}
        start_fill_icons(wanted)
