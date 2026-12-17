import fcntl
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import api as backend_api
import server


class ServerGuardrailTests(unittest.TestCase):
    def test_member_api_allows_reconcile_cancel_archive_and_blocks_admin_routes(self):
        allowed = (
            "/api/auth/login",
            "/api/auth/login/status",
            "/api/auth/login/cancel",
            "/api/public-collection/status",
            "/api/public-collection/schedule",
            "/api/public-collection/articles",
            "/api/public-collection/articles/13ee67082834f174a60211cae5fe764d",
            "/api/public-collection/runs",
            "/api/public-collection/runs/4216d71aa7124d14a5f71f8794a02d4e",
            "/api/public-collection/runs/4216d71aa7124d14a5f71f8794a02d4e/reconcile",
            "/api/public-collection/runs/4216d71aa7124d14a5f71f8794a02d4e/articles/13ee67082834f174a60211cae5fe764d",
        )
        for path in allowed:
            self.assertIsNotNone(server.MEMBER_API.fullmatch(path), path)

        blocked = (
            "/api/content-loop/sync-external",
            "/api/wiki/export-sources",
            "/api/generation/build-draft",
            "/api/site/users",
        )
        for path in blocked:
            self.assertIsNone(server.MEMBER_API.fullmatch(path), path)

    def test_member_research_is_free_only_and_uses_the_mcp_contract(self):
        url = "/api/social-topics/research"
        with patch.dict(os.environ, WXCOLLECT_ACCOUNT="member_demo"), \
                patch.object(server.social_topics, "_collect", return_value=([], True)) as collect:
            client = TestClient(server.app)
            self.assertEqual(client.post(url + "/run", json={}).status_code, 403)
            for extra in ({"audience": "private"}, {"endpoint": "/paid"}, {"channel": "wrong"},
                          {"query": "wxc_secret"}, {"limit": 2}):
                self.assertEqual(client.post(url, json={"query": "AI", **extra}).status_code, 400)
            collect.assert_not_called()
            response = client.post(url, json={"query": "AI", "channel": "@demo"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(collect.call_count, 4)
            self.assertEqual(response.json()["days"], 7)
            self.assertEqual(response.json()["title_matches"], [])
            self.assertEqual(response.json()["benchmark"]["channel"], "@demo")

    def test_qr_slot_lock_blocks_concurrent_chrome_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_file = Path(tmp) / "slot-0.lock"
            lock_file.write_text("", encoding="utf-8")
            with patch.dict(os.environ, WXCOLLECT_QR_LOCK=str(lock_file)):
                fd = backend_api._acquire_qr_slot()
                self.assertIsNotNone(fd)
                try:
                    with self.assertRaises(backend_api.HTTPException) as ctx:
                        backend_api._acquire_qr_slot()
                    self.assertEqual(ctx.exception.status_code, 429)
                finally:
                    os.close(fd)
                # Once released, another worker can acquire immediately.
                fd2 = backend_api._acquire_qr_slot()
                self.assertIsNotNone(fd2)
                os.close(fd2)

    def test_member_idle_exit_respects_admin_schedules_and_active_tasks(self):
        with patch.object(server, "IDLE_SECONDS", 10), \
             patch.object(server, "_last_request_at", time.monotonic() - 30), \
             patch.dict(backend_api._schedule_state, {"enabled": False}), \
             patch.dict(backend_api._crawl_state, {"running": False}), \
             patch.dict(backend_api._login_state, {"running": False}), \
             patch("public_collection.store") as mock_store:
            mock_store.return_value.has_active_work.return_value = False
            with patch.dict(os.environ, WXCOLLECT_ACCOUNT="pika"):
                self.assertFalse(server.member_can_idle_exit())
            with patch.dict(os.environ, WXCOLLECT_ACCOUNT="alice"):
                self.assertTrue(server.member_can_idle_exit())
                backend_api._schedule_state["enabled"] = True
                self.assertFalse(server.member_can_idle_exit())
                backend_api._schedule_state["enabled"] = False
                mock_store.return_value.has_active_work.return_value = True
                self.assertFalse(server.member_can_idle_exit())


if __name__ == "__main__":
    unittest.main()
