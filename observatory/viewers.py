"""Who has the app open: one entry per browser (the id each page keeps in localStorage), with the page it
is on. The dashboard reports through its live connection (/api/events), the other pages with each
/api/state poll. A browser that hasn't reported for VIEWER_TTL seconds has left. Shown in the top bar and
on the System page (state.viewers)."""

import re
import threading
import time

from observatory.logs import log_http, short_agent

VIEWER_TTL = 15   # s; the other pages poll every second (every 5 s in a background tab)
PAGES = {"dashboard", "surfacing", "materials", "history", "settings", "system", "camera"}
_ID = re.compile(r"^[A-Za-z0-9_-]{8,40}$")


class Viewers:
    def __init__(self):
        self.lock = threading.Lock()
        self.seen = {}   # id -> {ip, agent, page, since (time.time()), last (time.monotonic())}

    def touch(self, vid, ip, agent, page):
        """A page reported in. Without a valid id (an old page, a script) the address and browser stand in."""
        agent = short_agent(agent)
        if not vid or not _ID.match(vid):
            vid = "%s %s" % (ip, agent)
        page = page if page in PAGES else ""
        now, mono = time.time(), time.monotonic()
        with self.lock:
            v = self.seen.get(vid)
            if v is None:
                self.seen[vid] = {"ip": ip, "agent": agent, "page": page, "since": now, "last": mono}
                log_http.debug("viewer arrived: %s %s on %s (%d active)", ip, agent, page or "?", len(self.seen))
            else:
                v.update(ip=ip, agent=agent, last=mono)
                if page:
                    v["page"] = page

    def view(self):
        """The browsers active now, longest first."""
        now = time.monotonic()
        with self.lock:
            for vid in [k for k, v in self.seen.items() if now - v["last"] > VIEWER_TTL]:
                del self.seen[vid]
            items = sorted(self.seen.items(), key=lambda kv: kv[1]["since"])
        return [{"id": vid, "ip": v["ip"], "agent": v["agent"], "page": v["page"], "since": v["since"]}
                for vid, v in items]


VIEWERS = Viewers()
