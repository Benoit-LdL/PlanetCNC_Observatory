"""The Files tab and the folder picker of Settings > Files: what is in the Files folder (--files-dir, or the folder
Settings chose) and what the dashboard may do with it. Paths are always relative to that folder (settings.files_path
refuses any that leave it or reach a hidden entry), except the folder picker, which looks at any folder.

    GET  /api/files?path=               a folder's entries
    GET  /api/files/download?path=      a file (G-code gzipped)
    GET  /api/files/zip?path=           a folder as a zip
    GET  /api/folders?path=             the folders of any folder
    POST /api/files/upload?path=&name=[&overwrite=1]     the request body is the file
    POST /api/files/delete {"path"}     POST /api/files/mkdir | rename {"path", "name"}
    POST /api/files/move {"path", "to"[, "overwrite"]}
"""

import os
import shutil
import tempfile
import zipfile
import zlib
from urllib.parse import quote

from observatory import app, routes
from observatory.app import CONFIG
from observatory.handler import GZIP_MIN_BYTES, SEND_CHUNK
from observatory.logs import log_files
from observatory.programs import GCODE_EXTS, valid_name
from observatory.settings import files_path, norm_path

MAX_UPLOAD_BYTES = 200 * 1024 * 1024
UPLOAD_CHUNK = 1 << 20


def _api_folders(h):
    """The folders (names only, never files) in a folder anywhere on the Pi: the folder
    picker of Settings > Files. Starts in the Files folder; shortcuts to home, USB drives
    and the root."""
    start = CONFIG.files_dir or os.path.expanduser("~")
    full = os.path.realpath(os.path.expanduser(h.query("path") or start))
    if not os.path.isdir(full):
        h.send_json(404, {"ok": False, "message": "folder not found: %s" % full})
        return
    try:
        with os.scandir(full) as it:
            dirs = sorted((e.name for e in it if not e.name.startswith(".") and e.is_dir()), key=str.lower)
    except OSError as e:
        h.send_json(403, {"ok": False, "path": full, "message": "cannot open %s: %s" % (full, e.strerror or e)})
        return
    parent = os.path.dirname(full)
    home = os.path.realpath(os.path.expanduser("~"))
    places = [{"name": "Home", "path": home}]
    for usb in ("/media/" + os.path.basename(home), "/media", "/mnt"):
        if os.path.isdir(usb):
            places.append({"name": "USB drives", "path": usb})
            break
    places.append({"name": "Whole disk", "path": os.path.abspath(os.sep)})
    h.send_json(200, {"ok": True, "path": full, "parent": parent if parent != full else None,
                      "dirs": dirs, "places": places})


def _api_list(h):
    rel = h.query("path")
    full = files_path(rel)
    if not full or not os.path.isdir(full):
        h.send_json(404, {"ok": False, "message": "folder not found"})
        return
    entries = []
    with os.scandir(full) as it:
        for e in it:
            if e.name.startswith("."):
                continue
            try:
                st = e.stat()
                entries.append({"name": e.name, "dir": e.is_dir(), "size": st.st_size, "mtime": st.st_mtime})
            except OSError:
                pass
    entries.sort(key=lambda e: (not e["dir"], e["name"].lower()))
    root = os.path.realpath(CONFIG.files_dir)
    rel = "" if full == root else os.path.relpath(full, root).replace(os.sep, "/")
    h.send_json(200, {"ok": True, "root": os.path.basename(root) or root, "path": rel, "abs": full,
                      "entries": entries})


def _api_download(h):
    full = files_path(h.query("path"))
    if not full or not os.path.isfile(full):
        h.send_body(404, "Not found", "text/plain")
        return
    name = os.path.basename(full)
    disposition = "inline" if h.query("inline") else "attachment"
    # Streamed, not read whole: a file can be up to MAX_UPLOAD_BYTES. G-code goes out gzipped (in chunks: its
    # compressed size isn't known beforehand) to browsers that take it: it shrinks to about a third.
    with open(full, "rb") as f:
        st = os.fstat(f.fileno())
        zipped = (name.lower().endswith(GCODE_EXTS) and st.st_size >= GZIP_MIN_BYTES
                  and h.request_version == "HTTP/1.1" and h.accepts_gzip())
        h.send_response(200)
        h.send_header("Content-Type", "application/octet-stream")
        h.send_header("Cache-Control", "no-store")
        h.send_header("Last-Modified", h.date_time_string(st.st_mtime))
        h.send_header("Content-Disposition", "%s; filename*=UTF-8''%s" % (disposition, quote(name)))
        if zipped:
            h.send_header("Vary", "Accept-Encoding")
            h.send_header("Content-Encoding", "gzip")
            h.send_header("Transfer-Encoding", "chunked")
        else:
            h.send_header("Content-Length", str(st.st_size))
        h.end_headers()
        if h.command == "HEAD":
            return
        if zipped:
            packer = zlib.compressobj(6, zlib.DEFLATED, 31)
            while True:
                chunk = f.read(SEND_CHUNK)
                out = packer.compress(chunk) if chunk else packer.flush()
                if out:   # (an empty chunk would end the body)
                    h.wfile.write(b"%x\r\n%s\r\n" % (len(out), out))
                if not chunk:
                    break
            h.wfile.write(b"0\r\n\r\n")
            return
        left = st.st_size
        while left > 0:
            chunk = f.read(min(SEND_CHUNK, left))
            if not chunk:   # the file got shorter while it was sent: the length promised can't be kept
                h.close_connection = True
                break
            h.wfile.write(chunk)
            left -= len(chunk)


def _api_zip(h):
    """A folder of the files folder, with everything in it, as one zip (built in a temporary
    file and streamed, so a big folder doesn't have to fit in memory). Hidden files are left out."""
    full = files_path(h.query("path"))
    if not full or not os.path.isdir(full):
        h.send_body(404, "Not found", "text/plain")
        return
    name = (os.path.basename(full) or "files") + ".zip"
    root = os.path.realpath(CONFIG.files_dir)
    count = 0
    with tempfile.TemporaryFile() as tmp:
        try:
            # Level 1: G-code still shrinks a lot, and this runs on the request thread while TNG may be cutting
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
                for folder, dirs, files in os.walk(full):
                    dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                    rel_dir = os.path.relpath(folder, full)
                    if not files and not dirs and rel_dir != ".":
                        z.writestr(rel_dir.replace(os.sep, "/") + "/", "")   # keep empty folders
                    for f in sorted(files):
                        if f.startswith("."):
                            continue
                        src = os.path.join(folder, f)
                        if os.path.islink(src) and not files_path(os.path.relpath(src, root)):
                            continue   # a link out of the Files folder: the download refuses it too
                        try:
                            z.write(src, os.path.normpath(os.path.join(rel_dir, f)))
                            count += 1
                        except OSError as e:
                            log_files.warning("zip of %s: skipped %s: %s", full, f, e)
        except OSError as e:
            log_files.error("zip of %s failed: %s", full, e)
            h.send_body(500, "could not make the zip: %s" % e, "text/plain")
            return
        size = tmp.tell()
        tmp.seek(0)
        h.send_response(200)
        h.send_header("Content-Type", "application/zip")
        h.send_header("Content-Length", str(size))
        h.send_header("Cache-Control", "no-store")
        h.send_header("Content-Disposition", "attachment; filename*=UTF-8''%s" % quote(name))
        h.end_headers()
        if h.command != "HEAD":
            shutil.copyfileobj(tmp, h.wfile, SEND_CHUNK)
    log_files.info("zip of %s: %d files, %d bytes (to %s)", full, count, size, h.client_address[0])


def _api_upload(h):
    folder = files_path(h.query("path"))
    name = os.path.basename(h.query("name").replace("\\", "/")).strip()
    if not folder or not os.path.isdir(folder):
        h.send_json(404, {"ok": False, "message": "folder not found"})
        return
    if not valid_name(name):
        h.send_json(400, {"ok": False, "message": "invalid file name"})
        return
    try:
        length = int(h.headers.get("Content-Length") or 0)
    except ValueError:
        length = -1
    if length <= 0:   # a missing or empty body must not replace a program with an empty file
        h.send_json(400, {"ok": False, "message": "invalid or missing Content-Length"})
        return
    if length > MAX_UPLOAD_BYTES:
        h.send_json(413, {"ok": False, "message": "file larger than %d MB" % (MAX_UPLOAD_BYTES // 2**20)})
        return
    target = os.path.join(folder, name)
    if os.path.exists(target) and h.query("overwrite") != "1":
        h.send_json(409, {"ok": False, "exists": True, "message": "%s already exists" % name})
        return
    # Write to a temporary file first so a broken upload never leaves half a file behind.
    # (mkstemp: two uploads of one name at once must not write into the same temporary file)
    try:
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".upload-")
    except OSError as e:
        log_files.error("upload of %s from %s failed: %s", target, h.client_address[0], e)
        h.send_json(500, {"ok": False, "message": "could not save: %s" % e})
        return
    try:
        with os.fdopen(fd, "wb") as f:
            left = length
            while left > 0:
                chunk = h.rfile.read(min(left, UPLOAD_CHUNK))
                if not chunk:
                    raise OSError("upload interrupted")
                f.write(chunk)
                left -= len(chunk)
        os.replace(tmp, target)
    except OSError as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        log_files.error("upload of %s from %s failed: %s", target, h.client_address[0], e)
        h.send_json(500, {"ok": False, "message": "could not save: %s" % e})
        return
    log_files.info("uploaded %s (%d bytes, from %s)", target, length, h.client_address[0])
    h.send_json(200, {"ok": True, "message": "uploaded %s" % name})


def _api_delete(h):
    data = h.json_body()
    if data is None:
        return
    full = files_path(str(data.get("path", "")))
    if not full or full == os.path.realpath(CONFIG.files_dir) or not os.path.isfile(full):
        h.send_json(404, {"ok": False, "message": "file not found (only files can be deleted)"})
        return
    try:
        os.remove(full)
    except OSError as e:
        log_files.error("deleting %s failed: %s", full, e)
        h.send_json(500, {"ok": False, "message": "could not delete: %s" % e})
        return
    log_files.info("deleted %s (from %s)", full, h.client_address[0])
    h.send_json(200, {"ok": True, "message": "deleted %s" % os.path.basename(full)})


def _api_mkdir(h):
    """Make a new folder inside a folder of the files folder (New folder in the Files tab)."""
    data = h.json_body()
    if data is None:
        return
    rel, name = str(data.get("path", "")), str(data.get("name", "")).strip()
    parent = files_path(rel)
    if not parent or not os.path.isdir(parent):
        h.send_json(404, {"ok": False, "message": "folder not found"})
        return
    if not valid_name(name):
        h.send_json(400, {"ok": False, "message": "invalid folder name"})
        return
    target = os.path.join(parent, name)
    if os.path.exists(target):
        h.send_json(409, {"ok": False, "message": "%s already exists" % name})
        return
    try:
        os.mkdir(target)
    except OSError as e:
        log_files.error("making folder %s failed: %s", target, e)
        h.send_json(500, {"ok": False, "message": "could not make the folder: %s" % e})
        return
    log_files.info("made folder %s (from %s)", target, h.client_address[0])
    h.send_json(200, {"ok": True, "message": "made folder %s" % name})


def _api_rename(h):
    """Rename a folder of the files folder (the pencil in the Files tab). Not one holding the
    file loaded in TNG: TNG would lose it."""
    data = h.json_body()
    if data is None:
        return
    rel, name = str(data.get("path", "")), str(data.get("name", "")).strip()
    full = files_path(rel)
    if not full or full == os.path.realpath(CONFIG.files_dir) or not os.path.isdir(full):
        h.send_json(404, {"ok": False, "message": "folder not found"})
        return
    if not valid_name(name):
        h.send_json(400, {"ok": False, "message": "invalid folder name"})
        return
    old = os.path.basename(full)
    if name == old:
        h.send_json(200, {"ok": True, "message": "%s keeps its name" % old})
        return
    loaded = app.HUB.machine().get("file")
    if loaded and norm_path(loaded).startswith(norm_path(full) + os.sep):
        h.send_json(409, {"ok": False, "message": "%s holds the file loaded in TNG: it cannot be renamed" % old})
        return
    target = os.path.join(os.path.dirname(full), name)
    # A case-only change on Windows is the same folder: allowed
    if os.path.exists(target) and os.path.normcase(target) != os.path.normcase(full):
        h.send_json(409, {"ok": False, "message": "%s already exists" % name})
        return
    try:
        os.rename(full, target)
    except OSError as e:
        log_files.error("renaming %s to %s failed: %s", full, name, e)
        h.send_json(500, {"ok": False, "message": "could not rename: %s" % (e.strerror or e)})
        return
    log_files.info("renamed folder %s to %s (from %s)", full, name, h.client_address[0])
    h.send_json(200, {"ok": True, "message": "renamed %s to %s" % (old, name)})


def _api_move(h):
    """Move a file into another folder of the files folder (drag and drop in the Files tab).
    Never the file loaded in TNG: TNG would lose it."""
    data = h.json_body()
    if data is None:
        return
    rel, to = str(data.get("path", "")), str(data.get("to", ""))
    overwrite = bool(data.get("overwrite"))
    full = files_path(rel)
    folder = files_path(to)
    if not full or full == os.path.realpath(CONFIG.files_dir) or not os.path.isfile(full):
        h.send_json(404, {"ok": False, "message": "file not found (only files can be moved)"})
        return
    if not folder or not os.path.isdir(folder):
        h.send_json(404, {"ok": False, "message": "folder not found"})
        return
    name = os.path.basename(full)
    if os.path.dirname(full) == folder:
        h.send_json(200, {"ok": True, "message": "%s is already there" % name})
        return
    loaded = app.HUB.machine().get("file")
    if loaded and norm_path(loaded) == norm_path(full):
        h.send_json(409, {"ok": False, "message": "%s is loaded in TNG: it cannot be moved" % name})
        return
    target = os.path.join(folder, name)
    if os.path.exists(target) and not overwrite:
        h.send_json(409, {"ok": False, "exists": True, "message": "%s already exists there" % name})
        return
    try:
        os.replace(full, target)
    except OSError as e:
        log_files.error("moving %s to %s failed: %s", full, folder, e)
        h.send_json(500, {"ok": False, "message": "could not move: %s" % e})
        return
    log_files.info("moved %s to %s (from %s)", full, folder, h.client_address[0])
    root = os.path.realpath(CONFIG.files_dir)
    where = os.path.basename(root) if folder == root else os.path.relpath(folder, root).replace(os.sep, "/")
    h.send_json(200, {"ok": True, "message": "moved %s to %s" % (name, where)})


def setup():
    """Register this feature's routes (observatory/routes.py). Called by server.py."""
    routes.get("/api/files", _api_list)
    routes.get("/api/folders", _api_folders)
    routes.get("/api/files/zip", _api_zip, slow_ok=True)
    routes.get("/api/files/download", _api_download)
    routes.post("/api/files/upload", _api_upload, slow_ok=True)
    routes.post("/api/files/delete", _api_delete)
    routes.post("/api/files/move", _api_move)
    routes.post("/api/files/mkdir", _api_mkdir)
    routes.post("/api/files/rename", _api_rename)
