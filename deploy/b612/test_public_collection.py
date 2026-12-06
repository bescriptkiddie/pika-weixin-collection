from contextlib import contextmanager
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import public_collection as pc
import public_discovery
import public_reader
from youmind_client import article_id as legacy_id


ACCOUNT = "叶小钗"
BASE = "/api/public-collection"
EVIDENCE = "https://github.com/ttttmr/Wechat2RSS/issues/42"
HUXIU = "https://www.huxiu.com/article/123456.html"
TEXT = "这是本地用于回读核对的正文段落。" * 30


def candidate(number, **changes):
    item = {"url":f"https://mp.weixin.qq.com/s/ExamplePublic{number}", "title":f"文章{number}",
            "source":"public_directory", "evidence_url":EVIDENCE, "attribution":"directory_submission",
            "discovery_provider":"GitHub", "found_in_current_search":True}
    return dict(item, **changes)


def verified(account, item, *, deadline):
    return {"status":"verified", "title":item["title"], "url":item["url"], "publisher":account, "author":"记者甲",
            "reason":"已核对原文", "word_count":len(TEXT), "content":TEXT, "attempted":True, "stop_source":False}


class PublicCollectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.service = pc.Collection(self.root / "data", "member")
        self.enter_patch(patch.object(pc, "_collection", self.service))
        self.search = self.enter_patch(patch.object(pc, "discover_articles"))
        self.reader = self.enter_patch(patch.object(pc, "read_wechat_article", side_effect=verified))
        self.monid = self.enter_patch(patch.object(pc, "read_monid_article",side_effect=AssertionError("unapproved Monid call")))
        self.enter_patch(patch.object(pc, "monid_configured",return_value=True))
        self.paid = self.enter_patch(patch("youmind_client.YouMind", side_effect=AssertionError("paid provider called")))
        self.enter_patch(patch.dict(os.environ, {"WX_PUBLIC_YOUMIND_KEY_FILE":str(self.root / "absent")}))
        self.report([candidate(1)])
        app = FastAPI()
        app.include_router(pc.router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def enter_patch(self, target):
        result = target.start()
        self.addCleanup(target.stop)
        return result

    def report(self, items, status="ok"):
        self.search.return_value = {"candidates":items, "search_status":status, "warnings":[],
             "live_candidate_count":sum(i["found_in_current_search"] for i in items),
             "source_status":{"YouMind":"skipped", "Bing":status, "GitHub":"ok"}}

    def start(self, account=ACCOUNT):
        response = self.client.post(BASE + "/runs", json={"account":account})
        self.assertEqual(202,response.status_code,response.text)
        return response.json()["id"]

    def wait(self, run):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            data = self.client.get(f"{BASE}/runs/{run}").json()
            if data["status"] not in ("queued","running"):
                self.assertTrue(data["finished_at"])
                return data
            time.sleep(.02)
        self.fail("task did not finish")

    def body(self, run, item):
        return self.client.get(f"{BASE}/runs/{run}/articles/{item}")

    def test_name_only_persists_independent_body_and_source(self):
        self.assertEqual(self.client.get(BASE + "/status").json(),
             {"configured":True, "reason":"", "max_articles":8, "can_configure":False, "mode":"builtin", "requires_key":False,
              "monid_configured":True, "max_monid_budget_cents":5, "effective_max_monid_budget_cents":5,
              "daily_monid_limit_cents":20, "daily_monid_used_cents":0.0,
              "monthly_monid_limit_cents":200, "monthly_monid_used_cents":0.0})
        self.assertEqual(self.client.put(BASE + "/settings", json={"api_key":"example"}).status_code,410)
        self.assertEqual(self.client.post(BASE + "/runs",json={"account":" "}).status_code,422)
        self.report([candidate(1),candidate(1)])
        done = self.wait(self.start())
        self.assertEqual((done["mode"],done["status"],done["discovered_count"],done["direct_verified_count"],
                          done["direct_attempted_count"],done["cached_verified_count"]), ("builtin","completed",1,1,1,0))
        self.assertEqual(done["source_status"]["YouMind"],"skipped")
        self.assertTrue(self.search.call_args.kwargs["builtin_only"])
        self.assertEqual(self.search.call_args.kwargs["limit"],8)
        self.paid.assert_not_called()
        item = done["results"][0]
        self.assertEqual((item["body_source"],item["original_body_source"],item["direct_attempted"],item["publisher"],
                          item["author"],item["evidence_url"],item["found_in_current_search"]),
                         ("wechat_public_html","wechat_public_html",True,ACCOUNT,"记者甲",EVIDENCE,True))
        self.assertEqual(self.body(done["id"],item["id"]).json()["content"], TEXT)
        self.assertEqual(self.client.get(BASE + "/runs").json()["items"][0]["id"],done["id"])
        reopened = pc.Collection(self.service.root, "member")
        reopened.restore()
        self.assertEqual(reopened.body(done["id"],item["id"])["content"],TEXT)
        with self.assertRaises(RuntimeError):
            pc.Collection(self.service.root,"another-member").setup()
        self.report([])
        other = self.wait(self.start("另一公众号"))
        self.assertEqual(other["discovered_count"],0)
        self.assertEqual(self.body(other["id"],item["id"]).status_code,404)

    def test_legacy_schema_and_body_survive_independent_refresh(self):
        self.service.setup()
        old = candidate(3)
        aid = legacy_id(old["url"])
        with self.service.db() as db:
            # Model the published schema before the independent reader added these columns.
            for table, columns in {"runs":("mode","source_status","monid_budget_cents"),"results":("direct_attempted","publisher","historical_evidence_refreshed","discovery_provider"),
                                   "articles":("original_body_source","publisher")}.items():
                for column in columns:
                    db.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
            db.execute("INSERT INTO runs(id,account,status,created_at,message) VALUES ('old',?,'completed','2026','旧任务')",(ACCOUNT,))
            db.execute("""INSERT INTO articles(account,id,title,url,author,content,word_count) VALUES(?,?,?,?,?,?,?)""",
                       (ACCOUNT,aid,old["title"],old["url"],ACCOUNT,TEXT,len(TEXT)))
            db.execute("""INSERT INTO results(run_id,id,url,title,status,source,evidence_url,attribution,body_source,author)
                   VALUES ('old',?,?,?,'verified','public_directory',?,'directory_submission','youmind_existing',?)""",
                   (aid,old["url"],old["title"],EVIDENCE,ACCOUNT))
        reopened = pc.Collection(self.service.root,"member")
        with patch.object(pc,"_collection",reopened):
            old_receipt = self.client.get(BASE + "/runs/old").json()
            self.assertEqual((old_receipt["mode"],old_receipt["results"][0]["direct_attempted"]),("youmind",None))
            for key in ("monid_budget_cents","monid_cost_cents","monid_verified_count","monid_pending_count"):
                self.assertIsNone(old_receipt[key])
            self.assertIsNone(old_receipt["results"][0]["monid_cost_cents"])
            self.assertIsNone(old_receipt["results"][0]["monid_status"])
            self.assertEqual(self.body("old",aid).json()["original_body_source"],"youmind_existing")
            self.report([])
            result = self.wait(self.start())
            row = result["results"][0]
            self.assertEqual((result["monid_budget_cents"],result["monid_cost_cents"],row["monid_cost_cents"]),(0,0,0))
            self.assertEqual((result["historical_candidate_count"],result["cached_verified_count"],result["direct_attempted_count"]),(1,1,0))
            self.assertEqual((row["id"],row["body_source"],row["original_body_source"]),(aid,"local_verified","youmind_existing"))
            self.assertEqual(self.body(result["id"],aid).json()["content"],TEXT)
        self.reader.assert_not_called()

    def test_eight_archived_articles_leave_room_for_new_public_link(self):
        older = [candidate(i) for i in range(8)]
        self.report(older)
        old = self.wait(self.start())
        self.assertEqual(old["direct_verified_count"],8)
        self.report([*older,candidate(20)])
        self.reader.reset_mock()
        current = self.wait(self.start())
        self.assertEqual((current["discovered_count"],current["direct_verified_count"],current["cached_verified_count"]),(8,1,7))
        self.assertEqual(self.reader.call_args.args[1]["url"],candidate(20)["url"])
        self.assertEqual(self.body(old["id"],pc.article_id(older[7]["url"])).status_code,200)

    def test_three_cached_and_five_prior_huxiu_links_stop_after_challenge(self):
        self.report([candidate(i) for i in range(3)])
        self.wait(self.start())
        leads = [candidate(i,source="publisher_source",attribution="publisher_source_anchor",
                           evidence_url=HUXIU,found_in_current_search=True,historical_evidence_refreshed=True)
                 for i in range(3,8)]
        with self.service.db() as db:
            for owner in (ACCOUNT,"另一公众号"):
                db.execute("INSERT INTO runs(id,account,status,created_at,message) VALUES (?,?, 'failed','2026','')", (owner,owner))
                for lead in leads:
                    db.execute("""INSERT INTO results(run_id,id,url,title,status,source,evidence_url,attribution)
                                  VALUES (?,?,?,?,'failed','publisher_source',?,'publisher_source_anchor')""",
                               (owner,pc.article_id(lead["url"]),lead["url"],lead["title"],HUXIU))
        self.report(leads)
        self.reader.reset_mock()
        self.reader.side_effect = lambda *args, **kwargs: {"status":"failed", "reason":"微信要求访问验证",
             "attempted":True, "stop_source":True, "content":""}
        done = self.wait(self.start())
        prior = self.search.call_args.kwargs["prior_candidates"]
        self.assertEqual({row["account"] for row in prior},{ACCOUNT})
        self.assertEqual({row["url"] for row in prior if row["evidence_url"]==HUXIU},{row["url"] for row in leads})
        self.reader.assert_called_once()
        self.assertEqual((done["status"],done["cached_verified_count"],done["direct_attempted_count"],done["unread_count"],
                          done["skipped_count"],done["live_selected_count"],done["historical_candidate_count"]),("partial",3,1,5,4,5,3))
        self.assertIn("微信要求访问验证", done["warnings"])
        self.assertEqual([row["status"] for row in done["results"]][:5],["failed","skipped","skipped","skipped","skipped"])
        for i, row in enumerate(done["results"][:5]):
            self.assertEqual(row["direct_attempted"],i==0)
            self.assertTrue(row["historical_evidence_refreshed"])
            self.assertEqual(self.body(done["id"],row["id"]).status_code,404)
        for row in done["results"][5:]:
            self.assertEqual(self.body(done["id"],row["id"]).json()["content"],TEXT)

    def test_discovery_unavailable_reads_only_saved_body(self):
        first = self.wait(self.start())
        self.search.side_effect = OSError("private upstream detail")
        second = self.wait(self.start())
        self.assertEqual((second["search_status"],second["status"],second["cached_verified_count"]),("unavailable","partial",1))
        self.assertEqual(second["results"][0]["id"],first["results"][0]["id"])
        self.assertNotIn("private upstream",str(second))

    def test_running_task_cannot_be_started_twice_and_restart_preserves_receipt(self):
        started, finish = threading.Event(), threading.Event()
        def read(account,item,*,deadline):
            started.set()
            finish.wait(3)
            return verified(account,item,deadline=deadline)
        self.reader.side_effect = read
        run = self.start()
        try:
            self.assertTrue(started.wait(2))
            self.assertEqual(self.client.post(BASE + "/runs",json={"account":ACCOUNT}).status_code,409)
            self.assertEqual(self.body(run,pc.article_id(candidate(1)["url"])).status_code,404)
        finally:
            finish.set()
        self.assertEqual(self.wait(run)["verified_count"],1)
        with self.service.db() as db:
            db.execute("INSERT INTO runs(id,account,mode,status,created_at,message) VALUES ('dead',?,'builtin','running','2026','')",(ACCOUNT,))
            db.execute("""INSERT INTO results(run_id,id,url,title,status,source,evidence_url,attribution)
                          VALUES('dead','x',?,'','reading','public_search',?,'unverified')""",(candidate(2)["url"],EVIDENCE))
        dead = self.client.get(BASE + "/runs/dead").json()
        self.assertEqual((dead["status"],dead["results"][0]["status"],dead["results"][0]["direct_attempted"]),("interrupted","skipped",None))

    def test_real_discovery_and_html_reader_save_then_reopen(self):
        target = "本地测试出版社"
        first, second = candidate(30), candidate(31)
        document = f"""<html><body><h1 id="activity-name">社区活动记录</h1>
            <a id="js_name">{target}</a><span id="js_author_name">记者甲</span>
            <div id="js_content"><p>{TEXT}</p></div></body></html>""".encode()

        class HtmlResponse:
            headers = {"Content-Type":"text/html; charset=utf-8"}
            def __init__(self, status):
                self.status_code = status
            def iter_content(self, chunk_size):
                yield document

        @contextmanager
        def response(url, **kwargs):
            yield HtmlResponse(200 if url == first["url"] else 429)

        with patch.object(pc,"discover_articles",public_discovery.discover_articles), \
             patch.object(pc,"read_wechat_article",public_reader.read_wechat_article), \
             patch.object(public_discovery,"bing_search",return_value={"results":[first,second,candidate(32)]}), \
             patch.object(public_discovery,"public_read",return_value=b'{"items":[]}'), \
             patch.object(public_reader.requests.Session,"get",side_effect=response) as fetch, \
             patch.object(public_discovery.shutil,"which",side_effect=AssertionError("CLI lookup")):
            done = self.wait(self.start(target))
        self.assertEqual((done["status"],done["direct_attempted_count"],done["direct_verified_count"],done["skipped_count"]),
                         ("partial",2,1,1),done)
        self.assertEqual([c.args[0] for c in fetch.call_args_list],[first["url"],second["url"]])
        article = self.body(done["id"],pc.article_id(first["url"])).json()
        self.assertEqual((article["publisher"],article["author"],article["content"]), (target,"记者甲",TEXT))
        self.paid.assert_not_called()

    def run_paid(self, budget=5, account=ACCOUNT, **kwargs):
        response = self.client.post(BASE+"/runs",json={"account":account,"monid_budget_cents":budget,**kwargs})
        self.assertEqual(response.status_code,202,response.text)
        return self.wait(response.json()["id"])

    @staticmethod
    def gate(*args, **kwargs):
        return {"status":"failed","reason":"微信要求访问验证","attempted":True,"stop_source":True}

    @staticmethod
    def monid_success(account, item, *, deadline, before_submit, on_run_id, run_id=None):
        if not run_id:
            assert before_submit()
            run_id = "job-"+pc.article_id(item["url"])
            on_run_id(run_id)
        return dict(verified(account,item,deadline=deadline),monid_status="verified",monid_run_id=run_id,
                    monid_submitted=True,monid_cost_micro_usd=10_000)

    def test_monid_fallback_budget_per_article_and_reopen(self):
        items = [candidate(i) for i in range(7)]
        self.report(items)
        self.reader.side_effect = [verified(ACCOUNT,items[0],deadline=None),self.gate()]
        self.monid.side_effect=self.monid_success
        run=self.run_paid()
        self.assertEqual(self.reader.call_count,2)
        self.assertEqual(self.monid.call_count,5)
        self.assertEqual((run["direct_verified_count"],run["monid_verified_count"],run["monid_cost_cents"],
                          run["monid_pending_count"],run["monid_budget_cents"]),(1,5,5,0,5))
        rows=run["results"]
        self.assertEqual([(x["direct_status"],x["monid_status"],x["monid_cost_cents"]) for x in rows],
            [("verified","not_used",0),("failed","verified",1)]+[("skipped","verified",1)]*4+[("skipped","skipped",0)])
        reopened=pc.Collection(self.service.root,"member")
        reopened.restore()
        for item in rows[1:6]:
            self.assertEqual(reopened.body(run["id"],item["id"])["original_body_source"],"monid_wechat")
            self.assertTrue(item["monid_run_id"])

    def test_precise_rerun_uses_only_requested_unread_ids(self):
        self.report([candidate(6),candidate(7),candidate(8)])
        self.reader.side_effect=self.gate
        prior=self.wait(self.start())
        ids=[row["id"] for row in prior["results"]]
        for extra in ({"account":"其他公众号","parent_run":prior["id"],"article_ids":ids},
                      {"parent_run":prior["id"],"article_ids":["other"]},
                      {"parent_run":prior["id"],"article_ids":[ids[0],ids[0]]},
                      {"parent_run":prior["id"]},{"article_ids":ids},{"monid_budget_cents":6},
                      {"monid_budget_cents":True},{"monid_budget_cents":1.5}):
            self.assertIn(self.client.post(BASE+"/runs",json={"account":ACCOUNT,**extra}).status_code,(404,422))
        self.monid.side_effect=self.monid_success
        self.search.reset_mock()
        new=self.run_paid(2,parent_run=prior["id"],article_ids=ids[1:])
        self.search.assert_not_called()
        self.assertEqual(new["parent_run"],prior["id"])
        self.assertEqual([r["id"] for r in new["results"]],ids[1:])
        self.assertEqual(new["monid_cost_cents"],2)
        self.assertEqual(self.client.post(BASE+"/runs",json={"account":ACCOUNT,"parent_run":prior["id"],
                         "article_ids":ids[1:],"monid_budget_cents":5}).status_code,409)
        self.assertEqual(self.monid.call_count,2)

    def test_no_repeat_submission_after_losing_http_response_or_run_id(self):
        self.reader.side_effect=self.gate
        def lose_response(account,item,*,before_submit,on_run_id,run_id,deadline):
            self.assertTrue(before_submit())
            raise TimeoutError
        self.monid.side_effect=lose_response
        old=self.run_paid(1)
        self.assertEqual((old["monid_pending_count"],old["results"][0]["monid_cost_cents"]),(1,None))
        retry=self.run_paid(1,parent_run=old["id"],article_ids=[old["results"][0]["id"]])
        self.assertEqual(self.monid.call_count,1)
        self.assertEqual((retry["monid_cost_cents"],retry["results"][0]["monid_status"]),(0,"skipped"))

    def test_recover_by_remote_id_only_and_charge_original_run(self):
        self.reader.side_effect=self.gate
        def lose_response(account,item,*,before_submit,on_run_id,run_id,deadline):
            self.assertTrue(before_submit())
            on_run_id("existing-id")
            raise TimeoutError
        self.monid.side_effect=lose_response
        old=self.run_paid(1)
        row=old["results"][0]
        self.assertEqual(row["monid_run_id"],"existing-id")
        def recover(account,item,*,before_submit,on_run_id,run_id,deadline):
            self.assertEqual(run_id,"existing-id")
            return self.monid_success(account,item,run_id=run_id,deadline=deadline,before_submit=None,on_run_id=None)
        self.monid.side_effect=recover
        retry=self.run_paid(1,parent_run=old["id"],article_ids=[row["id"]])
        self.assertEqual((retry["verified_count"],retry["monid_cost_cents"],retry["results"][0]["body_source"]),(1,0,"local_verified"))
        original=self.service.get(old["id"])
        self.assertEqual((original["monid_pending_count"],original["monid_cost_cents"],original["monid_verified_count"]),(0,1,1))

    def test_free_reconciliation_only_polls_owned_ids_and_preserves_finished_time(self):
        self.report([candidate(i) for i in (5,6,7)])
        self.reader.side_effect=self.gate
        def interrupted(account,item,*,before_submit,on_run_id,**kw):
            self.assertTrue(before_submit())
            if item["url"] != candidate(7)["url"]:
                on_run_id("remote-"+pc.article_id(item["url"]))
            raise TimeoutError()
        self.monid.side_effect=interrupted
        old=self.run_paid(3)
        with self.service.db() as db:
            db.execute("UPDATE runs SET finished_at='original-finish' WHERE id=?",(old["id"],))
            db.execute("""UPDATE results SET status='needs_review',monid_status='needs_review',monid_cost_micro_usd=10000
                          WHERE run_id=? AND id=?""",(old["id"],pc.article_id(candidate(6)["url"])))
        def receipt(account,item,*,before_submit,on_run_id,run_id,deadline):
            self.assertFalse(before_submit())
            self.assertEqual(run_id,"remote-"+pc.article_id(item["url"]))
            return self.monid_success(account,item,run_id=run_id,deadline=deadline,before_submit=None,on_run_id=None)
        self.monid.reset_mock(); self.monid.side_effect=receipt
        target=BASE+"/runs/"+old["id"]+"/reconcile"
        with patch.object(self.service,"reserve_monid",side_effect=AssertionError("must not reserve")), \
             patch.object(self.service,"save_remote_id",side_effect=AssertionError("must not create remote jobs")):
            lock=self.service.claim()
            try:
                self.assertEqual(self.client.post(target).status_code,409)
            finally:
                lock.close()
            reply=self.client.post(target,json={"url":"https://mp.weixin.qq.com/s/NotFromThisJob"})
            self.assertEqual(reply.status_code,200,reply.text)
            new=reply.json()
            self.assertEqual(new["finished_at"],"original-finish")
            self.assertEqual((new["monid_cost_cents"],new["monid_verified_count"],new["monid_pending_count"]),(2,2,1))
            self.assertEqual(self.monid.call_count,2)
            self.assertEqual(self.body(new["id"],new["results"][0]["id"]).json()["content"],TEXT)
            self.assertEqual(self.client.post(target).json()["finished_at"],"original-finish")
            self.assertEqual(self.monid.call_count,2)
            self.assertEqual(self.client.post(BASE+"/runs/unknown/reconcile").status_code,404)

    def test_transient_reconciliation_error_preserves_confirmed_fee(self):
        self.reader.side_effect=self.gate
        def rejected(account,item,*,deadline,before_submit,on_run_id,run_id=None):
            self.assertTrue(before_submit())
            on_run_id("confirmed-failure")
            return {"status":"needs_review","reason":"未核实归属","monid_run_id":"confirmed-failure",
                    "monid_status":"needs_review","monid_cost_micro_usd":10000}
        self.monid.side_effect=rejected
        run=self.run_paid(1)
        self.monid.side_effect=lambda *a,**kw:{"status":"failed","reason":"核账暂时超时","monid_status":"pending",
                                             "monid_cost_micro_usd":None, "monid_run_id":"confirmed-failure"}
        row=self.client.post(BASE+"/runs/"+run["id"]+"/reconcile").json()["results"][0]
        self.assertEqual((row["monid_cost_cents"],row["monid_status"],row["reason"]),(1,"needs_review","未核实归属"))

    def test_blocked_article_does_not_trigger_paid_request(self):
        self.reader.side_effect=lambda *_a,**_kw:dict(self.gate(),reason="微信提示原文需要付费",stop_source=False)
        run=self.run_paid(1)
        self.monid.assert_not_called()
        self.assertEqual((run["monid_cost_cents"],run["results"][0]["monid_status"]),(0,"skipped"))

    def test_stable_article_identity_and_sanitized_public_evidence(self):
        long_url = "https://mp.weixin.qq.com/s?__biz=ABCDE&mid=123&idx=1&sn="+"a"*32+"&chksm=ABCD1234"
        for link in (long_url, candidate(22)["url"]):
            self.assertEqual(pc.article_id(pc.canonical_article(link)),legacy_id(link))
        self.assertEqual(pc.public_evidence(EVIDENCE),EVIDENCE)
        for unsafe in (EVIDENCE+"?secret=true","https://github.com.evil/ttttmr/Wechat2RSS/issues/1","http://localhost/"):
            self.assertEqual(pc.public_evidence(unsafe),"")

    def test_title_dedup_skips_paid_monid_across_archive_and_wechat_store(self):
        # 1) Save one verified article via free direct read.
        first = candidate(41, title="兄弟，找个班上吧！不要迷信AI创业，我是后悔离职的")
        self.report([first])
        self.wait(self.start())

        # 2) Also populate WeChat backend crawled store for another article.
        (self.service.root / "message_info.json").write_text(
            '{"叶小钗":{"blogs":[{"id":"wx-1","title":"半年亏掉100万，一人公司的坑比你想象的多！","is_deleted":false}]}}',
            encoding="utf-8",
        )
        (self.service.root / "message_detail_text.json").write_text(
            '{"wx-1":["第一段正文"]}',
            encoding="utf-8",
        )

        # 3) A repost link with '-虎嗅网' suffix and another URL for the crawled title must NOT spend Monid!
        dup_archive = candidate(42, title="兄弟，找个班上吧，不要迷信AI创业，我是后悔离职的-虎嗅网")
        dup_crawled = candidate(43, title="半年亏掉100万，一人公司的坑比你想象的多-虎嗅网")
        fresh = candidate(44, title="全新未收录的深度复盘长文：Agent架构演进")
        self.report([dup_archive, dup_crawled, fresh])
        self.reader.side_effect = self.gate
        self.monid.side_effect = self.monid_success
        run = self.run_paid(5)
        self.assertEqual(self.monid.call_count, 1)
        self.assertEqual(run["monid_cost_cents"], 1)
        by_id = {r["id"]: r for r in run["results"]}
        self.assertEqual(by_id[pc.article_id(dup_archive["url"])]["monid_status"], "skipped")
        self.assertIn("已有同题正文", by_id[pc.article_id(dup_archive["url"])]["monid_reason"])
        self.assertEqual(by_id[pc.article_id(dup_crawled["url"])]["monid_status"], "skipped")
        self.assertIn("已有同题正文", by_id[pc.article_id(dup_crawled["url"])]["monid_reason"])
        self.assertEqual(by_id[pc.article_id(fresh["url"])]["monid_status"], "verified")

    def test_daily_monid_cap_and_source_circuit_breaker(self):
        self.reader.side_effect = self.gate
        def invalid_param(account, item, *, deadline, before_submit, on_run_id, run_id=None):
            assert before_submit()
            rid = "bad-" + pc.article_id(item["url"])
            on_run_id(rid)
            return {"status":"failed", "reason":"供应商提示链接参数可能无效，未返回正文",
                    "monid_status":"failed", "monid_run_id":rid, "monid_submitted":True, "monid_cost_micro_usd":10_000}

        self.monid.side_effect = invalid_param
        # 3 consecutive invalid-parameter failures from HUXIU trigger host circuit breaker on next auto run.
        self.report([candidate(50 + i, source="publisher_source", evidence_url=HUXIU) for i in range(3)])
        r1 = self.run_paid(3)
        self.assertEqual(r1["monid_cost_cents"], 3)

        self.monid.reset_mock()
        self.report([candidate(55, source="publisher_source", evidence_url=HUXIU)])
        r2 = self.run_paid(3)
        self.monid.assert_not_called()
        self.assertIn("近期原链连续失效", r2["results"][0]["monid_reason"])

        # Daily cap enforcement: already spent 3 cents today; setting DAILY_MONID_CENTS=4 allows only 1 more cent.
        with patch.object(pc, "DAILY_MONID_CENTS", 4):
            status = self.client.get(BASE + "/status").json()
            self.assertEqual(status["effective_max_monid_budget_cents"], 1)
            self.monid.side_effect = self.monid_success
            self.report([candidate(61, title="独立新文章甲：测试每日上限一"), candidate(62, title="独立新文章乙：测试每日上限二")])
            r3 = self.run_paid(3)
            self.assertEqual(self.monid.call_count, 1)
            self.assertEqual(r3["monid_cost_cents"], 1)
            skipped = [x for x in r3["results"] if x["monid_status"] == "skipped"]
            self.assertEqual(len(skipped), 1)
            self.assertIn("今日 Monid 累计额度已达上限", skipped[0]["monid_reason"])

    def test_unified_archive_and_free_schedule(self):
        self.report([candidate(71, title="归档检索测试文章一"), candidate(72, title="归档检索测试文章二")])
        self.wait(self.start())
        listing = self.client.get(BASE + "/articles").json()
        self.assertEqual(listing["total"], 2)
        self.assertEqual(listing["accounts"], [{"account": ACCOUNT, "count": 2}])
        filtered = self.client.get(BASE + "/articles", params={"q": "文章二"}).json()
        self.assertEqual(filtered["filtered_count"], 1)
        aid = filtered["items"][0]["id"]
        full = self.client.get(f"{BASE}/articles/{aid}", params={"account": ACCOUNT}).json()
        self.assertEqual(full["content"], TEXT)

        # Schedule validation and execution strictly with 0 Monid budget
        self.assertEqual(self.client.post(BASE + "/schedule", json={"enabled": True, "time": "09:30", "accounts": []}).status_code, 422)
        saved = self.client.post(BASE + "/schedule", json={"enabled": True, "time": "09:30", "accounts": [ACCOUNT]}).json()
        self.assertTrue(saved["enabled"])
        self.assertTrue(self.service.has_active_work())
        self.service.stop_scheduler()
        self.report([candidate(73, title="定时免费巡检新增文章")])
        self.service._run_scheduled_batch()
        self.monid.assert_not_called()
        after = self.client.get(BASE + "/schedule").json()
        self.assertEqual(after["last_status"], "completed")
        self.assertEqual(self.client.get(BASE + "/articles").json()["total"], 3)


if __name__ == "__main__":
    unittest.main()
