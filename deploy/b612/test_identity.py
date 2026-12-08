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
        cls.http = requests.Session()
        cls.http.trust_env = False
        cls.addClassCleanup(cls.http.close)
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
        return cls.http.request(method, cls.url + path, headers=headers, json=data, timeout=12)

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

    def test_self_registration_invite_code_and_ip_rate_limit(self):
        admin = self.token("pika", "old-password")
        cfg = self.call("GET", "/api/site/auth-config").json()
        self.assertEqual(cfg, {"registration_open": True, "requires_invite_code": False})

        # Pre-bind socket for user 'ext_user1' so auto-login on registration succeeds immediately.
        sock1 = socket.socket(socket.AF_UNIX)
        sock1.bind(str(self.sockets / "ext_user1.sock"))
        self.addCleanup(sock1.close)

        # Reserved or too-short usernames rejected
        self.assertEqual(self.call("POST", "/api/site/register", {"username": "ab", "password": "valid-password"}).status_code, 422)
        self.assertEqual(self.call("POST", "/api/site/register", {"username": "admin", "password": "valid-password"}).status_code, 409)

        reg1 = self.call("POST", "/api/site/register", {"username": "ext_user1", "password": "valid-password-1"})
        self.assertEqual(reg1.status_code, 201, reg1.text)
        self.assertTrue(reg1.json()["authenticated"])
        self.assertIn(COOKIE, reg1.cookies)
        me1 = self.call("GET", "/api/site/me", token=reg1.cookies[COOKIE])
        self.assertEqual((me1.status_code, me1.json()["username"], me1.json()["role"]), (200, "ext_user1", "member"))

        # Admin enables invite code -> public auth-config reflects requires_invite_code without exposing code
        patched = self.call("PATCH", "/api/site/registration", {"invite_code": "B612-VIP"}, admin)
        self.assertEqual(patched.status_code, 200)
        self.assertTrue(patched.json()["requires_invite_code"])
        self.assertNotIn("B612-VIP", patched.text)
        self.assertEqual(self.call("GET", "/api/site/auth-config").json()["requires_invite_code"], True)

        self.assertEqual(self.call("POST", "/api/site/register", {"username": "ext_user2", "password": "valid-password-2"}).status_code, 403)
        self.assertEqual(self.call("POST", "/api/site/register", {"username": "ext_user2", "password": "valid-password-2", "invite_code": "WRONG"}).status_code, 403)

        for name in ("ext_user2", "ext_user3"):
            s = socket.socket(socket.AF_UNIX)
            s.bind(str(self.sockets / f"{name}.sock"))
            self.addCleanup(s.close)
            ok = self.call("POST", "/api/site/register", {"username": name, "password": "valid-password-2", "invite_code": "B612-VIP"})
            self.assertEqual(ok.status_code, 201, ok.text)

        # 4th registration from the same IP within 1h hits 429 anti-abuse limit!
        r4 = self.call("POST", "/api/site/register", {"username": "ext_user4", "password": "valid-password-4", "invite_code": "B612-VIP"})
        self.assertEqual(r4.status_code, 429)

        # Admin can pause self-registration completely
        self.call("PATCH", "/api/site/registration", {"registration_open": False, "invite_code": ""}, admin)
        self.assertEqual(self.call("GET", "/api/site/auth-config").json(), {"registration_open": False, "requires_invite_code": False})
        self.assertEqual(self.call("POST", "/api/site/register", {"username": "ext_user5", "password": "valid-password-5"}).status_code, 403)
        self.call("PATCH", "/api/site/registration", {"registration_open": True}, admin)

    def test_mcp_tokens_and_bearer_auth(self):
        admin = self.token("pika", "old-password")
        sock = socket.socket(socket.AF_UNIX)
        sock.bind(str(self.sockets / "mcp_member.sock"))
        self.addCleanup(sock.close)
        self.assertEqual(
            self.call("POST", "/api/site/users", {"username": "mcp_member", "password": "mcp-password-1"}, admin).status_code,
            201,
        )
        member = self.token("mcp_member", "mcp-password-1")

        listing0 = self.call("GET", "/api/site/mcp-tokens", token=member).json()
        self.assertEqual(listing0["endpoint"], ORIGIN + "/mcp")
        self.assertEqual(listing0["username"], "mcp_member")
        self.assertEqual(listing0["tokens"], [])

        created = self.call("POST", "/api/site/mcp-tokens", {"name": "WorkBuddy-Mac"}, member)
        self.assertEqual(created.status_code, 201, created.text)
        body = created.json()
        raw_key = body["token"]
        self.assertTrue(raw_key.startswith("wxc_"))
        self.assertEqual(len(raw_key), 47)

        # Plaintext key is hashed in SQLite, never stored raw, and never returned in subsequent GET list
        with sqlite3.connect(self.db) as conn:
            stored_digests = [r[0] for r in conn.execute("SELECT digest FROM mcp_tokens")]
            self.assertNotIn(raw_key, stored_digests)
        listing1 = self.call("GET", "/api/site/mcp-tokens", token=member).json()
        self.assertEqual(len(listing1["tokens"]), 1)
        self.assertNotIn("token", listing1["tokens"][0])

        # /internal/authorize-mcp validates Bearer token without Cookie
        unauth = self.http.get(self.url + "/internal/authorize-mcp", timeout=5)
        self.assertEqual(unauth.status_code, 401)
        bad_auth = self.http.get(
            self.url + "/internal/authorize-mcp",
            headers={"Authorization": "Bearer wxc_" + "A" * 43},
            timeout=5,
        )
        self.assertEqual(bad_auth.status_code, 401)

        ok_auth = self.http.get(
            self.url + "/internal/authorize-mcp",
            headers={"Authorization": f"Bearer {raw_key}"},
            timeout=5,
        )
        self.assertEqual(
            (ok_auth.status_code, ok_auth.headers["X-Wx-Account"], ok_auth.headers["X-Wx-Role"]),
            (204, "mcp_member", "member"),
        )
        listing2 = self.call("GET", "/api/site/mcp-tokens", token=member).json()
        self.assertIsNotNone(listing2["tokens"][0]["last_used_at"])

        # Cross-user deletion must return 404 and leave member's token intact
        self.assertEqual(self.call("DELETE", f"/api/site/mcp-tokens/{body['id']}", token=admin).status_code, 404)

        # Enforce 5-token per-user cap
        for idx in range(4):
            r = self.call("POST", "/api/site/mcp-tokens", {"name": f"Client-{idx}"}, member)
            self.assertEqual(r.status_code, 201, r.text)
        cap_hit = self.call("POST", "/api/site/mcp-tokens", {"name": "Overflow"}, member)
        self.assertEqual(cap_hit.status_code, 409)

        # Disabling user immediately blocks MCP Bearer token
        self.assertEqual(self.call("PATCH", "/api/site/users/mcp_member", {"enabled": False}, admin).status_code, 200)
        disabled_auth = self.http.get(
            self.url + "/internal/authorize-mcp",
            headers={"Authorization": f"Bearer {raw_key}"},
            timeout=5,
        )
        self.assertEqual(disabled_auth.status_code, 401)

        # Re-enable and revoke token
        self.assertEqual(self.call("PATCH", "/api/site/users/mcp_member", {"enabled": True}, admin).status_code, 200)
        member = self.token("mcp_member", "mcp-password-1")
        self.assertEqual(self.call("DELETE", f"/api/site/mcp-tokens/{body['id']}", token=member).status_code, 204)
        revoked_auth = self.http.get(
            self.url + "/internal/authorize-mcp",
            headers={"Authorization": f"Bearer {raw_key}"},
            timeout=5,
        )
        self.assertEqual(revoked_auth.status_code, 401)


if __name__ == "__main__":
    unittest.main()
