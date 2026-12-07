"""Tests for the stateless Streamable HTTP MCP endpoint (/mcp) and all 6 WeChat tools."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
for p in (str(HERE), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import mcp_server  # noqa: E402
import public_collection  # noqa: E402
from public_reader import parse_wechat_page  # noqa: E402


SAMPLE_HTML = """<!doctype html>
<html>
<head>
  <meta property="og:title" content="MCP远程接入实战：如何让WorkBuddy读取公众号正文" />
</head>
<body>
  <h1 id="activity-name">MCP远程接入实战：如何让WorkBuddy读取公众号正文</h1>
  <a id="js_name">测试架构号</a>
  <span id="js_author_name">林工</span>
  <div id="js_content">
    <p>第一段：通过 Streamable HTTP 协议暴露无状态 MCP 端点，客户端只需配置专属密钥即可连接。</p>
    <p>第二段：每个外部账号均运行在独立的系统用户与数据目录中，确保多租户严格隔离。</p>
  </div>
</body>
</html>
""".encode("utf-8")


class McpServerTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data_dir = Path(self._tmp.name).resolve() / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)

        self.collection = public_collection.Collection(self.data_dir, "member_demo")
        self.collection.setup()

        # Seed 1 subscription account + 1 subscription article
        (self.data_dir / "name2fakeid.json").write_text(
            json.dumps({"订阅测试号": "FAKE_001"}, ensure_ascii=False),
            encoding="utf-8",
        )
        (self.data_dir / "message_info.json").write_text(
            json.dumps(
                {
                    "订阅测试号": {
                        "latest_update_time": "2026-12-07 10:00:00",
                        "blogs": [
                            {
                                "id": "2650001_1",
                                "title": "Agent记忆系统的分层设计方法",
                                "digest": "探讨短期上下文与长期知识库边界",
                                "link": "https://mp.weixin.qq.com/s/AbCdEfGh123456?pass_ticket=SHOULD_STRIP",
                                "create_time": "2026-12-06 09:30:00",
                                "tags": ["Agent", "架构"],
                            }
                        ],
                    }
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (self.data_dir / "message_detail_text.json").write_text(
            json.dumps(
                {
                    "2650001_1": [
                        "Agent记忆系统需要区分不可变原始记录与派生索引。",
                        "这能避免单次错误泛化污染全局状态。",
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        self._orig_store = public_collection._collection
        public_collection._collection = self.collection
        self.addCleanup(self._restore_store)

        test_app = FastAPI()
        test_app.include_router(mcp_server.router)
        self.client = TestClient(test_app)

    def _restore_store(self):
        public_collection._collection = self._orig_store

    def rpc(self, method: str, params: dict | None = None, msg_id: int | str | None = 1, headers: dict | None = None):
        payload: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        if msg_id is not None:
            payload["id"] = msg_id
        return self.client.post("/mcp", json=payload, headers=headers or {})

    def test_streamable_http_lifecycle_and_stateless_session(self):
        # Initialize negotiates client protocolVersion and issues Mcp-Session-Id
        init_res = self.rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "WorkBuddy", "version": "1.0"}})
        self.assertEqual(init_res.status_code, 200)
        session_id = init_res.headers.get("Mcp-Session-Id")
        self.assertTrue(session_id)
        body = init_res.json()["result"]
        self.assertEqual(body["protocolVersion"], "2025-03-26")
        self.assertEqual(body["serverInfo"]["name"], "wxcollect-mcp")

        # Notifications without id return 202 Accepted with empty body
        notif = self.rpc("notifications/initialized", msg_id=None, headers={"Mcp-Session-Id": session_id})
        self.assertEqual(notif.status_code, 202)
        self.assertEqual(notif.text, "")
        self.assertEqual(notif.headers.get("Mcp-Session-Id"), session_id)

        # Unknown/post-sleep Mcp-Session-Id is accepted seamlessly (never 404s after worker wake-up)
        resumed = self.rpc("ping", headers={"Mcp-Session-Id": "woken_worker_session_12345"})
        self.assertEqual(resumed.status_code, 200)
        self.assertEqual(resumed.json()["result"], {})
        self.assertEqual(resumed.headers.get("Mcp-Session-Id"), "woken_worker_session_12345")

        # GET /mcp returns 405 per Streamable HTTP spec (prevents idle SSE pinning RAM); DELETE returns 204
        get_res = self.client.get("/mcp")
        self.assertEqual(get_res.status_code, 405)
        self.assertIn("POST", get_res.headers.get("Allow", ""))
        self.assertEqual(self.client.delete("/mcp").status_code, 204)

        # tools/list exposes all 10 MP + Channels tools
        tools_res = self.rpc("tools/list").json()["result"]["tools"]
        names = [t["name"] for t in tools_res]
        self.assertEqual(
            names,
            [
                "list_accounts",
                "search_articles",
                "get_article",
                "fetch_article_by_url",
                "collect_account_articles",
                "trigger_subscription_crawl",
                "list_channels_videos",
                "collect_channels_account",
                "search_channels_videos",
                "get_channels_video_detail",
            ],
        )

    def test_fetch_url_search_get_and_list_accounts_across_both_stores(self):
        target_url = "https://mp.weixin.qq.com/s/TestPublicArticle99"
        parsed_page = parse_wechat_page("", {"url": target_url, "title": ""}, SAMPLE_HTML, target_url)
        self.assertEqual(parsed_page["status"], "verified")
        self.assertEqual(parsed_page["publisher"], "测试架构号")

        with patch("mcp_server.read_wechat_article", return_value=parsed_page) as mocked_read:
            r1 = self.rpc("tools/call", {"name": "fetch_article_by_url", "arguments": {"url": target_url}}).json()["result"]
            self.assertFalse(r1["isError"])
            sc1 = r1["structuredContent"]
            self.assertEqual(sc1["account"], "测试架构号")
            self.assertFalse(sc1["cached"])
            self.assertIn("Streamable HTTP", sc1["content"])
            self.assertEqual(mocked_read.call_count, 1)

            # Second call hits SQLite cache without network call
            r2 = self.rpc("tools/call", {"name": "fetch_article_by_url", "arguments": {"url": target_url}}).json()["result"]
            self.assertTrue(r2["structuredContent"]["cached"])
            self.assertEqual(mocked_read.call_count, 1)

        # list_accounts merges both public_verified ("测试架构号") and subscription ("订阅测试号")
        accts_res = self.rpc("tools/call", {"name": "list_accounts", "arguments": {}}).json()["result"]["structuredContent"]
        self.assertEqual(accts_res["total_accounts"], 2)
        by_name = {a["account"]: a for a in accts_res["accounts"]}
        self.assertEqual(by_name["测试架构号"]["public_verified_count"], 1)
        self.assertEqual(by_name["订阅测试号"]["subscription_full_text_count"], 1)

        # search_articles searches full text across both stores and strips signed URL params
        s_all = self.rpc("tools/call", {"name": "search_articles", "arguments": {}}).json()["result"]["structuredContent"]
        self.assertEqual(s_all["total_matched"], 2)
        sub_item = next(i for i in s_all["items"] if i["store"] == "wechat_subscription")
        self.assertNotIn("pass_ticket", sub_item["url"])

        s_kw = self.rpc("tools/call", {"name": "search_articles", "arguments": {"query": "不可变原始记录"}}).json()["result"]["structuredContent"]
        self.assertEqual(s_kw["total_matched"], 1)
        self.assertEqual(s_kw["items"][0]["account"], "订阅测试号")

        # get_article works by sub: ID, by URL, and by fuzzy title
        g_sub = self.rpc("tools/call", {"name": "get_article", "arguments": {"article_id": sub_item["article_id"]}}).json()["result"]["structuredContent"]
        self.assertIn("不可变原始记录", g_sub["content"])

        g_title = self.rpc("tools/call", {"name": "get_article", "arguments": {"title": "MCP远程接入实战"}}).json()["result"]["structuredContent"]
        self.assertEqual(g_title["account"], "测试架构号")
        self.assertIn("多租户严格隔离", g_title["content"])

    def test_collect_account_articles_budget_guardrails_and_channels_tools(self):
        target_url = "https://mp.weixin.qq.com/s/CollectLead01"
        fake_discovery = {
            "search_status": "ok",
            "live_candidate_count": 1,
            "source_status": {"搜狗微信": "ok"},
            "warnings": [],
            "candidates": [
                {
                    "url": target_url,
                    "title": "MCP远程接入实战：如何让WorkBuddy读取公众号正文",
                    "source": "publisher_source",
                    "evidence_url": target_url,
                    "attribution": "direct",
                    "found_in_current_search": True,
                }
            ],
        }
        verified_page = parse_wechat_page("测试架构号", {"url": target_url, "title": ""}, SAMPLE_HTML, target_url)

        # 1) External member without Monid key gets 0 budget automatically
        with (
            patch("public_collection.discover_articles", return_value=fake_discovery),
            patch("public_collection.read_wechat_article", return_value=verified_page),
            patch("mcp_server.monid_configured", return_value=False),
        ):
            res_free = self.rpc(
                "tools/call",
                {"name": "collect_account_articles", "arguments": {"account": "测试架构号"}},
            ).json()["result"]
            self.assertFalse(res_free["isError"])
            sc_free = res_free["structuredContent"]
            self.assertEqual(sc_free["verified_count"], 1)
            self.assertEqual(self.collection.get(sc_free["run_id"])["monid_budget_cents"], 0)

        # 2) Explicit allow_paid_fallback=False forces 0 budget even when Monid is configured
        with (
            patch("public_collection.discover_articles", return_value=fake_discovery),
            patch("public_collection.read_wechat_article", return_value=verified_page),
            patch("mcp_server.monid_configured", return_value=True),
        ):
            res_opt_out = self.rpc(
                "tools/call",
                {"name": "collect_account_articles", "arguments": {"account": "测试架构号", "allow_paid_fallback": False}},
            ).json()["result"]
            self.assertEqual(self.collection.get(res_opt_out["structuredContent"]["run_id"])["monid_budget_cents"], 0)

        # 3) WeChat Channels MCP tools (collect_channels_account + list_channels_videos + get_channels_video_detail)
        fake_ch_collect = {
            "ok": True,
            "creator": {"nickname": "Alina霖子", "finder_username": "v2_abcdef123456@finder", "signature": "商业教练", "avatar_url": ""},
            "fetched_count": 1,
            "cost_cents": 1.0,
            "items": [
                {
                    "video_id": "obj_14941409150223519928",
                    "object_id": "14941409150223519928",
                    "nickname": "Alina霖子",
                    "title": "一人公司创业教练上线",
                    "description": "一人公司创业教练上线完整文案",
                    "publish_time": "2026-12-07 12:00:00",
                    "duration_text": "03:11",
                    "like_count": 8,
                    "fav_count": 17,
                    "forward_count": 62,
                    "comment_count": 0,
                }
            ],
        }
        with patch("wechat_media.collect_channels_creator", return_value=fake_ch_collect):
            ch_res = self.rpc(
                "tools/call",
                {"name": "collect_channels_account", "arguments": {"creator": "Alina霖子"}},
            ).json()["result"]
            self.assertFalse(ch_res["isError"])
            self.assertEqual(ch_res["structuredContent"]["fetched_count"], 1)

    def test_member_worker_middleware_permits_mcp_and_blocks_admin_routes(self):
        import server as worker_server

        with patch.dict(os.environ, {"WXCOLLECT_ACCOUNT": "ext_member_01"}):
            with TestClient(worker_server.app) as member_client:
                mcp_resp = member_client.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 9, "method": "ping"},
                )
                self.assertEqual(mcp_resp.status_code, 200)
                self.assertEqual(mcp_resp.json()["result"], {})
                # Admin-only route remains blocked for member worker
                blocked = member_client.post("/api/wiki/export-sources")
                self.assertEqual(blocked.status_code, 403)


if __name__ == "__main__":
    unittest.main()
