"""The System page: the Pi's OS packages (apt), reboot / shut down, the start-up and shut-down notices,
and the host details. Running apt and the power commands as root needs a sudoers rule;
tools/setup-sudo.sh writes it. Without it the page still shows what can be upgraded, but can't install
or reboot."""

import hashlib
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections import deque

from observatory import app
from observatory.app import APP_DIR, DATA_DIR, DEV_MODE
from observatory.bridge import BRIDGE_PROTOCOL
from observatory.logs import log_system, log_update, start_loop
from observatory.settings import SETTINGS, TNG_PROFILE
from observatory.util import SingleFlight, html_escape, lan_address, read_json, read_text, write_json


APT_GET = "/usr/bin/apt-get"
SYSTEMCTL = "/usr/bin/systemctl"
# Exactly these command lines are allowed by tools/setup-sudo.sh (sudo compares the arguments).
SUDO_APT_UPDATE = [APT_GET, "update"]
SUDO_APT_UPGRADE = [APT_GET, "-y", "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold",
                    "upgrade"]
SUDO_POWER = {"reboot": [SYSTEMCTL, "reboot"], "poweroff": [SYSTEMCTL, "poweroff"]}
OS_CHECK_EVERY = 6 * 3600
OS_UPDATE_WAIT = 300      # how long a check waits for apt-get update before it answers without it
OS_UPGRADE_WARN = 3600    # an upgrade running this long is reported (never killed)
APT_LISTS = "/var/lib/apt/lists"
REBOOT_REQUIRED = "/var/run/reboot-required"
C_LOCALE = dict(os.environ, LANG="C", LC_ALL="C")


def sudo_allowed(cmd):
    """True if this user may run exactly `cmd` through sudo without a password."""
    if os.geteuid() == 0:
        return True
    try:
        return subprocess.run(["sudo", "-n", "-l", *cmd], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def as_root(cmd):
    return cmd if os.geteuid() == 0 else ["sudo", "-n", *cmd]


class OsPackages:
    """Raspberry Pi OS package updates through apt: what can be upgraded, and upgrading it."""

    INST = re.compile(r"^Inst (\S+) \[([^\]]+)\] \((\S+)")

    def __init__(self):
        self.lock = threading.Lock()
        self.info = {"checked": None, "packages": [], "error": ""}
        # The running or last upgrade: {running, started, ended, exit, output, seq, who}; seq counts the output
        # lines, so a page can tell it has not changed.
        self.job = None
        self.flight = SingleFlight()   # one apt-get update at a time, see check()
        self.stray = None   # an apt-get update that outlived its time limit and is left to finish

    def start(self):
        """Start the 6-hourly check (server.py calls this once)."""
        start_loop("os-check", self._auto_check, OS_CHECK_EVERY, log=log_update, first_wait=30)

    @staticmethod
    def available():
        return (sys.platform.startswith("linux") and os.path.exists(APT_GET)
                and (os.geteuid() == 0 or bool(shutil.which("sudo"))))

    def count(self):
        with self.lock:
            return len(self.info.get("packages") or [])

    def _stray_running(self):
        proc = self.stray
        return proc is not None and proc.poll() is None

    def refresh(self, update_lists):
        """Find the upgradable packages; with update_lists, first fetch the package lists (apt-get update).
        An apt-get update is never killed (sudo can't be signalled, and a killed apt may leave a lock or a
        half-written list): after the time limit the check reports it and the update finishes by itself."""
        info = {"error": "", "checked": self.info.get("checked"),
                "can_update": sudo_allowed(SUDO_APT_UPDATE), "can_upgrade": sudo_allowed(SUDO_APT_UPGRADE),
                "can_power": all(sudo_allowed(c) for c in SUDO_POWER.values())}
        try:
            if update_lists and info["can_update"]:
                proc = subprocess.Popen(as_root(SUDO_APT_UPDATE), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True, errors="replace", env=C_LOCALE)
                try:
                    out, err = proc.communicate(timeout=OS_UPDATE_WAIT)
                except subprocess.TimeoutExpired:
                    self.stray = proc
                    threading.Thread(target=proc.communicate, name="os-update-reap", daemon=True).start()
                    info["error"] = "apt-get update is still running (slow network?): check again later"
                else:
                    if proc.returncode:
                        info["error"] = "apt-get update failed: " + ((err or out).strip().splitlines() or ["?"])[-1]
                    info["checked"] = time.time()
            # A dry run of exactly what "upgrade" would do; needs no root.
            r = subprocess.run([APT_GET, "-s", "-o", "Debug::NoLocking=1", "upgrade"], stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, errors="replace", timeout=120, env=C_LOCALE)
            if r.returncode and not info["error"]:
                info["error"] = ((r.stderr or r.stdout).strip().splitlines() or ["apt-get -s upgrade failed"])[-1]
            info["packages"] = [{"name": m.group(1), "from": m.group(2), "to": m.group(3)}
                                for m in map(self.INST.match, r.stdout.splitlines()) if m]
            kept = re.search(r"have been kept back:\n((?: .*\n)+)", r.stdout)
            info["kept_back"] = kept.group(1).split() if kept else []
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            info["error"] = str(e)
        info["lists_date"] = self._lists_date()
        info["reboot_required"] = os.path.exists(REBOOT_REQUIRED)
        if info["error"]:
            log_update.warning("OS package check: %s", info["error"])
        elif update_lists:
            log_update.info("OS packages: %d can be upgraded%s", len(info["packages"]),
                            "" if info["can_update"] else " (package lists not refreshed: no sudo rule)")
        with self.lock:
            self.info = info
        return self.status()

    def check(self):
        """Fetch the package lists and look again. When a check is already running (another
        browser, the 6-hourly one), wait for it and use its answer: apt allows one at a time.
        Nothing is checked while an upgrade (or a late apt-get update) still runs: it holds the apt lock."""
        return self.flight.call(self._check_now, self.status)

    def _check_now(self):
        with self.lock:
            upgrading = bool(self.job and self.job["running"])
        if upgrading or self._stray_running():
            return self.status()
        return self.refresh(update_lists=True)

    @staticmethod
    def _lists_date():
        try:
            times = [e.stat().st_mtime for e in os.scandir(APT_LISTS) if e.name.endswith("Release")]
            return max(times) if times else None
        except OSError:
            return None

    def status(self, have=""):
        """have: "started:seq" of the job output the caller already holds: the output is left out when it is
        still that one (the page keeps what it has: an upgrade's 400 lines are not sent again every 5 s)."""
        with self.lock:
            out = dict(self.info)
            job = dict(self.job) if self.job else None
        if job:
            job["output"] = None if have == "%s:%s" % (job.get("started"), job.get("seq")) \
                else list(job["output"])[-400:]
            out["job"] = job
        out["busy"] = bool(job and job["running"])
        return out

    def upgrade(self, who):
        with self.lock:
            if self.job and self.job["running"]:
                return {"ok": False, "message": "an upgrade is already running"}
            if not self.info.get("can_upgrade"):
                return {"ok": False, "message": "not allowed: run tools/setup-sudo.sh on the Pi once (see README)"}
            if self.flight.running() or self._stray_running():
                return {"ok": False, "message": "a package check is running: try again in a moment"}
            self.job = {"running": True, "started": time.time(), "ended": None, "exit": None,
                        "output": deque(maxlen=2000), "seq": 0, "who": who}
        app.HUB.log("cmd", "OS package upgrade started (%s)" % who)
        threading.Thread(target=self._run_upgrade, args=(self.job,), name="os-upgrade", daemon=True).start()
        return {"ok": True, "message": "upgrade started"}

    def _run_upgrade(self, job):
        code = -1
        timer = None
        try:
            proc = subprocess.Popen(as_root(SUDO_APT_UPGRADE), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, errors="replace", env=C_LOCALE, bufsize=1)
            # A long upgrade is only reported, never killed: a killed apt/dpkg can leave the system half-configured.
            timer = threading.Timer(OS_UPGRADE_WARN, app.HUB.log, ("warn", "The OS upgrade is still running"))
            timer.daemon = True   # never keeps the process alive; cancelled below when the upgrade ends
            timer.start()
            for line in proc.stdout:
                job["output"].append(line.rstrip("\n"))
                job["seq"] += 1
            code = proc.wait()
        except Exception as e:
            log_update.exception("OS upgrade thread failed")
            job["output"].append(str(e))
            job["seq"] += 1
        finally:
            if timer:
                timer.cancel()
            with self.lock:
                job.update(running=False, ended=time.time(), exit=code)
        tail = " | ".join(list(job["output"])[-5:])
        (log_update.info if code == 0 else log_update.error)("OS upgrade (exit code %d): %s", code, tail)
        app.HUB.log("ok" if code == 0 else "err", "OS package upgrade %s" % (
            "finished" if code == 0 else "FAILED (exit code %d) - see the System window" % code))
        self.refresh(update_lists=False)
        if os.path.exists(REBOOT_REQUIRED):
            app.HUB.log("warn", "The Pi needs a reboot to finish the OS upgrade")

    def _auto_check(self):
        if not app.HUB.machine().get("running") and not (self.job and self.job["running"]):
            self.check()


SEEN_FILE = (os.path.join(DATA_DIR, ".pcnc_seen") if DEV_MODE      # the version and boot seen at the last start
             else os.path.join(APP_DIR, ".git", "pcnc_seen"))
BOOT_ID = "/proc/sys/kernel/random/boot_id"               # a new one at each boot of the Pi
STOP_ANNOUNCED = False                                   # a reboot / shut down was already reported


def startup_notices():
    """At start: tell Telegram when the Pi has booted since the server last ran, and when the app
    runs another version than last time (an update from the dashboard or update.sh, or a roll back)."""
    if not app.UPDATER:
        return
    try:
        now = app.UPDATER.commit("HEAD")
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return
    boot = read_text(BOOT_ID)
    seen = read_json(SEEN_FILE)
    try:
        write_json(SEEN_FILE, {"sha": now["sha"], "boot": boot})
    except OSError as e:
        log_system.warning("cannot write %s: %s", SEEN_FILE, e)
    if not seen:
        return   # first start: nothing to compare with
    lines = []
    if boot and boot != seen.get("boot"):
        lines.append("\U0001f7e2 <b>Raspberry Pi started</b>: %s is running." % html_escape(SETTINGS["name"]))
    if now["sha"] != seen.get("sha"):
        try:
            back = app.UPDATER.is_ancestor(now["sha"], seen.get("sha", ""))   # the new version is older: a roll back
        except (OSError, subprocess.SubprocessError):
            back = False
        lines.append("%s <b>Observatory %s</b>: %s → %s\n%s" % (
            "↩️" if back else "✅", "rolled back" if back else "updated", html_escape(seen.get("sha", "?")),
            now["sha"], html_escape(now["subject"])))
    if lines:
        app.NOTIFY.system("\n\n".join(lines))


def power_action(action, who):
    """Reboot or shut down the Pi (the caller makes sure no program runs)."""
    cmd = SUDO_POWER.get(action)
    if not cmd:
        return {"ok": False, "message": "unknown action"}
    if DEV_MODE:
        return {"ok": False, "message": "not in dev mode: this would reboot or shut down this computer"}
    if not sudo_allowed(cmd):
        return {"ok": False, "message": "not allowed: run tools/setup-sudo.sh on the Pi once (see README)"}
    word = "Reboot" if action == "reboot" else "Shut down"
    app.HUB.log("warn", "%s of the Pi requested (%s)" % (word, who))

    def run():
        global STOP_ANNOUNCED
        time.sleep(1.0)  # let the answer reach the browser first
        if app.NOTIFY:
            app.NOTIFY.system("%s <b>%s</b> the Raspberry Pi (asked from %s)." % (
                "\U0001f504" if action == "reboot" else "\U0001f534",
                "Rebooting" if action == "reboot" else "Shutting down", html_escape(who)), now=True)
            STOP_ANNOUNCED = True   # don't report the service stopping as well
        try:
            r = subprocess.run(as_root(cmd), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
            if r.returncode:
                app.HUB.log("err", "%s failed: %s" % (word, (r.stderr or r.stdout).strip()))
        except (OSError, subprocess.SubprocessError) as e:
            app.HUB.log("err", "%s failed: %s" % (word, e))
    threading.Thread(target=run, name="power", daemon=True).start()
    return {"ok": True, "message": "%s in a moment" % word}


SERVER_STARTED = time.time()


_DIGESTS = {}   # path -> ((mtime, size), sha1): the bridge copies are hashed again only when they change


def _file_digest(path):
    try:
        st = os.stat(path)
        key = (st.st_mtime_ns, st.st_size)
        if _DIGESTS.get(path, (None,))[0] != key:
            with open(path, "rb") as f:
                _DIGESTS[path] = (key, hashlib.sha1(f.read()).hexdigest())
        return _DIGESTS[path][1]
    except OSError:
        return None


_HOST = {}   # what doesn't change while the server runs: model, OS name


def os_release():
    if "os" not in _HOST:
        _HOST["os"] = _os_release()
    return _HOST["os"]


def _os_release():
    info = {}
    for line in read_text("/etc/os-release").splitlines():
        k, _, v = line.partition("=")
        info[k] = v.strip().strip('"')
    return info.get("PRETTY_NAME") or platform.platform()


def system_view(have=""):
    """Everything the System window shows. have: see OsPackages.status."""
    state = app.HUB.machine()
    installed = os.path.join(TNG_PROFILE, "Scripts", "planetcnc_bridge.py")
    ours, theirs = _file_digest(os.path.join(APP_DIR, "bridge", "planetcnc_bridge.py")), _file_digest(installed)
    return {
        "now": time.time(),   # the pages compare the Pi's timestamps with this, not with their own clock
        "host": {
            "hostname": socket.gethostname(),
            "address": lan_address(),
            "model": _HOST.setdefault(
                "model", read_text("/proc/device-tree/model").rstrip("\x00") or platform.machine()),
            "os": os_release(),
            "kernel": "%s %s" % (platform.release(), platform.machine()),
            "python": sys.version.split()[0],
            "uptime": (app.SYSTEM.latest or {}).get("uptime") if app.SYSTEM else None,
            "server_started": SERVER_STARTED,
        },
        "app": app.UPDATER.status() if app.UPDATER else {"git": False, "message": app.UPDATES_OFF_REASON},
        "bridge": {
            "online": state["bridge_online"],
            "protocol": state.get("bridge_protocol"),
            "expected": BRIDGE_PROTOCOL,
            "installed": "missing" if theirs is None else "current" if theirs == ours else "different",
            "path": installed,
        },
        "os": app.OS_PACKAGES.status(have) if app.OS_PACKAGES else None,
        "running": bool(state.get("running")),
    }
