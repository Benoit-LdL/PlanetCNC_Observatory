"""Home Assistant over MQTT: with MQTT discovery the machine shows up in Home Assistant as a device by
itself, no YAML. Set up in Settings > Home Assistant > MQTT. (The air quality and the shop devices use
Home Assistant's REST API instead: ha_api.py.)

Topics (<base> = Settings' base topic, "planetcnc_observatory/<this Pi's host name>"):
    <base>/status                 online / offline: the server (last will)
    <base>/bridge                 online / offline: TNG and its bridge
    <base>/<entity>               the current value (retained)
    <base>/<entity>/attributes    more about it (JSON, retained)
It only reports: nothing in Home Assistant can move, start or stop the machine.
"""

import bisect
import json
import re
import select
import socket
import threading
import time
from datetime import datetime

from observatory import app
from observatory.app import CONFIG
from observatory.logs import log_mqtt
from observatory.pi import boot_time, network_info, power_text
from observatory.routes import error_changed
from observatory.settings import SETTINGS, clean_keys, numeric_choice
from observatory.tuning import program_operations
from observatory.util import job_name, lan_address


MQTT_KEEPALIVE = 60
MQTT_TIMEOUT = 10.0
MQTT_STABLE = 60           # a session that lasted this many seconds counts as having worked (resets the retry delay)
MQTT_EVERY = (1, 2, 5, 10, 30, 60, 120, 300)   # choices for the update intervals in Settings
MQTT_REFUSED = {1: "the broker doesn't speak MQTT 3.1.1", 2: "the broker refused the client id",
                3: "the broker is unavailable", 4: "wrong user name or password",
                5: "not authorised: check the user name and password"}


class MqttError(Exception):
    """The broker closed the connection, refused us, or stopped answering."""
    pass


class MqttClient:
    """Just enough MQTT 3.1.1 for Home Assistant, from the standard library: connect with a
    retained last will, publish (QoS 0), subscribe, keep alive. Used from one thread."""

    def __init__(self, host, port, client_id, user="", password="", will=None):
        self.buf = b""
        self.next_id = 1
        self.last_sent = self.last_recv = self.last_ping = time.time()
        flags, payload = 0x02, self._str(client_id)          # clean session
        if will:
            flags |= 0x04 | 0x20                              # a will, retained, QoS 0
            payload += self._str(will[0]) + self._str(will[1])
        if user:
            flags |= 0x80
            payload += self._str(user)
            if password:
                flags |= 0x40
                payload += self._str(password)
        self.sock = socket.create_connection((host, port), timeout=MQTT_TIMEOUT)
        try:
            self._send(0x10, self._str("MQTT") + bytes([4, flags]) + MQTT_KEEPALIVE.to_bytes(2, "big") + payload)
            first, body = self.read()
            if first != 0x20 or len(body) < 2:
                raise MqttError("no MQTT answer: is that the broker's MQTT port?")
            if body[1]:
                raise MqttError(MQTT_REFUSED.get(body[1], "the broker refused the connection (code %d)" % body[1]))
        except socket.timeout:
            self.sock.close()
            raise MqttError("no MQTT answer: is that the broker's MQTT port?") from None
        except BaseException:
            self.sock.close()
            raise

    @staticmethod
    def _str(text):
        data = text.encode("utf-8") if isinstance(text, str) else bytes(text)
        return len(data).to_bytes(2, "big") + data

    def _send(self, first, body=b""):
        n, length = len(body), bytearray()
        while True:
            n, digit = n >> 7, n & 0x7F
            length.append(digit | (0x80 if n else 0))
            if not n:
                break
        self.sock.sendall(bytes([first]) + bytes(length) + body)
        self.last_sent = time.time()

    def _recv(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise MqttError("the broker closed the connection")
            self.buf += chunk
        data, self.buf = self.buf[:n], self.buf[n:]
        return data

    def read(self):
        """The next packet from the broker: (first byte, body)."""
        first = self._recv(1)[0]
        length = shift = 0
        while True:
            b = self._recv(1)[0]
            length |= (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                break
            if shift > 21:
                raise MqttError("garbled packet from the broker")
        body = self._recv(length)
        self.last_recv = time.time()
        return first, body

    def waiting(self, timeout):
        """Wait up to `timeout` seconds for something from the broker; True when it came."""
        return bool(self.buf) or bool(select.select([self.sock], [], [], timeout)[0])

    @staticmethod
    def parse_publish(first, body):
        """A PUBLISH packet -> (topic, payload)."""
        n = int.from_bytes(body[:2], "big")
        start = 2 + n + (2 if first & 0x06 else 0)  # QoS 1 and 2 carry a packet id
        return body[2:2 + n].decode("utf-8", "replace"), body[start:]

    def publish(self, topic, payload, retain=True):
        """Publish `payload` to `topic` (retained by default)."""
        data = payload.encode("utf-8") if isinstance(payload, str) else payload
        self._send(0x30 | (1 if retain else 0), self._str(topic) + data)

    def subscribe(self, topic):
        """Subscribe to `topic` (QoS 0)."""
        pid, self.next_id = self.next_id, self.next_id % 65535 + 1
        self._send(0x82, pid.to_bytes(2, "big") + self._str(topic) + b"\x00")

    def keep_alive(self):
        """Ping the broker when it's due; MqttError when the broker stopped answering. Pings go out when
        nothing was sent for half the keepalive (the broker must hear from us), and also when nothing came
        in for that long: publishes (QoS 0) get no answer, so while values are sent all the time only the
        answer to a ping shows the broker is still there. Without that second rule the connection was
        dropped as dead every 1.5 x keepalive while values kept going out."""
        now = time.time()
        if now - self.last_recv > MQTT_KEEPALIVE * 1.5:
            raise MqttError("no answer from the broker for %d s" % (MQTT_KEEPALIVE * 1.5))
        quiet = now - self.last_recv >= MQTT_KEEPALIVE / 2 and now - self.last_ping >= MQTT_KEEPALIVE / 2
        if now - self.last_sent >= MQTT_KEEPALIVE / 2 or quiet:
            self._send(0xC0)  # PINGREQ
            self.last_ping = now

    def close(self, clean=True):
        """clean=False drops the connection, so the broker sends the last will."""
        try:
            if clean:
                self._send(0xE0)  # DISCONNECT
        except OSError:
            pass
        self.sock.close()


def _iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(t))


def _r(v, digits=1):
    return None if v is None else round(v, digits) if digits else int(round(v))


STATUS_WORDS = ["Offline", "Idle", "Running", "Paused", "E-stop"]


class HaEntity:
    """One Home Assistant entity. group: "now" = sent as soon as it changes, "machine" = at
    most every Settings' machine interval, "system" = every system interval."""

    def __init__(self, key, component, name, icon, group, machine=False, **extra):
        self.key, self.component, self.name, self.icon, self.group = key, component, name, icon, group
        self.machine = machine     # unavailable while TNG (the bridge) is offline
        self.extra = extra


def _sensor(key, name, icon, group, unit=None, device_class=None, state_class="measurement", **kw):
    extra = dict(kw)
    if unit:
        extra.update(unit_of_measurement=unit, state_class=state_class)
    if device_class:
        extra["device_class"] = device_class
    return HaEntity(key, "sensor", name, icon, group, **extra)


HA_ENTITIES = [
    # The machine
    _sensor("status", "Status", "mdi:state-machine", "now", device_class="enum", options=STATUS_WORDS),
    HaEntity("job", "binary_sensor", "Job running", "mdi:play-circle-outline", "now", machine=True,
             device_class="running", payload_on="ON", payload_off="OFF"),
    _sensor("program", "Program", "mdi:file-code-outline", "now", machine=True),
    _sensor("operation", "Operation", "mdi:cog-play-outline", "now", machine=True),
    _sensor("progress", "Progress", "mdi:progress-clock", "machine", "%", machine=True, suggested_display_precision=0),
    _sensor("operation_progress", "Operation progress", "mdi:progress-wrench", "machine", "%", machine=True,
            suggested_display_precision=0),
    _sensor("time_left", "Time left", "mdi:timer-sand", "machine", "min", "duration", machine=True,
            suggested_display_precision=0),
    _sensor("job_time", "Job time", "mdi:timer-outline", "machine", "min", "duration", machine=True,
            suggested_display_precision=0),
    _sensor("tool", "Tool", "mdi:screwdriver", "now", machine=True),
    _sensor("spindle", "Spindle speed", "mdi:fan", "machine", "rpm", machine=True, suggested_display_precision=0),
    # No device class: Home Assistant's "speed" doesn't take mm/min.
    _sensor("feed", "Feed rate", "mdi:speedometer", "machine", "mm/min", machine=True, suggested_display_precision=0),
    # The Raspberry Pi, as the rings at the bottom of the menu, and its network
    _sensor("cpu_use", "CPU use", "mdi:cpu-64-bit", "system", "%", entity_category="diagnostic",
            suggested_display_precision=0),
    _sensor("ram_use", "RAM use", "mdi:memory", "system", "%", entity_category="diagnostic",
            suggested_display_precision=0),
    _sensor("cpu_temperature", "CPU temperature", "mdi:thermometer", "system", "°C", "temperature",
            entity_category="diagnostic", suggested_display_precision=0),
    _sensor("disk_use", "Disk use", "mdi:harddisk", "system", "%", entity_category="diagnostic",
            suggested_display_precision=0),
    _sensor("power", "Power", "mdi:flash", "system", entity_category="diagnostic"),
    _sensor("last_boot", "Last boot", "mdi:clock-start", "system", device_class="timestamp",
            entity_category="diagnostic"),
    _sensor("ip_address", "IP address", "mdi:ip-network", "system", entity_category="diagnostic"),
    _sensor("mac_address", "MAC address", "mdi:network-outline", "system", entity_category="diagnostic"),
    _sensor("wifi_network", "WiFi network", "mdi:wifi-settings", "system", entity_category="diagnostic"),
    _sensor("wifi_signal", "WiFi signal", "mdi:wifi", "system", "dBm", "signal_strength",
            entity_category="diagnostic"),
    _sensor("wifi_quality", "WiFi quality", "mdi:wifi-strength-3", "system", "%", entity_category="diagnostic"),
    # This app's own version against GitHub (the System page's update check); only when updates work
    HaEntity("software", "update", "Software", "mdi:update", "app", entity_category="diagnostic"),
    _sensor("installed_version", "Installed version", "mdi:source-commit", "app", entity_category="diagnostic"),
    _sensor("commits_behind", "Commits behind", "mdi:source-branch-sync", "app", "commits",
            entity_category="diagnostic", suggested_display_precision=0),
]
HA_COMMITS_MAX = 50        # the Commits behind sensor lists at most this many new commits as an attribute
HA_SUMMARY_MAX = 255       # Home Assistant's limit for an update entity's release summary


def iso_date(epoch):
    """A commit's date for Home Assistant: ISO 8601 with the local offset (as git's %cI), None when unknown."""
    return datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="seconds") if epoch else None


def release_summary(commits):
    """The new commits' subjects, one per line, within Home Assistant's 255 characters."""
    lines, used = [], 0
    for k, c in enumerate(commits):
        line = "- " + c["subject"]
        more = "\n…and %d more" % (len(commits) - k)
        if used + len(line) + 1 + (len(more) if k + 1 < len(commits) else 0) > HA_SUMMARY_MAX:
            lines.append(more.strip())
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)[:HA_SUMMARY_MAX]


class HomeAssistant:
    """Publishes the machine and the Pi to Home Assistant through an MQTT broker (Settings > Home Assistant > MQTT).
    One thread: connects, announces the entities (MQTT discovery), then once a second sends
    what changed, each value no more often than its group's interval allows."""

    def __init__(self, http_port):
        self.node = re.sub(r"[^a-z0-9]+", "_", socket.gethostname().lower()).strip("_") or "planetcnc"
        self.http_port = http_port
        self.wake = threading.Event()
        self.restart = False          # the settings changed: reconnect with the new ones
        self.connected = False
        self.error = ""
        self.base = ""
        self.announced = None         # (device name, base, prefix) the discovery was sent with
        self.config_topics = set()    # the discovery topics holding a config on the broker, to clear when they go
        self.system_at = 0.0          # when the system and app values were last read (they change slowly)
        self.sent = {}                # entity key -> (state, attributes json, time sent)
        self.bridge_sent = None
        self.ops = ("", [], [], 0)   # (program id, program_operations(), their first lines, line count)
        self.network = ({}, 0.0)      # (network_info(), when)

    def start(self):
        """Start the publisher thread (the constructor starts none: server.py calls this once it is set up)."""
        threading.Thread(target=self._run, name="mqtt", daemon=True).start()

    # ----- settings -----

    @staticmethod
    def enabled():
        """Whether MQTT is switched on and has a broker address."""
        return bool(SETTINGS["mqtt_enabled"] and SETTINGS["mqtt_host"])

    def default_base(self):
        """The base topic used when Settings has none: planetcnc_observatory/<host name>."""
        return "planetcnc_observatory/" + self.node

    @staticmethod
    def entities():
        """The entities to announce: the software ones only when this install can update itself."""
        return [e for e in HA_ENTITIES if e.group != "app" or app.UPDATER]

    def base_topic(self):
        """The base topic in use: Settings' or the default, without slashes at the ends."""
        return (SETTINGS["mqtt_base"] or self.default_base()).strip("/")

    def settings_changed(self):
        """The settings changed: reconnect with the new ones."""
        self.restart = True
        self.wake.set()

    def view(self):
        """The MQTT settings and connection state for Settings (the password only as password_set)."""
        return {"enabled": bool(SETTINGS["mqtt_enabled"]), "host": SETTINGS["mqtt_host"], "port": SETTINGS["mqtt_port"],
                "user": SETTINGS["mqtt_user"], "password_set": bool(SETTINGS["mqtt_password"]),
                "prefix": SETTINGS["mqtt_prefix"], "base": SETTINGS["mqtt_base"], "base_default": self.default_base(),
                "machine_every": SETTINGS["mqtt_machine_every"], "system_every": SETTINGS["mqtt_system_every"],
                "every_choices": list(MQTT_EVERY), "connected": self.connected, "error": self.error,
                "entities": len(self.entities())}

    # ----- the connection -----

    def _run(self):
        backoff = 5
        while True:
            self.restart = False
            if not self.enabled():
                self.connected, self.error = False, ""
                self.wake.wait()
                self.wake.clear()
                continue
            started = time.time()
            try:
                self._session()
                backoff = 5
            except (OSError, MqttError) as e:
                if self.connected and time.time() - started > MQTT_STABLE:
                    backoff = 5    # the session worked for a while: the first retry after this drop is quick
                error = str(e) or e.__class__.__name__
                if isinstance(e, socket.gaierror):
                    error = "unknown broker address %s" % SETTINGS["mqtt_host"]
                elif isinstance(e, ConnectionRefusedError):
                    error = "nothing answers on %s port %s" % (SETTINGS["mqtt_host"], SETTINGS["mqtt_port"])
                if self.connected:
                    app.HUB.log("warn", "Home Assistant: MQTT connection lost (%s)" % error)
                error_changed(log_mqtt, self.error, error, "%s; trying again in %d s", backoff)
                self.connected, self.error = False, error
            except Exception:  # keep trying whatever happens
                log_mqtt.exception("unexpected error")
                self.connected, self.error = False, "unexpected error, see the log"
            if self.restart:
                continue
            self.wake.wait(backoff)
            self.wake.clear()
            backoff = min(backoff * 2, 300)

    def _session(self):
        self.base = self.base_topic()
        status = self.base + "/status"
        ha_status = SETTINGS["mqtt_prefix"].strip("/") + "/status"
        client = MqttClient(SETTINGS["mqtt_host"], int(SETTINGS["mqtt_port"]), "planetcnc_observatory_" + self.node,
                            SETTINGS["mqtt_user"], SETTINGS["mqtt_password"], will=(status, "offline"))
        try:
            log_mqtt.info("connected to %s:%s, topics %s/...", SETTINGS["mqtt_host"], SETTINGS["mqtt_port"], self.base)
            app.HUB.log("ok", "Home Assistant: connected to the MQTT broker %s" % SETTINGS["mqtt_host"])
            self.connected, self.error = True, ""
            client.subscribe(ha_status)
            self._announce(client)
            while not self.restart:
                if client.waiting(1.0):
                    first, body = client.read()
                    if first & 0xF0 == 0x30:
                        topic, payload = MqttClient.parse_publish(first, body)
                        if topic == ha_status and payload.strip() == b"online":
                            log_mqtt.info("Home Assistant (re)started: announcing again")
                            self._announce(client)
                    continue
                client.keep_alive()
                self._publish(client)
            if not self.enabled():   # switched off: take the entities out of Home Assistant too
                self._clear_configs(client, set(self.config_topics))
            client.publish(status, "offline")   # stopping cleanly: the broker only sends the will on a lost connection
            client.close()
            self.connected = False
            log_mqtt.info("disconnected (settings changed)")
        except BaseException:
            client.close(clean=False)
            raise

    # ----- what Home Assistant gets -----

    def _device(self):
        return {"identifiers": ["planetcnc_observatory_" + self.node], "name": SETTINGS["name"],
                "manufacturer": "PlanetCNC Observatory", "model": "PlanetCNC TNG machine",
                "sw_version": CONFIG.version or "unknown",
                "configuration_url": "http://%s:%d/" % (lan_address(), self.http_port)}

    def _announce(self, client):
        """Send the discovery configs, then every value (Home Assistant may have just started)."""
        prefix = SETTINGS["mqtt_prefix"].strip("/")
        device = self._device()
        topics = set()
        for e in self.entities():
            topic = "%s/%s" % (self.base, e.key)
            config = {"name": e.name, "unique_id": "planetcnc_observatory_%s_%s" % (self.node, e.key),
                      "icon": e.icon, "state_topic": topic, "device": device,
                      "availability": [{"topic": self.base + "/status"}]}
            if e.machine:
                config["availability"].append({"topic": self.base + "/bridge"})
                config["availability_mode"] = "all"
            if e.component == "sensor":
                config["json_attributes_topic"] = topic + "/attributes"
            config.update(e.extra)
            config_topic = self._config_topic(prefix, e)
            client.publish(config_topic, json.dumps(config))
            topics.add(config_topic)
        # An empty retained config removes an entity: the ones left out now (no updater, another prefix).
        gone = {self._config_topic(prefix, e) for e in HA_ENTITIES} - topics
        self._clear_configs(client, (self.config_topics - topics) | gone)
        self.config_topics = topics
        client.publish(self.base + "/status", "online")
        self.announced = (SETTINGS["name"], self.base, prefix)
        self.sent, self.bridge_sent, self.system_at = {}, None, 0.0
        self._publish(client)

    def _config_topic(self, prefix, e):
        return "%s/%s/%s/%s/config" % (prefix, e.component, self.node, e.key)

    def _clear_configs(self, client, topics):
        for topic in sorted(topics):
            client.publish(topic, b"")
        self.config_topics -= topics

    def _publish(self, client):
        if self.announced[0] != SETTINGS["name"]:   # the machine was renamed: tell Home Assistant
            self._announce(client)
            return
        now = time.time()
        every = {"now": 0, "machine": SETTINGS["mqtt_machine_every"], "system": SETTINGS["mqtt_system_every"],
                 "app": SETTINGS["mqtt_system_every"]}
        values, bridge = self._values(now)
        if bridge != self.bridge_sent:
            client.publish(self.base + "/bridge", bridge)
            self.bridge_sent = bridge
        for e in self.entities():
            if e.key not in values:
                continue
            state, attrs = values[e.key]
            payload = "None" if state is None else state if isinstance(state, str) else json.dumps(state)
            attrs = json.dumps(attrs, sort_keys=True) if attrs is not None else None
            last = self.sent.get(e.key)
            if last and (last[:2] == (payload, attrs) or now - last[2] < every[e.group] - 0.5):
                continue
            if attrs is not None and (not last or last[1] != attrs):
                client.publish("%s/%s/attributes" % (self.base, e.key), attrs)
            client.publish("%s/%s" % (self.base, e.key), payload)
            self.sent[e.key] = (payload, attrs, now)

    def operation(self, line):
        """(number, count, name, first line, first line of the next one) of the operation the
        program is at, or None."""
        program = app.HUB.get_program()
        pid, text = program["id"], program["text"]
        if self.ops[0] != pid:  # read each program once
            ops = program_operations(text)
            self.ops = (pid, ops, [o[0] for o in ops], text.count("\n") + 1)
        _, ops, starts, count = self.ops
        k = bisect.bisect_right(starts, line) - 1
        if k < 0:
            return None
        end = starts[k + 1] if k + 1 < len(ops) else count + 1
        return k + 1, len(ops), ops[k][1], ops[k][0], end

    def _values(self, now):
        """{entity key: (state, attributes)} and the bridge's availability."""
        s = app.HUB.machine()   # just the machine's fields: snapshot() would run every feature's state function
        with app.HUB.cond:
            started = app.HUB.job_started
        online = s["bridge_online"]
        v = self._machine_values(s, started, now)
        if now - self.system_at < SETTINGS["mqtt_system_every"] - 0.5:   # not due yet: _publish skips these
            return v, "online" if online else "offline"
        self.system_at = now
        v.update(self._system_values(now))
        if app.UPDATER:
            v.update(self._software())
        return v, "online" if online else "offline"

    def _machine_values(self, s, started, now):
        """The machine's entities (status, job, tool...) from its state `s`."""
        online, job = s["bridge_online"], bool(s.get("job"))
        status = ("Offline" if not online else "E-stop" if s.get("estop") else "Paused" if s.get("paused")
                  else "Running" if s.get("running") else "Idle")
        line, total = int(s.get("line") or 0), int(s.get("line_count") or 0)
        op = self.operation(line) if job and total else None
        left = s.get("time_to_end")
        inch = 25.4 if s.get("units") == "in" else 1.0
        tool = int(s.get("tool") or 0)
        return {
            "status": (status, None),
            "job": ("ON" if job else "OFF", None),
            "program": (job_name(s["file"]) if s.get("file") else None, {"path": s.get("file") or ""}),
            "operation": (op[2] if op else None,
                          {"number": op[0], "count": op[1], "first_line": op[3]} if op else {}),
            "progress": (_r(100.0 * line / total) if job and total else None,
                         {"line": line, "line_count": total} if job and total else {}),
            "operation_progress": (_r(max(0.0, min(100.0, 100.0 * (line - op[3]) / max(1, op[4] - op[3]))))
                                   if op else None, None),
            "time_left": (_r(left / 60.0) if job and left is not None and left >= 0 else None, None),
            "job_time": (_r((now - started) / 60.0) if job and started else None, None),
            "tool": (("T%d" % tool + (" " + s["tool_name"] if s.get("tool_name") else "")) if tool else None,
                     {"number": tool, "diameter": s.get("tool_diameter") or None}),
            "spindle": (_r(s.get("spindle") or 0, 0), None),
            "feed": (_r((s.get("feed") or 0) * inch, 0), None),
        }

    def _system_values(self, now):
        """The Pi's entities (CPU, memory, disk, network...), read every mqtt_system_every seconds."""
        sys_ = (app.SYSTEM.latest if app.SYSTEM else None) or {}
        net, when = self.network
        if now - when >= max(5, SETTINGS["mqtt_system_every"] - 1):
            try:
                net = network_info()
            except Exception:  # leave the network sensors as they were
                log_mqtt.exception("reading the network details failed")
            self.network = (net, now)

        def pct(used, total):
            return _r(100.0 * sys_[used] / sys_[total]) if sys_.get(total) else None

        boot = boot_time()
        return {
            "cpu_use": (_r(sys_.get("cpu")), None),
            "ram_use": (pct("mem_used", "mem_total"),
                        {"total_mb": int(sys_["mem_total"] / 2**20)} if sys_.get("mem_total") else {}),
            "cpu_temperature": (_r(sys_.get("temp")), None),
            "disk_use": (pct("disk_used", "disk_total"),
                         {"total_gb": round(sys_["disk_total"] / 2**30, 1)} if sys_.get("disk_total") else {}),
            "power": (power_text(sys_.get("throttled")),
                      {"throttled": "0x%x" % sys_["throttled"]} if sys_.get("throttled") is not None else {}),
            "last_boot": (_iso(boot) if boot else None, None),
            "ip_address": (net.get("ip"), {"interface": net.get("interface")}),
            "mac_address": (net.get("mac"), {"interface": net.get("interface")}),
            "wifi_network": (net.get("ssid"), None),
            "wifi_signal": (net.get("wifi_dbm"), {k: net.get("wifi_" + k) for k in ("freq", "bitrate")
                                                  if net.get("wifi_" + k) is not None}),
            "wifi_quality": (net.get("wifi_quality"), None),
        }

    @staticmethod
    def _software():
        """The installed version, how far GitHub is ahead and its new commits (the System page's check)."""
        u = app.UPDATER.status()
        cur, latest, commits = u.get("current") or {}, u.get("latest") or {}, u.get("commits") or []
        known = bool(cur) and not u.get("error")
        checked = _iso(u["checked"]) if u.get("checked") else None
        web = u.get("web_url")
        update = {"installed_version": cur.get("sha"), "latest_version": (latest or cur).get("sha") if known else None,
                  "title": "PlanetCNC Observatory", "release_summary": release_summary(commits) if commits else None,
                  "release_url": ("%s/compare/%s...%s" % (web, cur["sha"], latest["sha"]) if commits
                                  else "%s/commit/%s" % (web, cur["sha"])) if web and known else None}
        return {
            "software": (update, None),
            "installed_version": (cur.get("sha"), {"subject": cur.get("subject"), "date": iso_date(cur.get("date")),
                                                   "branch": u.get("branch")} if cur else {}),
            "commits_behind": (len(commits) if known else None,
                               {"commits": ["%s %s" % (c["sha"], c["subject"]) for c in commits[:HA_COMMITS_MAX]],
                                "more": max(0, len(commits) - HA_COMMITS_MAX), "latest_version": latest.get("sha"),
                                "checked": checked, "error": u.get("error") or None} if cur else {}),
        }


# ----- Settings: the checks and what follows a change (called by settings_api.py) -----

MAX_MQTT_TEXT = 200       # characters of the MQTT user and password
MAX_TOPIC = 120           # ... of an MQTT topic
MAX_HOST = 253            # ... of a host name


def _topic(what, default):
    def clean(v):
        topic = str(v or "").strip().strip("/")
        if len(topic) > MAX_TOPIC or any(c in topic for c in "+#") or " " in topic:
            raise ValueError("%s: a topic without spaces, + or #" % what)
        return topic or default
    return clean


def _host(v):
    host = str(v or "").strip()
    if host.startswith(("mqtt://", "tcp://")):
        host = host.split("://", 1)[1].rstrip("/")
    if len(host) > MAX_HOST or not re.match(r"^[\w.:\[\]-]*$", host):
        raise ValueError("broker: a host name or IP address, e.g. 192.168.1.10")
    return host


def _port(v):
    try:
        port = int(v)
    except (TypeError, ValueError):
        port = 0
    if not 1 <= port <= 65535:
        raise ValueError("port: a number from 1 to 65535 (usually 1883)")
    return port


_SETTINGS_CHECKS = (
    ("mqtt_enabled", bool), ("mqtt_host", _host), ("mqtt_port", _port),
    ("mqtt_user", lambda v: str(v or "").strip()[:MAX_MQTT_TEXT]),
    ("mqtt_password", lambda v: str(v or "")[:MAX_MQTT_TEXT]),
    ("mqtt_prefix", _topic("discovery prefix", "homeassistant")), ("mqtt_base", _topic("base topic", "")),
    ("mqtt_machine_every", numeric_choice(MQTT_EVERY, "mqtt_machine_every")),
    ("mqtt_system_every", numeric_choice(MQTT_EVERY, "mqtt_system_every")),
)


def clean_settings(data):
    """The Home Assistant (MQTT) settings asked for in `data`, cleaned: {key: value}. The intervals must be one of
    MQTT_EVERY. Raises ValueError with what to enter."""
    return clean_keys(data, _SETTINGS_CHECKS)


def on_settings_changed(changes):
    """The settings in `changes` were saved: reconnect to the broker with the new ones, and say so in the console."""
    if app.HA and any(k in changes for k in ("mqtt_enabled", "mqtt_host", "mqtt_port", "mqtt_user", "mqtt_password",
                                             "mqtt_prefix", "mqtt_base")):
        app.HA.settings_changed()
        app.HUB.log("info", "Home Assistant (MQTT): %s" % (
            "connecting to %s" % SETTINGS["mqtt_host"] if app.HA.enabled() else "off"))
