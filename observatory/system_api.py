"""The System page and the app's updates: the Pi's health and versions, the OS packages, reboot / shut down, and
updating the app from GitHub.

    GET  /api/system                              the page's data (system.py)
    GET  /api/update                              the app's update status (updates.py)
    POST /api/update/check | apply | rollback     check for, install or undo an update (apply restarts the server)
    POST /api/system/os/check | upgrade           the Pi's OS packages (apt)
    POST /api/system/power {"action"}             reboot or shut down the Pi
None of them runs while a program is running, except the checks."""

import functools
import logging
import os
import threading

from observatory import app, routes
from observatory.logs import LOG
from observatory.system import power_action, system_view


def _status(h):
    h.send_json(200, app.UPDATER.status() if app.UPDATER else {"git": False, "message": app.UPDATES_OFF_REASON})


def _update(h, action):
    if not app.UPDATER:
        h.send_json(409, {"ok": False, "message": app.UPDATES_OFF_REASON})
        return
    if action == "check":
        h.send_json(200, app.UPDATER.check())
        return
    if app.HUB.machine().get("running"):
        h.send_json(409, {"ok": False, "message": "A program is running - update afterwards"})
        return
    app.HUB.log("cmd", "software %s" % action)
    result = app.UPDATER.apply(action)
    app.HUB.log("ok" if result["ok"] else "err", (result.get("output") or result.get("message", "")).strip()[-300:])
    h.send_json(200 if result["ok"] else 409, result)
    if result.get("restarting"):
        # systemd (Restart=always) starts the new version a few seconds after we exit.
        LOG.info("restarting to run the new version")
        threading.Timer(1.0, lambda: (logging.shutdown(), os._exit(0))).start()


def _os(h, action):
    data = h.json_body()
    if data is None:
        return
    if not app.OS_PACKAGES:
        h.send_json(409, {"ok": False, "message": "only available on a Linux computer with apt"})
        return
    if action == "check":
        h.send_json(200, dict(app.OS_PACKAGES.check(), ok=True))
        return
    if app.HUB.machine().get("running"):
        h.send_json(409, {"ok": False, "message": "A program is running - do this afterwards"})
        return
    who = h.who()
    if action == "upgrade":
        result = app.OS_PACKAGES.upgrade(who)
    else:
        result = power_action(str(data.get("action", "")), who)
    h.send_json(200 if result["ok"] else 409, result)


def setup():
    """Register this feature's routes (observatory/routes.py). Called by server.py."""
    routes.get("/api/update", _status)
    routes.get("/api/system", lambda h: h.send_json(200, system_view(h.query("have"))))
    for action in ("check", "apply", "rollback"):
        # the page's words for what UPDATER.apply is told: "apply" installs ("update")
        routes.post("/api/update/" + action, functools.partial(_update, action={"apply": "update"}.get(action, action)),
                    slow_ok=True)
    routes.post("/api/system/os/check", functools.partial(_os, action="check"), slow_ok=True)
    routes.post("/api/system/os/upgrade", functools.partial(_os, action="upgrade"))
    routes.post("/api/system/power", functools.partial(_os, action="power"))
