"""Logging: everything worth knowing afterwards goes to logs/server.log (rotated, cleaned up
automatically) and warnings and errors also to stdout (journalctl); without a log file (--log-dir none)
stdout gets everything at INFO. Detailed (DEBUG) logging goes to the file only, and only while switched on. Also the count of open live
connections and the status line written every few minutes."""

import logging
import logging.handlers
import os
import shutil
import sys
import threading
import time

from observatory import app
from observatory.util import fmt_duration, read_text


LOG_FORMAT = "%(asctime)s.%(msecs)03d %(levelname)-7s %(name)-14s %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
LOG_FILE = "server.log"
LOG_FILE_COUNT = 10            # server.log + 9 older pieces; the size limit is shared between them
LOG_CLEANUP_EVERY = 3600       # seconds between cleanup runs
LOG_MIN_FREE_DISK = 500 * 2**20  # below this much free space, only the current log file is kept
HEARTBEAT_EVERY = 300          # seconds between status lines in the log


LOG = logging.getLogger("pcnc")
log_http = LOG.getChild("http")
log_bridge = LOG.getChild("bridge")
log_machine = LOG.getChild("machine")
log_camera = LOG.getChild("camera")
log_update = LOG.getChild("update")
log_files = LOG.getChild("files")
log_client = LOG.getChild("browser")
log_system = LOG.getChild("system")
log_notify = LOG.getChild("telegram")
log_timelapse = LOG.getChild("timelapse")   # "pcnc.timelapse" is 14 characters: the width of %(name)-14s
log_mqtt = LOG.getChild("mqtt")
log_air = LOG.getChild("air")
log_shop = LOG.getChild("shop")


class LogManager:
    """Sets up the log handlers (setup), switches detailed logging on and off, lists and cleans up the log
    folder so it stays within its size and age limits."""

    def __init__(self):
        self.dir = ""
        self.max_bytes = 0
        self.keep_days = 0
        self.file_handler = None
        self.low_disk_reported = False

    def setup(self, log_dir, max_mb, keep_days, debug):
        LOG.propagate = False
        console = logging.StreamHandler(sys.stdout)
        console.setLevel(logging.INFO)
        console.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))  # journald adds the time
        LOG.addHandler(console)

        self.max_bytes = max(1, max_mb) * 2**20
        self.keep_days = keep_days
        if log_dir != "none":
            try:
                os.makedirs(log_dir, exist_ok=True)
                handler = logging.handlers.RotatingFileHandler(
                    os.path.join(log_dir, LOG_FILE), maxBytes=self.max_bytes // LOG_FILE_COUNT,
                    backupCount=LOG_FILE_COUNT - 1, encoding="utf-8")
                handler.setFormatter(logging.Formatter(LOG_FORMAT, LOG_DATE_FORMAT))
                LOG.addHandler(handler)
                self.dir, self.file_handler = os.path.abspath(log_dir), handler
                console.setLevel(logging.WARNING)   # the file has the INFO lines: not written a second time via journald
            except OSError as e:
                LOG.error("cannot write logs to %s: %s - logging to the console only", log_dir, e)
        self.set_debug(debug)

        # Crashes in any thread end up in the log too, with their traceback.
        threading.excepthook = lambda a: LOG.critical(
            "unexpected error in thread %s", a.thread.name if a.thread else "?",
            exc_info=(a.exc_type, a.exc_value, a.exc_traceback))
        sys.excepthook = lambda t, v, tb: LOG.critical("unexpected error", exc_info=(t, v, tb))
        if self.dir:
            threading.Thread(target=self._cleanup_loop, name="log-cleanup", daemon=True).start()

    def set_debug(self, on):
        # The logger's own level too: with debug off the many log_http.debug calls then build no LogRecord at all
        LOG.setLevel(logging.DEBUG if on and self.file_handler else logging.INFO)
        if self.file_handler:
            self.file_handler.setLevel(logging.DEBUG if on else logging.INFO)

    def debug_enabled(self):
        return bool(self.file_handler) and self.file_handler.level <= logging.DEBUG

    def files(self):
        """[{name, size, mtime}] of the log folder, newest first."""
        out = []
        if self.dir:
            with os.scandir(self.dir) as it:
                for e in it:
                    if e.is_file():
                        st = e.stat()
                        out.append({"name": e.name, "size": st.st_size, "mtime": st.st_mtime})
        return sorted(out, key=lambda f: -f["mtime"])

    def path(self, name):
        """Full path of a file in the log folder, or None."""
        if not self.dir or not name or name != os.path.basename(name):
            return None
        full = os.path.join(self.dir, name)
        return full if os.path.isfile(full) else None

    def cleanup(self):
        """Delete log files older than keep_days, then the oldest ones while the folder is over
        its size limit or the disk is nearly full. The file being written is never deleted."""
        active = os.path.join(self.dir, LOG_FILE)
        files = [f for f in self.files() if os.path.join(self.dir, f["name"]) != active]
        removed, freed = [], 0
        cutoff = time.time() - self.keep_days * 86400
        total = sum(f["size"] for f in self.files())
        try:
            low_disk = shutil.disk_usage(self.dir).free < LOG_MIN_FREE_DISK
        except OSError:
            low_disk = False
        for f in sorted(files, key=lambda f: f["mtime"]):  # oldest first
            if f["mtime"] < cutoff or total > self.max_bytes or low_disk:
                try:
                    os.remove(os.path.join(self.dir, f["name"]))
                except OSError as e:
                    LOG.warning("log cleanup: cannot delete %s: %s", f["name"], e)
                    continue
                removed.append(f["name"])
                freed += f["size"]
                total -= f["size"]
        if removed:
            LOG.info("log cleanup: deleted %d old file%s (%.1f MB): %s", len(removed), "" if len(removed) == 1 else "s",
                     freed / 2**20, ", ".join(removed))
        if low_disk and not self.low_disk_reported:
            LOG.warning("disk almost full (less than %d MB free) - keeping only the current log file",
                        LOG_MIN_FREE_DISK // 2**20)
        self.low_disk_reported = low_disk

    def _cleanup_loop(self):
        while True:
            try:
                self.cleanup()
            except Exception:
                LOG.exception("log cleanup failed")
            time.sleep(LOG_CLEANUP_EVERY)


LOGS = LogManager()


def short_agent(ua):
    """Browser and OS from a User-Agent, enough to tell devices apart in the log."""
    ua = ua or ""
    browser = next((b for b in ("Edg/", "OPR/", "Firefox/", "Chrome/", "Safari/") if b in ua), "")
    system = next((s for s in ("Android", "iPhone", "iPad", "Windows", "Mac OS", "Linux") if s in ua), "")
    return ("%s %s" % (browser.rstrip("/").replace("Edg", "Edge"), system)).strip() or ua[:40] or "unknown"


class Streams:
    """Counts the open live connections (dashboards and camera viewers) for the log."""

    def __init__(self):
        self.lock = threading.Lock()
        self.open = {"dashboard": 0, "camera": 0}

    def change(self, kind, delta):
        with self.lock:
            self.open[kind] += delta
            return self.open[kind]


STREAMS = Streams()


def heartbeat():
    """A status line every few minutes: where the job stood and how the server was doing,
    for reconstructing what happened before a problem."""
    last = (time.time(), app.HUB.bridge_updates)
    while True:
        time.sleep(HEARTBEAT_EVERY)
        now, updates = time.time(), app.HUB.bridge_updates
        rate = (updates - last[1]) / (now - last[0])
        last = (now, updates)
        seq, s = app.HUB.snapshot()
        parts = ["bridge %s (%.1f updates/s)" % ("online" if s["bridge_online"] else "OFFLINE", rate)]
        if s.get("job"):
            total = s.get("line_count") or 0
            parts.append("job line %s/%s (%.0f %%)%s" % (
                s.get("line"), total or "?", 100.0 * s.get("line", 0) / total if total else 0,
                ", %s left" % fmt_duration(s["time_to_end"]) if (s.get("time_to_end") or -1) >= 0 else ""))
        else:
            parts.append("no job running")
        parts.append("%d dashboard(s), %d camera viewer(s)" % (STREAMS.open["dashboard"], STREAMS.open["camera"]))
        parts.append("%d threads" % threading.active_count())
        rss = read_text("/proc/self/statm").split()
        if len(rss) > 1:
            parts.append("server memory %.0f MB" % (int(rss[1]) * os.sysconf("SC_PAGE_SIZE") / 2**20))
        sysinfo = s.get("system") or {}
        if sysinfo.get("cpu") is not None:
            parts.append("CPU %.0f %%" % sysinfo["cpu"])
        if sysinfo.get("temp") is not None:
            parts.append("%.0f \u00b0C" % sysinfo["temp"])
        log_system.info("status: " + ", ".join(parts))
