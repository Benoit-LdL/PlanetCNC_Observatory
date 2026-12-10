"""What a G-code file in the Files folder holds, for the Files tab: size, lines, units, tools, extents,
lowest Z, an estimated run time, the comments at its top, and a small top-down picture of its toolpath
(SVG, coloured by depth).

A file is read once: the result is kept in gcode_cache/ in the data folder, keyed by the file's path,
size and modification time. Reading a big program takes a while (a 50 MB 3D job: half a minute on a PC,
minutes on the Pi), so it never happens in a request: requests queue the file and answer
{"pending": true}, and one worker reads the queue, one file at a time. Files over INLINE_MAX are read
by a separate Python process at the lowest priority, so the parsing neither slows TNG nor holds the
server's threads (Python runs one thread at a time).

    GET /api/gcode/meta?path=<path in the Files folder>     the facts (or {"pending": true})
    GET /api/gcode/thumb?path=...&size=s|l                  the picture (image/svg+xml), once read
    GET /api/gcode/folder?path=<folder>                     the facts of every program in a folder

meta_for(full_path) gives the facts to the rest of the server (the job history).

The run time is only an estimate, to choose between files: feed moves at their F, rapids at RAPID_MM_MIN,
no acceleration. TNG's own estimate of the loaded program is shown elsewhere.
Not understood (as in web/gcode.js): expressions, # parameters, subroutines and loops, cutter compensation.

    python -m observatory.gcode_meta <file>     prints {"meta": ..., "svg": ...} (what the worker runs)
"""

import hashlib
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from collections import OrderedDict

from observatory import app, routes
from observatory.gcode_text import FUSION_TOOL_RE, WORD_RE
from observatory.settings import files_path as _files_path   # the Files folder's paths, as handler.py

GCODE_EXTS = (".nc", ".ngc", ".gcode", ".gc", ".tap", ".cnc", ".txt")   # as handler.py: what the Files tab runs
CACHE_FORMAT = 2                 # bump when the facts or the picture change: older entries are read again
RAPID_MM_MIN = 5000.0            # assumed rapid rate, for the estimate
INLINE_MAX = 1 << 20             # files up to 1 MB are read in the worker thread; bigger ones in their own process
MAX_SIZE = 400 << 20             # bigger files are not read at all
PARSE_TIMEOUT = 20 * 60          # seconds
RETRY_AFTER = 3600               # seconds: a read that timed out or hit an OS error is tried once more after this
CLEAN_EVERY = 6 * 3600           # drop the cache entries of deleted files this often
MEMORY_ENTRIES = 2000            # facts kept in memory as well

# The picture: the cut area in cells, coloured by the deepest cut in each cell (shallow to deep).
# Mid-tone colours, readable on the night (navy) and the day (moon) surface alike. Rapids are left out.
THUMB_CELLS = {"s": 40, "l": 160}   # cells along the long side: the row's thumbnail, the details view
DEPTH_COLOURS = ("#17929f", "#2f86c8", "#6a6fdc", "#9b5cc9", "#c94f86")
ORIGIN_COLOUR = "#7b7b8a"
RASTER_MAX_CELLS = 80000         # while reading, the cells get coarser when there are more than this
RASTER_MAX_STEPS = 4096          # ... or when one move would cross more cells than this

COMMENT_RE = re.compile(rb"\(([^)]*)\)?")   # (an unclosed comment runs to the end of the line)
# Which CAM program wrote the file, from words in its first comments
CAM_WORDS = (("fusion", "Autodesk Fusion"), ("autodesk", "Autodesk Fusion"), ("vectric", "Vectric"),
             ("vcarve", "Vectric"), ("aspire", "Vectric"), ("estlcam", "Estlcam"), ("carbide create", "Carbide Create"),
             ("freecad", "FreeCAD"), ("kiri", "Kiri:Moto"), ("mastercam", "Mastercam"), ("solidcam", "SolidCAM"),
             ("hsmworks", "HSMWorks"), ("cambam", "CamBam"), ("planetcnc", "PlanetCNC"),
             ("observatory", "Observatory"))
MAX_COMMENTS = 30                # header comments kept
MAX_OPERATIONS = 100
MAX_HOLES = 1000                 # drilled holes drawn as dots on the picture

_lock = threading.Lock()
_wake = threading.Condition(_lock)
_queue = OrderedDict()           # full paths to read (-> size in bytes); the smallest file is read first
_memory = OrderedDict()          # full path -> cache entry (as in the cache file)
_busy = None                     # the path being read


def setup():
    """Create this feature's objects and register its routes (observatory/routes.py). Called by server.py."""
    os.makedirs(_cache_dir(), exist_ok=True)
    routes.GET["/api/gcode/meta"] = _api_meta
    routes.GET["/api/gcode/thumb"] = _api_thumb
    routes.GET["/api/gcode/folder"] = _api_folder
    threading.Thread(target=_worker, name="gcode-meta", daemon=True).start()


# ---------------------------------------------------------------- the cache

def _cache_dir():
    return os.path.join(app.DATA_DIR, "gcode_cache")


def _cache_name(full):
    """The cache files of a path: <hash>.json (the facts) and <hash>.s.svg / <hash>.l.svg (the pictures)."""
    return os.path.join(_cache_dir(), hashlib.sha1(full.encode("utf-8", "surrogateescape")).hexdigest())


def _stat(full):
    try:
        st = os.stat(full)
    except OSError:
        return None
    return st.st_size, round(st.st_mtime, 3)


def _cached(full, key, retry=True):
    """The cache entry of a file if it is up to date (same size and time), else None. A failed read that
    may work later (retry_after) counts as out of date once that time has come, unless retry is False."""
    with _lock:
        entry = _memory.get(full)
    if entry is None:
        try:
            with open(_cache_name(full) + ".json", encoding="utf-8") as f:
                entry = json.load(f)
        except (OSError, ValueError):
            return None
        _remember(full, entry)
    if (entry.get("format") != CACHE_FORMAT or entry.get("path") != full
            or [entry.get("size"), entry.get("mtime")] != list(key)):
        return None
    retry_after = (entry.get("meta") or {}).get("retry_after")
    if retry and retry_after and time.time() >= retry_after:
        return None
    return entry


def _remember(full, entry):
    with _lock:
        _memory[full] = entry
        _memory.move_to_end(full)
        while len(_memory) > MEMORY_ENTRIES:
            _memory.popitem(last=False)


def _store(full, key, meta, svgs):
    """Write a file's facts and pictures to the cache (each file whole, so a reader never sees half)."""
    base = _cache_name(full)
    for size, svg in svgs.items():
        _write(base + ".%s.svg" % size, svg)
    entry = {"format": CACHE_FORMAT, "path": full, "size": key[0], "mtime": key[1], "meta": meta,
             "thumb": bool(svgs)}
    _write(base + ".json", json.dumps(entry))
    _remember(full, entry)


def _write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def _clean_cache():
    """Drop the entries of files that no longer exist (deleted, renamed, moved)."""
    try:
        names = [n for n in os.listdir(_cache_dir()) if n.endswith(".json")]
    except OSError:
        return
    for name in names:
        base = os.path.join(_cache_dir(), name[:-5])
        try:
            with open(base + ".json", encoding="utf-8") as f:
                path = json.load(f).get("path") or ""
        except (OSError, ValueError):
            path = ""
        if path and os.path.isfile(path):
            continue
        for ext in (".json", ".s.svg", ".l.svg"):
            try:
                os.remove(base + ext)
            except OSError:
                pass
        with _lock:
            _memory.pop(path, None)


# ---------------------------------------------------------------- the worker

def _queue_file(full, size):
    """Queue a file to be read; its size (the caller has just stat'ed it) orders the queue."""
    with _lock:
        if full != _busy and full not in _queue:
            _queue[full] = size
            _wake.notify()


def _worker():
    global _busy
    cleaned = 0.0
    while True:
        with _lock:
            while not _queue:
                _wake.wait(timeout=600)
                if not _queue and time.time() - cleaned > CLEAN_EVERY:
                    break
            # The smallest first: a folder's small programs don't wait behind one big 3D job
            full = min(_queue, key=_queue.get) if _queue else None
            if full:
                del _queue[full]
            _busy = full
        try:
            if full:
                _read(full)
            elif time.time() - cleaned > CLEAN_EVERY:
                cleaned = time.time()
                _clean_cache()
        except Exception as e:   # one odd file must not stop the worker
            _log("cannot read %s: %s" % (full, e))
        finally:
            with _lock:
                _busy = None
        time.sleep(0.05)   # a breath between files: the Pi runs TNG too


def _log(text):
    from observatory.logs import LOG   # here, not at the top: the parsing process (_main) has no log
    LOG.getChild("gcode").warning("%s", text)


def _read(full):
    """Read one file (if it still needs it) and store the result."""
    key = _stat(full)
    if key is None or _cached(full, key):
        return
    started = time.time()
    if key[0] > MAX_SIZE:
        meta, svgs = {"error": "too big to read (%d MB)" % (key[0] >> 20)}, {}
    elif key[0] <= INLINE_MAX:
        try:
            meta, svgs = parse_file(full)
        except Exception as e:   # not stored as an error, the Files tab would queue it again every 2 s
            meta, svgs = {"error": "could not read it: %s" % e}, {}
            if isinstance(e, OSError):   # permissions, a USB drive: may work later
                meta["retry_after"] = time.time() + RETRY_AFTER
    else:
        meta, svgs = _parse_apart(full)
    if meta.get("retry_after") and _cached(full, key, retry=False):
        del meta["retry_after"]   # it failed the same way the last time (that entry has expired): give up
    meta.update(size=key[0], mtime=key[1], parse_seconds=round(time.time() - started, 2))
    if _stat(full) == key:   # not changed while it was read
        _store(full, key, meta, svgs)


def _parse_apart(full):
    """parse_file() in a separate Python process at the lowest priority."""
    cmd = [sys.executable, "-m", "observatory.gcode_meta", full]
    try:
        r = subprocess.run(cmd, cwd=app.APP_DIR, stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=PARSE_TIMEOUT)
        if r.returncode != 0:
            raise RuntimeError((r.stderr.decode("utf-8", "replace").strip().splitlines() or ["failed"])[-1])
        out = json.loads(r.stdout.decode("utf-8"))
        return out["meta"], out["svg"]
    except subprocess.TimeoutExpired:   # perhaps the Pi was busy: read again once, later
        return {"error": "reading it took too long", "retry_after": time.time() + RETRY_AFTER}, {}
    except (OSError, ValueError, KeyError, RuntimeError) as e:
        return {"error": "could not read it: %s" % e}, {}


# ---------------------------------------------------------------- for the rest of the server

def meta_for(full_path):
    """The facts of a G-code file (see parse_file; plus size and mtime), or None when it hasn't been read
    yet: it is then queued, so ask again later. A file that couldn't be read gives {"error": ...}."""
    full = os.path.realpath(full_path)
    key = _stat(full)
    if key is None:
        return None
    entry = _cached(full, key)
    if entry:
        return entry["meta"]
    _queue_file(full, key[0])
    return None


# ---------------------------------------------------------------- the API

def _program(h):
    """The G-code file a request names, or None after answering it with an error."""
    rel = h._query("path")
    full = _files_path(rel)
    if not full or not os.path.isfile(full):
        h._json(404, {"ok": False, "message": "file not found"})
        return None
    if not full.lower().endswith(GCODE_EXTS):
        h._json(400, {"ok": False, "message": "not a G-code file"})
        return None
    return full


def _api_meta(h):
    full = _program(h)
    if full:
        meta = meta_for(full)
        h._json(200, dict(meta, ok=True) if meta is not None else {"ok": True, "pending": True})


def _api_thumb(h):
    full = _program(h)
    if not full:
        return
    size = "l" if h._query("size") == "l" else "s"
    key = _stat(full) or (0, 0)
    entry = _cached(full, key)
    if not entry:
        _queue_file(full, key[0])
        h._json(404, {"ok": False, "pending": True, "message": "not read yet"})
        return
    try:
        with open(_cache_name(full) + ".%s.svg" % size, "rb") as f:
            svg = f.read()
    except OSError:
        h._json(404, {"ok": False, "message": entry["meta"].get("error") or "no picture"})
        return
    # The page asks with ?v=<size>-<mtime>, so a cached picture is never one of an older file
    cache = "private, max-age=604800" if h._query("v") else "no-store"
    h._send(200, svg, "image/svg+xml", {"Cache-Control": cache})


def _api_folder(h):
    """The facts of every program in a folder, without the comments (the rows of the Files tab)."""
    folder = _files_path(h._query("path"))
    if not folder or not os.path.isdir(folder):
        h._json(404, {"ok": False, "message": "folder not found"})
        return
    files = {}
    try:
        with os.scandir(folder) as it:
            names = [e.name for e in it if not e.name.startswith(".") and e.name.lower().endswith(GCODE_EXTS)
                     and e.is_file()]
    except OSError as e:
        h._json(403, {"ok": False, "message": str(e)})
        return
    for name in names:
        meta = meta_for(os.path.join(folder, name))
        files[name] = ({k: v for k, v in meta.items() if k not in ("comments", "operations")}
                       if meta is not None else {"pending": True})
    h._json(200, {"ok": True, "files": files})


# ---------------------------------------------------------------- reading a program

def _fusion_tool(comment):
    """Autodesk Fusion tool comment -> (number, {"name", "d", ...}), or None (the rules of web/gcode.js)."""
    t = FUSION_TOOL_RE.match(comment)
    if not t:
        return None
    rest = t.group(3)

    def num(pattern):
        m = re.search(pattern, rest, re.I)
        return float(m.group(1)) if m else 0.0
    kind = re.search(r"-\s*([A-Z][A-Z \-]*?)\s*$", rest, re.I)
    taper = num(r"TAPER=([\d.]+)")
    tool = {"name": kind.group(1).strip().lower() if kind else "", "d": _number(t.group(2)),
            "cr": num(r"CR=([\d.]+)")}
    if taper:   # Fusion gives drills their full point angle (118deg), other tools their half angle (45deg)
        tool["tip_angle"] = taper if "drill" in tool["name"] else taper * 2
    zmin = re.search(r"ZMIN=([-+]?[\d.]+)", rest, re.I)
    if zmin:
        tool["zmin"] = _number(zmin.group(1))
    return int(t.group(1)), tool


# Readers for the tool comments of each CAM program (the ids of TOOL_CAMS in settings.py). A tool comment's
# form is distinctive, so every reader is tried.
TOOL_READERS = {"fusion": _fusion_tool}


def _number(text):
    try:
        return float(text)
    except ValueError:
        return 0.0


class _Raster:
    """The cut area as cells holding the deepest Z cut in them. The cells start small and double in size
    when there are too many, so memory stays bounded however big the program is."""

    def __init__(self):
        self.cell = 0.05   # mm
        self.cells = {}
        self._forget_end()

    def _forget_end(self):
        self.end_x = self.end_y = math.nan   # the last move's end point and its cell (the next move often starts there)
        self.end_cell = None

    def mark(self, x0, y0, z0, x1, y1, z1):
        cell = self.cell
        cells = self.cells
        k = self.end_cell if (x0 == self.end_x and y0 == self.end_y) else (math.floor(x0 / cell), math.floor(y0 / cell))
        k1 = (math.floor(x1 / cell), math.floor(y1 / cell))
        if k == k1:   # most moves of a 3D job: within one cell
            self.end_x, self.end_y, self.end_cell = x1, y1, k1
            z = z0 if z0 < z1 else z1
            old = cells.get(k)
            if old is None or z < old:
                cells[k] = z
            return
        n = int(max(abs(x1 - x0), abs(y1 - y0)) / cell) + 1
        if n > RASTER_MAX_STEPS:   # a move longer than the picture can show (or a typo like X99999999)
            while max(abs(x1 - x0), abs(y1 - y0)) / self.cell >= RASTER_MAX_STEPS:
                self._double()
            self.mark(x0, y0, z0, x1, y1, z1)
            return
        self.end_x, self.end_y, self.end_cell = x1, y1, k1   # (_coarser below forgets them again)
        for i in range(n + 1):
            t = i / n
            k = (math.floor((x0 + (x1 - x0) * t) / cell), math.floor((y0 + (y1 - y0) * t) / cell))
            z = z0 + (z1 - z0) * t
            old = cells.get(k)
            if old is None or z < old:
                cells[k] = z
        if len(cells) > RASTER_MAX_CELLS:
            self._coarser()

    def _coarser(self):
        while len(self.cells) > RASTER_MAX_CELLS // 2:
            self._double()

    def _double(self):
        """Cells twice as big: four become one, with the deepest Z of the four."""
        merged = {}
        for (ix, iy), z in self.cells.items():
            k = (ix // 2, iy // 2)
            old = merged.get(k)
            if old is None or z < old:
                merged[k] = z
        self.cells = merged
        self.cell *= 2
        self._forget_end()


def _arc_points(start, end, w, clockwise, plane, scale, arc_absolute):
    """G2/G3 as the end points of short straight moves from `start` (as web/gcode.js, more coarsely: this is for
    extents and time). w: the line's words (I J K R P), plane: 17/18/19, scale: mm per unit."""
    ia, ib, ic, ka, kb = ((0, 1, 2, b"I", b"J") if plane == 17 else (2, 0, 1, b"K", b"I") if plane == 18
                          else (1, 2, 0, b"J", b"K"))
    sa, sb, ea, eb = start[ia], start[ib], end[ia], end[ib]
    if b"R" in w:
        r = w[b"R"] * scale
        dx, dy = ea - sa, eb - sb
        d = math.hypot(dx, dy)
        if d == 0:
            yield end
            return
        h = math.sqrt(max(r * r - (d / 2) ** 2, 0.0))
        sign = -1 if clockwise else 1
        if r < 0:
            sign, r = -sign, -r
        ca = sa + dx / 2 - sign * h * dy / d
        cb = sb + dy / 2 + sign * h * dx / d
    else:
        oa, ob = w.get(ka, 0.0) * scale, w.get(kb, 0.0) * scale
        ca, cb = (oa, ob) if arc_absolute else (sa + oa, sb + ob)
    r = math.hypot(sa - ca, sb - cb)
    a0 = math.atan2(sb - cb, sa - ca)
    a1 = math.atan2(eb - cb, ea - ca)
    sweep = a1 - a0
    if clockwise:
        if sweep >= -1e-9:
            sweep -= 2 * math.pi
    elif sweep <= 1e-9:
        sweep += 2 * math.pi
    turns = int(round(w.get(b"P", 1)))
    if turns > 1:
        sweep += (-2 if clockwise else 2) * math.pi * (turns - 1)
    n = max(2, min(720, int(math.ceil(abs(sweep) / (math.pi / 18)))))   # 10 degree steps
    for i in range(1, n + 1):
        t = i / n
        p = [0.0, 0.0, 0.0]
        if i == n:
            p[ia], p[ib] = ea, eb
        else:
            ang = a0 + sweep * t
            p[ia] = ca + r * math.cos(ang)
            p[ib] = cb + r * math.sin(ang)
        p[ic] = start[ic] + (end[ic] - start[ic]) * t
        yield p


def _split_comments(raw):
    """A line's bytes -> (code, [comment bytes]): the (...) comments and a ; comment are taken out of the code."""
    code = raw
    found = []
    if b"(" in code:
        found = COMMENT_RE.findall(code)
        code = COMMENT_RE.sub(b" ", code)
    semi = code.find(b";")
    if semi >= 0:
        found.append(code[semi + 1:])
        code = code[:semi]
    return code, found


def _tool_list(tool_order, tool_info, tool_seconds):
    """The tools used (in the order of first use), or those the comments describe: [{t, name, d, ..., seconds}]."""
    tools = []
    for t in tool_order or sorted(tool_info):
        info = tool_info.get(t, {})
        tools.append(dict({"t": t, "name": info.get("name", ""), "d": info.get("d")},
                          **{key: v for key, v in info.items() if key not in ("name", "d")},
                          seconds=round(tool_seconds.get(t, 0.0))))
    return tools


def parse_file(path):
    """Read a G-code file -> (facts, {"s": svg, "l": svg}). Lengths are in the file's units (G20/G21).

    facts: lines, units ("mm" or "in"), tools [{t, name, d, ...}], extents {min: [x,y,z], max: [x,y,z]}
    (every move but G53/G28/G30), cut_extents (the feed moves), depth (lowest Z cut), est_seconds,
    feed_length, rapid_length, spindle (highest S), cam, program, comments (the first comments),
    operations (Fusion's operation names), warnings."""
    lines = 0
    mn = [math.inf] * 3
    mx = [-math.inf] * 3
    cmn = [math.inf] * 3
    cmx = [-math.inf] * 3
    raster = _Raster()
    cut_top = -math.inf   # highest Z of a cut along the work (not plunges): the top of the depth colours
    cut_from = False      # the last move was a feed move, so the next one starts at a point already in cmn/cmx
    pos = [0.0, 0.0, 0.0]                # mm
    motion = 0
    absolute = True
    arc_absolute = False
    plane = 17
    scale = 1.0                          # 25.4 while in G20
    units = None
    cycle = None
    retract_old = True
    cycle_r = cycle_z = 0.0
    feed = 0.0                           # mm/min
    rapid_mm = feed_mm = seconds = 0.0
    tool = None
    tool_since = 0.0                     # the time (seconds) when that tool was selected
    tool_order = []                      # tool numbers in the order of first use
    tool_seconds = {}
    tool_info = {}
    spindle = 0.0
    comments = []
    operations = []
    program = ""
    in_header = True
    no_feed = False
    unsupported = set()
    holes = []                           # drilled by canned cycles: (x, y, z) mm, drawn as dots

    def move(a, b, rapid):
        """One straight move from a to b (mm). The extents take the end points: moves follow each other,
        and the position before the first move (0, 0, 0 until then) isn't one the program asked for."""
        nonlocal rapid_mm, feed_mm, seconds, cut_top, no_feed, cut_from
        ax, ay, az = a
        bx, by, bz = b
        if bx < mn[0]:
            mn[0] = bx
        if bx > mx[0]:
            mx[0] = bx
        if by < mn[1]:
            mn[1] = by
        if by > mx[1]:
            mx[1] = by
        if bz < mn[2]:
            mn[2] = bz
        if bz > mx[2]:
            mx[2] = bz
        dx, dy, dz = bx - ax, by - ay, bz - az
        d = math.sqrt(dx * dx + dy * dy + dz * dz)
        if rapid:
            rapid_mm += d
            seconds += d / RAPID_MM_MIN * 60
            cut_from = False
            return
        feed_mm += d
        if feed > 0:
            seconds += d / feed * 60
        elif d > 0:
            no_feed = True
        # A feed move cuts from its start. That is the end of the move before, already counted when that was
        # a feed move too; after a rapid (or at the first move) the start is counted as well.
        if not cut_from:
            cut_from = True
            if ax < cmn[0]:
                cmn[0] = ax
            if ax > cmx[0]:
                cmx[0] = ax
            if ay < cmn[1]:
                cmn[1] = ay
            if ay > cmx[1]:
                cmx[1] = ay
            if az < cmn[2]:
                cmn[2] = az
            if az > cmx[2]:
                cmx[2] = az
        if bx < cmn[0]:
            cmn[0] = bx
        if bx > cmx[0]:
            cmx[0] = bx
        if by < cmn[1]:
            cmn[1] = by
        if by > cmx[1]:
            cmx[1] = by
        if bz < cmn[2]:
            cmn[2] = bz
        if bz > cmx[2]:
            cmx[2] = bz
        if dx or dy:
            top = az if az > bz else bz
            if top > cut_top:
                cut_top = top
        raster.mark(ax, ay, az, bx, by, bz)

    def comment(text, alone):
        text = text.decode("latin-1").strip()
        if not text:
            return
        for read in TOOL_READERS.values():
            found = read(text)
            if found:
                tool_info.setdefault(found[0], found[1])
                return
        if in_header:
            if len(comments) < MAX_COMMENTS:
                comments.append(text)
        elif alone and len(operations) < MAX_OPERATIONS and (not operations or operations[-1] != text):
            operations.append(text)

    with open(path, "rb") as f:
        for raw in f:
            lines += 1
            if b"(" in raw or b";" in raw:
                code, found = _split_comments(raw)
                alone = not code.strip()
                for c in found:
                    comment(c, alone)
                if not program and found and code.lstrip()[:1] in (b"O", b"o"):
                    program = found[0].decode("latin-1").strip()
            else:
                code = raw
            words = WORD_RE.findall(code.upper())
            if not words:
                continue
            if in_header and any(letter not in (b"O", b"N") for letter, _ in words):
                in_header = False   # the first line of code: later comment lines name operations
            gs = []
            w = {}
            for letter, value in words:
                if letter == b"G":
                    gs.append(float(value))
                else:
                    w[letter] = float(value)

            skip = False
            for g in gs:
                gi = int(round(g * 10))
                if gi in (0, 10, 20, 30):
                    motion = gi // 10
                    cycle = None
                elif gi == 170:
                    plane = 17
                elif gi == 180:
                    plane = 18
                elif gi == 190:
                    plane = 19
                elif gi == 200:
                    scale = 25.4
                    units = units or "in"
                elif gi == 210:
                    scale = 1.0
                    units = units or "mm"
                elif gi == 900:
                    absolute = True
                elif gi == 910:
                    absolute = False
                elif gi == 901:
                    arc_absolute = True
                elif gi == 911:
                    arc_absolute = False
                elif gi in (530, 280, 300, 100, 920):
                    skip = True   # machine coordinates, homing, offsets: not part of the toolpath
                elif gi == 40:
                    seconds += max(w.get(b"P", 0.0), 0.0)   # dwell, P in seconds
                elif gi == 800:
                    cycle = None
                elif 810 <= gi <= 890 and gi % 10 == 0:
                    cycle = gi // 10
                    motion = -1
                elif gi == 980:
                    retract_old = True
                elif gi == 990:
                    retract_old = False
                elif gi in (410, 411, 420, 421, 930):
                    unsupported.add("G%g" % g)

            if b"F" in w and w[b"F"] > 0:
                feed = w[b"F"] * scale
            if b"S" in w and w[b"S"] > spindle:
                spindle = w[b"S"]
            if b"T" in w:
                if tool is not None:
                    tool_seconds[tool] = tool_seconds.get(tool, 0.0) + seconds - tool_since
                tool = int(w[b"T"])
                tool_since = seconds
                if tool not in tool_order:
                    tool_order.append(tool)
            if skip:
                continue
            # The axes the line names, in mm (None: not named)
            wx, wy, wz = w.get(b"X"), w.get(b"Y"), w.get(b"Z")
            if wx is not None:
                wx = wx * scale if absolute else pos[0] + wx * scale
            if wy is not None:
                wy = wy * scale if absolute else pos[1] + wy * scale

            if cycle is not None:
                if b"R" in w:
                    cycle_r = w[b"R"] * scale
                if b"Z" in w:
                    cycle_z = w[b"Z"] * scale
                if wx is None and wy is None:
                    continue
                start_z = pos[2]
                x = pos[0] if wx is None else wx
                y = pos[1] if wy is None else wy
                r = cycle_r if absolute else start_z + cycle_r
                z = cycle_z if absolute else r + cycle_z
                p1, p2, p3 = [x, y, start_z], [x, y, r], [x, y, z]
                move(pos, p1, True)
                move(p1, p2, True)
                move(p2, p3, False)
                if len(holes) < MAX_HOLES:
                    holes.append((x, y, z))
                back = [x, y, max(start_z, r) if retract_old else r]
                move(p3, back, True)
                pos = back
                continue

            if (wx is None and wy is None and wz is None) or motion < 0:
                continue
            target = [pos[0] if wx is None else wx, pos[1] if wy is None else wy,
                      pos[2] if wz is None else (wz * scale if absolute else pos[2] + wz * scale)]
            if motion in (2, 3):
                prev = pos
                for p in _arc_points(pos, target, w, motion == 2, plane, scale, arc_absolute):
                    move(prev, p, False)
                    prev = p
            else:
                move(pos, target, motion == 0)
            pos = target

    if tool is not None:
        tool_seconds[tool] = tool_seconds.get(tool, 0.0) + seconds - tool_since
    units = units or "mm"
    k = 25.4 if units == "in" else 1.0
    rnd = 4 if units == "in" else 3

    def out(v):
        return round(v / k, rnd)
    header = " ".join(comments).lower()
    cam = next((name for word, name in CAM_WORDS if word in header), "")
    if not cam and tool_info:
        cam = "Autodesk Fusion"
    warnings = []
    if no_feed:
        warnings.append("some feed moves have no F: their time is not counted")
    if unsupported:
        warnings.append("not taken into account: %s" % ", ".join(sorted(unsupported)))
    meta = {
        "lines": lines, "units": units, "tools": _tool_list(tool_order, tool_info, tool_seconds),
        "extents": ({"min": [out(v) for v in mn], "max": [out(v) for v in mx]} if mn[0] != math.inf else None),
        "cut_extents": ({"min": [out(v) for v in cmn], "max": [out(v) for v in cmx]} if cmn[0] != math.inf else None),
        "depth": out(cmn[2]) if cmn[0] != math.inf else None,
        "cut_top": out(cut_top) if cut_top != -math.inf else None,
        "est_seconds": round(seconds), "rapid_mm_min": RAPID_MM_MIN,
        "feed_length": round(feed_mm / k, 1), "rapid_length": round(rapid_mm / k, 1),
        "spindle": spindle, "cam": cam, "program": program, "comments": comments,
        "operations": operations if cam == "Autodesk Fusion" else [], "warnings": warnings,
    }
    if cut_top == -math.inf:
        cut_top = cmx[2]
    svgs = {size: _svg(raster, holes, n, cut_top, cmn[2]) for size, n in THUMB_CELLS.items()} if raster.cells else {}
    return meta, svgs


def _svg(raster, holes, long_side, top, low):
    """The raster as a small SVG: `long_side` cells along the long side, one path of row runs per depth
    colour, and a dot per drilled hole."""
    cell = raster.cell
    xs = [k[0] for k in raster.cells]
    ys = [k[1] for k in raster.cells]
    x0, y0 = min(xs) * cell, min(ys) * cell
    span = max((max(xs) + 1) * cell - x0, (max(ys) + 1) * cell - y0)
    size = max(span / long_side, cell)
    w = int(((max(xs) + 1) * cell - x0) / size - 1e-9) + 1
    h = int(((max(ys) + 1) * cell - y0) / size - 1e-9) + 1
    grid = {}
    for (ix, iy), z in raster.cells.items():
        gx = min(int(((ix + 0.5) * cell - x0) / size), w - 1)
        gy = h - 1 - min(int(((iy + 0.5) * cell - y0) / size), h - 1)   # SVG's y goes down
        old = grid.get((gx, gy))
        if old is None or z < old:
            grid[(gx, gy)] = z
    depth = top - low
    bins = len(DEPTH_COLOURS)

    def colour(z):
        if depth <= 1e-6:
            return bins - 1
        return max(0, min(bins - 1, int((top - z) / depth * bins)))
    rows = {}
    for (gx, gy), z in grid.items():
        rows.setdefault(gy, {})[gx] = colour(z)
    paths = [[] for _ in range(bins)]
    for gy in sorted(rows):
        row = rows[gy]
        run_start, run_bin, prev = None, None, None
        for gx in sorted(row) + [None]:
            b = row.get(gx) if gx is not None else None
            if gx is not None and run_start is not None and gx == prev + 1 and b == run_bin:
                prev = gx
                continue
            if run_start is not None:
                paths[run_bin].append("M%d %d.5h%d" % (run_start, gy, prev - run_start + 1))
            run_start, run_bin, prev = gx, b, gx
    margin = 1
    vw, vh = w + 2 * margin, h + 2 * margin
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="-%d -%d %d %d" width="%d" height="%d" '
             'shape-rendering="crispEdges" fill="none" stroke-width="1">' % (margin, margin, vw, vh, vw, vh)]
    for b, runs in enumerate(paths):
        if runs:
            parts.append('<path stroke="%s" d="%s"/>' % (DEPTH_COLOURS[b], "".join(runs)))
    dot = max(w, h) / 70
    for x, y, z in holes:
        parts.append('<circle cx="%.1f" cy="%.1f" r="%.2f" fill="%s" shape-rendering="auto"/>'
                     % ((x - x0) / size, h - (y - y0) / size, dot, DEPTH_COLOURS[colour(z)]))
    # The work zero (X0 Y0), when it is on the picture
    ox, oy = (0 - x0) / size, h - (0 - y0) / size
    if -margin <= ox <= w + margin and -margin <= oy <= h + margin:
        arm = max(w, h) / 12
        parts.append('<path stroke="%s" stroke-width="%.2f" shape-rendering="auto" d="M%.1f %.1fh%.1fM%.1f %.1fv%.1f"/>'
                     % (ORIGIN_COLOUR, max(w, h) / 80, ox - arm, oy, 2 * arm, ox, oy - arm, 2 * arm))
    parts.append("</svg>")
    return "".join(parts)


def _main(path):
    """Read one file and print the result as JSON (what _parse_apart runs), at the lowest priority."""
    try:
        os.nice(19)
    except (AttributeError, OSError):
        pass   # not on Windows (dev mode)
    meta, svgs = parse_file(path)
    sys.stdout.write(json.dumps({"meta": meta, "svg": svgs}))


if __name__ == "__main__":
    _main(sys.argv[1])
