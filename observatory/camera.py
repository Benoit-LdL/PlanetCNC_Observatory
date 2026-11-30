"""The USB camera: ffmpeg -> MJPEG frames -> multipart HTTP stream, and single pictures from it (for
Telegram, and /api/camera.jpg)."""

import base64
import os
import shlex
import subprocess
import threading
import time
from collections import deque

from observatory import app
from observatory.app import CONFIG
from observatory.logs import log_camera
from observatory.util import read_text


CAMERA_IDLE_STOP = 10.0   # stop ffmpeg this many seconds after the last viewer leaves
CAMERA_STALL = 10.0       # restart ffmpeg if it produces no data for this long
CAMERA_KEEPALIVE = 2.0    # resend a frame this often so dead viewer connections get noticed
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


def camera_state():
    """(camera, problem) for the dashboard: {"live"} when there is a camera to stream, else
    None and why not, so the camera panel can say why it shows no picture."""
    if not app.CAMERA:
        return None, "The camera can't run: %s." % (CONFIG.camera_note or "it is turned off on the server")
    if app.CAMERA.enabled():
        return {"live": app.CAMERA.live()}, ""
    if app.CAMERA.choice == "none":
        return None, "The camera is set to Off in Settings → Camera."
    return None, "No camera found on the Pi. Check its USB cable, then press Rescan in Settings → Camera."


class Camera:
    """Runs ffmpeg while at least one viewer is connected and keeps the latest JPEG frame.

    With a V4L2 device it first asks the camera for MJPEG and copies the frames
    untouched (almost no CPU on a Raspberry Pi). If the camera can't do MJPEG it
    falls back to raw capture + JPEG encoding in ffmpeg.

    `choice` is "auto" (the first camera found), "none", or a device path.
    """

    def __init__(self, choice="auto", size="", fps=0, command=""):
        self.choice, self.size, self.fps, self.command = choice, size, fps, command
        self.cond = threading.Condition()
        self.frame = None
        self.frame_seq = 0
        self.frame_time = 0.0
        self.clients = 0
        self.transcode = False       # current capture mode for a V4L2 device
        self.mode_confirmed = False  # a mode has produced frames: stop alternating
        self.proc = None
        self.stop_reason = ""
        self.generation = 0          # bumped when the device changes
        self._resolved = (0.0, None)
        self._reported = set()  # errors already printed since the last good capture
        threading.Thread(target=self._run, daemon=True).start()

    def device(self):
        """The device to open now, or None. Looked up at most every few seconds."""
        if self.choice == "none":
            return None
        if self.choice != "auto":
            return self.choice
        t, dev = self._resolved
        if time.time() - t > 3.0:
            cams = list_cameras()
            dev = cams[0]["path"] if cams else None
            self._resolved = (time.time(), dev)
        return dev

    def enabled(self):
        """Whether there is a camera to stream. A chosen camera that is unplugged counts
        (it shows as 'no signal'); 'auto' without any camera doesn't."""
        return bool(self.command) or self.device() is not None

    def set_choice(self, choice):
        with self.cond:
            self.choice = choice
            self._resolved = (0.0, None)
            self.transcode = self.mode_confirmed = False
            self.generation += 1
            self._reported.clear()
            if self.proc:
                self.stop_reason = "camera changed"
                self.proc.kill()  # _run starts over with the new device
            self.cond.notify_all()
        log_camera.info("camera set to %s", choice)

    def live(self):
        return time.time() - self.frame_time < 3.0

    def add_client(self):
        with self.cond:
            self.clients += 1
            self.cond.notify_all()
            log_camera.debug("viewer added (%d watching)", self.clients)

    def remove_client(self):
        with self.cond:
            self.clients -= 1
            log_camera.debug("viewer left (%d watching)", self.clients)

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
        while True:
            with self.cond:
                self.cond.wait_for(lambda: self.clients > 0)
            device = None if self.command else self.device()
            if not self.command and not device:
                with self.cond:
                    self.cond.wait(2.0)  # nothing to open; woken early when the choice changes
                continue
            gen = self.generation
            got = self._capture(device, gen)
            if gen != self.generation:
                continue  # switched to another device meanwhile: start fresh
            if got:
                self.mode_confirmed = True
            else:
                if not self.command and not self.mode_confirmed:
                    self.transcode = not self.transcode  # try the other capture mode next
                time.sleep(2.0)

    def _capture(self, device, gen):
        """Run one ffmpeg process until it dies, stalls or nobody watches. True if it produced frames."""
        cmd = self._cmd(device)
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE)
        except OSError as e:
            self._report("cannot start %s: %s" % (cmd[0], e))
            return False
        started = time.time()
        log_camera.info("starting capture (pid %d): %s", proc.pid, " ".join(cmd))
        with self.cond:
            self.proc = proc
            self.stop_reason = ""
            if gen != self.generation:
                self.stop_reason = "camera changed"
                proc.kill()  # the choice changed while starting

        errors = deque(maxlen=20)
        threading.Thread(target=lambda: errors.extend(
            ln.decode("utf-8", "replace").strip() for ln in proc.stderr), daemon=True).start()

        last_data = [time.time()]
        stop = threading.Event()

        def watchdog():
            idle_since = None
            while not stop.wait(1.0):
                now = time.time()
                with self.cond:
                    idle_since = None if self.clients else (idle_since or now)
                if now - last_data[0] > CAMERA_STALL or (idle_since and now - idle_since > CAMERA_IDLE_STOP):
                    self.stop_reason = ("no viewers for %d s" % CAMERA_IDLE_STOP if idle_since and
                                        now - idle_since > CAMERA_IDLE_STOP else
                                        "stalled: no data from the camera for %d s" % CAMERA_STALL)
                    proc.kill()
                    return
        threading.Thread(target=watchdog, daemon=True).start()

        got = False
        frames = 0
        buf = bytearray()
        try:
            while True:
                chunk = proc.stdout.read1(65536)
                if not chunk:
                    break
                last_data[0] = time.time()
                buf += chunk
                # Split the concatenated JPEGs on SOI/EOI markers (0xFFD9 can't occur
                # inside entropy-coded data, so this is safe for webcam frames).
                while True:
                    start = buf.find(b"\xff\xd8")
                    if start < 0:
                        del buf[:-1]
                        break
                    end = buf.find(b"\xff\xd9", start + 2)
                    if end < 0:
                        del buf[:start]
                        break
                    self._publish(bytes(buf[start:end + 2]))
                    got = True
                    frames += 1
                    del buf[:end + 2]
                if len(buf) > 16 * 1024 * 1024:
                    buf.clear()
        finally:
            stop.set()
            proc.kill()
            code = proc.wait()
            with self.cond:
                self.proc = None
        reason = self.stop_reason or "exited with code %s" % code
        took = time.time() - started
        (log_camera.info if got else log_camera.debug)(
            "capture stopped after %.0f s, %d frames (%.1f/s): %s", took, frames, frames / max(took, 0.001), reason)
        if errors:
            log_camera.debug("%s said: %s", cmd[0], " | ".join(errors))
        if got:
            self._reported.clear()
        else:
            self._report("%s produced no image%s" % (cmd[0], (" - " + " | ".join(list(errors)[-3:])) if errors else ""))
        return got

    def _publish(self, jpeg):
        with self.cond:
            self.frame = jpeg
            self.frame_seq += 1
            self.frame_time = time.time()
            self.cond.notify_all()

    def _report(self, msg):
        if msg not in self._reported:  # don't flood the log while a camera is unplugged
            log_camera.warning(msg)
            self._reported.add(msg)
        else:
            log_camera.debug(msg)


SNAPSHOT_WAIT = 8.0             # how long a photo may wait for the camera to start
SNAPSHOT_WARMUP = 1.5           # a camera that was off needs a moment to set its exposure
SNAPSHOT_HOLD = 30.0            # keep the camera running this long after a still was asked for: a program that
                                # polls stills (Home Assistant: every 10 s) would otherwise restart it every time


def camera_snapshot(wait=SNAPSHOT_WAIT):
    """A fresh JPEG from the camera (started for a moment if nobody watches), or None."""
    if not app.CAMERA or not app.CAMERA.enabled():
        return None
    app.CAMERA.add_client()
    try:
        with app.CAMERA.cond:
            seq = app.CAMERA.frame_seq
            ready = time.time() + (0 if app.CAMERA.live() else SNAPSHOT_WARMUP)
            app.CAMERA.cond.wait_for(lambda: app.CAMERA.frame_seq != seq and app.CAMERA.frame_time >= ready, timeout=wait)
            return app.CAMERA.frame if app.CAMERA.live() else None
    finally:
        app.CAMERA.remove_client()


class SnapshotHold:
    """Counts as one camera viewer from a still-picture request until SNAPSHOT_HOLD seconds after the last one.

    Without it the camera stops 10 s after each /api/camera.jpg and starts again (with its
    warm-up) for the next one, so a program polling stills would restart it every time."""

    def __init__(self):
        self.lock = threading.Lock()
        self.timer = None
        self.gen = 0

    def holding(self):
        return self.timer is not None

    def touch(self):
        with self.lock:
            self.gen += 1
            if self.timer is None:
                app.CAMERA.add_client()
                log_camera.info("still pictures asked for: the camera keeps running until %d s after the last one",
                                SNAPSHOT_HOLD)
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
            app.CAMERA.remove_client()
            log_camera.info("no still picture asked for %d s", SNAPSHOT_HOLD)


SNAPSHOT_HOLD_STATE = SnapshotHold()
