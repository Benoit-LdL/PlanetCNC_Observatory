"""The job timelapse: camera pictures taken during a job, made into a short video when it ends (sent
on Telegram, and kept in the data folder's timelapses/)."""

import math
import os
import re
import shutil
import subprocess
import threading
import time

from observatory import app
from observatory.app import DATA_DIR
from observatory.camera import SNAPSHOT_WARMUP
from observatory.logs import log_notify
from observatory.settings import SETTINGS


TIMELAPSE_DIR = os.path.join(DATA_DIR, "timelapses")
TIMELAPSE_KEEP = 20             # finished timelapses kept on the Pi
TIMELAPSE_MAX_FRAMES = 300      # frames kept per job: more are thinned out while recording
TIMELAPSE_SECONDS = 20          # aimed length of the finished video
TIMELAPSE_WIDTH = 960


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
            log_notify.warning("timelapse folder %s: %s", TIMELAPSE_DIR, e)

    def start(self, job_file):
        if not (SETTINGS["timelapse"] and app.CAMERA and app.CAMERA.enabled()):
            return
        with self.lock:
            if self.rec:
                return
            folder = os.path.join(TIMELAPSE_DIR, ".frames-%d" % time.time())
            try:
                os.makedirs(folder)
            except OSError as e:
                log_notify.error("timelapse: cannot create %s: %s", folder, e)
                return
            self.rec = {"dir": folder, "file": job_file, "started": time.time(), "stop": threading.Event(),
                        "frames": [], "interval": float(SETTINGS["timelapse_interval"])}
            rec = self.rec
        rec["thread"] = threading.Thread(target=self._record, args=(rec,), name="timelapse", daemon=True)
        rec["thread"].start()
        log_notify.info("timelapse started: a photo every %d s", rec["interval"])

    def _record(self, rec):
        app.CAMERA.add_client()
        n = 0
        try:
            next_shot = time.time() + SNAPSHOT_WARMUP
            while True:
                stopped = rec["stop"].wait(max(0.0, next_shot - time.time()))
                with app.CAMERA.cond:
                    jpeg = app.CAMERA.frame if app.CAMERA.live() else None
                if jpeg:
                    path = os.path.join(rec["dir"], "%06d.jpg" % n)
                    n += 1
                    try:
                        with open(path, "wb") as f:
                            f.write(jpeg)
                        rec["frames"].append(path)
                    except OSError as e:
                        log_notify.error("timelapse: cannot save a photo: %s", e)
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
                    log_notify.info("timelapse: long job, now a photo every %d s", rec["interval"])
                next_shot += rec["interval"]
        finally:
            app.CAMERA.remove_client()

    def stop(self):
        """End the recording and make the video. Returns its path, or None (no camera, too short)."""
        with self.lock:
            rec, self.rec = self.rec, None
        if not rec:
            return None
        rec["stop"].set()
        rec["thread"].join(30)
        try:
            return self._encode(rec)
        finally:
            shutil.rmtree(rec["dir"], ignore_errors=True)
            self._prune()

    def _encode(self, rec):
        frames = rec["frames"]
        if len(frames) < 3:
            log_notify.info("timelapse: only %d photo(s), no video", len(frames))
            return None
        for i, path in enumerate(frames):  # ffmpeg wants numbers without gaps
            os.replace(path, os.path.join(rec["dir"], "f%06d.jpg" % i))
        fps = max(4, min(30, math.ceil(len(frames) / TIMELAPSE_SECONDS)))
        job = os.path.splitext(os.path.basename(str(rec["file"]).replace("\\", "/")))[0] or "job"
        job = re.sub(r"[^\w.-]+", "_", job)[:60]
        base = os.path.join(TIMELAPSE_DIR, time.strftime("%Y-%m-%d_%H%M", time.localtime(rec["started"])) + "_" + job)
        nice = ["nice", "-n", "10"] if shutil.which("nice") else []
        source = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-framerate", str(fps),
                  "-i", os.path.join(rec["dir"], "f%06d.jpg")]
        attempts = [
            # Standard (limited) range yuv420p: webcams give full-range JPEGs, which phones may not play.
            (base + ".mp4", ["-vf", "scale='min(%d,iw)':-2:out_range=tv,format=yuv420p" % TIMELAPSE_WIDTH,
                             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-color_range", "tv", "-preset", "veryfast",
                             "-crf", "28", "-movflags", "+faststart", "-an"]),
            # ffmpeg without H.264: a GIF (bigger, but Telegram shows it the same way)
            (base + ".gif", ["-vf", "scale='min(480,iw)':-2:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse"]),
        ]
        t0 = time.time()
        for out, opts in attempts:
            try:
                r = subprocess.run(nice + source + opts + [out], stdin=subprocess.DEVNULL, capture_output=True,
                                   text=True, timeout=900)
            except (OSError, subprocess.SubprocessError) as e:
                log_notify.error("timelapse: ffmpeg failed: %s", e)
                return None
            if r.returncode == 0 and os.path.isfile(out):
                log_notify.info("timelapse: %s (%d photos, %d fps, %.0f KB) made in %.0f s", os.path.basename(out),
                                len(frames), fps, os.path.getsize(out) / 1024, time.time() - t0)
                return out
            log_notify.warning("timelapse: ffmpeg could not make %s: %s", os.path.basename(out),
                               (r.stderr or "").strip().replace("\n", " | ")[-300:])
            try:
                os.remove(out)
            except OSError:
                pass
        return None

    def _prune(self):
        for old in self.list()[TIMELAPSE_KEEP:]:
            try:
                os.remove(os.path.join(TIMELAPSE_DIR, old["name"]))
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

    def recording(self):
        return self.rec is not None
