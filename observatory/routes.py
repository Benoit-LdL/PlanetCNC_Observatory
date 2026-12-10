"""The one place that says which path is answered by what: the API paths of every feature, its fields in the
machine state, and a hook on every state update. Handler (handler.py) looks a request's path up here, so a new
route is one line in the feature's setup() (which server.py calls at start-up), not an edit of handler.py or
bridge.py. handler.py registers the pages and streams it serves itself; files_api.py, settings_api.py, tng_api.py,
shop_api.py, system_api.py, logs_api.py, surfacing.py, tuning.py, history.py, maintenance.py, gcode_meta.py and
outline.py the rest.

    GET[path] = fn(handler)     /api/... answered by fn; handler.query(name), handler.send_json(code, obj),
                                handler.send_body(code, body, ctype) (the older names _query, _json, _send work too)
    POST[path] = fn(handler)    the same for POST, after handler.require_writer() has passed (the X-CNC-Control
                                check: done once for every route here, fn doesn't repeat it); fn reads the body
                                itself: data = handler.json_body(max_bytes=1 MB), a dict (empty body: {}), or None
                                after it answered 400 / 413 (then fn just returns)
    SLOW_OK                     the paths that may take long (uploads, a zip, a stream, a TNG command, an update):
                                a request there is not logged as a "slow request"
    STATE[key] = fn()           state[key] = fn() in every snapshot (/api/state, /api/events): keep it cheap
    STATE_HOOKS: fn(old, new)   called with every state update from the bridge, with the hub's lock held:
                                only look and queue, never block (no file or network I/O). old is {} at first.

The API's conventions, for a new route: keys in snake_case; a time is epoch seconds (a float or int); an answer to a
write is {"ok": true, ...} or {"ok": false, "message": "what went wrong"} with a 4xx / 5xx status (the page shows the
message); an unknown /api/ path is that same JSON with a 404. The pages read it with msg.js fetchJson / postJson.

get() and post() register with a check that a path isn't taken twice; features may also assign to GET / POST.
The bridge's own posts (/api/state, /api/program) are not here: they have a token, not X-CNC-Control (handler.py).
"""

GET = {}
POST = {}
SLOW_OK = set()
STATE = {}
STATE_HOOKS = []


def _add(table, path, fn, slow_ok):
    if path in table:
        raise ValueError("route %s is registered twice" % path)
    table[path] = fn
    if slow_ok:
        SLOW_OK.add(path)


def get(path, fn, slow_ok=False):
    """GET `path` is answered by fn(handler). slow_ok: it may take long (not logged as a slow request)."""
    _add(GET, path, fn, slow_ok)


def post(path, fn, slow_ok=False):
    """POST `path` is answered by fn(handler), once the request has X-CNC-Control. slow_ok: as get()."""
    _add(POST, path, fn, slow_ok)


def error_changed(log, old, new, fmt="%s", *args):
    """For the integrations' workers: log `new` as a warning only when it differs from the error shown
    now (`old`), so an outage doesn't fill the log. fmt/args: the line, with `new` as its first value."""
    if new == old:
        return False
    log.warning(fmt, new, *args)
    return True


def recovered(log, old, text):
    """Log `text` (info) when there was an error (`old`) and the integration works again."""
    if old:
        log.info(text)
