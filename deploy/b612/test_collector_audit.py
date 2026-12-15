"""Run against a clean copy of the deployed source after applying collector-audit.patch.

WXCOLLECT_TEST_SOURCE=/path/to/patched/backend python -m unittest test_collector_audit
Only allowlisted Python sources are copied. All test data and credentials are synthetic.
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from audit import Audit, public_article_url, query_page


class StoreTests(unittest.TestCase):
    def test_permanent_article_links(self):
        url = "https://mp.weixin.qq.com/s?__biz=abc&mid=101&idx=1&sn=2&pass_ticket=TEST&key=TEST"
        self.assertEqual(public_article_url(url), url.split("&pass_ticket")[0])
        self.assertEqual(public_article_url("https://mp.weixin.qq.com/s/Example?token=TEST#frag"),
                         "https://mp.weixin.qq.com/s/Example")
        self.assertEqual(public_article_url("https://mp.weixin.qq.com/cgi-bin/search?token=TEST"), "")

    def test_import_preexisting_task_and_correlated_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            audit = Audit(root, "alice")
            audit.initialize()
            task = audit.enqueue("manual", "测试档案", {"叶小钗": "fake"})
            audit.finish(task, "叶小钗", "error", "微信请求频率受限")
            audit.enqueue("manual", None, {"叶小钗": "fake"}, "微信频率限制冷却中，约 120 分钟后再试")
            local_stamp = "2026-12-06 15:12:17"
            deadline = "2026-12-06 21:12:17"
            exact = datetime.fromisoformat(local_stamp).astimezone().isoformat()
            with audit.connection() as db:
                db.execute("UPDATE activity SET finished_at=? WHERE task_id=?", (exact,task))
                db.execute("DROP TABLE crawl_tasks")
                db.execute("DROP TABLE migrations")
            lines = [{"type":"crawl_error", "timestamp":local_stamp, "details":{"account":"叶小钗","cooldown_until":deadline}},
                     {"type":"crawl_error", "timestamp":local_stamp, "details":{"account":"另一账号","cooldown_until":"2026-12-07 00:00:00"}}]
            (root/"operation_logs.jsonl").write_text("\n".join(map(json.dumps, lines)))
            audit.initialize()
            status = audit.task_status(policy_until=deadline)
            self.assertEqual(status["result"]["task_id"], task)
            self.assertEqual(len(status["errors"]), 1)
            self.assertEqual(status["result"]["failed_count"], 1)
            self.assertEqual(status["result"]["skipped_count"], 0)
            self.assertEqual(status["result"]["cooldown_until"], datetime.fromisoformat(deadline).astimezone().isoformat())
            self.assertIsNone(audit.task_status(task, "2026-12-07 00:00:00")["result"]["cooldown_until"])
            self.assertTrue(audit.task_status(task)["result"]["rate_limited"])
            fresh = audit.enqueue("manual", None, {"新任务":"new"})
            audit.finish(fresh, "新任务", "no_new")
            self.assertFalse(audit.task_status(policy_until=deadline)["result"]["rate_limited"])
            self.assertIsNone(audit.task_status(policy_until=deadline)["result"]["cooldown_until"])

    def test_persistence_and_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            (data / "name2fakeid.json").write_text('{"历史":"old"}')
            db_path = data / "separate.sqlite"
            with patch.dict(os.environ, WXCOLLECT_AUDIT_DB=str(db_path)):
                audit = Audit(data, "alice")
                audit.initialize()
                self.assertEqual(audit.page("activity")["total"], 0)
                self.assertIsNone(audit.page("subscriptions")["items"][0]["added_at"])
                self.assertTrue(audit.change("测试", "fake"))
                self.assertFalse(audit.change("测试", "fake"))
                self.assertTrue(audit.change("测试", None, remove=True))
                rows = query_page(db_path, "activity", offset=1, limit=1, expected_user="alice")
                self.assertEqual((rows["total"], rows["items"][0]["status"]), (2, "added"))
                with self.assertRaises(ValueError):
                    query_page(db_path, "activity", expected_user="other")
                with self.assertRaises(sqlite3.OperationalError):
                    query_page(data / "absent.sqlite", "activity")
                self.assertFalse((data / "absent.sqlite").exists())
                task = audit.enqueue("manual", "档案一", {"历史": "old"})
                audit.start_target(task, "历史")
                article = {"id": "one", "title": "第一篇", "link": "https://mp.weixin.qq.com/s/example"}
                audit.stage(task, "历史", [article, dict(article, id="never-persisted")])
                (data / "message_info.json").write_text(json.dumps({"历史": {"blogs": [article]}}))
                (data / "message_detail_text.json").write_text(json.dumps({"one": ["正文"]}))
                (data / "name2fakeid.json").write_text('{"历史":"old","外部添加":"new"}')
                reopened = Audit(data, "alice")
                reopened.initialize()
                row = reopened.page("activity")["items"][0]
                self.assertEqual(row["status"], "interrupted")
                self.assertEqual(row["articles"], [dict(article, content_ok=True)])
                self.assertEqual(reopened.page("subscriptions")["total"], 2)


@unittest.skipUnless(os.environ.get("WXCOLLECT_TEST_SOURCE"), "set the patched collector source directory")
class WorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        root = Path(cls.tmp.name)
        src = Path(os.environ["WXCOLLECT_TEST_SOURCE"])
        shutil.copyfile(src / "api.py", root / "api.py")
        shutil.copytree(src / "src", root / "src", ignore=shutil.ignore_patterns("__pycache__"))
        data = root / "data"
        data.mkdir()
        (data / "id_info.json").write_text('{"token":"test-one","cookie":"test-cookie"}')
        (data / "name2fakeid.json").write_text("{}")
        # This test synchronizes on a mocked provider event within 3s. Do not
        # add production's random 2.5–3.5s preflight delay to that wait.
        (data / "crawl_policy.json").write_text(json.dumps({"page_delay_seconds": 0}))
        env = patch.dict(os.environ, WXCOLLECT_ACCOUNT="alice", WXCOLLECT_AUDIT_DB=str(root / "audit.db"))
        env.start()
        cls.addClassCleanup(env.stop)
        sys.path.insert(0, str(root))
        cls.addClassCleanup(sys.path.remove, str(root))
        saved_modules = {
            name: sys.modules.pop(name)
            for name in list(sys.modules)
            if name == "api" or name == "src" or name.startswith("src.")
        }
        def _restore_modules():
            for name in list(sys.modules):
                if name == "api" or name == "src" or name.startswith("src."):
                    sys.modules.pop(name, None)
            sys.modules.update(saved_modules)
        cls.addClassCleanup(_restore_modules)
        import api
        from src.crawler.wechat_request import WechatRequest
        from src.utils.data_manager import data_manager
        cls.api = api
        cls.crawler = WechatRequest
        cls.dm = data_manager
        api.monitor.initialize()

    def test_real_thread_attribution_and_failure(self):
        api = self.api
        api._save_credential_profile("档案一", "test-one", "test-cookie", "test")
        api.add_account(api.ConfirmAddRequest(name="测试号", fakeid="fid"))
        article = {"id": "1", "title": "第一篇", "link": "https://mp.weixin.qq.com/s/example"}
        started, release = threading.Event(), threading.Event()

        def retrieve(client, fakeid, seen):
            self.assertEqual((client.token, client.headers["Cookie"]), ("test-one", "test-cookie"))
            self.assertTrue(started.is_set() or fakeid == "fid")
            started.set()
            release.wait(5)
            return [dict(article, id="1"), dict(article, id="2")]

        def body(aid, link):
            self.dm.message_detail_text[aid] = ["正文"] if aid == "1" else "请求错误"
            return True

        with patch.object(api, "_check_auth_valid", return_value=("ok", "")), \
             patch.object(self.crawler, "fakeid2message_update", retrieve), \
             patch.object(api, "_fetch_article_detail_text", side_effect=body), \
             patch("src.llm.article_tagging.tag_article", return_value=[]), \
             patch("src.llm.article_summary.summarize_article", return_value=""):
            first = api.start_crawl()
            self.assertTrue(started.wait(3))
            api._save_credential_profile("档案二", "test-two", "test-two-cookie", "test")
            api._activate_credential("档案二")
            with self.assertRaises(api.HTTPException) as blocked:
                api.start_crawl()
            self.assertEqual(blocked.exception.status_code, 409)
            live = api.get_crawl_status()
            self.assertEqual((live.result.task_id, live.result.running_count), (first["task_id"], 1))
            api._schedule_state["enabled"] = True
            api._scheduled_crawl_job()
            release.set()
            end = time.monotonic() + 5
            while api._crawl_state["running"] and time.monotonic() < end:
                time.sleep(0.01)
            self.assertFalse(api._crawl_state["running"])
        rows = api.monitor.page("activity")["items"]
        row = next(r for r in rows if r["task_id"] == first["task_id"])
        self.assertEqual((row["user"], row["trigger"], row["credential"], row["status"]),
                         ("alice", "manual", "档案一", "partial"))
        self.assertEqual([a["content_ok"] for a in row["articles"]], [True, False])
        self.assertEqual(api.get_crawl_status().result.partial_count, 1)
        self.assertEqual(api.get_crawl_status().new_articles, 2)
        self.assertEqual({r["trigger"] for r in rows if r["status"] == "skipped"}, {"manual", "scheduled"})
        with patch.object(api, "_check_auth_valid", return_value=("auth_invalid","invalid session")), \
             patch("src.content_loop.sync_external_sources", return_value={"items_synced":0, "errors":[]}):
            api._scheduled_crawl_job()
        row = api.monitor.page("activity")["items"][0]
        self.assertEqual((row["trigger"],row["credential"],row["status"]), ("scheduled","档案二","auth_failed"))
        with patch.object(api, "_check_auth_valid", return_value=("ok","")), \
             patch.object(self.crawler, "fakeid2message_update", return_value=[]):
            api._run_crawl(*api._reserve_crawl("manual"))
        self.assertEqual(api.monitor.page("activity")["items"][0]["status"], "no_new")
        with patch.object(api, "_check_auth_valid", return_value=("ok","")), \
             patch.object(self.crawler, "_get_json", return_value={"base_resp":{"ret":10,"err_msg":"fail"}}):
            api._run_crawl(*api._reserve_crawl("manual"))
        self.assertEqual(api.monitor.page("activity")["items"][0]["status"], "error")
        canary = "SyntheticDiagnosticSecret"
        error = RuntimeError(f"https://mp.weixin.qq.com/cgi-bin/appmsgpublish?token={canary}")
        with patch.object(api, "_check_auth_valid", return_value=("ok","")), \
             patch.object(self.crawler, "fakeid2message_update", side_effect=error):
            api._run_crawl(*api._reserve_crawl("manual"))
        self.assertNotIn(canary, str(api.get_logs()))
        self.assertNotIn(canary, str(api._crawl_state))
        self.assertNotIn(canary, str(api.monitor.page("activity")))
        with api.LOGS_FILE.open("a") as f:
            f.write(json.dumps({"type":"crawl_error", "message":str(error),
                                "details":{"cookie":canary, "error":str(error)}}) + "\n")
        self.assertNotIn(canary, str(api.get_logs()))
        api.remove_account("测试号")
        self.assertEqual(api.monitor.page("subscriptions")["total"], 0)
        self.assertEqual(api.monitor.page("activity")["items"][0]["status"], "removed")

    def test_target_limit_and_preflight(self):
        api = self.api
        api.add_account(api.ConfirmAddRequest(name="目标一", fakeid="first"))
        with patch.object(api, "_check_auth_valid", return_value=("ok", "")), \
             patch.object(self.crawler, "_get_json", return_value={"base_resp":{"ret":-1,"err_msg":"freq control"}}):
            reserved = api._reserve_crawl("manual")
            status = api._run_crawl(*reserved)
        result = status["result"]
        self.assertEqual((result["target_count"], result["failed_count"], result["completed_count"],
                          result["skipped_count"], result["running_count"]), (1, 1, 0, 0, 0))
        self.assertTrue(result["rate_limited"])
        self.assertTrue(__import__("datetime").datetime.fromisoformat(result["cooldown_until"]).tzinfo)
        self.assertEqual(len(status["errors"]), 1)
        self.assertNotIn("跳过", api._describe_outcome(status))
        with self.assertRaises(api.HTTPException) as refusal:
            api.start_crawl()
        self.assertEqual(refusal.exception.status_code, 429)
        api.monitor.initialize()
        self.assertEqual(api.get_crawl_status().result.task_id, reserved[0])
        self.assertEqual(api.get_crawl_status().finished_at, status["finished_at"])

        api._write_policy(dict(api._read_policy(), cooldown_until=""))
        api.add_account(api.ConfirmAddRequest(name="目标二", fakeid="second"))
        response = Mock(status_code=200)
        response.json.return_value = {"base_resp":{"ret":200013,"err_msg":"freq control"}}
        with patch("requests.Session.get", return_value=response) as probe, \
             patch.object(self.crawler, "_get_json", side_effect=AssertionError("preflight must stop")) as outbound, \
             patch("src.content_loop.sync_external_sources", return_value={"items_synced":0,"errors":[]}):
            api._schedule_state["enabled"] = True
            api._scheduled_crawl_job()
            probe.assert_called_once()
            outbound.assert_not_called()
        self.assertEqual(api._schedule_state["last_status"], "error")
        self.assertIn("跳过 2 个", api._schedule_state["last_message"])
        latest = api.get_crawl_status()
        self.assertEqual((latest.result.failed_count, latest.result.skipped_count, latest.result.rate_limited),
                         (0, 2, True))
        self.assertNotEqual(latest.result.task_id, reserved[0])
        api._write_policy(dict(api._read_policy(), cooldown_until=""))
        self.assertIsNone(api.get_crawl_status(reserved[0]).result.cooldown_until)

        response.status_code = 429
        with patch("requests.Session.get", return_value=response):
            self.assertEqual(api._check_auth_valid({"token":"test","cookie":"test"})[0],"rate_limited")

        for name in ("目标一","目标二"):
            api.remove_account(name)
