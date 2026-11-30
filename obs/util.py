"""Small helpers used all over the server: reading a system file, durations and HTML for messages,
numbers from the bridge, the address on the local network."""

import os
import socket


def to_float(v, default=0.0):
    """A value from the bridge or a request as a number, or `default`."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def read_text(path, default=""):
    """A small text file (/proc, /sys...), stripped, or `default` when it can't be read."""
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def html_escape(text):
    """Text made safe for a Telegram message in HTML."""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def job_name(path):
    """A program's file name without its folder (TNG's paths can use either slash)."""
    return os.path.basename(str(path or "").replace("\\", "/")) or "program"


def fmt_duration(sec):
    """Seconds as m:ss, or h:mm:ss from an hour."""
    sec = int(sec)
    return "%d:%02d:%02d" % (sec // 3600, sec // 60 % 60, sec % 60) if sec >= 3600 else "%d:%02d" % (sec // 60, sec % 60)


def lan_address():
    """This machine's address on the local network, i.e. what other computers should open."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # UDP connect sends nothing; it just picks the outgoing interface
            return s.getsockname()[0]
    except OSError:
        return "localhost"
