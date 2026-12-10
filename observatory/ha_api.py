"""Home Assistant's REST API: the address and token in Settings > Home Assistant, used by the air
quality (reading only, air.py) and the shop devices (reading, and switching the devices chosen in Settings,
shop.py). Home Assistant over MQTT is in mqtt.py."""

import http.client
import json
import urllib.error
import urllib.request

from observatory.settings import SETTINGS

HA_RETRY = 30.0   # seconds before polling Home Assistant again after an error (air.py, shop.py)


def ha_configured():
    """Whether the Home Assistant address and token are set in Settings."""
    return bool(SETTINGS["ha_url"] and SETTINGS["ha_token"])


def ha_request(path, body=None):
    """GET `path` from Home Assistant, or POST `body` (JSON) to it, and return the answer's JSON.

    Raises RuntimeError with a message for people.
    """
    req = urllib.request.Request(SETTINGS["ha_url"] + path, headers={
        "Authorization": "Bearer " + SETTINGS["ha_token"], "Accept": "application/json",
        **({"Content-Type": "application/json"} if body is not None else {})},
        data=None if body is None else json.dumps(body).encode("utf-8"))
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise RuntimeError("Home Assistant refused the token (401)")
        raise RuntimeError("Home Assistant answered HTTP %d" % e.code) from e
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:  # e.g. a reply cut off half way
        raise RuntimeError("cannot reach Home Assistant: %s" % getattr(e, "reason", e))
    except ValueError:
        raise RuntimeError("Home Assistant sent something that isn't JSON - is the address right?")
