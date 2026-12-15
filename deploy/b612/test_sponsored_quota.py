"""Workspace-level Monid spending limits. No network or real credentials."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import time
import unittest
from unittest.mock import patch

import public_collection as pc
from wxcollect_backup import snapshot_sqlite


class SponsoredQuotaTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.mode = self.enterContext(patch.object(pc, "sponsored_member", return_value=True))
        self.limit = self.enterContext(patch.object(pc, "sponsored_limit_micro_usd", return_value=1_000_000))
        self.key = self.enterContext(patch.object(pc, "monid_api_key", return_value="test-only"))
        self.poll = self.enterContext(patch.object(pc, "monid_poll_status", side_effect=AssertionError("unexpected poll")))
        self.service = pc.Collection(root / "one", "one")
        self.service.setup()

    def quota(self):
        return self.service.spend_summary()["sponsored_quota"]

    def reserve(self, amount):
        return self.service.reserve_api_call("test", "provider:search", micro_usd=amount)

    def prepare_article(self, run="run", url="https://mp.weixin.qq.com/s/ExamplePublic1"):
        aid = pc.article_id(url)
        with self.service.db() as db:
            db.execute("""INSERT INTO runs(id,account,status,created_at,message,monid_budget_cents)
                          VALUES (?, 'account', 'completed', ?, '', 1)""", (run, pc.stamp()))
            db.execute("""INSERT INTO results(run_id,id,url,title,status,source,evidence_url,attribution)
                          VALUES (?,?,?,'sample','failed','source','','')""", (run, aid, url))
        return aid

    def test_lifetime_not_period_or_key_based_and_no_double_charge(self):
        self.assertEqual(self.quota(), {
            "limit_micro_usd": 1_000_000, "used_micro_usd": 0, "pending_micro_usd": 0,
            "remaining_micro_usd": 1_000_000,
        })
        call = self.reserve(995_000)
        self.assertIsNotNone(call)
        self.assertEqual(self.quota()["pending_micro_usd"], 995_000)
        self.assertIsNone(self.reserve(5_001))
        self.service.update_api_call(call, status="completed", cost_micro_usd=994_444)
        # A stale response after reconciliation must not release already billed credit.
        self.service.update_api_call(call, status="failed", cost_micro_usd=0)
        with self.service.db() as db:
            db.execute("UPDATE api_calls SET created_at='2021-01-01T00:00:00+00:00'")
        self.service = pc.Collection(self.service.root, self.service.owner)
        self.assertEqual(self.service.spend_summary()["monthly_used_cents"], 0)
        self.assertEqual(self.quota()["used_micro_usd"], 994_444)
        self.assertEqual(self.quota()["remaining_micro_usd"], 5_556)
        self.assertEqual(self.service.spend_summary()["effective_max_budget_cents"], 0)
        self.assertIsNotNone(self.reserve(5_556))
        self.assertEqual(self.quota()["pending_micro_usd"], 5_556)
        self.assertEqual(self.quota()["remaining_micro_usd"], 0)
        self.assertIsNone(self.reserve(1))
        self.assertEqual(self.service.reconcile_unknown_api_calls(), 0)
        self.key.assert_not_called()
        other = pc.Collection(self.service.root.parent / "two", "two")
        self.assertEqual(other.spend_summary()["sponsored_quota"]["remaining_micro_usd"], 1_000_000)
        # A restored copy must contain both the pending debit and the paid one.
        backup = self.service.root.parent / "restored" / self.service.path.name
        snapshot_sqlite(self.service.path, backup)
        with closing(sqlite3.connect(f"file:{backup}?mode=ro", uri=True)) as db:
            self.assertEqual(pc.sponsored_quota(db), self.quota())
        restored = pc.Collection(backup.parent, self.service.owner)
        self.assertIsNone(restored.reserve_api_call("test", "search", micro_usd=1))

    def test_new_member_starts_at_zero_and_changes_keep_used_and_pending(self):
        aid = self.prepare_article()
        self.limit.return_value = 0
        self.assertEqual(self.quota()["remaining_micro_usd"], 0)
        self.assertIsNone(self.reserve(1))
        self.assertFalse(self.service.reserve_monid("run", "account", aid))
        self.assertEqual(self.service.spend_summary()["effective_max_budget_cents"], 0)

        self.limit.return_value = 50_000
        self.assertEqual(self.service.spend_summary()["effective_max_budget_cents"], 5)
        call = self.reserve(30_000)
        self.assertIsNotNone(call)
        self.service.update_api_call(call, status="completed", cost_micro_usd=29_000)
        self.assertTrue(self.service.reserve_monid("run", "account", aid))
        self.assertEqual(self.quota()["remaining_micro_usd"], 11_000)

        # An assigned total is not a top-up. Pending charges keep their place
        # even when the new total is lower than the confirmed charges alone.
        for limit in (35_000, 20_000, 0):
            self.limit.return_value = limit
            self.assertIsNone(self.reserve(1))
            self.assertEqual(self.quota(), {
                "limit_micro_usd": limit, "used_micro_usd": 29_000, "pending_micro_usd": 10_000,
                "remaining_micro_usd": 0,
            })
        self.limit.return_value = 1_250_000
        self.assertEqual(self.quota()["remaining_micro_usd"], 1_211_000)
        self.assertIsNotNone(self.reserve(1_211_000))
        self.assertIsNone(self.reserve(1))

    def test_assignment_read_failure_blocks_payment_without_losing_history(self):
        call = self.reserve(2_000)
        self.service.update_api_call(call, status="completed", cost_micro_usd=1_800)
        aid = self.prepare_article()
        self.limit.side_effect = OSError("assignment temporarily unavailable")
        self.assertIsNone(self.reserve(1))
        self.assertFalse(self.service.reserve_monid("run", "account", aid))
        self.assertEqual(self.quota(), {
            "limit_micro_usd": 0, "used_micro_usd": 1_800, "pending_micro_usd": 0,
            "remaining_micro_usd": 0,
        })
        self.limit.side_effect = None
        self.assertEqual(self.quota()["remaining_micro_usd"], 998_200)

    def test_article_and_api_reservations_compete_for_last_cent(self):
        aid = self.prepare_article()
        self.assertIsNotNone(self.reserve(240_000))
        self.limit.return_value = 250_000
        barrier = Barrier(8)

        def take_last_cent(i):
            barrier.wait(timeout=5)
            if i % 2:
                return self.service.reserve_monid("run", "account", aid)
            return self.reserve(10_000) is not None

        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(sum(pool.map(take_last_cent, range(8))), 1)
        self.assertEqual(self.quota()["pending_micro_usd"], 250_000)
        self.assertIsNone(self.reserve(1))
        self.assertFalse(self.service.reserve_monid("run", "account", aid))

    def test_article_settlement_and_run_limit(self):
        aid = self.prepare_article()
        self.assertTrue(self.service.reserve_monid("run", "account", aid))
        self.assertEqual(self.quota()["pending_micro_usd"], 10_000)
        self.assertIsNone(self.service.reserve_api_call("test", "search", run_id="run"))
        with self.service.db() as db:
            self.service.write_monid_result(db, "run", "account", aid, {}, {
                "status": "failed", "reason": "upstream failure", "monid_status": "failed",
                "monid_cost_micro_usd": 6_400,
            })
            db.execute("UPDATE runs SET created_at='2021-01-01T00:00:00+00:00'")
        self.assertEqual(self.quota()["used_micro_usd"], 6_400)
        self.assertEqual(self.quota()["pending_micro_usd"], 0)
        self.assertIsNotNone(self.reserve(993_600))
        self.assertIsNone(self.reserve(1))

    def test_legacy_funding_neither_charged_nor_polled_with_new_key(self):
        self.mode.return_value = False
        self.assertIsNone(self.quota())
        self.assertIsNone(self.reserve(200_001))
        call = self.reserve(10_000)
        self.service.update_api_call(call, status="unknown", remote_run_id="old_api_001")
        aid = self.prepare_article()
        self.assertTrue(self.service.reserve_monid("run", "account", aid))
        self.service.save_remote_id("run", aid, "old_article_001")
        with self.service.db() as db:
            db.execute("ALTER TABLE api_calls DROP COLUMN sponsored")
            db.execute("ALTER TABLE api_calls DROP COLUMN reserved_micro_usd")
            db.execute("ALTER TABLE results DROP COLUMN sponsored")
        self.mode.return_value = True
        self.service = pc.Collection(self.service.root, self.service.owner)
        self.assertEqual(self.quota()["remaining_micro_usd"], 1_000_000)
        self.assertIsNotNone(self.reserve(1_000_000))
        self.key.assert_not_called()
        self.prepare_article("repeat")
        with patch.object(pc, "read_monid_article") as provider:
            self.service.reconcile("run")
            self.service.fallback("repeat", "account", aid, {}, time.monotonic() + 5)
            provider.assert_not_called()
        self.assertEqual(self.quota()["remaining_micro_usd"], 0)
        self.mode.return_value = False
        self.assertEqual(self.service.spend_summary()["daily_effective_micro_usd"], 20_000)

    def test_unconfirmed_or_mismatched_receipts_never_release_pending_credit(self):
        call = self.reserve(7_014)
        self.service.update_api_call(call, status="unknown", remote_run_id="remote_123")
        self.poll.side_effect = [
            TimeoutError(),
            (200, {"runId": "remote_123", "status": "FAILED"}),
            (200, {"runId": "someone_else", "status": "FAILED", "cost": {"currency": "USD", "value": "0"}}),
            (200, {"runId": "remote_123", "status": "FAILED", "cost": {"currency": "USD", "value": "0"}}),
        ]
        for _ in range(3):
            self.assertEqual(self.service.reconcile_unknown_api_calls(), 0)
            self.assertEqual(self.quota()["pending_micro_usd"], 7_014)
        self.assertEqual(self.service.reconcile_unknown_api_calls(), 1)
        self.assertEqual(self.quota()["remaining_micro_usd"], 1_000_000)
        self.assertEqual(self.service.reconcile_unknown_api_calls(), 0)
        self.assertEqual(self.poll.call_count, 4)
