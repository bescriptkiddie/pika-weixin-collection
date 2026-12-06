"""Exercise the gateway through a running Uvicorn server and a disposable database."""
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
ORIGIN = "https://wxcollect.example.test"
COOKIE = "__Host-wxcollect_session"


class IdentityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        cls.addClassCleanup(tmp.cleanup)
        cls.db = Path(tmp.name) / "state" / "accounts.sqlite"
        cls.signal = Path(tmp.name) / "worker.signal"
        cls.sockets = Path(tmp.name) / "sockets"
        cls.sockets.mkdir()
        ready = socket.socket(socket.AF_UNIX)
        ready.bind(str(cls.sockets / "reader-1.sock"))
        cls.addClassCleanup(ready.close)
        cls.env = dict(os.environ, WX_PUBLIC_ORIGIN=ORIGIN, WX_IDENTITY_DB=str(cls.db),
                       WX_PROVISION_SIGNAL=str(cls.signal), WX_WORKER_SOCKET_DIR=str(cls.sockets))
        cls.cli("bootstrap-admin", "old-password\n")
        cls.cli("bootstrap-admin", "ignored-password\n")
        # Pass a bound listening socket to avoid a race between port selection and startup.
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            cls.url = "http://127.0.0.1:" + str(listener.getsockname()[1])
            child = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "identity:app", "--fd", str(listener.fileno()), "--no-access-log"],
                pass_fds=(listener.fileno(),), env=cls.env, cwd=HERE,
            )
            cls.addClassCleanup(lambda: (child.terminate(), child.wait(timeout=5)))
        for _ in range(75):
            try:
                if cls.call("GET", "/api/site/me").status_code == 401:
                    break
            except requests.ConnectionError:
                pass
            time.sleep(0.05)
        else:
            raise RuntimeError("identity did not start")

    @classmethod
    def cli(cls, *args):
        return subprocess.check_output([sys.executable, str(HERE / "identity.py"), args[0]],
                                       input=args[1] if len(args) > 1 else "", text=True, env=cls.env)

    @classmethod
    def call(cls, method, path, data=None, token=None, origin=ORIGIN):
        headers = {}
        if origin is not None:
            headers["Origin"] = origin
        if token:
            headers["Cookie"] = f"{COOKIE}={token}"
        return requests.request(method, cls.url + path, headers=headers, json=data, timeout=12)

    def token(self, username, password):
        r = self.call("POST", "/api/site/login", {"username": username, "password": password})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["username"], username)
        return r.cookies[COOKIE]

    def test_account_lifecycle(self):
        admin = self.token("pika", "old-password")
        new = {"username": "reader-1", "password": "member-secret"}
        self.assertEqual(self.call("POST", "/api/site/users", new).status_code, 401)
        for origin in [None, "https://another-site.test", ORIGIN + ".another-site.test"]:
            self.assertEqual(self.call("POST", "/api/site/users", new, admin, origin).status_code, 403)
        self.signal.unlink(missing_ok=True)
        self.assertEqual(self.call("POST", "/api/site/users", new, admin).status_code, 201)
        self.assertTrue(self.signal.is_file())
        self.assertEqual(self.call("POST", "/api/site/users", new, admin).status_code, 409)
        self.assertEqual(self.call("PATCH", "/api/site/users/pika", {"enabled": False}, admin).status_code, 403)
        self.assertEqual(json.loads(self.cli("active-users")), ["pika", "reader-1"])

        r = self.call("POST", "/api/site/login", new)
        self.assertEqual(r.status_code, 200)
        token = r.cookies[COOKIE]
        for value in ("HttpOnly", "Secure", "Path=/", "SameSite=lax"):
            self.assertIn(value, r.headers["Set-Cookie"])
        self.assertNotIn("Domain=", r.headers["Set-Cookie"])
        with sqlite3.connect(self.db) as conn:
            self.assertNotIn(token, [x[0] for x in conn.execute("SELECT digest FROM sessions")])
            self.assertNotIn(new["password"], [x[0] for x in conn.execute("SELECT pw FROM users")])
        auth = self.call("GET", "/internal/authorize", token=token)
        self.assertEqual((auth.status_code, auth.headers["X-Wx-Account"], auth.headers["X-Wx-Role"]),
                         (204, "reader-1", "member"))
        self.assertEqual(self.call("GET", "/api/site/users", token=token).status_code, 403)
        self.assertEqual(self.call("PATCH", "/api/site/users/reader-1", {"enabled": False}, token).status_code, 403)
        self.signal.unlink(missing_ok=True)
        self.assertEqual(self.call("PATCH", "/api/site/users/reader-1", {"enabled": False}, admin).status_code, 200)
        self.assertTrue(self.signal.is_file())
        self.assertEqual(self.call("GET", "/internal/authorize", token=token).status_code, 401)
        self.assertEqual(self.call("POST", "/api/site/login", new).status_code, 401)
        self.assertEqual(json.loads(self.cli("active-users")), ["pika"])
        self.assertEqual(self.call("PATCH", "/api/site/users/reader-1", {"enabled": True}, admin).status_code, 200)
        self.assertEqual(self.call("GET", "/internal/authorize", token=token).status_code, 401)
        token = self.token("reader-1", new["password"])
        self.assertEqual(self.call("PATCH", "/api/site/users/reader-1", {"password": "reset-password"}, admin).status_code, 200)
        self.assertEqual(self.call("GET", "/api/site/me", token=token).status_code, 401)
        self.assertEqual(self.call("POST", "/api/site/login", new).status_code, 401)
        token = self.token("reader-1", "reset-password")
        change = {"current_password": "wrong-old-password", "new_password": "changed-pw"}
        self.assertEqual(self.call("POST", "/api/site/password", change, token).status_code, 403)
        change["current_password"] = "reset-password"
        self.assertEqual(self.call("POST", "/api/site/password", change, token).status_code, 204)
        self.assertEqual(self.call("GET", "/api/site/me", token=token).status_code, 401)
        token = self.token("reader-1", "changed-pw")
        self.assertEqual(self.call("POST", "/api/site/logout", token=token).status_code, 204)
        self.assertEqual(self.call("GET", "/api/site/me", token=token).status_code, 401)

    def test_pending_worker_login(self):
        admin = self.token("pika", "old-password")
        new = {"username": "pending", "password": "member-secret"}
        self.assertEqual(self.call("POST", "/api/site/users", new, admin).status_code, 201)
        with sqlite3.connect(self.db) as db:
            before = db.execute("SELECT attempts FROM limits WHERE key='ip/127.0.0.1'").fetchone()[0]
        r = self.call("POST", "/api/site/login", new)
        self.assertEqual(r.status_code, 503)
        self.assertNotIn("Set-Cookie", r.headers)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT attempts FROM limits WHERE key='ip/127.0.0.1'").fetchone()[0], before)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sessions WHERE username='pending'").fetchone()[0], 0)
        with ThreadPoolExecutor(max_workers=1) as pool:
            waiting = pool.submit(self.call, "POST", "/api/site/login", new)
            time.sleep(0.35)
            # The admin can disable the member during its socket wait.
            self.assertEqual(self.call("PATCH", "/api/site/users/pending", {"enabled": False}, admin).status_code, 200)
            with socket.socket(socket.AF_UNIX) as sock:
                sock.bind(str(self.sockets / "pending.sock"))
                self.assertEqual(waiting.result().status_code, 401)

    def test_throttle_and_validation(self):
        invalid = {"username": "../root", "password": "secret-test-value"}
        response = self.call("POST", "/api/site/login", invalid)
        self.assertEqual(response.status_code, 422)
        self.assertNotIn(invalid["password"], response.text)
        for _ in range(12):
            self.assertEqual(self.call("POST", "/api/site/login", {
                "username": "missing", "password": "guess",
            }).status_code, 401)
        response = self.call("POST", "/api/site/login", {"username": "missing", "password": "guess"})
        self.assertEqual(response.status_code, 429)
        self.assertGreater(int(response.headers["Retry-After"]), 0)


if __name__ == "__main__":
    unittest.main()
