"""Home Assistant's REST API: the address and token in Settings > Home Assistant, used by the air
quality (reading only, air.py) and the shop devices (reading, and switching the devices chosen in Settings,
shop.py). Home Assistant over MQTT is in mqtt.py."""

import http.client
import json
import re
import threading
import urllib.parse

from observatory.settings import SETTINGS, clean_keys

HA_RETRY = 30.0   # seconds before polling Home Assistant again after an error (air.py, shop.py)


def ha_configured():
    """Whether the Home Assistant address and token are set in Settings."""
    return bool(SETTINGS["ha_url"] and SETTINGS["ha_token"])


_LOCAL = threading.local()   # one kept-alive connection per thread (air, shop, request threads): no TCP set-up per entity


def _connection(url):
    """This thread's connection to Home Assistant at `url` (the base address from Settings), opened if needed."""
    conn = getattr(_LOCAL, "conn", None)
    if conn is not None and _LOCAL.url == url:
        return conn, True
    _drop()
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("unknown url type: %s" % url)
    cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    _LOCAL.conn, _LOCAL.url = cls(parts.hostname, parts.port, timeout=8), url
    return _LOCAL.conn, False


def _drop():
    conn = getattr(_LOCAL, "conn", None)
    _LOCAL.conn = _LOCAL.url = None
    if conn is not None:
        try:
            conn.close()
        except OSError:
            pass


def ha_request(path, body=None):
    """GET `path` from Home Assistant, or POST `body` (JSON) to it, and return the answer's JSON. The connection is
    kept open between calls (opened again when Home Assistant closed it or the address changed).

    Raises RuntimeError with a message for people.
    """
    url = SETTINGS["ha_url"]
    headers = {"Authorization": "Bearer " + SETTINGS["ha_token"], "Accept": "application/json",
               **({"Content-Type": "application/json"} if body is not None else {})}
    data = None if body is None else json.dumps(body).encode("utf-8")
    try:
        for attempt in (0, 1):
            conn, reused = _connection(url)
            try:
                conn.request("GET" if body is None else "POST", urllib.parse.urlsplit(url).path + path,
                             body=data, headers=headers)
                r = conn.getresponse()
                raw = r.read()
            except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError):
                _drop()
                if reused and attempt == 0:   # Home Assistant closed the idle connection: once more on a new one
                    continue
                raise
            break
        if r.will_close:
            _drop()
        if r.status == 401:
            raise RuntimeError("Home Assistant refused the token (401)")
        if r.status >= 400:
            raise RuntimeError("Home Assistant answered HTTP %d" % r.status)
        return json.loads(raw or b"null")
    except RuntimeError:
        raise
    except (OSError, http.client.HTTPException) as e:  # e.g. a reply cut off half way
        _drop()
        raise RuntimeError("cannot reach Home Assistant: %s" % getattr(e, "reason", e))
    except ValueError:
        _drop()
        raise RuntimeError("Home Assistant sent something that isn't JSON - is the address right?")


def _url(v):
    url = str(v or "").strip().rstrip("/")
    if url and not re.match(r"^https?://[^\s/]+(/\S*)?$", url):
        raise ValueError("the address starts with http:// or https://, e.g. http://homeassistant.local:8123")
    return url


def _token(v):
    token = str(v or "").strip()
    if token and not re.match(r"^[\w.-]{20,}$", token):
        raise ValueError("that doesn't look like a long-lived access token")
    return token


def clean_settings(data):
    """The Home Assistant address and token asked for in `data`, cleaned: {key: value}. Raises ValueError with
    what to enter."""
    return clean_keys(data, (("ha_url", _url), ("ha_token", _token)))
