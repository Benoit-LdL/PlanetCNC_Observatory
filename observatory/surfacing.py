"""What the Surfacing page keeps in the data folder: its material presets and bits, its "More settings",
the last program it loaded into TNG (for Surface more), and the programs sent to TNG without saving."""

import json
import math
import os
import threading

from observatory.app import DATA_DIR
from observatory.logs import log_files
from observatory.util import set_aside_corrupt


PRESETS_FILE = os.path.join(DATA_DIR, "surfacing_presets.json")   # material presets of the /surfacing page
BITS_FILE = os.path.join(DATA_DIR, "surfacing_bits.json")         # surfacing bits of the /surfacing page
SURF_DEFAULTS_FILE = os.path.join(DATA_DIR, "surfacing_defaults.json")   # the /surfacing page's "More settings"
# Their names before the page was called Surfacing (Planing): renamed when found, see SurfacingPresets
OLD_PRESETS_FILE = os.path.join(DATA_DIR, "planing_presets.json")
OLD_BITS_FILE = os.path.join(DATA_DIR, "planing_bits.json")
SENT_DIR = os.path.join(DATA_DIR, "sent")    # programs loaded in TNG without being saved (/api/tng/send)
SURF_LAST_FILE = os.path.join(DATA_DIR, "surfacing_last.json")   # the last surfacing program loaded (Surface more)
MAX_SEND_BYTES = 20 * 2**20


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
            for k in list(self.presets):
                if k.lower() == name.lower() or k == replaces:
                    del self.presets[k]
            if len(self.presets) >= self.MAX_PRESETS:
                raise ValueError("at most %d %s" % (self.MAX_PRESETS, self.what_plural))
            self.presets[name] = values
            self._write()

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
                old, self.presets = self.presets, trial
                try:
                    self._write()
                except OSError:
                    self.presets = old
                    raise
        return added, errors

    def delete(self, name):
        with self.lock:
            if name not in self.presets:
                return False
            del self.presets[name]
            self._write()
            return True

    def _write(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"presets": self.presets}, f, indent=1, sort_keys=True)
        os.replace(tmp, self.path)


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
            self.values.update(values)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"values": self.values}, f, indent=1, sort_keys=True)
            os.replace(tmp, self.path)
            return dict(self.values)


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
