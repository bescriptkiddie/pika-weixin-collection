"""Tests for Xiaohongshu collection, PER_CALL <= $0.01 budget guardrails, multi-tenant key isolation, and $0 hot trends."""
from __future__ import annotations

import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import requests

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
for p in (str(HERE), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import monid_reader  # noqa: E402
import public_collection as pc  # noqa: E402
import wechat_media  # noqa: E402
import xhs_media  # noqa: E402


SAMPLE_NOTE_ID = "697c0eee000000000a03c308"
SAMPLE_USER_ID = "61b46d790000000010008153"
SAMPLE_XSEC_URL = f"https://www.xiaohongshu.com/explore/{SAMPLE_NOTE_ID}?xsec_token=example_xhs_share_token_for_test&xsec_source=pc_search"
SAMPLE_HOT_HTML = """<!DOCTYPE html>
<html><body>
<span id="update-time">约 15 分钟前更新</span>
<table><tbody id="hot-list">
  <tr><td>1</td><td><a href="https://www.xiaohongshu.com/search_result?keyword=AI%E5%B7%A5%E4%BD%9C%E6%B5%81">AI工作流提效</a></td><td>918.6万</td></tr>
  <tr><td>2</td><td><a href="https://www.xiaohongshu.com/search_result?keyword=%E4%B8%80%E4%BA%BA%E5%85%AC%E5%8F%B8">一人公司实战</a></td><td>742.1万</td></tr>
  <tr><td>3</td><td><a href="https://www.xiaohongshu.com/search_result?keyword=%E6%98%A5%E6%97%A5%E7%A9%BF%E6%90%AD">春日穿搭灵感</a></td><td>510.0万</td></tr>
</tbody></table>
</body></html>
"""


class XhsMediaAndIsolationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data_dir = Path(self.tmp.name).resolve() / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.service = pc.Collection(self.data_dir, "pika")
        self.service.setup()

        self._orig_store = pc._collection
        pc._collection = self.service
        self.addCleanup(self._restore_store)

        with xhs_media._offer_lock:
            xhs_media._offer_cache.clear()

        app = FastAPI()
        app.include_router(pc.router)
        app.include_router(wechat_media.router)
        app.include_router(xhs_media.router)
        self.client = TestClient(app)

    def _restore_store(self):
        pc._collection = self._orig_store
        with xhs_media._offer_lock:
            xhs_media._offer_cache.clear()

    def test_price_guard_allows_everyinfra_half_cent_and_tikhub_one_cent_but_blocks_per_result_and_over_one_cent(self):
        # 1) Hard-blocked PER_RESULT endpoints never even touch /v1/inspect or reserve_api_call
        with patch.object(xhs_media, "monid_api_key", return_value="unit-key"), \
             patch.object(xhs_media, "monid_http_request") as http_mock:
            for blocked_ep in ("/xiaohongshu/trending", "/xiaohongshu/comments_batch"):
                res = xhs_media.run_monid_xhs(self.service, "xhs_blocked", "everyinfra", blocked_ep, {})
                self.assertFalse(res["ok"])
                self.assertIn("PER_RESULT", res["reason"])
            http_mock.assert_not_called()

        # 2) /v1/inspect returning PER_RESULT, PER_UNIT_MATRIX, or > $0.01 ($0.016 / $0.02) is blocked with 0 reservation
        bad_prices = [
            {"type": "PER_RESULT", "amount": {"value": 0.005556, "currency": "USD"}},
            {"type": "PER_UNIT_MATRIX", "amount": {"value": 0.01, "currency": "USD"}},
            {"type": "PER_CALL", "amount": {"value": 0.016, "currency": "USD"}},
            {"type": "PER_CALL", "amount": {"value": 0.02, "currency": "USD"}},
            {"type": "PER_CALL", "amount": {"value": 0, "currency": "USD"}},
        ]
        for bad_price in bad_prices:
            with self.subTest(price=bad_price), \
                 patch.object(xhs_media, "monid_api_key", return_value="unit-key"), \
                 patch.object(
                     xhs_media,
                     "monid_http_request",
                     return_value=(200, {"provider": "everyinfra", "endpoint": "/xiaohongshu/search", "price": bad_price}),
                 ) as http_mock:
                with xhs_media._offer_lock:
                    xhs_media._offer_cache.clear()
                res = xhs_media.run_monid_xhs(self.service, "xhs_search", "everyinfra", "/xiaohongshu/search", {"keyword": "AI"})
                self.assertFalse(res["ok"])
                self.assertEqual(http_mock.call_count, 1)  # Only /v1/inspect, never /v1/run!

        with self.service.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM api_calls").fetchone()[0], 0)

        # 3) Valid everyinfra $0.005556 PER_CALL reserves, submits input.body, and records 5556 micro-USD
        ei_offer = {
            "provider": "everyinfra",
            "endpoint": "/xiaohongshu/search",
            "price": {"type": "PER_CALL", "amount": {"value": 0.005556, "currency": "USD"}},
            "input": {"body": {"properties": {"query": {"type": "string"}, "date_range": {"type": "string"}}}},
        }
        ei_run_done = {
            "runId": "run_ei_001",
            "status": "COMPLETED",
            "providerResponse": {"httpStatus": 200},
            "cost": {"value": 0.005556, "currency": "USD"},
            "output": {"items": []},
        }
        submitted_payloads: list[dict] = []

        def fake_monid_http(key, path, payload, deadline):
            if path == "/v1/inspect":
                return 200, ei_offer
            if path == "/v1/run":
                submitted_payloads.append(payload)
                return 200, ei_run_done
            raise AssertionError(path)

        with patch.object(xhs_media, "monid_api_key", return_value="unit-key"), \
             patch.object(xhs_media, "monid_http_request", side_effect=fake_monid_http):
            ok_res = xhs_media.run_monid_xhs(
                self.service,
                "xhs_search",
                "everyinfra",
                "/xiaohongshu/search",
                {"keyword": "一人公司", "date_range": "last_7_days"},
            )
        self.assertTrue(ok_res["ok"])
        self.assertEqual(ok_res["cost_micro_usd"], 5556)
        # Schema adapter automatically mapped "keyword" -> "query" inside input.body!
        self.assertEqual(
            submitted_payloads[0]["input"],
            {"body": {"query": "一人公司", "date_range": "last_7_days"}},
        )
        self.assertEqual(self.service.spend_summary()["daily_effective_micro_usd"], 5556)

    def test_budget_exhaustion_hard_blocks_paid_xhs_calls(self):
        ei_offer = {
            "provider": "everyinfra",
            "endpoint": "/xiaohongshu/search",
            "price": {"type": "PER_CALL", "amount": {"value": 0.005556, "currency": "USD"}},
            "input": {"body": {"properties": {"keyword": {"type": "string"}}}},
        }
        with patch.object(pc, "DAILY_MONID_CENTS", 1), \
             patch.object(xhs_media, "monid_api_key", return_value="unit-key"), \
             patch.object(xhs_media, "monid_http_request", return_value=(200, ei_offer)) as http_mock:
            # Pre-fill 6000 micro-USD used out of 10,000 micro-USD (1 cent) daily cap -> remaining 4000 < 5556!
            cid = self.service.reserve_api_call("seed", "everyinfra:/xiaohongshu/note", micro_usd=6000)
            self.assertIsNotNone(cid)
            self.service.update_api_call(cid, status="completed", cost_micro_usd=6000, remote_run_id="seed_1")

            blocked = xhs_media.run_monid_xhs(
                self.service,
                "xhs_search",
                "everyinfra",
                "/xiaohongshu/search",
                {"keyword": "商业教练"},
            )
            self.assertFalse(blocked["ok"])
            self.assertTrue(blocked.get("budget_exhausted"))
            # Only /v1/inspect was called, /v1/run was NEVER called
            self.assertEqual(http_mock.call_count, 1)

    def test_dual_engine_routing_xhslink_to_tikhub_and_xsec_url_to_everyinfra_with_cache_protection(self):
        calls: list[tuple[str, str, dict]] = []

        def fake_run_xhs(service, kind, provider, endpoint, params, *, run_id=None, deadline=None):
            calls.append((provider, endpoint, dict(params)))
            if (provider, endpoint) == ("tikhub", xhs_media.EP_TH_IMAGE_NOTE):
                return {
                    "ok": True,
                    "cost_cents": 1.0,
                    "output": {
                        "data": {
                            "note_id": SAMPLE_NOTE_ID,
                            "type": "normal",
                            "title": "一人公司 AI 提效完整复盘",
                            "desc": "这是通过手机分享短链直接解出的 800 字完整正文。#一人公司[话题]# #AI工作流[话题]#",
                            "images_list": [
                                {"url_size_large": "https://sns-webpic-qc.xhscdn.com/demo1.jpg"},
                                {"url_size_large": "https://sns-webpic-qc.xhscdn.com/demo2.jpg"},
                            ],
                            "user": {"userid": SAMPLE_USER_ID, "nickname": "Alina霖子", "red_id": "alinalinzi"},
                            "liked_count": 328,
                            "collected_count": 215,
                            "comments_count": 42,
                            "shared_count": 19,
                            "time": 1796604558,
                        }
                    },
                }
            if (provider, endpoint) == ("everyinfra", xhs_media.EP_EI_SEARCH):
                return {
                    "ok": True,
                    "cost_cents": 0.5556,
                    "output": {
                        "items": [
                            {
                                "note_id": SAMPLE_NOTE_ID,
                                "url": SAMPLE_XSEC_URL,
                                "title": "一人公司 AI 提效完整复盘",
                                "excerpt": "短短 20 字搜索摘要不应覆盖已有完整正文",
                                "author": {"user_id": SAMPLE_USER_ID, "nickname": "Alina霖子"},
                                "likes": 330,
                                "saves": 220,
                            }
                        ]
                    },
                }
            if (provider, endpoint) == ("everyinfra", xhs_media.EP_EI_NOTE):
                return {
                    "ok": True,
                    "cost_cents": 0.5556,
                    "output": {
                        "note_id": "697c0eee000000000a03c399",
                        "url": "https://www.xiaohongshu.com/explore/697c0eee000000000a03c399?xsec_token=tok99",
                        "title": "带 xsec_token 走半美分引擎",
                        "body": "带 xsec_token 的网页链接优先走 everyinfra 半美分接口获取全文。",
                        "images": ["https://sns-webpic-qc.xhscdn.com/ei1.jpg"],
                        "author": {"user_id": SAMPLE_USER_ID, "nickname": "Alina霖子"},
                        "likes": 99,
                    },
                }
            raise AssertionError(f"unexpected call: {provider} {endpoint}")

        with patch.object(xhs_media, "monid_configured", return_value=True), \
             patch.object(xhs_media, "run_monid_xhs", side_effect=fake_run_xhs):
            # 1) Mobile copy-paste text containing xhslink.com routes directly to tikhub app_v2
            share_copy = "58 【一人公司 AI 提效】 😆 http://xhslink.com/o/8GqargIxrko 复制本条信息，打开【小红书】App查看！"
            detail1 = xhs_media.fetch_xhs_note_detail(self.service, share_text=share_copy)
            self.assertFalse(detail1["cached"])
            self.assertEqual(detail1["provider"], "tikhub")
            self.assertEqual(calls[-1], ("tikhub", xhs_media.EP_TH_IMAGE_NOTE, {"share_text": "http://xhslink.com/o/8GqargIxrko"}))
            self.assertEqual(detail1["note"]["image_count"], 2)
            self.assertIn("一人公司", detail1["note"]["tags"])

            # 2) Second detail call by note_id hits SQLite cache at $0 (no new upstream calls!)
            before_cnt = len(calls)
            detail_cached = xhs_media.fetch_xhs_note_detail(self.service, note_id=SAMPLE_NOTE_ID)
            self.assertTrue(detail_cached["cached"])
            self.assertEqual(detail_cached["cost_cents"], 0.0)
            self.assertEqual(len(calls), before_cnt)

            # 3) Subsequent keyword search returning an excerpt for the same note_id NEVER overwrites full text!
            search_res = xhs_media.search_xhs_by_keyword(self.service, "一人公司", sort="hot", publish_time="week")
            self.assertEqual(search_res["provider"], "everyinfra")
            archived = xhs_media.get_archived_xhs_note(self.service, SAMPLE_NOTE_ID)
            self.assertIsNotNone(archived)
            self.assertTrue(archived["has_full_text"])
            self.assertIn("800 字完整正文", archived["content"])
            self.assertEqual(len(archived["images"]), 2)
            self.assertEqual(archived["like_count"], 330)

            # 4) Full web URL with xsec_token routes to everyinfra /xiaohongshu/note ($0.0056)
            ei_detail = xhs_media.fetch_xhs_note_detail(
                self.service,
                url="https://www.xiaohongshu.com/explore/697c0eee000000000a03c399?xsec_token=tok999999",
            )
            self.assertEqual(ei_detail["provider"], "everyinfra")
            self.assertEqual(calls[-1][0:2], ("everyinfra", xhs_media.EP_EI_NOTE))

    def test_external_non_admin_tenant_never_touches_admin_monid_key_and_gets_clear_refusal(self):
        with tempfile.TemporaryDirectory() as secret_dir, tempfile.TemporaryDirectory() as member_home:
            admin_key_file = Path(secret_dir) / "admin-monid-key"
            admin_key_file.write_text("sk_live_admin_secret_never_touch\n", encoding="ascii")

            member_service = pc.Collection(Path(member_home) / "data", "coach_external_01")
            member_service.setup()

            with (
                patch.object(monid_reader, "ADMIN_MONID_KEY_PATH", admin_key_file),
                patch.dict(
                    os.environ,
                    {
                        "WXCOLLECT_ACCOUNT": "coach_external_01",
                        "WXCOLLECT_MONID_KEY_FILE": str(admin_key_file),
                        "HOME": member_home,
                    },
                ),
                patch.object(monid_reader, "_request") as monid_net,
            ):
                # Admin key exists and is readable on disk, yet non-admin tenant gets ""!
                self.assertFalse(monid_reader.is_admin_workspace())
                self.assertEqual(monid_reader._key(), "")
                self.assertFalse(monid_reader.monid_configured())
                self.assertFalse(monid_reader.system_monid_managed())

                # Paid Xiaohongshu & WeChat Channels calls all fail closed with friendly message and 0 network calls
                for fn in (
                    lambda: xhs_media.collect_xhs_creator(member_service, "Alina霖子"),
                    lambda: xhs_media.search_xhs_by_keyword(member_service, "AI工作流"),
                    lambda: xhs_media.discover_xhs_hot_notes(member_service, keywords="销售,获客"),
                    lambda: xhs_media.fetch_xhs_note_detail(member_service, note_id=SAMPLE_NOTE_ID),
                    lambda: wechat_media.collect_channels_creator(member_service, "Alina霖子"),
                    lambda: wechat_media.search_channels_by_keyword(member_service, "AI工作流"),
                    lambda: wechat_media.fetch_single_channels_video(member_service, object_id="14941409150223519928"),
                ):
                    with self.assertRaises(xhs_media.HTTPException) as ctx:
                        fn()
                    self.assertEqual(ctx.exception.status_code, 503)
                    self.assertIn("不会消耗站点公共额度", str(ctx.exception.detail))

                monid_net.assert_not_called()

                # Free local lookup still works cleanly for the external tenant ($0)
                local_list = xhs_media.list_archived_xhs_notes(member_service)
                self.assertEqual(local_list["total"], 0)

    def test_free_public_hot_trends_parsing_cache_and_graceful_degradation(self):
        fake_resp = Mock()
        fake_resp.status_code = 200
        fake_resp.headers = {"Content-Type": "text/html; charset=utf-8"}
        fake_resp.iter_content.return_value = [SAMPLE_HOT_HTML.encode("utf-8")]
        fake_resp.raise_for_status.return_value = None
        sess = Mock()
        sess.get.return_value = fake_resp

        pub_dns = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))]
        with patch("src.content_loop.url_safety.socket.getaddrinfo", return_value=pub_dns):
            # 1) Fresh parse + keyword filter preserves original rank (#2 stays rank=2, not renumbered to 1!)
            hot = xhs_media.fetch_xhs_hot_trends(self.service, limit=20, keyword="一人公司", session=sess)
            self.assertTrue(hot["ok"])
            self.assertFalse(hot["cached"])
            self.assertEqual(hot["cost_cents"], 0.0)
            self.assertEqual(len(hot["items"]), 1)
            self.assertEqual(hot["items"][0]["rank"], 2)
            self.assertEqual(hot["items"][0]["topic"], "一人公司实战")
            self.assertEqual(sess.get.call_count, 1)

            # 2) Subsequent call within 10-minute TTL returns cached snapshot with 0 network requests
            hot_cached = xhs_media.fetch_xhs_hot_trends(self.service, limit=20, session=sess)
            self.assertTrue(hot_cached["cached"])
            self.assertEqual(hot_cached["count"], 3)
            self.assertEqual(sess.get.call_count, 1)

            # 3) If forced refresh hits timeout or anti-bot/changed HTML, degrades gracefully to stale cache without crashing
            sess.get.side_effect = requests.Timeout("upstream timeout")
            degraded = xhs_media.fetch_xhs_hot_trends(self.service, limit=20, force_refresh=True, session=sess)
            self.assertTrue(degraded["ok"])
            self.assertTrue(degraded["stale_cache"])
            self.assertEqual(degraded["status"], "degraded_stale_cache")
            self.assertEqual(degraded["count"], 3)

    def test_public_hot_ranking_html_adversarial_contract(self):
        def mk_row(rank=1, topic="用万能旅行拍照姿势美美出片", heat="918.6万", host="https://www.xiaohongshu.com"):
            return (
                f'<tr><td><span class="b b-1">{rank}</span></td>'
                f'<td><a href="{host}/search_result?keyword=test&amp;type=51">{topic}</a></td>'
                f'<td><span class="b">{heat}</span></td></tr>'
            )

        def mk_page(rows_html):
            return (
                '<!doctype html><html><body>'
                '<div id="update-time" class="hot-update">更新于：50 分钟前</div>'
                f'<table><tbody id="hot-list">{rows_html}</tbody></table></body></html>'
            )

        # Duplicate ranks drop all conflicting rows rather than guessing
        items, updated, issues = xhs_media.parse_public_hot_ranking_html(
            mk_page(mk_row(1, "话题A") + mk_row(1, "话题B") + mk_row(2, "话题C")),
            limit=20,
        )
        self.assertEqual(updated, "更新于：50 分钟前")
        self.assertEqual([item["rank"] for item in items], [2])
        self.assertTrue(any("重复序号" in msg for msg in issues))

        # Empty, login wall, truncated tbody, or duplicate tbody fail closed
        for bad_html in (
            "",
            "<h1>请登录后继续访问</h1>",
            mk_page(mk_row()).replace('id="hot-list"', 'id="changed"'),
            mk_page(mk_row()).replace("</tbody>", ""),
            mk_page(mk_row()) + mk_page(mk_row()),
        ):
            parsed_items, _, parsed_issues = xhs_media.parse_public_hot_ranking_html(bad_html, limit=10)
            self.assertEqual(parsed_items, [])
            self.assertTrue(parsed_issues)

        # Non-Xiaohongshu or javascript: URLs inside rows are rejected
        for bad_row in (
            mk_row(0),
            mk_row(1, ""),
            mk_row(1, heat=""),
            mk_row(1, host="javascript:alert(1)//"),
            mk_row(1, host="https://evil.example.com"),
        ):
            parsed_items, _, _ = xhs_media.parse_public_hot_ranking_html(mk_page(bad_row), limit=10)
            self.assertEqual(parsed_items, [])

    def test_real_everyinfra_flat_fields_and_single_results_dict_contract(self):
        # Exact live schema observed from everyinfra /xiaohongshu/note and /xiaohongshu/user_posts
        note_output = {
            "results": {
                "id": "6a50d1b6000000001503daba",
                "url": "https://www.xiaohongshu.com/explore/6a50d1b6000000001503daba?xsec_token=YBAy4Rve%3D",
                "title": "6月除了跨境，我还靠这些小副业赚了点",
                "text": "完整正文段落内容。",
                "like_count": 267,
                "collect_count": 239,
                "comment_count": 31,
                "share_count": 42,
                "posted_at": "2026-07-10T11:04:22+00:00",
                "ip_location": None,
                "author_name": "努力流动的江江",
                "author_id": "5fe0caf2000000000101f589",
                "author_red_id": "1085352645",
                "is_video": False,
                "avatar_url": "https://sns-avatar-qc.xhscdn.com/avatar/demo.jpg",
                "images": ["https://sns-webpic-qc.xhscdn.com/1.jpg", "https://sns-webpic-qc.xhscdn.com/2.jpg"],
                "tags": ["自由职业", "副业"],
            }
        }
        extracted = xhs_media._extract_note_items(note_output)
        self.assertEqual(len(extracted), 1)
        norm = xhs_media._normalize_xhs_note(
            extracted[0],
            provider="everyinfra",
            source_mode="note_detail",
            is_full_detail=True,
        )
        self.assertIsNotNone(norm)
        self.assertEqual(norm["nickname"], "努力流动的江江")
        self.assertEqual(norm["user_id"], "5fe0caf2000000000101f589")
        self.assertEqual(norm["red_id"], "1085352645")
        self.assertEqual(norm["like_count"], 267)
        self.assertEqual(norm["collect_count"], 239)
        self.assertEqual(norm["comment_count"], 31)
        self.assertEqual(norm["share_count"], 42)
        self.assertEqual(norm["publish_time"], "2026-07-10 19:04:22")
        self.assertEqual(norm["ip_location"], "")
        self.assertEqual(len(norm["images"]), 2)
        self.assertEqual(norm["has_full_text"], 1)

    def test_pgy_hot_square_discovery_low_follower_filter_and_search_failover(self):
        # Exact live response shape from tikhub:/api/v1/xiaohongshu/pgy/get_content_square
        recent_pub = xhs_media.datetime.now(xhs_media.CN_TZ).strftime("%Y-%m-%d %H:%M:%S")
        pgy_output = {
            "data": {
                "pageInfoDto": {"pageNum": 1, "pageSize": 20, "total": 100, "totalPage": 0},
                "noteList": [
                    {
                        "noteInfo": {
                            "noteId": "6b0e723a000000002c018d9a",
                            "title": "卖护肤，模仿她就够了",
                            "noteType": 1,
                            "noteLink": "https://www.xiaohongshu.com/explore/6b0e723a000000002c018d9a?xsec_token=QBt4ZEEbNA&xsec_source=pc_pgy",
                            "notePublishTime": recent_pub,
                            "likeNum": 1280,
                            "favNum": 1640,
                            "cmtNum": 42,
                            "readNum": 35800,
                            "videoDuration": 0,
                            "noteImages": [{"imageUrl": "https://ci.xiaohongshu.com/pgy1.jpg"}],
                        },
                        "userInfo": {
                            "userId": "634f6d1b000000001802f9f3",
                            "nickName": "苏格私域变现",
                            "avatar": "https://sns-avatar-qc.xhscdn.com/avatar/a1.jpg",
                            "fansNum": 1112,
                        },
                    },
                    {
                        "noteInfo": {
                            "noteId": "6b110dd5000000001203d290",
                            "title": "头部大号常规日常帖",
                            "noteType": 2,
                            "noteLink": "https://www.xiaohongshu.com/explore/6b110dd5000000001203d290?xsec_token=QBcrAIeI&xsec_source=pc_pgy",
                            "notePublishTime": "2024-05-10 10:00:00",
                            "likeNum": 180,
                            "favNum": 90,
                            "cmtNum": 5,
                            "readNum": 2500,
                            "videoDuration": 46,
                            "videoUrl": "http://v.xiaohongshu.com/stream/demo.mp4",
                            "noteImages": [{"imageUrl": "https://ci.xiaohongshu.com/pgy2.jpg"}],
                        },
                        "userInfo": {
                            "userId": "5d652e9a000000000100590c",
                            "nickName": "大号博主",
                            "fansNum": 500000,
                        },
                    },
                ],
            }
        }

        calls: list[tuple[str, str, dict]] = []

        def fake_run(service, kind, provider, endpoint, params, *, run_id=None, deadline=None):
            calls.append((provider, endpoint, dict(params)))
            if (provider, endpoint) == ("everyinfra", xhs_media.EP_EI_SEARCH):
                return {"ok": False, "reason": "provider outage 503"}
            if (provider, endpoint) == ("tikhub", xhs_media.EP_TH_PGY_SQUARE):
                return {"ok": True, "cost_cents": 2.0, "output": pgy_output}
            raise AssertionError(f"unexpected call: {provider} {endpoint}")

        with patch.object(xhs_media, "monid_configured", return_value=True), \
             patch.object(xhs_media, "run_monid_xhs", side_effect=fake_run):
            # 1) discover_xhs_hot_notes batch-normalizes comma keywords, filters low-follower + <=7d + >=1000 likes
            hot_res = xhs_media.discover_xhs_hot_notes(
                self.service,
                keywords="销售， 销冠、获客",
                board="lead_generation",
                window_days=7,
                sort="likes",
                note_type="normal",
                max_publish_days=7,
                min_likes=1000,
                low_follower_viral_only=True,
            )
            self.assertTrue(hot_res["ok"])
            self.assertEqual(hot_res["keywords"], "销售,销冠,获客")
            self.assertEqual(calls[-1][2]["biz_type"], 5)
            self.assertEqual(calls[-1][2]["note_type"], 1)
            self.assertEqual(hot_res["stats"]["raw_fetched_count"], 2)
            self.assertEqual(hot_res["fetched_count"], 1)
            top = hot_res["items"][0]
            self.assertEqual(top["note_id"], "6b0e723a000000002c018d9a")
            self.assertEqual(top["read_count"], 35800)
            self.assertEqual(top["author_followers"], 1112)
            self.assertGreater(top["like_to_follower_ratio"], 1.0)
            self.assertIn("xsec_token=QBt4ZEEbNA", top["url"])

            # 2) search_xhs_by_keyword sends fixed "most_liked" enum to EveryInfra, and on 503 automatically fails over to PGY!
            s_res = xhs_media.search_xhs_by_keyword(
                self.service,
                "销售话术",
                sort="hot",
                publish_time="week",
                max_publish_days=7,
                min_likes=1000,
            )
            self.assertEqual(calls[-2], ("everyinfra", xhs_media.EP_EI_SEARCH, {"keyword": "销售话术", "date_range": "last_7_days", "sort": "most_liked"}))
            self.assertEqual(s_res["source_mode"], "pgy_hot_search_fallback")
            self.assertEqual(s_res["fetched_count"], 1)
            self.assertEqual(s_res["items"][0]["like_count"], 1280)

        # 3) Local $0 list_archived_xhs_notes supports sort="most_read", min_likes, and max_publish_days
        local_viral = xhs_media.list_archived_xhs_notes(
            self.service,
            sort="most_read",
            min_likes=1000,
            max_publish_days=7,
        )
        self.assertEqual(local_viral["total"], 1)
        self.assertEqual(local_viral["items"][0]["read_count"], 35800)

        # 4) Timed-out unknown api_calls with remote_run_id auto-reconcile $0 failed upstream runs so phantom spend is released
        with patch.object(pc, "DAILY_MONID_CENTS", 1), \
             patch.object(pc, "monid_api_key", return_value="unit-key"), \
             patch.object(
                 pc,
                 "monid_poll_status",
                 return_value=(
                     200,
                     {
                         "status": "COMPLETED",
                         "providerResponse": {"httpStatus": 502},
                         "cost": {"value": 0, "currency": "USD"},
                     },
                 ),
             ):
            stale_id = self.service.reserve_api_call("xhs_search_notes", "tikhub:search", micro_usd=10_000)
            self.assertIsNotNone(stale_id)
            self.service.update_api_call(stale_id, status="unknown", remote_run_id="01M9F8G3JGF4EJE0E618TDQ4X2")
            # Next reservation auto-reconciles the $0 failed run and succeeds within the 1-cent cap!
            next_id = self.service.reserve_api_call("xhs_search_notes", "everyinfra:search", micro_usd=5556)
            self.assertIsNotNone(next_id)


if __name__ == "__main__":
    unittest.main()
