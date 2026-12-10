"""Air quality: a Sensirion SEN55 (ESPHome) read from Home Assistant's REST API, shown in the menu's
rings, with Telegram warnings when a value is high."""

import math
import re
import threading
import time
from datetime import datetime
from urllib.parse import quote

from observatory import app
from observatory.ha_api import HA_RETRY, ha_configured, ha_request
from observatory.logs import log_air
from observatory.routes import error_changed, recovered
from observatory.settings import AIR_DEFAULT_PREFIX, SETTINGS, clean_keys
from observatory.util import fmt_duration


AIR_POLL = 10.0          # the SEN55 reports every 10 s
AIR_RESOLVE_EVERY = 300  # look for missing sensors again this often
AIR_STALE = 60.0         # values older than this are shown as old
# Which sensor is which, from the end of its entity id (after "<prefix>_"). ESPHome names them from
# the sensor names, e.g. " PM <2.5µm Weight concentration" -> sensor.smart_sen55_pm_2_5um_weight_concentration.
AIR_MATCH = (("pm1", r"pm_?1(?:_0)?(?:um|_|$)"), ("pm25", r"pm_?2_?5"), ("pm4", r"pm_?4(?:_0)?(?:um|_|$)"),
             ("pm10", r"pm_?10(?:_0)?(?:um|_|$)"), ("temp", r"temp"), ("hum", r"hum"),
             ("voc", r"voc"), ("nox", r"nox"))
# The rings' limits: key -> (amber from, red from). Sent to the pages in view() ("limits": web/nav.js uses them,
# its own copy in AIR_RINGS is only for an older server); the popups' "High" ranges (web/topbar-boot.js AIR_INFO)
# are prose and still carry the red edges: keep them the same.
AIR_LIMITS = {"pm25": (15, 50), "pm10": (45, 100), "voc": (150, 250), "nox": (20, 150)}
# When a value is high, it goes to the Console and to Telegram (Settings > Telegram > Messages: "Air quality high").
# A sensor warns again only after going back below AIR_ALERT_CLEAR of its limit, and not within AIR_ALERT_GAP,
# so a value hovering at the limit (a sanding session) gives one message, not one every 10 s.
AIR_HIGH = (("pm25", "PM2.5", AIR_LIMITS["pm25"][1], " µg/m³", "run the dust extraction and wear a mask"),
            ("pm10", "PM10", AIR_LIMITS["pm10"][1], " µg/m³", "run the dust extraction and wear a mask"),
            ("voc", "VOC index", AIR_LIMITS["voc"][1], "", "ventilate and find the source (finishes, glue, solvents)"),
            ("nox", "NOx index", AIR_LIMITS["nox"][1], "", "ventilate (a gas stove, a fire, fumes?)"))
AIR_ALERT_CLEAR = 0.8
AIR_ALERT_GAP = 30 * 60


def _ha_time(st):
    """When Home Assistant last heard from the sensor for this reading, in seconds since the epoch (0: unknown):
    last_reported (Home Assistant 2024.3+: each report, even of the same value), else last_updated (a change)."""
    for k in ("last_reported", "last_updated"):
        try:
            return datetime.fromisoformat(str(st[k]).replace("Z", "+00:00")).timestamp()
        except (KeyError, TypeError, ValueError):
            continue
    return 0.0


class AirQuality:
    """Polls the air-quality sensors in Home Assistant; `view()` is sent with every state update.
    Reading only (the shop devices, shop.py, are what the app switches)."""

    def __init__(self):
        self.entities = {}     # "pm25" -> entity id
        self.values = {}       # "pm25" -> {"v": float or None, "unit": str}
        self.updated = 0.0     # time of the last successful reading
        self.reported = 0.0    # when the sensor itself last reported, as Home Assistant has it (0: not known)
        self.error = ""
        self.down_since = 0.0  # since when nothing is measured: Home Assistant unreachable, or the sensor offline
        self.resolved = 0.0    # time of the last search for the entities
        self.lost = False      # a sensor answered 404 (renamed or removed): search again
        self.settled = False   # the last two searches found the same sensors: no need to keep looking for more
        self.gen = 0           # +1 on each settings change, so a poll that was running then is dropped
        self.high = {}         # "pm25" -> True while it's high (until it went back below AIR_ALERT_CLEAR)
        self.alerted = {}      # "pm25" -> time of its last warning
        self.lock = threading.Lock()   # one poll at a time
        self.wake = threading.Event()

    def start(self):
        """Start the polling thread (the constructor starts none: server.py calls this once it is set up)."""
        threading.Thread(target=self._run, name="air", daemon=True).start()

    @staticmethod
    def configured():
        """Whether the Home Assistant address and token are set."""
        return ha_configured()

    def reconfigure(self):
        """The URL, token or prefix changed: start over."""
        self.gen += 1
        self.entities, self.values, self.updated, self.error, self.resolved = {}, {}, 0.0, "", 0.0
        self.lost, self.settled = False, False
        self.reported = 0.0
        self.down_since = 0.0
        self.wake.set()

    def _resolve_due(self):
        """Time to search the entities again? When none are known; soon after one answered 404 (renamed or
        removed); and while some are missing (a SEN54 has no NOx), every AIR_RESOLVE_EVERY s until a search
        brings the same set twice in a row, so the whole state list isn't downloaded for ever."""
        if not self.entities:
            return True
        age = time.time() - self.resolved
        if self.lost:
            return age > HA_RETRY
        return len(self.entities) < len(AIR_MATCH) and not self.settled and age > AIR_RESOLVE_EVERY

    def _resolve(self, gen):
        prefix = SETTINGS["air_prefix"] + "_"
        states = ha_request("/api/states")
        if not isinstance(states, list):
            raise RuntimeError("unexpected answer from Home Assistant")
        found = {}
        for eid in sorted(st.get("entity_id", "") for st in states if isinstance(st, dict)):
            if eid.startswith(prefix):
                rest = eid[len(prefix):]
                for key, pattern in AIR_MATCH:
                    if key not in found and re.match(pattern, rest):
                        found[key] = eid
                        break
        if gen != self.gen:   # the settings changed meanwhile: this is for the old prefix
            return
        self.resolved, self.lost = time.time(), False
        if not found:
            raise RuntimeError("no sensors whose id starts with %s" % prefix)
        self.settled = found == self.entities
        if not self.settled:
            log_air.info("sensors: %s", ", ".join("%s=%s" % kv for kv in sorted(found.items())))
        self.entities = found

    def _check_high(self, values):
        """Warn (Console, Telegram) about the sensors that just became high: one message for all of them."""
        now, new = time.time(), []
        for key, label, limit, unit, advice in AIR_HIGH:
            v = (values.get(key) or {}).get("v")
            if v is None:
                continue
            if v >= limit:
                if not self.high.get(key) and now - self.alerted.get(key, 0) >= AIR_ALERT_GAP:
                    new.append({"label": label, "value": round(v), "limit": limit, "unit": unit, "advice": advice})
                    self.alerted[key] = now
                self.high[key] = True
            elif v < limit * AIR_ALERT_CLEAR:
                self.high[key] = False
        if new:
            text = ", ".join("%s %s%s" % (n["label"], n["value"], n["unit"]) for n in new)
            log_air.warning("high: %s", text)
            app.HUB.log("warn", "Air quality high: %s" % text)
            if app.NOTIFY:
                app.NOTIFY.event("air", items=new)

    def poll(self):
        """Read every sensor once. Returns True when it worked."""
        with self.lock:
            gen = self.gen
            if not self.configured():
                self.values, self.error, self.down_since = {}, "", 0.0
                return False
            try:
                if self._resolve_due():
                    self._resolve(gen)
                values, reported = {}, 0.0
                for key, eid in self.entities.items():
                    try:
                        st = ha_request("/api/states/" + quote(eid))
                    except RuntimeError as e:
                        if "HTTP 404" in str(e):   # renamed or removed: search again soon
                            self.lost = True
                            continue
                        raise
                    try:
                        v = float(st.get("state"))
                        v = v if math.isfinite(v) else None
                    except (TypeError, ValueError):
                        v = None   # "unavailable", "unknown"
                    values[key] = {"v": v, "unit": (st.get("attributes") or {}).get("unit_of_measurement", "")}
                    reported = max(reported, _ha_time(st))
                if gen != self.gen:
                    return False
                self.values, self.updated, self.reported = values, time.time(), reported
                self._check_high(values)
                recovered(log_air, self.error, "Home Assistant: reading again")
                self.error = ""
                # The SEN55 off its power or Wi-Fi: Home Assistant still answers, with every reading "unavailable"
                self._down(bool(values) and all(x["v"] is None for x in values.values()),
                           "the sensor is offline (unavailable in Home Assistant)")
                return True
            except RuntimeError as e:
                if gen != self.gen:
                    return False
                error_changed(log_air, self.error, str(e))
                self.error = str(e)
                self._down(True, "no connection to Home Assistant: %s" % e)
                return False

    def _down(self, down, why):
        """Say in the Console (which also goes to the log) when the air stops being measured, and when it is again."""
        if down and not self.down_since:
            self.down_since = time.time()
            app.HUB.log("warn", "Air quality not measured: %s" % why)
        elif not down and self.down_since:
            app.HUB.log("ok", "Air quality measured again (after %s)" % fmt_duration(time.time() - self.down_since))
            self.down_since = 0.0

    def _run(self):
        while True:
            try:
                ok = self.poll()
            except Exception:  # never let a hiccup stop the polling
                log_air.exception("air quality poll failed")
                ok = False
            self.wake.wait(AIR_POLL if ok or not self.configured() else HA_RETRY)
            self.wake.clear()

    def view(self):
        """For the dashboard; None when it isn't set up."""
        if not self.configured():
            return None
        return {"values": self.values, "age": time.time() - self.updated if self.updated else None,
                "limits": AIR_LIMITS, "stale": not self.updated or time.time() - self.updated > AIR_STALE,
                "error": self.error,
                "down_for": time.time() - self.down_since if self.down_since else None,
                # How old the readings are: since the sensor last reported (the newest of its readings in Home
                # Assistant), or since the last poll when Home Assistant gives no time
                "reading_age": time.time() - (self.reported or self.updated) if self.updated else None}

    def settings_view(self):
        """The air sensor settings and what was found, for Settings."""
        return {"url": SETTINGS["ha_url"], "token_set": bool(SETTINGS["ha_token"]), "prefix": SETTINGS["air_prefix"],
                "default_prefix": AIR_DEFAULT_PREFIX, "entities": self.entities, "error": self.error,
                "ok": bool(self.updated) and not self.error, "keys": [k for k, _ in AIR_MATCH]}


# ----- Settings: the check and what follows a change (called by settings_api.py) -----

def _prefix(v):
    prefix = str(v or "").strip().lower().rstrip("_") or AIR_DEFAULT_PREFIX
    if "." not in prefix:
        prefix = "sensor." + prefix
    if not re.match(r"^[a-z_]+\.[a-z0-9_]+$", prefix):
        raise ValueError("an entity id is like sensor.smart_sen55")
    return prefix


def clean_settings(data):
    """The air sensors' entity prefix asked for in `data`, cleaned: {"air_prefix": value}. Raises ValueError."""
    return clean_keys(data, (("air_prefix", _prefix),))


def on_settings_changed(changes):
    """The settings in `changes` were saved: start reading with the new address, token or prefix, and say so in
    the console."""
    if app.AIR and changes.keys() & {"ha_url", "ha_token", "air_prefix"}:
        app.AIR.reconfigure()
        app.HUB.log("info", "Air quality: %s" % ("reading %s from %s" % (SETTINGS["air_prefix"], SETTINGS["ha_url"])
                                                 if app.AIR.configured() else "off"))
