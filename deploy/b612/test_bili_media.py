"""Tests for Bilibili HTTP 412 resilience, Monid PER_CALL fallback, spoken subtitles, and free archive fallback."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
for p in (str(HERE), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import bili_media  # noqa: E402
import public_collection as pc  # noqa: E402
from src.content_loop.media_sources import (  # noqa: E402
    MediaSourceImportError,
    sync_bilibili_space_source,
)


class BiliMediaResilienceTests(unittest.TestCase):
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

        with bili_media._bili_offer_lock:
            bili_media._bili_offer_cache.clear()

    def _restore_store(self):
        pc._collection = self._orig_store
        with bili_media._bili_offer_lock:
            bili_media._bili_offer_cache.clear()

    def test_blocks_per_result_bili_endpoint_and_allows_sub_cent_per_call(self):
        with patch.object(bili_media, "monid_api_key", return_value="unit-key"), \
             patch.object(bili_media, "monid_http_request") as http_mock:
            blocked = bili_media.run_monid_bili(
                "bili_blocked",
                "everyinfra",
                "/bilibili/user_posts",
                {"user_id": "520819684"},
                service=self.service,
            )
            self.assertFalse(blocked["ok"])
            http_mock.assert_not_called()

        sub_offer = {
            "provider": "everyinfra",
            "endpoint": "/bilibili/subtitles",
            "price": {"type": "PER_CALL", "amount": {"value": 0.000792, "currency": "USD"}},
        }
        sub_done = {
            "runId": "run_bili_sub_1",
            "status": "COMPLETED",
            "providerResponse": {"httpStatus": 200},
            "cost": {"value": 0.000792, "currency": "USD"},
            "output": {
                "results": {
                    "video_id": "BV1SVkHzwEPF",
                    "language": "zh",
                    "segments": [
                        {"start": 0.5, "end": 3.2, "text": "大家好，我是小Lin。"},
                        {"start": 3.3, "end": 7.0, "text": "今天我们来聊一聊全球宏观经济。"},
                    ],
                }
            },
        }

        def fake_http(key, path, payload, deadline):
            if path == "/v1/inspect":
                return 200, sub_offer
            if path == "/v1/run":
                self.assertEqual(payload["input"], {"body": {"url": "https://www.bilibili.com/video/BV1SVkHzwEPF"}})
                return 200, sub_done
            raise AssertionError(path)

        with patch.object(bili_media, "monid_api_key", return_value="unit-key"), \
             patch.object(bili_media, "monid_http_request", side_effect=fake_http):
            text, segs, sub_url, _raw = bili_media.fetch_subtitles_via_monid("BV1SVkHzwEPF", service=self.service)

        self.assertIn("大家好，我是小Lin。", text)
        self.assertEqual(len(segs), 2)
        self.assertTrue(sub_url.startswith("monid://"))
        self.assertEqual(self.service.spend_summary()["daily_effective_micro_usd"], 792)

    def test_space_sync_recovers_from_412_via_monid_with_spoken_subtitles_for_top_n(self):
        source = {
            "id": "bilibili-space-520819684",
            "type": "bilibili_space",
            "name": "B站空间 520819684",
            "url": "https://space.bilibili.com/520819684/video",
            "options": {
                "max_items": 3,
                "max_subtitle_items": 1,
                "transcribe": False,
                "download_subtitles": True,
                "write_transcript_markdown": True,
                "snapshot_raw_sources": False,
                "tags": ["B站", "UP主主页"],
            },
        }
        err_412 = requests.HTTPError("412 Client Error: Precondition Failed")

        fake_bridge = Mock()
        fake_bridge.fetch_space_videos_via_monid.return_value = {
            "ok": True,
            "total": 180,
            "author": "小Lin说",
            "archives": [
                {
                    "bvid": "BV1SVkHzwEPF",
                    "aid": 1001,
                    "title": "一口气看懂关税战",
                    "desc": "本期详解贸易与汇率机制",
                    "author": "小Lin说",
                    "pubdate": 1796500000,
                    "duration": 1260,
                    "cover": "https://i0.hdslb.com/bfs/archive/demo1.jpg",
                    "fetch_mode": "monid_tikhub_space",
                },
                {
                    "bvid": "BV1FCps68EGf",
                    "aid": 1002,
                    "title": "一口气了解金融史",
                    "desc": "金融史核心脉络",
                    "author": "小Lin说",
                    "pubdate": 1796000000,
                    "duration": 1500,
                    "cover": "https://i0.hdslb.com/bfs/archive/demo2.jpg",
                    "fetch_mode": "monid_tikhub_space",
                },
            ],
        }
        fake_bridge.fetch_subtitles_via_monid.return_value = (
            "哈喽大家好，欢迎回到小Lin说。",
            [{"start": 0.0, "end": 2.5, "text": "哈喽大家好，欢迎回到小Lin说。"}],
            "monid://everyinfra/bilibili/subtitles/BV1SVkHzwEPF",
            "{}",
        )

        with patch("src.content_loop.media_sources._fetch_bilibili_space_total", side_effect=err_412), \
             patch("src.content_loop.media_sources._monid_bili_bridge", return_value=fake_bridge), \
             patch("src.content_loop.media_sources.CONTENT_ITEMS_FILE", self.data_dir / "content_items.jsonl"):
            res = sync_bilibili_space_source(source, session=Mock(), export_root=self.data_dir / "export")

        self.assertEqual(res["items_fetched"], 2)
        self.assertEqual(res["errors"], [])
        self.assertIn("monid_tikhub_space", res["fetch_mode"])
        # Only newest 1 video probed subtitles per max_subtitle_items=1
        self.assertEqual(fake_bridge.fetch_subtitles_via_monid.call_count, 1)
        self.assertEqual(res["content_items"][0]["source_name"], "B站 / 小Lin说")
        self.assertIn("哈喽大家好，欢迎回到小Lin说。", res["content_items"][0]["content_markdown"])
        self.assertEqual(res["content_items"][0]["metadata"]["transcript_source"], "monid_bilibili_subtitle")
        self.assertIn("金融史核心脉络", res["content_items"][1]["content_markdown"])

    def test_free_workspace_without_monid_circuit_breaks_412_and_preserves_discovered_archives(self):
        source = {
            "id": "bilibili-space-520819684",
            "type": "bilibili_space",
            "name": "小Lin说",
            "url": "https://space.bilibili.com/520819684/video",
            "options": {"max_items": 3, "transcribe": False, "snapshot_raw_sources": False},
        }
        discovered = {
            "mid": "520819684",
            "space_video_total": 30,
            "archives": [
                {"bvid": "BV1aaa", "title": "视频一", "desc": "简介一", "pubdate": 1796500000, "fetch_mode": "space_series_inline"},
                {"bvid": "BV1bbb", "title": "视频二", "desc": "简介二", "pubdate": 1796400000, "fetch_mode": "space_series_inline"},
                {"bvid": "BV1ccc", "title": "视频三", "desc": "简介三", "pubdate": 1796300000, "fetch_mode": "space_series_inline"},
            ],
            "archives_discovered": 3,
            "fetch_modes": ["space_series_inline"],
            "errors": [],
        }

        with patch("src.content_loop.media_sources.list_bilibili_space_videos", return_value=discovered), \
             patch("src.content_loop.media_sources._monid_bili_bridge", return_value=None), \
             patch(
                 "src.content_loop.media_sources._fetch_bilibili_metadata",
                 side_effect=MediaSourceImportError("412 Precondition Failed"),
             ) as meta_spy, \
             patch("src.content_loop.media_sources.CONTENT_ITEMS_FILE", self.data_dir / "content_items.jsonl"):
            res = sync_bilibili_space_source(source, session=Mock(), export_root=self.data_dir / "export")

        # All 3 discovered videos are preserved instead of 0!
        self.assertEqual(res["items_fetched"], 3)
        self.assertEqual([it["title"] for it in res["content_items"]], ["视频一", "视频二", "视频三"])


if __name__ == "__main__":
    unittest.main()
