"""Replay registration, two tokens, provider receipts and the admin view in isolation."""
from pathlib import Path
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import audit
import identity
import mcp_server
import monid_reader
import public_collection as pc
import site_server
import wechat_media
import xhs_media


class SponsoredDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.directory = self.root / "credentials"
        self.directory.mkdir()
        self.credential = self.directory / "sponsored-monid"
        self.credential.write_text("test-only-service-value\n")
        self.audits = self.root / "audits"
        (self.audits / "learner").mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, HOME=str(self.root),
                                     WXCOLLECT_ACCOUNT="learner", WXCOLLECT_SPONSORED_MEMBER="1",
                                     CREDENTIALS_DIRECTORY=str(self.directory),
                                     WXCOLLECT_AUDIT_DB=str(self.audits / "learner/monitor.sqlite3")))
        self.enterContext(patch.object(site_server, "AUDITS", self.audits))
        self.enterContext(patch.object(identity, "DB", self.root / "identity.sqlite3"))
        self.enterContext(patch.object(identity, "WORKER_SOCKET_DIR", None))
        self.enterContext(patch.object(identity, "PROVISION_SIGNAL", None))
        self.service = pc.Collection(self.root / "data", "learner")
        self.enterContext(patch.object(pc, "_collection", self.service))
        self.limit_lookup = self.enterContext(patch.object(pc, "sponsored_limit_micro_usd", return_value=1_000_000))
        self.service.setup()
        app = FastAPI()
        app.include_router(wechat_media.router)
        app.include_router(mcp_server.router)
        self.member = self.enterContext(TestClient(app))
        self.site = self.enterContext(TestClient(site_server.app, base_url=identity.ORIGIN,
                                                 headers={"Origin": identity.ORIGIN}))

    def quota(self):
        response = self.member.get("/api/channels/status")
        self.assertNotIn(self.credential.read_text().strip(), response.text)
        self.assertFalse(response.json()["can_configure_member_key"])
        return response.json()["sponsored_quota"]

    def test_registration_two_keys_payer_and_admin_snapshot(self):
        reg = self.site.post("/api/site/register", json={"username":"learner", "password":"learner-test-pass"})
        self.assertEqual(reg.status_code, 201)
        self.assertTrue(reg.json()["authenticated"])
        self.assertEqual(self.site.get("/api/site/member-quotas").status_code, 403)
        url = "/api/site/member-quotas/learner"
        grant = {"previous_limit_cents": 0, "limit_cents": 100}
        self.assertEqual(self.site.patch(url, json=grant).status_code, 403)
        with identity.database(write=True) as conn:
            conn.execute("INSERT INTO users VALUES('pika','admin',1,?)", (identity.hash_password("owner-test"),))
        admin = self.enterContext(TestClient(site_server.app, base_url=identity.ORIGIN, client=("127.0.0.1", 40000),
                                             headers={"Origin": identity.ORIGIN}))
        self.assertEqual(admin.post("/api/site/login", json={"username":"pika","password":"owner-test"}).status_code, 200)
        self.assertEqual(self.site.get("/internal/member-limit/learner").status_code, 403)
        def live_limit():
            return admin.get("/internal/member-limit/learner").json()["limit_cents"] * 10_000
        self.limit_lookup.side_effect = live_limit
        self.assertEqual(self.quota()["remaining_micro_usd"], 0)
        self.assertIsNone(self.service.reserve_api_call("test","sample",micro_usd=1))
        for invalid in (-1, 0.01, "1", True, 900719925475):
            self.assertEqual(admin.patch(url, json={**grant, "limit_cents": invalid}).status_code, 422)
        self.assertEqual(admin.patch("/api/site/member-quotas/pika",json=grant).status_code, 404)
        self.assertEqual(admin.patch(url,json=grant).status_code, 200)
        self.assertEqual(admin.patch(url,json=grant).status_code, 409)
        self.assertEqual(self.quota()["remaining_micro_usd"], 1_000_000)
        for i in (1, 2):
            token = self.site.post("/api/site/mcp-tokens", json={"name": f"client{i}"}).json()["token"]
            login = self.site.get("/internal/authorize-mcp", headers={"Authorization":"Bearer " + token})
            self.assertEqual(login.status_code, 204)
            self.assertEqual(login.headers["x-wx-account"], self.service.owner)
            if i == 1:
                self.assertEqual(monid_reader._key(), "test-only-service-value")
                def provider(key, path, payload, deadline):
                    self.assertEqual(key, "test-only-service-value")
                    if path == "/v1/inspect":
                        return 200, {**payload, "price":{"type":"PER_CALL","amount":{"currency":"USD","value":"0.005556"}}}
                    self.assertEqual(path, "/v1/run")
                    self.assertEqual(self.quota()["pending_micro_usd"], 5556)
                    return 200, {"runId":"run_test", "status":"COMPLETED", "providerResponse":{"httpStatus":200},
                                 "output":{"results":[]}, "cost":{"currency":"USD","value":"0.005556"}}
                with patch.object(xhs_media, "monid_http_request", side_effect=provider):
                    result = xhs_media.run_monid_xhs(self.service, "test", "everyinfra", "/xiaohongshu/search", {"keyword":"test"})
                    self.assertTrue(result["ok"])
            response = self.member.post("/mcp", json={"jsonrpc":"2.0","method":"tools/call","id":i,
                                                     "params":{"name":"list_accounts","arguments":{}}})
            self.assertNotIn("test-only-service-value", response.text)
            status = response.json()["result"]["structuredContent"]["workspace_status"]
            self.assertTrue(status["deep_collection_configured"])
            self.assertEqual(status["sponsored_quota"], self.quota())
            self.assertEqual(self.quota()["remaining_micro_usd"], 994444)
        def admin_quota():
            return admin.get("/api/site/member-quotas").json()["quotas"]["learner"]
        self.assertEqual(admin_quota(), {**self.quota(), "usage_synced": True})
        self.assertEqual(admin.patch(url,json={"previous_limit_cents":100,"limit_cents":32}).status_code, 200)
        self.assertEqual(admin_quota()["remaining_micro_usd"],314444)
        self.assertEqual(admin.patch(url,json={"previous_limit_cents":32,"limit_cents":0}).status_code, 200)
        identity.initialize()  # Re-deploying does not re-credit an account.
        self.assertEqual(admin_quota()["remaining_micro_usd"], 0)
        self.assertEqual(self.quota()["used_micro_usd"],5556)
        self.assertEqual(admin.patch(url,json=grant).status_code, 200)
        self.assertEqual(admin_quota()["remaining_micro_usd"],994444)
        with identity.database() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM allowance_changes").fetchone()[0], 4)
        last = self.service.reserve_api_call("test","sample",micro_usd=994444)
        self.service.update_api_call(last, status="completed", cost_micro_usd=994444)
        self.assertEqual(admin_quota()["remaining_micro_usd"],0)
        with patch.object(xhs_media,"_inspect_xhs_offer", return_value={"unit_micro_usd":5556}), \
             patch.object(xhs_media,"monid_http_request") as post:
            blocked = xhs_media.run_monid_xhs(self.service, "test", "everyinfra", "/xiaohongshu/search", {"keyword":"test"})
            self.assertTrue(blocked["budget_exhausted"])
            post.assert_not_called()

    def test_missing_site_key_never_falls_back_to_private_key(self):
        personal = monid_reader.member_monid_key_path()
        personal.parent.mkdir(parents=True)
        personal.write_text("private-value-kept")
        self.credential.unlink()
        self.assertFalse(monid_reader.monid_configured())
        self.assertTrue(monid_reader.system_monid_managed())
        self.assertEqual(self.member.put("/api/channels/provider-key", json={"api_key":"do-not-overwrite"}).status_code,403)
        self.assertEqual(self.member.delete("/api/channels/provider-key").status_code,403)
        self.assertEqual(personal.read_text(),"private-value-kept")
        with patch.dict(os.environ, WXCOLLECT_SPONSORED_MEMBER="0"):
            self.assertEqual(monid_reader._key(),"private-value-kept")
            self.assertIsNone(self.service.spend_summary()["sponsored_quota"])

    def test_worker_allowance_contract(self):
        with patch.object(monid_reader, "HTTPConnection") as http:
            response = http.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"limit_cents": 123}'
            self.assertEqual(monid_reader.sponsored_limit_micro_usd(), 1_230_000)
            http.return_value.request.assert_called_once_with("GET", "/internal/member-limit/learner")
            for payload in (b'{}', b'{"limit_cents":-1}', b'{"limit_cents":true}', b'not JSON'):
                response.read.return_value = payload
                with self.assertRaises(OSError):
                    monid_reader.sponsored_limit_micro_usd()
            response.status = 503
            with self.assertRaises(OSError):
                monid_reader.sponsored_limit_micro_usd()

    def test_snapshot_is_owner_scoped_and_untrusted(self):
        snapshot = self.audits / "learner" / audit.QUOTA_SNAPSHOT
        self.assertEqual(audit.read_sponsored_quota(self.audits,"learner"),self.quota())
        self.assertEqual(snapshot.stat().st_mode & 0o777,0o640)
        snapshot.write_text(json.dumps({"owner":"other","quota":self.quota()}))
        self.assertIsNone(audit.read_sponsored_quota(self.audits,"learner"))
        snapshot.unlink()
        snapshot.symlink_to(self.credential)
        self.assertIsNone(audit.read_sponsored_quota(self.audits,"learner"))
        with self.assertRaises(ValueError):
            audit.publish_sponsored_quota("other",self.quota())

    def test_failure_without_receipt_holds_reservation(self):
        offer = {"unit_micro_usd":5556,"properties":{},"input_mode":"body"}
        with patch.object(xhs_media,"_inspect_xhs_offer",return_value=offer), \
             patch.object(xhs_media,"monid_http_request",return_value=(200,{"status":"FAILED","runId":"job_failed"})):
            result = xhs_media.run_monid_xhs(self.service,"test","everyinfra","/xiaohongshu/search",{"keyword":"test"})
        self.assertFalse(result["ok"])
        self.assertEqual(self.quota()["pending_micro_usd"],5556)
        with patch.object(pc,"monid_poll_status",return_value=(200,{"runId":"job_failed","status":"FAILED",
                                                                     "cost":{"value":0,"currency":"USD"}})):
            self.assertEqual(self.service.reconcile_unknown_api_calls(),1)
        self.assertEqual(self.quota()["remaining_micro_usd"],1_000_000)
