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

        # tools/list exposes all MP + Channels + external-source + Xiaohongshu tools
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
                "list_external_sources",
                "list_external_items",
                "collect_external_source",
                "sync_external_sources",
                "list_xhs_notes",
                "discover_xhs_hot_notes",
                "collect_xhs_creator",
                "search_xhs_notes",
                "get_xhs_note_detail",
                "get_xhs_hot_trends",
                "search_social_topics",
                "get_youtube_benchmark",
                "read_social_comments",
                "research_social_topics",
            ],
        )

    def test_social_tools_dispatch_and_validate(self):
        with patch.object(mcp_server.social_topics.monid, "_request") as net:
            invalid = self.rpc("tools/call", {"name": "search_social_topics",
                               "arguments": {"query": "AI", "cost": 5}}).json()
            self.assertEqual(invalid["error"]["code"], -32602)
            net.assert_not_called()
        with patch.object(mcp_server.social_topics, "_collect", return_value=([], False)):
            for name, args in (("search_social_topics", {"query": "AI"}),
                               ("research_social_topics", {"query": "AI", "channel": "@demo"}),
                               ("get_youtube_benchmark", {"channel": "@demo"}),
                               ("read_social_comments", {"platform": "youtube", "url": "https://youtu.be/abcdefghijk"})):
                result = self.rpc("tools/call", {"name": name, "arguments": args}).json()["result"]
                self.assertFalse(result["isError"])
                self.assertTrue(result["structuredContent"]["ok"])

    def test_external_source_tools_register_and_collect(self):
        """外部信源三件套：空工作区列举、按链接登记、重复链接更新而非新增。"""
        tmp_sources = self.data_dir / "external_sources.json"
        with patch("src.content_loop.store.EXTERNAL_SOURCES_FILE", tmp_sources), \
             patch("src.content_loop.source_configs.EXTERNAL_SOURCES_FILE", tmp_sources):
            # 1) 空工作区
            empty = self.rpc("tools/call", {"name": "list_external_sources", "arguments": {}}).json()["result"]
            self.assertFalse(empty["isError"])
            self.assertEqual(empty["structuredContent"]["total"], 0)

            # 2) 播客 RSS：自动识别类型，仅登记不联网
            rss = self.rpc("tools/call", {
                "name": "collect_external_source",
                "arguments": {"url": "https://feeds.example.com/podcast.xml", "sync_now": False},
            }).json()["result"]
            self.assertFalse(rss["isError"])
            sc = rss["structuredContent"]
            self.assertTrue(sc["created"])
            self.assertEqual(sc["source"]["type"], "podcast_feed")
            self.assertEqual(sc["source"]["type_label"], "播客 RSS")
            self.assertFalse(sc["synced"])
            self.assertEqual(sc["items_synced"], 0)

            # 3) GitHub 仓库：走自建配置路径
            gh = self.rpc("tools/call", {
                "name": "collect_external_source",
                "arguments": {"url": "https://github.com/Thysrael/Horizon", "sync_now": False},
            }).json()["result"]
            self.assertFalse(gh["isError"])
            self.assertEqual(gh["structuredContent"]["source"]["type"], "github_repo")
            self.assertEqual(gh["structuredContent"]["source"]["id"], "github-thysrael-horizon")

            # 4) 列举应看到两个信源
            listed = self.rpc("tools/call", {"name": "list_external_sources", "arguments": {}}).json()["result"]
            self.assertEqual(listed["structuredContent"]["total"], 2)

            # 5) 同一链接再次提交：更新而非新增
            again = self.rpc("tools/call", {
                "name": "collect_external_source",
                "arguments": {"url": "https://github.com/Thysrael/Horizon", "name": "Horizon 项目", "sync_now": False},
            }).json()["result"]
            self.assertFalse(again["structuredContent"]["created"])
            self.assertEqual(again["structuredContent"]["source"]["name"], "Horizon 项目")
            final = self.rpc("tools/call", {"name": "list_external_sources", "arguments": {}}).json()["result"]
            self.assertEqual(final["structuredContent"]["total"], 2)

    def test_external_source_rejects_unknown_link_and_bad_args(self):
        tmp_sources = self.data_dir / "external_sources.json"
        with patch("src.content_loop.store.EXTERNAL_SOURCES_FILE", tmp_sources), \
             patch("src.content_loop.source_configs.EXTERNAL_SOURCES_FILE", tmp_sources):
            # 无法识别的链接应给出可操作的错误，而不是抛异常
            bad = self.rpc("tools/call", {
                "name": "collect_external_source",
                "arguments": {"url": "https://example.com/not-a-feed"},
            }).json()["result"]
            self.assertTrue(bad["isError"])
            self.assertIn("source_type", bad["content"][0]["text"])

            # 未知参数应被拒绝
            unknown = self.rpc("tools/call", {
                "name": "collect_external_source",
                "arguments": {"url": "https://feeds.example.com/a.xml", "bogus": 1},
            }).json()
            self.assertIn("error", unknown)

            # 同步不存在的信源 ID 应报错并列出已知 ID
            missing = self.rpc("tools/call", {
                "name": "sync_external_sources",
                "arguments": {"source_id": "nope"},
            }).json()["result"]
            self.assertTrue(missing["isError"])
            self.assertEqual(missing["structuredContent"]["known_ids"], [])

    def test_sync_external_sources_reports_counts(self):
        tmp_sources = self.data_dir / "external_sources.json"
        with patch("src.content_loop.store.EXTERNAL_SOURCES_FILE", tmp_sources), \
             patch("src.content_loop.source_configs.EXTERNAL_SOURCES_FILE", tmp_sources):
            self.rpc("tools/call", {
                "name": "collect_external_source",
                "arguments": {"url": "https://feeds.example.com/podcast.xml", "sync_now": False},
            })
            fake = {
                "sources_selected": 1, "sources_synced": 1, "sources_skipped": 0,
                "items_synced": 3, "errors": [], "source_results": [{"source_id": "x"}],
            }
            with patch("src.content_loop.sync_external_sources", return_value=fake), \
                 patch("mcp_server._synced_items_preview", return_value=[{"title": "条目"}]) as mocked_preview:
                res = self.rpc("tools/call", {"name": "sync_external_sources", "arguments": {}}).json()["result"]
            mocked_preview.assert_called_once_with(["x"], False)
            self.assertFalse(res["isError"])
            self.assertEqual(res["structuredContent"]["items_synced"], 3)
            self.assertEqual(res["structuredContent"]["sources_synced"], 1)
            self.assertEqual(len(res["structuredContent"]["items"]), 1)

    def test_list_external_items_filters_transcripts_and_keywords(self):
        fake_items = [
            {
                "id": "bilibili_video:BV1SVkHzwEPF",
                "source_id": "bilibili-space-520819684",
                "source_type": "bilibili_video",
                "source_name": "B站 / 小Lin说",
                "title": "一口气了解关税大战底层逻辑",
                "author": "小Lin说",
                "summary": "拆解宏观贸易与汇率传导。",
                "content_markdown": "# 一口气了解关税大战底层逻辑\n\n## 视频口播转写 / 字幕文本\n\n- [00:00] 哈喽大家好，我是小Lin。",
                "tags": ["B站", "宏观经济"],
                "metadata": {"bvid": "BV1SVkHzwEPF", "transcript_source": "bilibili_subtitle_monid:ai-zh"},
            },
            {
                "id": "bilibili_video:BV1FCps68EGf",
                "source_id": "bilibili-space-520819684",
                "source_type": "bilibili_video",
                "source_name": "B站 / 小Lin说",
                "title": "美联储降息意味着什么",
                "author": "小Lin说",
                "summary": "利率周期科普。",
                "content_markdown": "# 美联储降息意味着什么\n\n## 视频简介\n\n利率周期科普。",
                "tags": ["B站"],
                "metadata": {"bvid": "BV1FCps68EGf", "transcript_source": ""},
            },
        ]
        with patch("src.content_loop.list_content_items", return_value=fake_items):
            all_res = self.rpc(
                "tools/call",
                {"name": "list_external_items", "arguments": {"source_id": "bilibili-space-520819684"}},
            ).json()["result"]
            self.assertFalse(all_res["isError"])
            self.assertEqual(all_res["structuredContent"]["total"], 2)
            self.assertEqual(all_res["structuredContent"]["with_transcript_count"], 1)
            self.assertNotIn("content_markdown", all_res["structuredContent"]["items"][0])

            trans_res = self.rpc(
                "tools/call",
                {
                    "name": "list_external_items",
                    "arguments": {
                        "source_id": "bilibili-space-520819684",
                        "has_transcript_only": True,
                        "include_content": True,
                        "query": "我是小Lin",
                    },
                },
            ).json()["result"]
            self.assertFalse(trans_res["isError"])
            self.assertEqual(trans_res["structuredContent"]["total"], 1)
            self.assertIn("我是小Lin", trans_res["structuredContent"]["items"][0]["content_markdown"])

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

    def test_xhs_mcp_tools_ssrf_block_and_multitenant_paid_isolation(self):
        # 1) MCP collect_external_source blocks loopback/private RSS URLs before saving or fetching
        tmp_sources = self.data_dir / "external_sources.json"
        with patch("src.content_loop.store.EXTERNAL_SOURCES_FILE", tmp_sources), \
             patch("src.content_loop.source_configs.EXTERNAL_SOURCES_FILE", tmp_sources):
            for ssrf_url in (
                "http://127.0.0.1:43138/api/accounts",
                "http://[::ffff:127.0.0.1]:43140/internal/authorize-mcp",
                "http://localhost/feed.xml",
            ):
                blocked_rss = self.rpc("tools/call", {
                    "name": "collect_external_source",
                    "arguments": {"url": ssrf_url, "source_type": "rss_feed", "sync_now": False},
                }).json()["result"]
                self.assertTrue(blocked_rss["isError"])
            self.assertFalse(tmp_sources.exists())

        # 2) Xiaohongshu 5 MCP tools contract round-trip (0 live billable calls)
        sample_nid = "697c0eee000000000a03c308"
        fake_creator_res = {
            "ok": True,
            "creator": {"user_id": "61b46d790000000010008153", "nickname": "Alina霖子", "red_id": "alinalinzi", "signature": "", "avatar_url": ""},
            "provider": "everyinfra",
            "fetched_count": 1,
            "cost_cents": 0.5556,
            "items": [{"note_id": sample_nid, "title": "一人公司复盘", "nickname": "Alina霖子", "like_count": 120, "collect_count": 88, "image_count": 3}],
        }
        with patch("xhs_media.collect_xhs_creator", return_value=fake_creator_res):
            c_out = self.rpc("tools/call", {"name": "collect_xhs_creator", "arguments": {"creator": "Alina霖子"}}).json()["result"]
            self.assertFalse(c_out["isError"])
            self.assertEqual(c_out["structuredContent"]["fetched_count"], 1)

        with patch("xhs_media.discover_xhs_hot_notes", return_value={
            "ok": True,
            "board": "hot",
            "board_label": "小红书热门",
            "keywords": "销售,销冠",
            "window_days": 7,
            "provider": "tikhub",
            "source_mode": "pgy_hot_7d",
            "fetched_count": 1,
            "cost_cents": 2.0,
            "stats": {
                "raw_fetched_count": 20,
                "matched_count": 1,
                "published_within_7d_count": 5,
                "published_within_30d_count": 15,
                "over_1000_likes_count": 1,
                "max_likes_in_batch": 1560,
                "max_saves_in_batch": 1820,
                "max_reads_in_batch": 42000,
            },
            "items": fake_creator_res["items"],
        }):
            dh_out = self.rpc(
                "tools/call",
                {"name": "discover_xhs_hot_notes", "arguments": {"keywords": "销售,销冠", "window_days": 7, "min_likes": 1000}},
            ).json()["result"]
            self.assertFalse(dh_out["isError"])
            self.assertEqual(dh_out["structuredContent"]["fetched_count"], 1)

        with patch("xhs_media.search_xhs_by_keyword", return_value={"ok": True, "keyword": "AI", "provider": "everyinfra", "fetched_count": 1, "cost_cents": 0.5556, "items": fake_creator_res["items"]}):
            s_out = self.rpc("tools/call", {"name": "search_xhs_notes", "arguments": {"keyword": "AI", "sort": "hot"}}).json()["result"]
            self.assertFalse(s_out["isError"])
            self.assertEqual(s_out["structuredContent"]["provider"], "everyinfra")

        with patch("xhs_media.fetch_xhs_note_detail", return_value={
            "ok": True,
            "cached": False,
            "provider": "tikhub",
            "cost_cents": 1.0,
            "note": {"note_id": sample_nid, "title": "一人公司复盘", "nickname": "Alina霖子", "content": "全文内容", "like_count": 120, "collect_count": 88, "image_count": 3, "images": [], "comments": []},
        }):
            d_out = self.rpc("tools/call", {
                "name": "get_xhs_note_detail",
                "arguments": {"share_text": "复制 http://xhslink.com/o/8GqargIxrko 打开小红书"},
            }).json()["result"]
            self.assertFalse(d_out["isError"])
            self.assertEqual(d_out["structuredContent"]["provider"], "tikhub")

        l_out = self.rpc("tools/call", {"name": "list_xhs_notes", "arguments": {}}).json()["result"]
        self.assertFalse(l_out["isError"])
        self.assertEqual(l_out["structuredContent"]["total"], 0)

        with patch("xhs_media.fetch_xhs_hot_trends", return_value={
            "ok": True,
            "title": "第三方小红书热搜快照（非官方榜单）",
            "status": "complete",
            "cached": False,
            "stale_cache": False,
            "cost_cents": 0.0,
            "count": 1,
            "items": [{"rank": 1, "topic": "AI工作流", "heat_raw": "900万", "topic_url": "https://www.xiaohongshu.com/search_result?keyword=AI"}],
            "warnings": [],
        }):
            h_out = self.rpc("tools/call", {"name": "get_xhs_hot_trends", "arguments": {"limit": 10}}).json()["result"]
            self.assertFalse(h_out["isError"])
            self.assertEqual(h_out["structuredContent"]["count"], 1)

        # 3) External non-admin tenant calling paid XHS MCP tool gets clear refusal without touching admin Monid key
        import monid_reader

        with tempfile.TemporaryDirectory() as secret_dir, tempfile.TemporaryDirectory() as member_home:
            admin_key = Path(secret_dir) / "admin.key"
            admin_key.write_text("sk_admin_do_not_touch\n", encoding="ascii")
            with (
                patch.object(monid_reader, "ADMIN_MONID_KEY_PATH", admin_key),
                patch.dict(os.environ, {"WXCOLLECT_ACCOUNT": "member_ext_99", "WXCOLLECT_MONID_KEY_FILE": str(admin_key), "HOME": member_home}),
                patch.object(monid_reader, "_request") as net_spy,
            ):
                denied = self.rpc("tools/call", {"name": "search_xhs_notes", "arguments": {"keyword": "一人公司"}}).json()["result"]
                self.assertTrue(denied["isError"])
                self.assertIn("不会消耗站点公共额度", denied["content"][0]["text"])
                denied_hot = self.rpc("tools/call", {"name": "discover_xhs_hot_notes", "arguments": {"keywords": "一人公司"}}).json()["result"]
                self.assertTrue(denied_hot["isError"])
                self.assertIn("不会消耗站点公共额度", denied_hot["content"][0]["text"])
                net_spy.assert_not_called()


if __name__ == "__main__":
    unittest.main()
