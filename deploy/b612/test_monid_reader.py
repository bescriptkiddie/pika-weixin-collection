import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import monid_reader as reader


URL = "https://mp.weixin.qq.com/s/abcdef123456"
OTHER = "https://mp.weixin.qq.com/s/zyxwvut65432"
ITEM = {"url": URL, "title": "转载方用了不同的标题"}
ACCOUNT = "测试出版社"
TEXT = "在图书馆举行了阅读会。 参加者交流了各自最喜欢的书。"
RID = "monid_test_1"
OFFER = {"provider": "tikhub", "endpoint": reader.ENDPOINT,
         "price": {"type": "PER_CALL", "amount": {"value": 0.01, "currency": "USD"}}}


def completed():
    return {"runId": RID, "status": "COMPLETED", "provider": "tikhub", "endpoint": reader.ENDPOINT,
            "input": {"body": {"url": URL}}, "providerResponse": {"httpStatus": 200},
            "cost": {"value": 0.01, "currency": "USD"}, "billedUnits": 1,
            "output": {"url": URL, "content": {"title": "本周读书会", "nick_name": ACCOUNT, "author": "摄影记者",
                                                 "content_text": TEXT, "_content_type": "article"}}}


class MonidReaderTests(unittest.TestCase):
    def setUp(self):
        self.key = self.enterContext(patch.object(reader, "_key", return_value="unit-test-key"))
        self.net = self.enterContext(patch.object(reader, "_request"))
        self.enterContext(patch.object(reader.time, "sleep"))
        self.reserve = Mock(return_value=True)
        self.save_id = Mock()

    def call(self, *, item=ITEM, run_id=None):
        return reader.read_monid_article(ACCOUNT, item, deadline=time.monotonic()+20,
                                         before_submit=self.reserve, on_run_id=self.save_id, run_id=run_id)

    def test_async_reservation_before_submit_and_only_get_afterwards(self):
        events = []
        self.reserve.side_effect = lambda: events.append("reserve") or True
        self.save_id.side_effect = lambda rid: events.append("save:" + rid)
        responses = [(200, OFFER), (202, {"runId": RID, "status": "RUNNING"}), (200, completed())]
        def http(key, path, payload, deadline):
            events.append(path)
            if path == "/v1/run":
                self.assertEqual(payload["input"], {"body": {"url": URL, "raw": False}})
            return responses.pop(0)
        self.net.side_effect = http
        out = self.call()
        self.assertEqual(events, ["/v1/inspect", "reserve", "/v1/run", "save:"+RID, "/v1/runs/"+RID])
        self.assertEqual((out["status"], out["publisher"], out["author"]), ("verified", ACCOUNT, "摄影记者"))
        self.assertEqual((out["body_source"], out["title"]), ("monid_wechat", "本周读书会"))
        self.assertEqual(out["content"], TEXT.replace("。 ", "。\n\n"))
        self.assertEqual(out["monid_cost_micro_usd"], 10000)

    def test_no_post_if_price_unconfirmed_or_budget_not_reserved(self):
        for price in ({}, {"type": "PER_CALL", "amount": {"value": 0.02, "currency": "USD"}},
                      {"type": "PER_RESULT", "amount": {"value": 0.01, "currency": "USD"}}):
            with self.subTest(price=price):
                self.net.return_value = (200, {**OFFER, "price": price})
                out = self.call()
                self.assertEqual((out["monid_status"], out["monid_cost_micro_usd"]), ("not_submitted", 0))
                self.reserve.assert_not_called()
        self.net.return_value = (200, OFFER)
        self.reserve.return_value = False
        self.assertFalse(self.call()["monid_submitted"])
        self.save_id.assert_not_called()
        self.assertTrue(all(c.args[1]=="/v1/inspect" for c in self.net.call_args_list))

    def test_ambiguous_submission_never_retried_or_treated_free(self):
        self.net.side_effect = [(200, OFFER), TimeoutError()]
        out = self.call()
        self.assertTrue(out["monid_submitted"])
        self.assertEqual((out["monid_status"], out["monid_cost_micro_usd"]), ("pending", None))
        self.assertEqual(self.net.call_count, 2)
        self.save_id.assert_not_called()

    def test_resume_uses_recorded_id_without_repeat_purchase(self):
        self.net.return_value = (200, completed())
        out = self.call(run_id=RID)
        self.assertEqual(out["monid_status"], "verified")
        self.assertEqual(self.net.call_args.args[1:3], ("/v1/runs/"+RID, None))
        self.reserve.assert_not_called()
        self.save_id.assert_not_called()

    def test_temporary_status_errors_retry_only_get_after_submission(self):
        self.net.side_effect = [(200, OFFER), (202, {"runId": RID, "status": "RUNNING"}),
                                ConnectionResetError(), (503, {}), (200, completed())]
        out = self.call()
        paths = [c.args[1] for c in self.net.call_args_list]
        self.assertEqual(paths, ["/v1/inspect", "/v1/run", *(["/v1/runs/"+RID]*3)])
        self.assertEqual(out["status"], "verified")
        self.assertEqual(out["monid_cost_micro_usd"], 10000)

    def test_status_retries_exhausted_keep_id_and_cost_unknown(self):
        self.net.side_effect = TimeoutError()
        out = self.call(run_id=RID)
        self.assertEqual((out["monid_status"], out["monid_run_id"], out["monid_cost_micro_usd"]),
                         ("pending", RID, None))
        self.assertEqual(self.net.call_count, 3)
        self.assertTrue(all(c.args[1]=="/v1/runs/"+RID for c in self.net.call_args_list))

    def test_business_failure_or_empty_output_is_not_an_article_link_conflict(self):
        message = "请求参数可能有误（如无效的文章 URL / finder username / 视频 object_id），请检查参数后重试。"
        for output, reason in (({"message": message, "debug_id": "private", "debug_info": "secret"},
                                "供应商提示链接参数可能无效，未返回正文"),
                               ({}, "Monid 上游返回空结果，未取得正文"),
                               ({"message": "other provider error"}, "Monid 上游未返回原链和正文"),
                               ({"url": URL}, "Monid 上游未返回正文")):
            with self.subTest(reason=reason):
                self.net.return_value = (200, {**completed(), "output": output})
                out = self.call(run_id=RID)
                self.assertEqual((out["status"], out["monid_status"], out["reason"], out["monid_cost_micro_usd"]),
                                 ("failed", "failed", reason, 10000))
        record = completed()
        del record["output"]["url"]
        self.net.return_value = (200, record)
        out = self.call(run_id=RID)
        self.assertEqual((out["status"], out["reason"]), ("needs_review", "Monid 未返回可核验的微信原链"))

    def test_wrong_publisher_article_irrelevant_excerpt_or_gate_costs_logged(self):
        for changed in ({"nick_name": "另一个账号", "author": ACCOUNT},
                        {"_content_type": "video"}, {"content_text": "加载中"},
                        {"content_text": "本文开头。付费阅读全文"}, {"content_text": "滑动验证。"},
                        {"content_text": "该文章已被发布者删除。"}, {"title": "【转载】本周读书会"},
                        {"content_text": "【AI 摘要】周末举行了活动。"}):
            with self.subTest(changed=changed):
                r = completed()
                r["output"]["content"].update(changed)
                self.net.return_value = (200, r)
                out = self.call(run_id=RID)
                self.assertEqual((out["status"], out["monid_cost_micro_usd"], out["content"]), ("needs_review", 10000, ""))
        r = completed()
        r["output"]["url"] = OTHER
        self.net.return_value = (200, r)
        self.assertEqual(self.call(run_id=RID)["status"], "needs_review")

    def test_failed_run_keeps_actual_cost_and_zero_distinct_from_unknown(self):
        r = completed()
        r.update(status="FAILED", providerResponse={"httpStatus": 403})
        for amount, expected in (({"value": 0, "currency": "USD"}, 0),
                                 ({"value": 0.01, "currency": "USD"}, 10000), (None, None)):
            with self.subTest(amount=amount):
                self.net.return_value = (200, {**r, "cost": amount})
                out = self.call(run_id=RID)
                self.assertEqual((out["monid_status"], out["monid_cost_micro_usd"]), ("failed", expected))
                self.assertFalse(out["content"])

    def test_invalid_link_or_missing_key_never_billed(self):
        self.assertFalse(self.call(item={"url": "https://example.com/article"})["monid_submitted"])
        self.key.return_value = ""
        self.assertFalse(self.call()["monid_submitted"])
        self.net.assert_not_called()


class TransportTests(unittest.TestCase):
    def test_credentials_path_and_no_redirect(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder)/"key"
            with patch.dict(os.environ, WXCOLLECT_MONID_KEY_FILE=str(p)):
                self.assertFalse(reader.monid_configured())
                p.write_text("bad key\n")
                self.assertFalse(reader.monid_configured())
                p.write_text("test-token\n")
                self.assertTrue(reader.monid_configured())
        with patch.object(reader, "HTTPSConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 302
            response.read.return_value = b""
            self.assertEqual(reader._request("unit-test", "/v1/run", {}, time.monotonic()+10), (302, {}))
            conn.assert_called_once()
            self.assertEqual(conn.call_args.args, ("api.monid.ai",))
            conn.return_value.request.assert_called_once()
