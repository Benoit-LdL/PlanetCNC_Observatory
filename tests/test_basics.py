"""Offline checks, standard library only: python -m unittest discover -s tests -v

The server is started in dev mode (PCNC_DEV=1) on a free port in 19380-19399, with a temporary data folder,
no camera and a token, and is stopped at the end. Nothing here touches dev/data or port 8090."""
import ast
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOKEN = "test-token"
SKIP_DIRS = {".git", "__pycache__", "data", "demo-data", "node_modules"}


def python_files():
    for folder, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for name in files:
            if name.endswith(".py"):
                yield os.path.join(folder, name)


class Sources(unittest.TestCase):
    def test_every_module_compiles(self):
        for path in python_files():
            with self.subTest(path=os.path.relpath(path, ROOT)):
                with open(path, encoding="utf-8") as f:
                    compile(f.read(), path, "exec")

    def test_syntax_is_python_3_8(self):
        # The README says Python 3.8+: no match statements, parenthesised context managers, except*...
        for path in python_files():
            with self.subTest(path=os.path.relpath(path, ROOT)):
                with open(path, encoding="utf-8") as f:
                    ast.parse(f.read(), path, feature_version=(3, 8))


def free_port():
    for port in range(19380, 19400):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise RuntimeError("no free port in 19380-19399")


class Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = tempfile.TemporaryDirectory()
        cls.port = free_port()
        env = dict(os.environ, PCNC_DEV="1", PCNC_DATA_DIR=cls.data.name, PCNC_LOG_DIR="none", PYTHONUNBUFFERED="1")
        cls.proc = subprocess.Popen(
            [sys.executable, os.path.join(ROOT, "server.py"), "--host", "127.0.0.1", "--port", str(cls.port),
             "--camera", "none", "--token", TOKEN, "--demo"],
            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                cls.call("GET", "/api/settings")
                return
            except OSError:
                if cls.proc.poll() is not None:
                    break
                time.sleep(0.3)
        cls.tearDownClass()
        raise RuntimeError("the server did not start")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(10)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.data.cleanup()

    @classmethod
    def call(cls, method, path, body=None, headers=None):
        """(status, body bytes, headers) of a request; HTTP errors are answers, not exceptions."""
        data = json.dumps(body).encode() if body is not None else (b"" if method == "POST" else None)
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (cls.port, path), data=data, method=method,
                                     headers=dict({"Content-Type": "application/json"}, **(headers or {})))
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            try:
                return e.code, e.read(), e.headers
            finally:
                e.close()

    def test_state_is_json(self):
        # The demo machine is a bridge posting over HTTP: its first update only brings it the spec
        for _ in range(50):
            status, body, _ = self.call("GET", "/api/state")
            state = json.loads(body)
            if "machine" in state:
                break
            time.sleep(0.1)
        self.assertEqual(status, 200)
        self.assertIn("machine", state)
        self.assertIn("running", state)

    def test_settings_round_trip(self):
        status, body, _ = self.call("POST", "/api/settings", {"name": "Test Shop"}, {"X-CNC-Control": "1"})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(self.call("GET", "/api/settings")[1])["name"], "Test Shop")

    def test_settings_change_needs_the_control_header(self):
        status, _, _ = self.call("POST", "/api/settings", {"name": "Nope"})
        self.assertEqual(status, 403)
        self.assertNotEqual(json.loads(self.call("GET", "/api/settings")[1])["name"], "Nope")

    def test_head_is_refused_on_live_streams(self):
        status, _, headers = self.call("HEAD", "/api/events")
        self.assertEqual(status, 405)
        self.assertIn("GET", headers.get("Allow", ""))

    def test_bridge_post_needs_the_token(self):
        self.assertEqual(self.call("POST", "/api/state", {})[0], 403)
        self.assertEqual(self.call("POST", "/api/state", {}, {"X-Bridge-Token": "wrong"})[0], 403)
        self.assertNotEqual(self.call("POST", "/api/state", {}, {"X-Bridge-Token": TOKEN})[0], 403)

    def test_paths_stay_inside_the_web_folder(self):
        for path in ("/../server.py", "/%2e%2e/server.py", "/..%2fserver.py", "/web/../../server.py"):
            with self.subTest(path=path):
                status, body, _ = self.call("GET", path)
                self.assertNotEqual(status, 200)
                self.assertNotIn(b"argparse", body)

    def test_machine_model_is_served(self):
        status, body, _ = self.call("GET", "/machine/evo-m.glb")
        self.assertEqual(status, 200)
        self.assertEqual(body[:4], b"glTF")


if __name__ == "__main__":
    unittest.main()
