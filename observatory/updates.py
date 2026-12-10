"""Updates of the app from GitHub: the app folder must be a git clone; update.sh does the work."""

import os
import re
import shutil
import subprocess
import threading
import time

from observatory.app import APP_DIR
from observatory.logs import log_update


UPDATE_SCRIPT = os.path.join(APP_DIR, "update.sh")
UPDATE_CHECK_EVERY = 6 * 3600
# Never let git (or ssh) wait for a password on the terminal: the server runs unattended.
GIT_ENV = dict(os.environ, GIT_TERMINAL_PROMPT="0",
               GIT_SSH_COMMAND=os.environ.get("GIT_SSH_COMMAND", "ssh -o BatchMode=yes"))


class Updater:
    """Looks for a newer version on GitHub and runs update.sh."""

    def __init__(self):
        self.lock = threading.Lock()
        self.info = {"git": True, "checked": None, "error": ""}
        self.busy = False
        self.check_lock = threading.Lock()   # one GitHub check at a time, see check()
        threading.Thread(target=self._auto_check, name="update-check", daemon=True).start()

    @staticmethod
    def available():
        return bool(shutil.which("git")) and os.path.isdir(os.path.join(APP_DIR, ".git"))

    def _git(self, *args, timeout=30):
        r = subprocess.run(["git", *args], cwd=APP_DIR, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           timeout=timeout, env=GIT_ENV)
        if r.returncode:
            raise RuntimeError((r.stderr or r.stdout).strip() or "git %s failed" % args[0])
        return r.stdout.rstrip()  # keep leading spaces: `git status --porcelain` lines start with one

    def is_ancestor(self, older, newer):
        """True if commit `older` is an ancestor of `newer` (False also when either is unknown)."""
        try:
            self._git("merge-base", "--is-ancestor", older, newer)
            return True
        except RuntimeError:
            return False

    def commit(self, ref):
        sha, subject, date = self._git("log", "-1", "--format=%h%x1f%s%x1f%cI", ref).split("\x1f")
        return {"sha": sha, "subject": subject, "date": date}

    def refresh(self, fetch):
        """Compare the local checkout with GitHub (`fetch` it first) and store the result in self.info."""
        info = {"git": True, "error": "", "checked": self.info.get("checked")}
        try:
            if fetch:
                self._git("fetch", "--quiet", "origin", timeout=60)
                info["checked"] = time.time()
            info["branch"] = self._git("rev-parse", "--abbrev-ref", "HEAD")
            info["current"] = self.commit("HEAD")
            try:
                info["latest"] = self.commit("@{u}")
                log = self._git("log", "--format=%h%x1f%s%x1f%cI%x1f%an", "HEAD..@{u}")
                info["commits"] = [dict(zip(("sha", "subject", "date", "author"), line.split("\x1f")))
                                   for line in log.splitlines() if line]
                info["behind"] = len(info["commits"])
                info["ahead"] = int(self._git("rev-list", "--count", "@{u}..HEAD"))
            except RuntimeError:
                info["error"] = "this branch has no counterpart on GitHub"
            info["dirty"] = [line[3:] for line in
                             self._git("status", "--porcelain", "--untracked-files=no").splitlines()]
            info["can_rollback"] = os.path.isfile(os.path.join(APP_DIR, ".git", "pcnc_previous"))
            try:
                info["web_url"] = github_web_url(self._git("remote", "get-url", "origin"))
            except RuntimeError:
                info["web_url"] = None
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            info["error"] = str(e)
        info["auto_restart"] = bool(os.environ.get("INVOCATION_ID"))  # set when systemd runs us
        if info["error"]:
            log_update.warning("update check: %s", info["error"])
        elif fetch:
            log_update.info("checked GitHub: %s (installed %s)", "%d update(s) available" % info.get("behind", 0)
                            if info.get("behind") else "up to date", info["current"]["sha"])
        with self.lock:
            self.info = info
        return dict(info, ok=not info["error"])

    def status(self):
        """The update state for the Settings page."""
        with self.lock:
            return dict(self.info, busy=self.busy)

    def summary(self):
        """How many commits behind, and the current sha, for the dashboard state."""
        with self.lock:
            return {"behind": self.info.get("behind", 0), "current": (self.info.get("current") or {}).get("sha")}

    def check(self):
        """Check GitHub now. The System page checks each time it opens, so a check may already
        be running (another browser, the 6-hourly one): then wait for it and use its answer.
        While update.sh runs there is nothing to check: the answer is the last one."""
        with self.lock:
            if self.busy:
                return dict(self.info, ok=not self.info["error"])
        if not self.check_lock.acquire(blocking=False):
            with self.check_lock:
                pass
            with self.lock:
                return dict(self.info, ok=not self.info["error"])
        try:
            return self.refresh(fetch=True)
        finally:
            self.check_lock.release()

    def apply(self, action):
        """Run update.sh (update | rollback). Returns {ok, output, restarting}. Waits for a running check
        first: its git fetch and status must not hold .git locks while update.sh fetches and merges."""
        with self.lock:
            if self.busy:
                return {"ok": False, "message": "an update is already running"}
            self.busy = True
        try:
            with self.check_lock:
                before = self._git("rev-parse", "HEAD")
                r = subprocess.run(["sh", UPDATE_SCRIPT, action], cwd=APP_DIR, stdin=subprocess.DEVNULL,
                                   capture_output=True, text=True, timeout=180, env=GIT_ENV)
                output = (r.stdout + r.stderr).strip()
                changed = self._git("rev-parse", "HEAD") != before
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            log_update.exception("%s failed", action)
            return {"ok": False, "message": str(e), "output": str(e)}
        finally:
            with self.lock:
                self.busy = False
        self.refresh(fetch=False)
        restarting = r.returncode == 0 and changed and bool(os.environ.get("INVOCATION_ID"))
        if r.returncode == 0 and changed and not restarting:
            output += "\nRestart server.py to run the new version."
        (log_update.info if r.returncode == 0 else log_update.error)(
            "%s (exit code %d): %s", action, r.returncode, output.replace("\n", " | "))
        return {"ok": r.returncode == 0, "message": output.splitlines()[-1] if output else "",
                "output": output, "restarting": restarting}

    def _auto_check(self):
        time.sleep(20)
        while True:
            try:
                self.check()
            except Exception:
                log_update.exception("update check failed")
            time.sleep(UPDATE_CHECK_EVERY)


def github_web_url(remote):
    """https://github.com/owner/repo for a GitHub remote (https or ssh), else None."""
    m = re.match(r"(?:https?://|ssh://)?(?:[^@/]+@)?github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?/?$", remote or "")
    return "https://github.com/%s/%s" % m.groups() if m else None
