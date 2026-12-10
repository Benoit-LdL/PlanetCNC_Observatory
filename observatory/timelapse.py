"""The job timelapse: camera pictures taken during a job, made into a short video when it ends (sent
on Telegram, and kept in the data folder's timelapses/).

A CNC can't park its tool for each picture as a 3D printer does, so each picture is taken, when it
can be, while the tool is lifted above the work (Z at the program's retract height), and the video
blends neighbouring pictures so the moving tool fades and the part being cut stays sharp."""

import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time

from observatory import app
from observatory.app import DATA_DIR
from observatory.camera import CAMERA_IDLE_STOP, SNAPSHOT_WAIT, SNAPSHOT_WARMUP, photo_camera
from observatory.gcode_text import WORD_STR_RE
from observatory.logs import log_timelapse
from observatory.settings import SETTINGS


TIMELAPSE_DIR = os.path.join(DATA_DIR, "timelapses")
TIMELAPSE_KEEP = 20             # finished timelapses kept on the Pi
TIMELAPSE_KEEP_BYTES = 500 * 2**20   # ...and no more than this much of them (the newest one is always kept)
TIMELAPSE_MAX_FRAMES = 300      # frames kept per job: more are thinned out while recording
TIMELAPSE_SECONDS = 20          # aimed length of the finished video
TIMELAPSE_WIDTH = 960
# The photos of a job are kept in RAM (/dev/shm) while there is room: about 600 photos can wait there at once, and
# writing them to the SD card all job long wears it. Otherwise they go to the data folder as before.
SHM_DIR = "/dev/shm"
SHM_PREFIX = "planetcnc-frames-"
SHM_MIN_AVAILABLE = 400 * 2**20      # bytes of free memory (MemAvailable) needed to use it
CAMERA_LEAD = SNAPSHOT_WARMUP + 3.0   # asked for this long before a photo when let go between photos (start-up)
TOOL_UP_SETTLE = 0.3            # the tool must have been lifted this long (s), so the camera's picture shows it
TOOL_UP_POLL = 0.1
# Averages each picture with its neighbours (ffmpeg >= 4.2): the moving tool becomes a faint blur
TIMELAPSE_BLEND = "tmix=frames=3:weights='1 2 1',"

_COMMENT = re.compile(r"\(.*?\)|;.*")


def memory_available():
    """MemAvailable in bytes (0 where /proc/meminfo has none)."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def frames_folder():
    """A new folder for a job's photos: in RAM when there is room (see SHM_DIR), else in the data folder.
    None when neither can be made."""
    stamp = int(time.time())
    if memory_available() >= SHM_MIN_AVAILABLE and os.access(SHM_DIR, os.W_OK):
        try:
            return tempfile.mkdtemp(prefix="%s%d-" % (SHM_PREFIX, stamp), dir=SHM_DIR)
        except OSError as e:
            log_timelapse.warning("timelapse: cannot use %s, the photos go to the SD card: %s", SHM_DIR, e)
    folder = os.path.join(TIMELAPSE_DIR, ".frames-%d" % stamp)
    try:
        os.makedirs(folder)
    except OSError as e:
        log_timelapse.error("timelapse: cannot create %s: %s", folder, e)
        return None
    return folder


def retract_height(text):
    """The lowest Z at which the program makes sideways rapid (G0) moves: its retract height. A program
    never rapids sideways through the work, so at or above it the tool is clear of the part.
    None when it can't tell: no such rapids (a post that writes them as G1), or incremental moves (G91)."""
    motion, z, low, incremental = None, None, None, False
    for raw in text.splitlines():
        words = WORD_STR_RE.findall(_COMMENT.sub(" ", raw.upper()))
        if not words:
            continue
        gs = [float(v) for k, v in words if k == "G"]
        if any(g in (28, 30, 53) for g in gs):   # machine coordinates: Z in work coordinates unknown after
            z = None                             # (Fusion starts with G28 G91 Z0, then G90)
            continue
        if 91 in gs:
            incremental = True
        if 90 in gs:
            incremental = False
        if incremental and any(k in "XYZ" for k, _ in words):
            return None
        for g in gs:
            if g in (0, 1, 2, 3):
                motion = int(g)
            elif g == 80:
                motion = None
            elif 73 <= g <= 89:
                motion = "cycle"                 # a drilling cycle
        moves = any(k in "XYZ" for k, _ in words)
        if motion == "cycle" and moves:
            z = None                             # where a drilling cycle leaves Z depends on G98/G99
            continue
        new_z = next((float(v) for k, v in words if k == "Z"), z)
        if motion == 0 and any(k in "XY" for k, _ in words) and z is not None and new_z is not None:
            lowest = min(z, new_z)
            low = lowest if low is None else min(low, lowest)
        z = new_z
    return low


class Timelapse:
    """Takes a camera photo every few seconds during a job, and makes a short video of them at the end.

    The frames of a long job are thinned out while recording (every other one is dropped and the
    interval doubled), so a job of any length needs at most 2 x TIMELAPSE_MAX_FRAMES photos on disk.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.rec = None
        try:
            os.makedirs(TIMELAPSE_DIR, exist_ok=True)
            for e in os.scandir(TIMELAPSE_DIR):  # frames of a job the server didn't see end
                if e.is_dir() and e.name.startswith(".frames-"):
                    shutil.rmtree(e.path, ignore_errors=True)
        except OSError as e:
            log_timelapse.warning("timelapse folder %s: %s", TIMELAPSE_DIR, e)
        try:
            for e in os.scandir(SHM_DIR):   # the same, kept in RAM
                if e.is_dir() and e.name.startswith(SHM_PREFIX):
                    shutil.rmtree(e.path, ignore_errors=True)
        except OSError:
            pass   # no /dev/shm here

    def start(self, job_file):
        cam = photo_camera()   # the camera chosen for photos in Settings
        if not (SETTINGS["timelapse"] and cam and cam.enabled()):
            return
        with self.lock:
            if self.rec:
                return
            folder = frames_folder()
            if not folder:
                return
            self.rec = {"dir": folder, "file": job_file, "started": time.time(), "stop": threading.Event(),
                        "frames": [], "interval": float(SETTINGS["timelapse_interval"]), "lifted": 0,
                        "clear_z": None, "cam": cam}
            rec = self.rec
        rec["thread"] = threading.Thread(target=self._record, args=(rec,), name="timelapse", daemon=True)
        rec["thread"].start()
        log_timelapse.info("timelapse started: a photo every %d s from camera %d (%s)", rec["interval"], cam.number,
                           cam.name)

    def _tool_up(self, rec):
        work = app.HUB.get("work") or []
        return len(work) > 2 and work[2] >= rec["clear_z"] - 0.05

    def _wait_tool_up(self, rec, deadline):
        """Wait (until deadline at most) for the tool to be lifted clear of the work. True if the job ended."""
        up_since = None
        while True:
            now = time.monotonic()
            if self._tool_up(rec):
                up_since = up_since or now
                if now - up_since >= TOOL_UP_SETTLE:
                    rec["lifted"] += 1
                    return False
            else:
                up_since = None
            if now >= deadline:
                return False
            if rec["stop"].wait(TOOL_UP_POLL):
                return True

    def _record(self, rec):
        cam = rec["cam"]
        cam.add_client()
        held = True   # False while the camera is let go between two photos (a long interval)
        n = 0
        try:
            text = app.HUB.get_program()["text"]
            try:
                rec["clear_z"] = retract_height(text)
            except Exception:
                log_timelapse.exception("timelapse: reading the program's retract height failed")
            if rec["clear_z"] is None:
                log_timelapse.info("timelapse: no retract height found in the program, photos on time only")
            else:
                log_timelapse.info("timelapse: photos preferably with the tool above Z %.3f", rec["clear_z"])
            next_shot, asked = time.monotonic() + SNAPSHOT_WARMUP, 0.0
            while True:
                if not held:
                    # Let go of the camera between photos: ffmpeg stops and encodes nothing. Ask for it again in time
                    if not rec["stop"].wait(max(0.0, next_shot - CAMERA_LEAD - time.monotonic())):
                        cam.add_client()
                        held, asked = True, time.monotonic()
                stopped = rec["stop"].wait(max(0.0, next_shot - time.monotonic()))
                if not held:   # stopped while it was let go: the last photo needs it
                    cam.add_client()
                    held, asked = True, time.monotonic()
                if asked:
                    with cam.cond:   # a picture from after it was asked for, not the last one from before
                        cam.cond.wait_for(lambda: (cam.frame_mono or 0) >= asked + SNAPSHOT_WARMUP,
                                          timeout=SNAPSHOT_WAIT)
                    asked = 0.0
                # A photo is due: take it once the tool is lifted, or after one more interval anyway
                if not stopped and rec["clear_z"] is not None:
                    stopped = self._wait_tool_up(rec, next_shot + rec["interval"])
                with cam.cond:
                    jpeg = cam.frame if cam.live() else None
                if jpeg:
                    path = os.path.join(rec["dir"], "%06d.jpg" % n)
                    n += 1
                    try:
                        with open(path, "wb") as f:
                            f.write(jpeg)
                        rec["frames"].append(path)
                    except OSError as e:
                        log_timelapse.error("timelapse: cannot save a photo: %s", e)
                        break
                if stopped:
                    break  # the photo just taken shows the finished job
                if len(rec["frames"]) >= 2 * TIMELAPSE_MAX_FRAMES:
                    for old in rec["frames"][1::2]:
                        try:
                            os.remove(old)
                        except OSError:
                            pass
                    rec["frames"] = rec["frames"][::2]
                    rec["interval"] *= 2
                    log_timelapse.info("timelapse: long job, now a photo every %d s", rec["interval"])
                # Not two photos of the same moment when the last one waited for the tool
                next_shot = max(next_shot + rec["interval"], time.monotonic() + rec["interval"] / 2)
                if next_shot - time.monotonic() > CAMERA_IDLE_STOP + CAMERA_LEAD + 5.0:
                    cam.remove_client()
                    held = False
        finally:
            if held:
                cam.remove_client()

    def take(self):
        """End the recording (a job that starts next can record at once) and return it for finish(), or None."""
        with self.lock:
            rec, self.rec = self.rec, None
        if rec:
            rec["stop"].set()
        return rec

    def stop(self):
        """End the recording and make the video. Returns its path, or None (no camera, too short)."""
        return self.finish(self.take())

    def finish(self, rec):
        """Make the video of a recording from take(): slow (the recorder's last photo, then ffmpeg)."""
        if not rec:
            return None
        rec["thread"].join(30)
        try:
            return self._encode(rec)
        finally:
            shutil.rmtree(rec["dir"], ignore_errors=True)
            self._prune()

    def _encode(self, rec):
        frames = rec["frames"]
        if len(frames) < 3:
            log_timelapse.info("timelapse: only %d photo(s), no video", len(frames))
            return None
        for i, path in enumerate(frames):  # ffmpeg wants numbers without gaps
            os.replace(path, os.path.join(rec["dir"], "f%06d.jpg" % i))
        fps = max(4, min(30, math.ceil(len(frames) / TIMELAPSE_SECONDS)))
        job = os.path.splitext(os.path.basename(str(rec["file"]).replace("\\", "/")))[0] or "job"
        job = re.sub(r"[^\w.-]+", "_", job)[:60]
        base = os.path.join(TIMELAPSE_DIR, time.strftime("%Y-%m-%d_%H%M", time.localtime(rec["started"])) + "_" + job)
        stem, n = base, 1
        while os.path.exists(base + ".mp4") or os.path.exists(base + ".gif"):   # same job, same minute: keep both
            n += 1
            base = "%s-%d" % (stem, n)
        nice = ["nice", "-n", "10"] if shutil.which("nice") else []
        source = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-framerate", str(fps),
                  "-i", os.path.join(rec["dir"], "f%06d.jpg")]
        mp4 = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-color_range", "tv", "-preset", "veryfast",
               "-crf", "28", "-movflags", "+faststart", "-an"]
        scale = "scale='min(%d,iw)':-2:out_range=tv,format=yuv420p" % TIMELAPSE_WIDTH
        attempts = [
            # Standard (limited) range yuv420p: webcams give full-range JPEGs, which phones may not play.
            (base + ".mp4", ["-vf", TIMELAPSE_BLEND + scale] + mp4),
            (base + ".mp4", ["-vf", scale] + mp4),       # an ffmpeg too old to blend
            # ffmpeg without H.264: a GIF (bigger, but Telegram shows it the same way)
            (base + ".gif", ["-vf", "scale='min(480,iw)':-2:flags=lanczos,split[a][b];[a]palettegen[p];"
                                    "[b][p]paletteuse"]),
        ]
        t0 = time.monotonic()
        for out, opts in attempts:
            try:
                r = subprocess.run(nice + source + opts + [out], stdin=subprocess.DEVNULL, capture_output=True,
                                   text=True, timeout=900)
            except (OSError, subprocess.SubprocessError) as e:
                log_timelapse.error("timelapse: ffmpeg failed: %s", e)
                return None
            if r.returncode == 0 and os.path.isfile(out):
                log_timelapse.info("timelapse: %s (%d photos, %d with the tool lifted, %d fps, %.0f KB) made in %.0f s",
                                   os.path.basename(out), len(frames), rec["lifted"], fps,
                                   os.path.getsize(out) / 1024, time.monotonic() - t0)
                return out
            log_timelapse.warning("timelapse: ffmpeg could not make %s: %s", os.path.basename(out),
                                  (r.stderr or "").strip().replace("\n", " | ")[-300:])
            try:
                os.remove(out)
            except OSError:
                pass
        return None

    def _prune(self):
        files = self.list()
        total = 0
        for i, f in enumerate(files):   # newest first: keep TIMELAPSE_KEEP of them, within TIMELAPSE_KEEP_BYTES
            total += f["size"]
            if i < 1 or (i < TIMELAPSE_KEEP and total <= TIMELAPSE_KEEP_BYTES):
                continue
            try:
                os.remove(os.path.join(TIMELAPSE_DIR, f["name"]))
            except OSError:
                pass

    def list(self):
        """Finished timelapses, newest first."""
        try:
            files = [{"name": e.name, "size": e.stat().st_size, "mtime": e.stat().st_mtime}
                     for e in os.scandir(TIMELAPSE_DIR) if e.is_file() and e.name.endswith((".mp4", ".gif"))]
        except OSError:
            return []
        return sorted(files, key=lambda f: f["mtime"], reverse=True)
