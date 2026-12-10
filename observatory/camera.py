"""The USB cameras: ffmpeg -> MJPEG frames -> multipart HTTP stream, and single pictures from them (for
Telegram, the timelapse and /api/camera.jpg).

There can be several cameras: app.CAMERAS, camera 1 first; app.CAMERA is camera 1. Settings keeps them as
"cameras": [{"name", "device", "size", "fps", "view"}]; a settings.json from before that has only "camera"
(the device) and "camera_view", which are camera 1. Each camera runs its own ffmpeg, only while someone
watches it."""

import base64
import os
import shlex
import shutil
import subprocess
import threading
import time
from collections import deque

from observatory import app, routes
from observatory.app import CONFIG
from observatory.logs import log_camera
from observatory.settings import SETTINGS
from observatory.util import read_text


CAMERA_IDLE_STOP = 10.0   # stop ffmpeg this many seconds after the last viewer leaves
CAMERA_STALL = 10.0       # restart ffmpeg if it produces no data for this long
CAMERA_KEEPALIVE = 2.0    # resend a frame this often so dead viewer connections get noticed
CAMERA_RETRY = 2.0        # wait this long before ffmpeg is started again after it gave no picture (grows to...)
CAMERA_RETRY_MAX = 30.0   # ...this, when it keeps failing
# 16x9 dark JPEG sent while there is no camera image
NO_SIGNAL_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAgAAAQABAAD//gAQTGF2YzYyLjI4LjEwMQD/2wBDAAgUFBcUFxsbGxsbGyAeICEhISAgICAhISEkJCQq"
    "KiokJCQhISQkKCgqKi4vLisrKisvLzIyMjw8OTlGRkhWVmf/xABMAAEBAAAAAAAAAAAAAAAAAAAABwEBAQAAAAAAAAAAAAAA"
    "AAAAAgMQAQAAAAAAAAAAAAAAAAAAAAARAQAAAAAAAAAAAAAAAAAAAAD/wAARCAAJABADASIAAhEAAxEA/9oADAMBAAIRAxEA"
    "PwCKAGm//9k=")
SYS_V4L = "/sys/class/video4linux"
V4L_BY_ID = "/dev/v4l/by-id"
# Video devices of the Pi itself (hardware codecs, image processor), not cameras
NOT_CAMERAS = ("bcm2835-codec", "bcm2835-isp", "rpivid", "rpi-hevc", "pispbe", "hevc")

MAX_CAMERAS = 4
MAX_CAMERA_NAME = 24
CAMERA_SIZES = ("640x480", "800x600", "1024x576", "1280x720", "1920x1080")   # offered in Settings
CAMERA_FPS = (5, 10, 15, 20, 25, 30)
# What server.py was started with (setup_cameras): camera 1's device (--camera), the size and frame rate of a
# camera that has none of its own (--camera-size, --camera-fps), and whether ffmpeg is installed
DEFAULTS = {"device": "auto", "size": "1280x720", "fps": 15, "ffmpeg": False}
# Custom commands (--camera-cmd, --more-camera-cmd) of cameras 1, 2...; "" = that camera uses ffmpeg.
# They are only set on the server: anyone on the LAN can change Settings, so Settings never sets a command.
COMMANDS = []


def list_cameras():
    """Capture devices as [{"path", "label"}], by their stable /dev/v4l/by-id name where there is one
    (a USB camera keeps that name when it is plugged into another port)."""
    by_id = {}
    try:
        for n in sorted(os.listdir(V4L_BY_ID)):
            full = os.path.join(V4L_BY_ID, n)
            by_id.setdefault(os.path.realpath(full), full)
    except OSError:
        pass
    try:
        names = os.listdir(SYS_V4L)
    except OSError:
        return []
    cams = []
    for n in sorted(names, key=lambda n: int(n[5:]) if n[5:].isdigit() else 1 << 30):
        base = os.path.join(SYS_V4L, n)
        # A USB camera has several nodes; index 0 is the picture, the others metadata.
        if not n.startswith("video") or read_text(os.path.join(base, "index"), "0") != "0":
            continue
        name = read_text(os.path.join(base, "name"), n)
        if name.startswith(NOT_CAMERAS):
            continue
        dev = "/dev/" + n
        cams.append({"path": by_id.get(dev, dev), "label": "%s (%s)" % (name, dev)})
    return cams


# ---------- the cameras Settings keeps, and the running Camera objects ----------

def clean_entry(c, i):
    """Camera i+1 of Settings with only known keys and sane values. None: the server's default."""
    name = " ".join(str(c.get("name") or "").split())[:MAX_CAMERA_NAME] or "Camera %d" % (i + 1)
    device = c.get("device")
    return {"name": name, "device": str(device) if device else None,
            "size": c.get("size") if c.get("size") in CAMERA_SIZES else None,
            "fps": c.get("fps") if c.get("fps") in CAMERA_FPS else None,
            "view": c.get("view", True) is not False}


def camera_entries():
    """The cameras as Settings keeps them, camera 1 first: [{"name", "device", "size", "fps", "view"}].
    An old settings.json has only "camera" and "camera_view": they are camera 1. A camera with a custom
    command on the server always has an entry."""
    saved = SETTINGS.get("cameras")
    if not isinstance(saved, list) or not saved:
        saved = [{"device": SETTINGS.get("camera"), "view": SETTINGS.get("camera_view", True)}]
    entries = [clean_entry(c, i) for i, c in enumerate(c for c in saved if isinstance(c, dict))][:MAX_CAMERAS]
    while len(entries) < max(1, len(COMMANDS)):
        entries.append(clean_entry({}, len(entries)))
    return entries


def sync_cameras():
    """Make app.CAMERAS match Settings: start the cameras added, change the changed ones, stop the
    removed ones. Called at start-up and after Settings change."""
    if not DEFAULTS["ffmpeg"] and not any(COMMANDS):
        app.CAMERAS, app.CAMERA = [], None   # nothing can run (as before there were several cameras)
        return
    entries = camera_entries()
    cams = list(app.CAMERAS)
    for i, e in enumerate(entries):
        device = e["device"] or (DEFAULTS["device"] if i == 0 else "auto")
        size, fps = e["size"] or DEFAULTS["size"], e["fps"] or DEFAULTS["fps"]
        if i < len(cams):
            cams[i].configure(device, size, fps)
        else:
            cam = Camera(device, size, fps, command=COMMANDS[i] if i < len(COMMANDS) else "", number=i + 1)
            cam.start()
            cams.append(cam)
        cams[i].name, cams[i].view = e["name"], e["view"]
    for gone in cams[len(entries):]:
        gone.close()
    app.CAMERAS = cams[:len(entries)]
    app.CAMERA = app.CAMERAS[0]


def setup_cameras(device, size, fps, commands):
    """Create the cameras at start-up (server.py): --camera, --camera-size, --camera-fps, and the custom
    commands of cameras 1, 2... ("" for a camera without one)."""
    DEFAULTS.update(device=device, size=size, fps=fps, ffmpeg=bool(shutil.which("ffmpeg")))
    COMMANDS[:] = list(commands)
    while COMMANDS and not COMMANDS[-1]:
        COMMANDS.pop()
    if not DEFAULTS["ffmpeg"]:
        CONFIG.camera_note = "ffmpeg is not installed (sudo apt install ffmpeg)"
    sync_cameras()
    for cam in app.CAMERAS:
        if cam.command:
            log_camera.info("camera %d (%s): custom command: %s", cam.number, cam.name, cam.command)
        elif DEFAULTS["ffmpeg"]:
            log_camera.info("camera %d (%s): %s (%s @ %d fps)", cam.number, cam.name, cam.choice, cam.size, cam.fps)
    if DEFAULTS["ffmpeg"]:
        log_camera.info("found: %s", ", ".join(c["label"] for c in list_cameras()) or "no camera")
    else:
        log_camera.warning("ffmpeg not found, %s (sudo apt install ffmpeg)",
                           "only the cameras with a custom command run" if app.CAMERAS else "camera disabled")
    routes.STATE["cameras"] = cameras_state


def camera_by_number(n):
    """Camera n (1, 2...; also as text, from ?cam=), or None. Empty: camera 1."""
    if n in (None, ""):
        return app.CAMERA
    try:
        n = int(n)
    except (TypeError, ValueError):
        return None
    return app.CAMERAS[n - 1] if 1 <= n <= len(app.CAMERAS) else None


def photo_camera():
    """The camera chosen in Settings for the Telegram photos and the timelapse (camera 1 by default)."""
    return camera_by_number(SETTINGS.get("camera_photos") or 1) or app.CAMERA


def camera_problem(cam):
    """Why `cam` shows no picture, or "" when it can stream."""
    if cam is None:
        return "The camera can't run: %s." % (CONFIG.camera_note or "it is turned off on the server")
    if cam.enabled():
        return ""
    if not cam.command and not DEFAULTS["ffmpeg"]:
        return "The camera can't run: ffmpeg is not installed (sudo apt install ffmpeg)."
    if cam.choice == "none":
        return "The camera is set to Off in Settings → Camera."
    if cam.choice == "auto" and cam.number > 1:
        return "No other camera found on the Pi. Check its USB cable, then press Rescan in Settings → Camera."
    return "No camera found on the Pi. Check its USB cable, then press Rescan in Settings → Camera."


def camera_state():
    """(camera, problem) of camera 1 for the dashboard: {"live"} when there is a camera to stream, else
    None and why not, so the camera panel can say why it shows no picture."""
    if app.CAMERA and app.CAMERA.enabled():
        return {"live": app.CAMERA.live()}, ""
    return None, camera_problem(app.CAMERA)


def cameras_state():
    """state.cameras, every camera for the pages: [{"n", "name", "view", "on", "live", "problem"}]."""
    out = []
    for cam in app.CAMERAS:
        on = cam.enabled()
        out.append({"n": cam.number, "name": cam.name, "view": cam.view, "on": on, "live": on and cam.live(),
                    "problem": "" if on else camera_problem(cam)})
    return out


class MjpegSplitter:
    """Cuts the stream of concatenated JPEGs ffmpeg writes into pictures: feed() it what was read."""

    MAX_BUFFER = 16 * 1024 * 1024   # no picture end in this much data: it is not MJPEG, start over

    def __init__(self):
        self.buf = bytearray()
        self.scan = 0   # where the search for the end of the frame goes on: nothing before it was one

    def feed(self, chunk):
        """Add `chunk`; yields each complete picture (bytes) now in the buffer."""
        buf = self.buf
        buf += chunk
        # Split the concatenated JPEGs on SOI/EOI markers (0xFFD9 can't occur
        # inside entropy-coded data, so this is safe for webcam frames).
        while True:
            start = buf.find(b"\xff\xd8")
            if start < 0:
                del buf[:-1]
                self.scan = 0
                break
            end = buf.find(b"\xff\xd9", max(start + 2, self.scan))
            if end < 0:
                del buf[:start]
                self.scan = max(2, len(buf) - 1)  # not again over what was searched (the marker may be split)
                break
            yield bytes(memoryview(buf)[start:end + 2])  # one copy, not two
            del buf[:end + 2]
            self.scan = 0
        if len(buf) > self.MAX_BUFFER:
            buf.clear()
            self.scan = 0


class Camera:
    """Runs ffmpeg while at least one viewer is connected and keeps the latest JPEG frame.

    With a V4L2 device it first asks the camera for MJPEG and copies the frames
    untouched (almost no CPU on a Raspberry Pi). If the camera can't do MJPEG it
    falls back to raw capture + JPEG encoding in ffmpeg.

    `choice` is "auto" (the first camera found that no other camera uses), "none", or a device path.
    """

    def __init__(self, choice="auto", size="", fps=0, command="", number=1):
        self.choice, self.size, self.fps, self.command = choice, size, fps, command
        self.number = number         # 1, 2...: ?cam= and Settings
        self.name = "Camera %d" % number
        self.view = True             # shown on the dashboard
        self.closed = False          # removed in Settings: its thread ends, its viewers are let go
        self.hold = SnapshotHold(self)
        self.cond = threading.Condition()
        self.frame = None
        self.frame_seq = 0
        self.frame_time = 0.0        # time.time() of the latest frame (timelapse.py compares it with its own
                                     # time.time())
        self.frame_mono = None       # time.monotonic() of it: what live() and the stall checks use
        self.clients = 0
        self.transcode = False       # current capture mode for a V4L2 device
        self.mode_confirmed = False  # a mode has produced frames: stop alternating
        self.failures = 0            # ffmpeg runs in a row that gave no picture
        self.proc = None
        self.stop_reason = ""
        self.generation = 0          # bumped when the device changes
        self._resolved = (float("-inf"), None)   # (time.monotonic() of the lookup, device)
        self._reported = set()  # errors already printed since the last good capture

    def start(self):
        """Start the camera's thread (sync_cameras does, for a camera it just made)."""
        threading.Thread(target=self._run, name="camera-%d" % self.number, daemon=True).start()

    def device(self):
        """The device to open now, or None. Looked up at most every few seconds."""
        if self.choice == "none" or not DEFAULTS["ffmpeg"]:
            return None
        if self.choice != "auto":
            return self.choice
        t, dev = self._resolved
        if time.monotonic() - t > 3.0:
            dev = self._auto_device()
            self._resolved = (time.monotonic(), dev)
        return dev

    def _auto_device(self):
        """'auto': the cameras found that no other camera has chosen, the first for the first 'auto' camera,
        the second for the next one... so two cameras on 'auto' don't both open the same one."""
        others = [c for c in app.CAMERAS if c is not self and not c.command]
        taken = {os.path.realpath(c.choice) for c in others if c.choice not in ("auto", "none")}
        free = [c["path"] for c in list_cameras() if os.path.realpath(c["path"]) not in taken]
        autos = [c for c in app.CAMERAS if c.choice == "auto" and not c.command]
        k = autos.index(self) if self in autos else 0
        return free[k] if k < len(free) else None

    def enabled(self):
        """Whether there is a camera to stream. A chosen camera that is unplugged counts
        (it shows as 'no signal'); 'auto' without any camera doesn't."""
        return not self.closed and (bool(self.command) or self.device() is not None)

    def configure(self, choice, size, fps):
        """Another device, size or frame rate: ffmpeg starts over with them (if it runs)."""
        if (choice, size, fps) == (self.choice, self.size, self.fps):
            return
        with self.cond:
            self.choice, self.size, self.fps = choice, size, fps
            self._resolved = (float("-inf"), None)
            self.transcode = self.mode_confirmed = False
            self.failures = 0
            self.generation += 1
            self._reported.clear()
            if self.proc:
                self.stop_reason = "camera changed"
                self.proc.kill()  # _run starts over with the new device
            self.cond.notify_all()
        log_camera.info("camera %d set to %s (%s @ %s fps)", self.number, choice, size, fps)

    def close(self):
        """Removed in Settings: stop ffmpeg and the thread; open streams of it end."""
        with self.cond:
            self.closed = True
            self.generation += 1
            if self.proc:
                self.stop_reason = "camera removed"
                self.proc.kill()
            self.cond.notify_all()
        log_camera.info("camera %d (%s) removed", self.number, self.name)

    def live(self):
        return self.frame_mono is not None and time.monotonic() - self.frame_mono < 3.0

    def add_client(self):
        with self.cond:
            self.clients += 1
            self.cond.notify_all()
            log_camera.debug("camera %d: viewer added (%d watching)", self.number, self.clients)

    def remove_client(self):
        with self.cond:
            self.clients -= 1
            log_camera.debug("camera %d: viewer left (%d watching)", self.number, self.clients)

    def wait_frame(self, last_seq, timeout):
        """Return (jpeg, seq): a newer frame, or after `timeout` a keepalive frame."""
        with self.cond:
            self.cond.wait_for(lambda: self.frame_seq != last_seq, timeout=timeout)
            if self.frame is not None and self.live():
                return self.frame, self.frame_seq
            return NO_SIGNAL_JPEG, self.frame_seq

    def _cmd(self, device):
        if self.command:
            return shlex.split(self.command)
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "v4l2"]
        if not self.transcode:
            cmd += ["-input_format", "mjpeg"]
        if self.size:
            cmd += ["-video_size", self.size]
        if self.fps:
            cmd += ["-framerate", str(self.fps)]
        cmd += ["-i", device]
        cmd += ["-c:v", "mjpeg", "-q:v", "6"] if self.transcode else ["-c:v", "copy"]
        return cmd + ["-f", "mjpeg", "-"]

    def _run(self):
        """The camera's thread: one capture after the other until the camera is removed. An unexpected error is
        logged and the thread goes on after a pause, so the camera doesn't stay dead until a restart."""
        failed = None
        while True:
            try:
                if not self._cycle():
                    return
            except Exception:
                now = time.monotonic()
                if failed is None or now - failed >= 60:   # not on every round while it keeps failing
                    failed = now
                    log_camera.exception("camera %d: the camera thread failed (it goes on)", self.number)
                with self.cond:
                    self.cond.wait_for(lambda: self.closed, timeout=CAMERA_RETRY)
                if self.closed:
                    return

    def _cycle(self):
        """One round of _run: wait for a viewer, then run one capture. False when the camera was removed."""
        with self.cond:
            if self.clients <= 0:
                self.failures = 0  # nobody watched for a while: the next viewer starts afresh
            self.cond.wait_for(lambda: self.clients > 0 or self.closed)
            if self.closed:
                return False
        device = None if self.command else self.device()
        if not self.command and not device:
            with self.cond:
                self.cond.wait(2.0)  # nothing to open; woken early when the choice changes
            return True
        gen = self.generation
        if not self.command and not os.path.exists(device):
            # A chosen camera that is unplugged: look for it every 2 s (a stat), don't start ffmpeg for it
            self._report("%s is not there (camera unplugged?), waiting for it" % device)
            with self.cond:
                self.cond.wait_for(lambda: self.closed or self.generation != gen, timeout=CAMERA_RETRY)
            return True
        got = self._capture(device, gen)
        if gen != self.generation:
            return True  # switched to another device meanwhile: start fresh
        if got:
            self.failures = 0
            self.mode_confirmed = True
        else:
            self.failures += 1
            if not self.command and not self.mode_confirmed:
                self.transcode = not self.transcode  # try the other capture mode next
            # 2 s, then longer (4, 8, 16, 30 s) while ffmpeg keeps failing; Settings changes end the wait
            delay = min(CAMERA_RETRY * 2 ** max(self.failures - 2, 0), CAMERA_RETRY_MAX)
            with self.cond:
                self.cond.wait_for(lambda: self.closed or self.generation != gen, timeout=delay)
        return True

    def _capture(self, device, gen):
        """Run one ffmpeg process until it dies, stalls or nobody watches. True if it produced frames."""
        cmd = self._cmd(device)
        started = time.monotonic()
        proc = self._spawn(cmd, gen)
        if proc is None:
            return False
        errors = deque(maxlen=20)
        threading.Thread(target=lambda: errors.extend(
            ln.decode("utf-8", "replace").strip() for ln in proc.stderr),
            name="camera-%d-stderr" % self.number, daemon=True).start()

        last_data = [time.monotonic()]
        stop = threading.Event()
        threading.Thread(target=self._watchdog, args=(proc, last_data, stop),
                         name="camera-%d-watchdog" % self.number, daemon=True).start()
        try:
            frames = self._read_frames(proc, last_data)
        finally:
            stop.set()
            proc.kill()
            code = proc.wait()
            with self.cond:
                self.proc = None
        got = frames > 0
        reason = self.stop_reason or "exited with code %s" % code
        took = time.monotonic() - started
        (log_camera.info if got else log_camera.debug)(
            "camera %d: capture stopped after %.0f s, %d frames (%.1f/s): %s", self.number, took, frames,
            frames / max(took, 0.001), reason)
        if errors:
            log_camera.debug("%s said: %s", cmd[0], " | ".join(errors))
        if got:
            self._reported.clear()
        else:
            self._report("%s produced no image%s" % (cmd[0], (" - " + " | ".join(list(errors)[-3:])) if errors else ""))
        return got

    def _spawn(self, cmd, gen):
        """Start the ffmpeg process `cmd` and make it self.proc; None (reported) when it can't be started.
        It is killed at once when the device choice changed meanwhile (`gen` is no longer the generation)."""
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE)
        except OSError as e:
            self._report("cannot start %s: %s" % (cmd[0], e))
            return None
        # INFO for the first start after a good capture, DEBUG for the retries of one that keeps failing
        (log_camera.info if not self.failures else log_camera.debug)(
            "camera %d: starting capture (pid %d): %s", self.number, proc.pid, " ".join(cmd))
        with self.cond:
            self.proc = proc
            self.stop_reason = ""
            if gen != self.generation:
                self.stop_reason = "camera changed"
                proc.kill()  # the choice changed while starting
        return proc

    def _watchdog(self, proc, last_data, stop):
        """Kill `proc` when it gave no data for CAMERA_STALL s, or nobody watched for CAMERA_IDLE_STOP s, and say
        why in self.stop_reason. Ends with `stop`. last_data[0] is the time.monotonic() of its latest data."""
        idle_since = None
        while not stop.wait(1.0):
            now = time.monotonic()
            with self.cond:
                idle_since = None if self.clients else (idle_since or now)
            if now - last_data[0] > CAMERA_STALL or (idle_since and now - idle_since > CAMERA_IDLE_STOP):
                with self.cond:
                    self.stop_reason = ("no viewers for %d s" % CAMERA_IDLE_STOP if idle_since and
                                        now - idle_since > CAMERA_IDLE_STOP else
                                        "stalled: no data from the camera for %d s" % CAMERA_STALL)
                proc.kill()
                return

    def _read_frames(self, proc, last_data):
        """Publish each picture ffmpeg writes until its output ends; returns how many there were."""
        frames = 0
        splitter = MjpegSplitter()
        while True:
            chunk = proc.stdout.read1(65536)
            if not chunk:
                return frames
            last_data[0] = time.monotonic()
            for jpeg in splitter.feed(chunk):
                self._publish(jpeg)
                frames += 1

    def _publish(self, jpeg):
        with self.cond:
            self.frame = jpeg
            self.frame_seq += 1
            self.frame_time = time.time()
            self.frame_mono = time.monotonic()
            self.cond.notify_all()

    def _report(self, msg):
        msg = "camera %d: %s" % (self.number, msg)
        if msg not in self._reported:  # don't flood the log while a camera is unplugged
            log_camera.warning(msg)
            self._reported.add(msg)
        else:
            log_camera.debug(msg)


SNAPSHOT_WAIT = 8.0             # how long a photo may wait for the camera to start
SNAPSHOT_WARMUP = 1.5           # a camera that was off needs a moment to set its exposure
SNAPSHOT_HOLD = 30.0            # keep the camera running this long after a still was asked for: a program that
                                # polls stills (Home Assistant: every 10 s) would otherwise restart it every time


def camera_snapshot(cam=None, wait=SNAPSHOT_WAIT):
    """A fresh JPEG from `cam` (default: the camera for photos, see photo_camera), started for a moment if
    nobody watches it, or None."""
    cam = cam or photo_camera()
    if not cam or not cam.enabled():
        return None
    cam.add_client()
    try:
        with cam.cond:
            seq = cam.frame_seq
            ready = time.monotonic() + (0 if cam.live() else SNAPSHOT_WARMUP)
            cam.cond.wait_for(lambda: cam.frame_seq != seq and (cam.frame_mono or 0) >= ready, timeout=wait)
            return cam.frame if cam.live() else None
    finally:
        cam.remove_client()


class SnapshotHold:
    """Counts as one viewer of its camera from a still-picture request until SNAPSHOT_HOLD seconds after the
    last one (each camera has its own: camera.hold).

    Without it the camera stops 10 s after each /api/camera.jpg and starts again (with its
    warm-up) for the next one, so a program polling stills would restart it every time."""

    def __init__(self, cam):
        self.cam = cam
        self.lock = threading.Lock()
        self.timer = None
        self.gen = 0

    def touch(self):
        with self.lock:
            self.gen += 1
            if self.timer is None:
                self.cam.add_client()
                log_camera.info("camera %d: still pictures asked for: it keeps running until %d s after the last one",
                                self.cam.number, SNAPSHOT_HOLD)
            else:
                self.timer.cancel()
            self.timer = threading.Timer(SNAPSHOT_HOLD, self._expire, (self.gen,))
            self.timer.daemon = True
            self.timer.start()

    def _expire(self, gen):
        with self.lock:
            if gen != self.gen:  # a newer request has restarted the clock
                return
            self.timer = None
            self.cam.remove_client()
            log_camera.info("camera %d: no still picture asked for %d s", self.cam.number, SNAPSHOT_HOLD)
