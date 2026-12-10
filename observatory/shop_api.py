"""The shop devices (plugs, lights, fans) of the dashboard's top bar, switched through Home Assistant (shop.py).

    GET  /api/shop/choices                  the devices Home Assistant has, for Settings
    GET  /api/shop/icon?name=mdi:saw-blade  that icon's drawing, for the preview in Settings
    POST /api/shop/switch {"entity", "on"}  turn a device on or off
    POST /api/shop/preset {"entity", "preset"}   set a fan's preset mode
"""

from observatory import app, routes
from observatory.ha_api import ha_configured
from observatory.logs import log_shop
from observatory.shop import mdi_path


def _choices(h):
    if not app.SHOP or not ha_configured():
        h.send_json(409, {"ok": False, "message": "set up the Home Assistant address and token first"})
        return
    try:
        h.send_json(200, {"ok": True, "entities": app.SHOP.choices()})
    except RuntimeError as e:
        h.send_json(502, {"ok": False, "message": str(e)})


def _icon(h):
    """?name=mdi:saw-blade (or saw-blade): that icon's drawing, for the preview in Settings."""
    icon = h.query("name").strip().lower()
    icon = icon if icon.startswith("mdi:") else "mdi:" + icon
    try:
        h.send_json(200, {"ok": True, "icon": icon, "path": mdi_path(icon)})
    except ValueError as e:
        h.send_json(404, {"ok": False, "message": str(e)})
    except RuntimeError as e:
        h.send_json(502, {"ok": False, "message": str(e)})


def _switch(h):
    data = h.json_body()
    if data is None:
        return
    entity, on = str(data.get("entity") or ""), bool(data.get("on"))
    try:
        name = app.SHOP.switch(entity, on) if app.SHOP else None
    except ValueError as e:
        h.send_json(400, {"ok": False, "message": str(e)})
        return
    except RuntimeError as e:
        log_shop.warning("%s %s: %s", "turn on" if on else "turn off", entity, e)
        h.send_json(502, {"ok": False, "message": str(e)})
        return
    log_shop.info("%s turned %s from %s", entity, "on" if on else "off", h.client_address[0])
    app.HUB.log("info", "%s turned %s" % (name, "on" if on else "off"))
    h.send_json(200, {"ok": True, "message": "%s turned %s" % (name, "on" if on else "off")})


def _preset(h):
    data = h.json_body()
    if data is None:
        return
    entity, preset = str(data.get("entity") or ""), str(data.get("preset") or "")
    try:
        name = app.SHOP.set_preset(entity, preset) if app.SHOP else None
    except ValueError as e:
        h.send_json(400, {"ok": False, "message": str(e)})
        return
    except RuntimeError as e:
        log_shop.warning("preset %s %s: %s", entity, preset, e)
        h.send_json(502, {"ok": False, "message": str(e)})
        return
    log_shop.info("%s set to %s from %s", entity, preset, h.client_address[0])
    app.HUB.log("info", "%s set to %s" % (name, preset))
    h.send_json(200, {"ok": True, "message": "%s set to %s" % (name, preset)})


def setup():
    """Wire the shop devices (app.SHOP: their job automations hook into every state update) and register their
    routes (observatory/routes.py). Called by server.py once app.SHOP exists."""
    routes.STATE_HOOKS.append(app.SHOP.on_state)   # turn a device on at a job, off after
    routes.get("/api/shop/choices", _choices)
    routes.get("/api/shop/icon", _icon)
    routes.post("/api/shop/switch", _switch)
    routes.post("/api/shop/preset", _preset)
