"""The Surfacing page's side of the server: what it keeps in the data folder (its material presets and bits, its
"More settings", the last program it loaded into TNG, for Surface more), their API (below the classes), and the rules of
Surface more that /api/tng/send (tng_api.py) applies to a program sent from the page."""

import json
import math
import os
import threading
import time

from observatory import app, routes
from observatory.app import DATA_DIR
from observatory.logs import log_files
from observatory.util import set_aside_corrupt


PRESETS_FILE = os.path.join(DATA_DIR, "surfacing_presets.json")   # material presets of the /surfacing page
BITS_FILE = os.path.join(DATA_DIR, "surfacing_bits.json")         # surfacing bits of the /surfacing page
SURF_DEFAULTS_FILE = os.path.join(DATA_DIR, "surfacing_defaults.json")   # the /surfacing page's "More settings"
# Their names before the page was called Surfacing (Planing): renamed when found, see SurfacingPresets
OLD_PRESETS_FILE = os.path.join(DATA_DIR, "planing_presets.json")
OLD_BITS_FILE = os.path.join(DATA_DIR, "planing_bits.json")
SURF_LAST_FILE = os.path.join(DATA_DIR, "surfacing_last.json")   # the last surfacing program loaded (Surface more)
MAX_PARAMS_JSON = 8000   # characters of the form's values (surfacing.params) kept for Surface more
Z_TOLERANCE = 0.005      # mm: the Z zero may differ this much from when the last program was loaded


class SurfacingPresets:
    """Named values for the /surfacing page, kept in a JSON file in the data folder so every device
    sees the same ones: the cutting values per material (oak, cherry...) in surfacing_presets.json,
    and the surfacing bits (their diameter) in surfacing_bits.json."""

    MAX_PRESETS = 100
    MAX_NAME = 40

    def __init__(self, path, keys=("rpm", "feed", "plunge", "stepdown", "stepover"), what="material",
                 what_plural="materials", old_path=None):
        self.path, self.keys, self.what, self.what_plural = path, keys, what, what_plural
        self.lock = threading.Lock()
        self.presets = {}
        if old_path and os.path.isfile(old_path) and not os.path.exists(path):
            try:   # saved under the page's old name (Planing): keep them under the new one
                os.replace(old_path, path)
                log_files.info("renamed %s to %s", os.path.basename(old_path), os.path.basename(path))
            except OSError as e:
                log_files.warning("cannot rename %s to %s: %s", old_path, path, e)
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f).get("presets", {})
            self.presets = {str(k): v for k, v in data.items() if isinstance(v, dict)}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError) as e:
            set_aside_corrupt(path, e, "starting without surfacing %s" % what_plural)

    def list(self):
        with self.lock:
            return {k: dict(v) for k, v in self.presets.items()}

    def clean(self, name, values):
        """(name, values) checked, or raises ValueError with a message for the page."""
        name = " ".join(str(name or "").split())
        if not name or len(name) > self.MAX_NAME:
            raise ValueError("a %s name of 1 to %d characters is needed" % (self.what, self.MAX_NAME))
        if not isinstance(values, dict):
            raise ValueError("invalid values")
        out = {}
        for k in self.keys:
            v = values.get(k)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
                raise ValueError("invalid value for %s" % k)
            out[k] = v
        return name, out

    def save(self, name, values, replaces=None):
        """Save under `name`; `replaces`: the name it is renamed from, dropped in the same write."""
        with self.lock:
            # A name that differs only in case replaces the existing one (Oak = oak)
            new = {k: v for k, v in self.presets.items() if k.lower() != name.lower() and k != replaces}
            if len(new) >= self.MAX_PRESETS:
                raise ValueError("at most %d %s" % (self.MAX_PRESETS, self.what_plural))
            new[name] = values
            self._write(new)

    def import_many(self, items, replace):
        """Save many at once, with one write of the file. items: {name: values}; a name that is already
        saved (any case) is replaced when `replace`, else kept. Returns ([names saved], {name: why not})."""
        if not isinstance(items, dict):
            raise ValueError("invalid presets")
        added, errors = [], {}
        with self.lock:
            trial = dict(self.presets)
            for raw, values in items.items():
                try:
                    name, values = self.clean(raw, values)
                except ValueError as e:
                    errors[str(raw)] = str(e)
                    continue
                clash = [k for k in trial if k.lower() == name.lower()]
                if clash and not replace:
                    continue
                for k in clash:
                    del trial[k]
                if len(trial) >= self.MAX_PRESETS:
                    errors[name] = "at most %d %s" % (self.MAX_PRESETS, self.what_plural)
                    continue
                trial[name] = values
                added.append(name)
            if added:
                self._write(trial)
        return added, errors

    def delete(self, name):
        with self.lock:
            if name not in self.presets:
                return False
            self._write({k: v for k, v in self.presets.items() if k != name})
            return True

    def _write(self, presets):
        """Write `presets`; they replace the current ones only once written."""
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"presets": presets}, f, indent=1, sort_keys=True)
        os.replace(tmp, self.path)
        self.presets = presets


class SurfacingDefaults:
    """The /surfacing page's "More settings" (safe height, run past the edges...), kept in
    surfacing_defaults.json so every device and every new tab starts from the last values set."""

    # key -> (kind, smallest value allowed)
    KEYS = {"safe": ("num", 1), "clearance": ("num", 0), "dwell": ("num", 0), "parkGap": ("num", 0),
            "clearTurn": ("bool", None), "cleanEdges": ("bool", None)}

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.values = {}
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f).get("values", {})
            self.values = self.clean(data, strict=False)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError) as e:
            set_aside_corrupt(path, e, "starting from the page's own defaults")

    def get(self):
        with self.lock:
            return dict(self.values)

    def clean(self, values, strict=True):
        """The known keys of `values`, checked. strict: a bad value raises ValueError, else it's dropped."""
        if not isinstance(values, dict):
            raise ValueError("invalid values")
        out = {}
        for k, (kind, low) in self.KEYS.items():
            if k not in values:
                continue
            v = values[k]
            if kind == "bool":
                ok = isinstance(v, bool)
            else:
                ok = not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v) and v >= low
            if ok:
                out[k] = v
            elif strict:
                raise ValueError("invalid value for %s" % k)
        return out

    def update(self, values):
        """Merge the (cleaned) values in and write the file; returns all of them."""
        with self.lock:
            new = dict(self.values, **values)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"values": new}, f, indent=1, sort_keys=True)
            os.replace(tmp, self.path)
            self.values = new
            return dict(new)


def work_z_offset(state):
    """Work Z minus machine Z: where TNG's Z zero is. It changes when Z is set again (touched off, zeroed)
    or the tool length changes; None when TNG doesn't report the positions."""
    w, m = state.get("work") or [], state.get("machine") or []
    try:
        return round(float(w[2]) - float(m[2]), 4)
    except (IndexError, TypeError, ValueError):
        return None


class SurfacingLast:
    """The last program the /surfacing page loaded into TNG, for its Surface more button: the values it was
    made from, where its last pass was (finalTop), and TNG's Z zero and tool when it was loaded, so a Z
    zero set again since is noticed. Kept in surfacing_last.json, so any device can continue from it."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.last = None
        try:
            with open(path, encoding="utf-8") as f:
                last = json.load(f)
            self.last = last if isinstance(last, dict) and isinstance(last.get("params"), dict) else None
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            set_aside_corrupt(path, e, "Surface more starts from the next program loaded")

    def get(self):
        with self.lock:
            return dict(self.last) if self.last else None

    def set(self, last):
        with self.lock:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(last, f, indent=1)
            os.replace(tmp, self.path)
            self.last = last
            return dict(last)


def check_send(surf):
    """(finalTop, top) of the surfacing information that comes with a program sent from the /surfacing page
    (what it was made from, kept for Surface more); raises ValueError when it isn't what the page sends."""
    try:
        if not isinstance(surf.get("params"), dict) or len(json.dumps(surf["params"])) > MAX_PARAMS_JSON:
            raise ValueError
        final_top, top = float(surf["finalTop"]), float(surf["top"])
        if not (math.isfinite(final_top) and math.isfinite(top)):
            raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError):
        raise ValueError("surfacing: expected params, finalTop and top")
    return final_top, top


def more_refusal(last, z_offset, final_top):
    """Why Surface more must not go ahead, or "". It continues from where the last program ended, from the same Z
    zero: refused if Z was set again since (it would cut from the wrong height), or if it doesn't go deeper than
    before. `last`: SurfacingLast.get(); z_offset: work_z_offset() now; final_top: where this program's last pass is."""
    if not last:
        return "there is no earlier surfacing program to continue from"
    if z_offset is None or last.get("zOffset") is None:
        return "TNG doesn't report the machine's position: can't check the Z zero"
    if abs(z_offset - last["zOffset"]) > Z_TOLERANCE:
        return ("Z zero is %.3g mm %s than when %s was loaded (Z was set again): Surface more would cut "
                "from the wrong height - make a new program with the form instead"
                % (abs(z_offset - last["zOffset"]), "lower" if z_offset > last["zOffset"] else "higher",
                   last.get("name")))
    if final_top >= float(last.get("finalTop", 0)) - 1e-6:
        return "it must go deeper than the last program (Z%s)" % last.get("finalTop")
    return ""


def remember_loaded(result, name, surf, final_top, top, z_offset, state, last):
    """A surfacing program was loaded in TNG (result["ok"]): keep what it was made from for Surface more, and
    put it in `result` as "surfacing_last". `last`: the program it continues when `surf` says more, else None."""
    more = bool(surf.get("more"))
    record = {"name": name, "time": time.time(), "params": surf["params"], "top": top, "finalTop": final_top,
              "zOffset": z_offset, "tool": state.get("tool"),
              "first": last.get("first") or last.get("name") if more else name,
              "more": (int(last.get("more") or 0) + 1) if more else 0}
    try:
        result["surfacing_last"] = app.SURF_LAST.set(record)
    except OSError as e:
        log_files.error("cannot save %s: %s", SURF_LAST_FILE, e)
    log_files.info("surfacing program loaded: %s, last pass at Z%s%s", name, final_top,
                   " (Surface more, from Z%s)" % last.get("finalTop") if more else "")


# ----- the API (observatory/routes.py) -----

def _api_last(h):
    state = app.HUB.machine()
    h.send_json(200, {"ok": True, "last": app.SURF_LAST.get(),
                      "now": {"zOffset": work_z_offset(state), "tool": state.get("tool"),
                              "online": state["bridge_online"]}})


def _api_defaults_change(h):
    """Save the /surfacing page's "More settings": {"values": {key: value, ...}}, any of them."""
    data = h.json_body()
    if data is None:
        return
    try:
        values = app.SURF_DEFAULTS.clean(data.get("values"))
    except (ValueError, AttributeError) as e:
        h.send_json(400, {"ok": False, "message": str(e) if isinstance(e, ValueError) else "invalid values"})
        return
    try:
        saved = app.SURF_DEFAULTS.update(values)
    except OSError as e:
        log_files.error("cannot save the surfacing defaults: %s", e)
        h.send_json(500, {"ok": False, "message": "could not save: %s" % e})
        return
    log_files.info("surfacing defaults saved: %s (from %s)", values, h.client_address[0])
    h.send_json(200, {"ok": True, "values": saved})


def _api_presets_change(h, store):
    """Save, import or delete a material or a bit (store: app.PRESETS or app.BITS)."""
    data = h.json_body()
    if data is None:
        return
    action = data.get("action")
    try:
        if action == "save":
            name, values = store.clean(data.get("name"), data.get("values"))
            replaces = data.get("replaces")   # a rename: the old name goes in the same write
            store.save(name, values, replaces if isinstance(replaces, str) else None)
            log_files.info("surfacing %s %s saved: %s (from %s)", store.what, name, values, h.client_address[0])
            result = {"ok": True, "name": name, "message": "Saved %s" % name}
        elif action == "import":   # many at once, one write of the file
            added, errors = store.import_many(data.get("presets"), data.get("replace") is True)
            log_files.info("surfacing %s imported: %d saved, %d refused (from %s)", store.what_plural,
                           len(added), len(errors), h.client_address[0])
            result = {"ok": True, "added": len(added), "errors": errors, "message": "Imported %d" % len(added)}
        elif action == "delete":
            name = str(data.get("name", ""))
            if not store.delete(name):
                h.send_json(404, {"ok": False, "message": "no %s called %s" % (store.what, name)})
                return
            log_files.info("surfacing %s %s deleted (from %s)", store.what, name, h.client_address[0])
            result = {"ok": True, "message": "Deleted %s" % name}
        else:
            h.send_json(400, {"ok": False, "message": "unknown action"})
            return
    except ValueError as e:
        h.send_json(400, {"ok": False, "message": str(e)})
        return
    except OSError as e:
        log_files.error("cannot save the surfacing %s: %s", store.what_plural, e)
        h.send_json(500, {"ok": False, "message": "could not save: %s" % e})
        return
    h.send_json(200, dict(result, presets=store.list()))


def setup():
    """Create this feature's stores (app.PRESETS, BITS, SURF_DEFAULTS, SURF_LAST) and register its routes
    (observatory/routes.py). Called by server.py."""
    app.PRESETS = SurfacingPresets(PRESETS_FILE, old_path=OLD_PRESETS_FILE)
    app.BITS = SurfacingPresets(BITS_FILE, keys=("d",), what="bit", what_plural="bits", old_path=OLD_BITS_FILE)
    app.SURF_DEFAULTS = SurfacingDefaults(SURF_DEFAULTS_FILE)
    app.SURF_LAST = SurfacingLast(SURF_LAST_FILE)
    routes.get("/api/surfacing/presets", lambda h: h.send_json(200, {"ok": True, "presets": app.PRESETS.list()}))
    routes.get("/api/surfacing/bits", lambda h: h.send_json(200, {"ok": True, "presets": app.BITS.list()}))
    routes.get("/api/surfacing/last", _api_last)
    routes.get("/api/surfacing/defaults", lambda h: h.send_json(200, {"ok": True, "values": app.SURF_DEFAULTS.get()}))
    routes.post("/api/surfacing/presets", lambda h: _api_presets_change(h, app.PRESETS))
    routes.post("/api/surfacing/bits", lambda h: _api_presets_change(h, app.BITS))
    routes.post("/api/surfacing/defaults", _api_defaults_change)
