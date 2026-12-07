"""Tests for WeChat MP account discovery, WeChat Channels collection, HTTP link upgrade, and crawl prioritization."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
for p in (str(HERE), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import api as backend_api  # noqa: E402
import public_collection as pc  # noqa: E402
from public_collection import public_evidence  # noqa: E402
from public_discovery import canonical_article  # noqa: E402
import wechat_media  # noqa: E402


FAKE_ACCOUNT_SEARCH_OUTPUT = {
    "keyword": "Alina霖子",
    "items": [
        {
            "accTypeName": "公众号",
            "acctDesc": "450篇原创内容",
            "title": '<em class="highlight">Alina霖子</em>',
            "jumpInfo": {
                "aliasName": "Alinalinzi",
                "nickName": "Alina霖子",
                "userName": "gh_d0367c75848c",
                "signature": "个人品牌商业教练",
                "headHDImgUrl": "https://wx.qlogo.cn/mmhead/demo/0",
            },
        },
        {
            "accTypeName": "视频号",
            "authInfo": "教育自媒体",
            "desc": "@自由人生教练 创始人｜商业教练",
            "title": '<em class="highlight">Alina霖子</em>',
            "jumpInfo": {
                "userName": "v2_060000231003b20faec8c6e48d1ac1dc@finder",
            },
            "thumbUrl": "https://wx.qlogo.cn/finderhead/demo/132",
        },
    ],
}

FAKE_MP_ARTICLES_OUTPUT = {
    "biz_username": "gh_d0367c75848c",
    "articles": [
        {
            "app_msg_id": 2654480700,
            "idx": 1,
            "title": "别教客户用AI，直接把事给他干了",
            "digest": "客户不会用 AI，就不要教他怎么用",
            "url": "http://mp.weixin.qq.com/s?__biz=MjM5MDAzNjQ0Nw==&mid=2654480700&idx=1&sn=48066473cbbc8b2e4595a2daaba71fc9&chksm=bc979631928b53bc1ba6bc0f83c9b518d0a54bdbf7ade8feb2918db07deb8a401a885bb43a31&scene=126#rd",
            "is_paid": 0,
            "create_time": 1796604558,
        },
        {
            "app_msg_id": 2654480684,
            "idx": 1,
            "title": "我给一人公司招了10个AI员工",
            "digest": "每个AI员工就是一份写好的工作说明书",
            "url": "http://mp.weixin.qq.com/s?__biz=MjM5MDAzNjQ0Nw==&mid=2654480684&idx=1&sn=77bf52551e3d4abb47a40e134d167b40&chksm=bc1472b2296ec4f40ea265bafe9648ebb868d7b4f5e70c0c1a796880305c210856720cc94b1d#rd",
            "is_paid": 0,
            "create_time": 1796500000,
        },
    ],
}

FAKE_USER_VIDEOS_OUTPUT = {
    "username": "v2_060000231003b20faec8c6e48d1ac1dc@finder",
    "nickname": "Alina霖子",
    "count": 1,
    "videos": [
        {
            "id": "14941409150223519928",
            "object_nonce_id": "6853173649442632952_0_3_2",
            "username": "v2_060000231003b20faec8c6e48d1ac1dc@finder",
            "nickname": "Alina霖子",
            "title": "【AI霖子】你的专属一人公司创业教练上线啦！",
            "description": "【AI霖子】你的专属一人公司创业教练上线啦！#一人公司",
            "create_time": 1781154769,
            "like_count": 8,
            "fav_count": 17,
            "forward_count": 62,
            "comment_count": 3,
            "cover_img_url": "https://mmsns.qpic.cn/demo/0",
            "media": {
                "full_url": "https://wxapp.tc.qq.com/stodownload?demo=1",
                "decode_key": "123456789",
                "video_play_len": 191,
            },
        }
    ],
}


class WechatMediaTests(unittest.TestCase):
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

        app = FastAPI()
        app.include_router(pc.router)
        app.include_router(wechat_media.router)
        self.client = TestClient(app)

    def _restore_store(self):
        pc._collection = self._orig_store

    def test_http_mp_url_upgrades_while_non_wechat_http_stays_rejected(self):
        raw_http = "http://mp.weixin.qq.com/s?__biz=MjM5MDAzNjQ0Nw==&mid=2654480700&idx=1&sn=48066473cbbc8b2e4595a2daaba71fc9&scene=126#rd"
        upgraded = wechat_media.normalize_mp_article_url(raw_http)
        self.assertTrue(upgraded.startswith("https://mp.weixin.qq.com/s?"))
        self.assertNotIn("#rd", upgraded)
        self.assertNotIn("scene=", upgraded)
        self.assertEqual(canonical_article(raw_http), "")
        self.assertEqual(public_evidence("http://localhost/"), "")

    def test_mp_discovery_caches_both_mp_and_channels_profiles_and_fetches_bodies(self):
        calls: list[tuple[str, dict]] = []

        def fake_tikhub(service, kind, endpoint, body, *, run_id=None, deadline=None):
            calls.append((endpoint, body))
            cid = service.reserve_api_call(kind, endpoint, run_id=run_id, cents=1)
            assert cid is not None, "budget exhausted unexpectedly"
            service.update_api_call(cid, status="completed", cost_micro_usd=10_000, remote_run_id="r-" + kind)
            if endpoint == wechat_media.EP_SEARCH:
                return {"ok": True, "output": FAKE_ACCOUNT_SEARCH_OUTPUT, "cost_cents": 1.0}
            if endpoint == wechat_media.EP_MP_ARTICLES:
                return {"ok": True, "output": FAKE_MP_ARTICLES_OUTPUT, "cost_cents": 1.0}
            if endpoint == wechat_media.EP_CHANNELS_USER_VIDEOS:
                return {"ok": True, "output": FAKE_USER_VIDEOS_OUTPUT, "cost_cents": 1.0}
            raise AssertionError(f"unexpected endpoint {endpoint}")

        def fake_monid_article(account, item, *, deadline, before_submit, on_run_id, run_id=None):
            if not before_submit():
                return {"status": "skipped", "reason": "预算用尽", "monid_status": "not_submitted", "monid_cost_micro_usd": 0}
            on_run_id("art-run-1")
            return {
                "status": "verified",
                "title": item["title"],
                "url": item["url"],
                "publisher": "Alina霖子",
                "author": "Alina霖子",
                "word_count": 680,
                "content": "客户不会用 AI，就不要教他怎么用，直接把做好的系统交给他。" * 20,
                "reason": "已核验",
                "monid_status": "verified",
                "monid_run_id": "art-run-1",
                "monid_cost_micro_usd": 10_000,
            }

        empty_free = {"candidates": [], "search_status": "partial", "warnings": [], "live_candidate_count": 0, "source_status": {"Bing": "ok"}}
        blocked_direct = {"status": "failed", "reason": "微信要求安全验证或登录，已停止访问该来源", "attempted": True, "stop_source": True}

        with (
            patch.object(pc, "discover_articles", return_value=empty_free),
            patch.object(pc, "read_wechat_article", return_value=blocked_direct),
            patch.object(pc, "read_monid_article", side_effect=fake_monid_article),
            patch.object(pc, "monid_configured", return_value=True),
            patch.object(wechat_media, "monid_configured", return_value=True),
            patch.object(wechat_media, "run_tikhub", side_effect=fake_tikhub),
        ):
            r = self.client.post("/api/public-collection/runs", json={"account": "Alina霖子", "monid_budget_cents": 4})
            self.assertEqual(r.status_code, 202, r.text)
            run_id = r.json()["id"]
            for _ in range(80):
                detail = self.client.get(f"/api/public-collection/runs/{run_id}").json()
                if detail["status"] not in ("queued", "running"):
                    break
                time.sleep(0.03)
            self.assertEqual(detail["discovered_count"], 2)
            # 4 cents budget = 1c account search + 1c article timeline + 2c for 2 article bodies!
            self.assertEqual(detail["verified_count"], 2)
            self.assertEqual(detail["monid_cost_cents"], 4.0)

            # Now collect Alina霖子's WeChat Channels! Because v2_...@finder was already cached by MP search,
            # collect-creator skips EP_SEARCH and calls EP_CHANNELS_USER_VIDEOS directly (1 cent)!
            calls.clear()
            ch_resp = self.client.post("/api/channels/collect-creator", json={"creator": "Alina霖子"})
            self.assertEqual(ch_resp.status_code, 200, ch_resp.text)
            ch_data = ch_resp.json()
            self.assertEqual(ch_data["fetched_count"], 1)
            self.assertEqual([ep for ep, _ in calls], [wechat_media.EP_CHANNELS_USER_VIDEOS])

            # Local archive search & detail hit cache at 0 cost
            vids = self.client.get("/api/channels/videos", params={"q": "创业教练"}).json()
            self.assertEqual(vids["filtered_count"], 1)
            self.assertEqual(vids["items"][0]["duration_text"], "03:11")

            det = self.client.post("/api/channels/fetch-detail", json={"object_id": "14941409150223519928"}).json()
            self.assertTrue(det["cached"])
            self.assertEqual(det["cost_cents"], 0.0)
            self.assertIn("stodownload", det["video"]["media_url"])

            # Spend summary reflects total 5 cents (4c MP + 1c Channels)
            spend = self.service.spend_summary()
            self.assertEqual(spend["daily_used_cents"], 5.0)

    def test_subscription_crawl_prioritizes_new_uncrawled_account_and_supports_single_account(self):
        raw_n2f = {"叶小钗": "FAKE_OLD", "Alina霖子": "FAKE_NEW"}
        fake_msg = {
            "叶小钗": {
                "latest_update_time": "2026-12-06 15:00:00",
                "blogs": [{"id": "1", "title": "旧文", "is_deleted": False}],
            }
        }
        with patch.object(backend_api, "_read_message_info", return_value=fake_msg):
            ordered = list(backend_api._prioritized_targets(raw_n2f).keys())
            self.assertEqual(ordered, ["Alina霖子", "叶小钗"])
            single = backend_api._prioritized_targets(raw_n2f, "Alina霖子")
            self.assertEqual(single, {"Alina霖子": "FAKE_NEW"})


if __name__ == "__main__":
    unittest.main()
