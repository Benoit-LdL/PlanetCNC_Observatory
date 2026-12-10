"""What dev/fake_ha.py and dev/fake_telegram.py share: a quiet JSON handler, their page next to them as an
.html file, and the server start. Python standard library only; it listens on this computer only (127.0.0.1)."""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))


class FakeHandler(BaseHTTPRequestHandler):
    page = None   # the file name of the fake's page in dev/, served at / (read again on each request)

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _page(self):
        js = self.path == "/dev.js"   # the helpers both pages share
        with open(os.path.join(HERE, "dev.js" if js else self.page), "rb") as f:
            self._send(200, f.read(), "text/javascript; charset=utf-8" if js else "text/html; charset=utf-8")


def serve(port, handler, name):
    print("%s on http://localhost:%d" % (name, port), flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), handler).serve_forever()
