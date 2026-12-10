"""What a feature adds to the server without editing handler.py or bridge.py: its API paths, its fields
in the machine state, and a hook on every state update. Each feature module (history.py, maintenance.py,
gcode_meta.py...) registers here from its setup(), which server.py calls at start-up.

    GET[path] = fn(handler)     /api/... answered by fn; handler._query(name), handler._json(code, obj),
                                handler._send(code, body, ctype) as in handler.py
    POST[path] = fn(handler)    the same for POST, after handler._require_writer() has passed; fn reads
                                the body itself: data = handler.json_body(max_bytes=1 MB), a dict (empty
                                body: {}), or None after it answered 400 / 413 (then fn just returns)
    STATE[key] = fn()           state[key] = fn() in every snapshot (/api/state, /api/events): keep it cheap
    STATE_HOOKS: fn(old, new)   called with every state update from the bridge, with the hub's lock held:
                                only look and queue, never block (no file or network I/O). old is {} at first.
"""

GET = {}
POST = {}
STATE = {}
STATE_HOOKS = []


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
