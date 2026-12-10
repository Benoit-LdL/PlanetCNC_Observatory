"""The Raspberry Pi's health: CPU, RAM, temperature, disk, power (Linux only), its network, and made-up
values for the demo on a computer that isn't a Pi."""

import logging
import math
import os
import re
import shutil
import subprocess
import time

from observatory import app
from observatory.logs import log_system, start_loop
from observatory.util import lan_address, read_text


PROC_STAT = "/proc/stat"
PROC_MEMINFO = "/proc/meminfo"
PROC_UPTIME = "/proc/uptime"
THERMAL_ZONE = "/sys/class/thermal/thermal_zone0/temp"
THROTTLED_FILE = "/sys/devices/platform/soc/soc:firmware/get_throttled"   # the firmware flags, as vcgencmd gives them
PROC_NET_ROUTE = "/proc/net/route"
PROC_NET_WIRELESS = "/proc/net/wireless"
SYS_NET = "/sys/class/net"
# Disk warnings (the root file system: logs, timelapses, uploads): low, then full, by share used or GB left
DISK_LOW, DISK_LOW_GB = 0.90, 2.0
DISK_FULL, DISK_FULL_GB = 0.95, 0.5
# Power/temperature warnings: a changed level must last this many samples (2 s each) before it counts, and
# Telegram hears of a change at most this often (s) unless it gets worse
PI_HOLD = 3
PI_NOTIFY_EVERY = 900
PI_TEMP_RANK = {None: 0, "warm": 1, "hot": 2}


class SystemStats:
    """Samples the Pi's health every few seconds; `latest` is sent with every state update."""

    def __init__(self, interval=2.0):
        self.interval = interval
        self.latest = None
        self._last_cpu = None
        self._throttled = None
        self._throttle_checked = float("-inf")   # time.monotonic() of the last vcgencmd call
        self._levels = {}   # last reported level per warning, so each change is logged once
        self._seen = {}     # power/temperature: (level, samples in a row) of a change not yet held long enough
        self._text = {}     # power/temperature: the wording of the current level
        self._told = {}     # power/temperature: (level, time.monotonic()) of the last message to Telegram

    def start(self):
        """Start the sampling thread (server.py calls this once)."""
        start_loop("pi-health", self._step, self.interval, log=log_system)

    @staticmethod
    def available():
        return os.path.exists(PROC_STAT)

    def _step(self):
        self.latest = self._sample()
        self._warn(self.latest)

    def _pi_level(self, key, level, text):
        """Power and temperature: as _level, but a changed level must last PI_HOLD samples before it counts,
        and Telegram is told of a change at most every PI_NOTIFY_EVERY s (at once if it gets worse), so a value
        hovering at a threshold or a flickering supply doesn't send message after message. A change it
        wasn't told of stays pending until it may be."""
        now, current = time.monotonic(), self._levels.get(key)
        if level == current:
            self._seen.pop(key, None)
            self._text[key] = text   # the latest wording, for a message that has to wait
        else:
            seen = self._seen.get(key)
            count = seen[1] + 1 if seen and seen[0] == level else 1
            self._seen[key] = (level, count)
            if count >= PI_HOLD:
                del self._seen[key]
                log_system.log(logging.WARNING if level else logging.INFO, text)
                self._levels[key], self._text[key] = level, text
        level = self._levels.get(key)
        told = self._told.get(key)   # (level, when) of the last message
        if told is None and level is None:
            return
        told_level = told[0] if told else None
        if level != told_level and app.NOTIFY:
            if key == "temp":
                worse = PI_TEMP_RANK[level] > PI_TEMP_RANK[told_level]
            else:
                worse = bool((level or 0) & ~(told_level or 0))   # a power flag that wasn't there
            if not told or worse or now - told[1] >= PI_NOTIFY_EVERY:
                self._told[key] = (level, now)
                app.NOTIFY.event("pi", text=self._text[key])

    def _level(self, key, level, text):
        """Log `text` when the level of `key` changes (None = all fine)."""
        if key in ("power", "temp"):
            return self._pi_level(key, level, text)
        if self._levels.get(key) == level:
            return
        if level or key in self._levels:
            log_system.log(logging.WARNING if level else logging.INFO, text)
            # Disk: told when it gets worse (fine -> low -> full), not when space is being freed (full -> low)
            if key == "disk" and level and not (level == "low" and self._levels.get(key) == "full"):
                if app.NOTIFY:
                    app.NOTIFY.event("disk", text=text)
                if app.HUB:
                    app.HUB.log("err" if level == "full" else "warn", text)
        self._levels[key] = level

    def _warn(self, s):
        t = s.get("throttled")
        if t is not None:
            now = t & 0xF   # what is happening now (the "since boot" bits aren't)
            self._level("power", now or None, "Pi power/temperature: " + (power_text(now) if now else "back to normal")
                        + " (vcgencmd get_throttled = 0x%x)" % t)
        temp = s.get("temp")
        if temp is not None:
            # Hysteresis: warm from 75 \u00b0C until below 72, hot from 80 \u00b0C until below 77
            was = self._levels.get("temp")
            level = ("hot" if temp >= 80 or (was == "hot" and temp >= 77) else
                     "warm" if temp >= 75 or (was in ("warm", "hot") and temp >= 72) else None)
            self._level("temp", level, "Pi temperature %.0f \u00b0C%s" % (
                temp, " - the Pi slows itself down from 80 \u00b0C" if level else ""))
        if s.get("mem_total"):
            used = s["mem_used"] / s["mem_total"]
            self._level("mem", "high" if used >= 0.9 else None, "Pi memory %.0f %% used" % (used * 100))
        if s.get("disk_total"):
            used = s["disk_used"] / s["disk_total"]
            free = (s["disk_total"] - s["disk_used"]) / 1024 ** 3
            level = ("full" if used >= DISK_FULL or free < DISK_FULL_GB else
                     "low" if used >= DISK_LOW or free < DISK_LOW_GB else None)
            self._level("disk", level, "Pi disk %.0f %% full, %.1f GB free%s" % (used * 100, free, {
                "full": " - timelapses and uploads may fail: delete old timelapses or files",
                "low": " - time to clear out old timelapses or files"}.get(level, "")))

    def _cpu_percent(self):
        with open(PROC_STAT) as f:
            vals = [int(v) for v in f.readline().split()[1:]]
        idle, total = vals[3] + (vals[4] if len(vals) > 4 else 0), sum(vals)  # idle + iowait
        prev, self._last_cpu = self._last_cpu, (idle, total)
        if not prev or total == prev[1]:
            return None
        return 100.0 * (1 - (idle - prev[0]) / (total - prev[1]))

    def _sample(self):
        s = {"cpu": self._cpu_percent()}
        mem = {}
        with open(PROC_MEMINFO) as f:
            for line in f:
                key, _, rest = line.partition(":")
                mem[key] = int(rest.split()[0]) * 1024
        if "MemTotal" in mem and "MemAvailable" in mem:
            s["mem_total"] = mem["MemTotal"]
            s["mem_used"] = mem["MemTotal"] - mem["MemAvailable"]
        try:
            with open(THERMAL_ZONE) as f:
                s["temp"] = int(f.read().strip()) / 1000.0
        except (OSError, ValueError):
            s["temp"] = None
        try:
            du = shutil.disk_usage("/")
            s["disk_total"], s["disk_used"] = du.total, du.used
        except OSError:
            pass
        try:
            with open(PROC_UPTIME) as f:
                s["uptime"] = float(f.read().split()[0])
        except (OSError, ValueError):
            pass
        s["throttled"] = self._get_throttled()
        s["power"] = power_status(s["throttled"])
        return s

    _vcgencmd = None

    def _get_throttled(self):
        """Raspberry Pi firmware flags (under-voltage, throttling), checked every 10 s: from the kernel's file when
        it has one (the same flags, no process to start), else from `vcgencmd get_throttled`."""
        if time.monotonic() - self._throttle_checked >= 10.0:
            self._throttle_checked = time.monotonic()
            try:
                with open(THROTTLED_FILE) as f:
                    self._throttled = int(f.read().strip(), 16)   # "50005" (no 0x)
                return self._throttled
            except (OSError, ValueError):
                pass   # not on this kernel: vcgencmd
            if self._vcgencmd is None:   # looked up once ("" = not on this computer)
                self._vcgencmd = shutil.which("vcgencmd") or ""
            exe = self._vcgencmd
            if exe:
                try:
                    out = subprocess.run([exe, "get_throttled"], capture_output=True, text=True, timeout=3).stdout
                    self._throttled = int(out.strip().split("=")[1], 16)  # "throttled=0x50005"
                except (OSError, subprocess.SubprocessError, ValueError, IndexError):
                    self._throttled = None
        return self._throttled


class DemoStats:
    """--demo on a computer that isn't a Pi: made-up Pi health, so the rings have something to show."""

    def __init__(self):
        self.started = time.time() - 2 * 86400 - 7 * 3600

    @property
    def latest(self):
        t = time.time()
        gb = 1024 ** 3
        return {"cpu": 18 + 8 * math.sin(t / 7), "mem_total": 8 * gb,
                "mem_used": int((1.9 + 0.1 * math.sin(t / 30)) * gb),
                "temp": 52 + 3 * math.sin(t / 20), "disk_total": 58 * gb, "disk_used": 11 * gb,
                "uptime": t - self.started, "throttled": 0, "power": power_status(0)}


def network_info():
    """The network the Pi reaches the home network through (its default route): interface,
    address, MAC and, on WiFi, network name, signal and link details."""
    info = {"interface": None, "ip": None, "mac": None, "ssid": None, "wifi_dbm": None, "wifi_quality": None,
            "wifi_freq": None, "wifi_bitrate": None}
    best = None
    for line in read_text(PROC_NET_ROUTE).splitlines()[1:]:
        f = line.split()  # Iface Destination Gateway Flags RefCnt Use Metric ...
        try:
            if len(f) >= 7 and f[1] == "00000000" and int(f[3], 16) & 1 and (best is None or int(f[6]) < best[0]):
                best = int(f[6]), f[0]
        except ValueError:
            continue
    address = lan_address()
    info["ip"] = None if address == "localhost" else address
    if not best:
        return info
    iface = info["interface"] = best[1]
    info["mac"] = read_text(os.path.join(SYS_NET, iface, "address")).strip() or None
    for line in read_text(PROC_NET_WIRELESS).splitlines()[2:]:
        name, _, rest = line.partition(":")
        if name.strip() == iface:
            try:
                dbm = float(rest.split()[2].rstrip("."))  # status, link, level (dBm), noise
            except (ValueError, IndexError):
                break
            info["wifi_dbm"] = round(dbm)
            # -100 dBm and below = 0 %, -50 dBm and above = 100 %, as most systems show it.
            info["wifi_quality"] = max(0, min(100, round(2 * (dbm + 100))))
    if info["wifi_dbm"] is not None:
        iw = shutil.which("iw", path=os.environ.get("PATH", "") + os.pathsep + "/usr/sbin:/sbin")
        if iw:
            try:
                out = subprocess.run([iw, "dev", iface, "link"], capture_output=True, text=True, timeout=3).stdout
            except (OSError, subprocess.SubprocessError):
                out = ""
            for key, pattern in (("ssid", r"^\s*SSID:\s*(.+)$"), ("wifi_freq", r"^\s*freq:\s*([\d.]+)"),
                                 ("wifi_bitrate", r"^\s*tx bitrate:\s*([\d.]+)")):
                m = re.search(pattern, out, re.M)
                if m:
                    info[key] = m.group(1).strip() if key == "ssid" else float(m.group(1))
    return info


def power_status(t):
    """vcgencmd get_throttled flags as {"level": "err" / "warn" / "", "code": id, "text": words}, None when
    unknown. The one place that decodes them: the menu's lightning mark and the Pi popup (state.system.power,
    web/nav.js), MQTT and the log all say it this way. Bits: 0 under-voltage, 1 frequency capped, 2 throttled,
    3 soft temperature limit;
    16-19: the same "has happened since boot"."""
    if t is None:
        return None
    level, code, text = (("err", "undervolt", "Under-voltage!") if t & 0x1
                         else ("warn", "throttled", "Throttled") if t & 0x6
                         else ("warn", "temp_limit", "Temperature limit") if t & 0x8
                         else ("warn", "undervolt_boot", "Under-voltage since boot") if t & 0x10000
                         else ("warn", "throttled_boot", "Throttled since boot") if t & 0xE0000
                         else ("", "ok", "Power OK"))
    return {"level": level, "code": code, "text": text}


def power_text(t):
    """The words of power_status, None when unknown."""
    status = power_status(t)
    return status["text"] if status else None


_BOOT = []   # the kernel's boot time, read once: it doesn't change until the next boot


def boot_time():
    if _BOOT:
        return _BOOT[0]
    for line in read_text(PROC_STAT).splitlines():
        if line.startswith("btime "):
            try:
                _BOOT.append(int(line.split()[1]))
                return _BOOT[0]
            except (ValueError, IndexError):
                break
    up = ((app.SYSTEM.latest if app.SYSTEM else None) or {}).get("uptime")
    return None if up is None else int((time.time() - up) // 60 * 60)
