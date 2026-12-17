"""No network, no real credentials. Exercise the contract on both sides of the free run."""
import datetime as dt
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import social_topics as st

ZERO = {"value": 0, "currency": "USD"}
PRICE = {"type": "PER_CALL", "amount": ZERO}
BILL = {"reportedCost": {**ZERO, "unit": "MICRO_DOLLAR"}}
VIDEO = "abcdefghijk"
URL = "https://www.youtube.com/watch?v=" + VIDEO
CHANNEL = "UC" + "x" * 22


class FreeTopics(unittest.TestCase):
    def setUp(self):
        st._cache.clear()
        self.addCleanup(st._cache.clear)
        self.key = self.enterContext(patch.object(st.monid, "_key", return_value="demo"))
        self.request = self.enterContext(patch.object(st.monid, "_request", side_effect=self.reply))
        self.output = {"query": "AI", "videos": [], "posts": []}
        self.offer, self.receipt = {}, {}

    def reply(self, key, path, data, deadline):
        self.assertEqual(key, "demo")
        spec = {"provider": "sft", "endpoint": data["endpoint"], "price": PRICE}
        if path == "/v1/inspect":
            return 200, {**spec, **self.offer}
        self.assertEqual(path, "/v1/run")
        return 200, {**spec, "runId": "same-run", "status": "COMPLETED", "billing": BILL,
                     "providerResponse": {"httpStatus": 200}, "output": self.output, **self.receipt}

    def search(self, **kwargs):
        return st.run("search_social_topics", {"query": "AI", "platform": "youtube", **kwargs})

    def test_reject_inputs_before_inspect(self):
        for args in ({"query": "https://example.org"}, {"query": "a@company.com"}, {"limit": True},
                     {"days": 7.0}, {"endpoint": "paid"}, {"platform": []}, {"query": " "}, {"limit": 11}):
            with self.assertRaises(st.InvalidInput):
                self.search(**args)
        for link in (URL.replace(".com", ".com.example"), "http://youtu.be/" + VIDEO,
                     "https://www.youtube.com@invalid.example/watch?v=" + VIDEO, URL + "&v=" + VIDEO,
                     "https://www.tiktok.com/@sample/video/1234567890123456789"):
            with self.assertRaises(st.InvalidInput):
                st.run("read_social_comments", {"platform": "youtube", "url": link})
        self.request.assert_not_called()

    def test_zero_quote_or_no_submit(self):
        for offer in ({"price": None}, {"provider": "other"}, {"endpoint": "/other"},
                      {"price": {"type": "PER_CALL", "amount": {**ZERO, "value": False}}},
                      {"price": {"type": "PER_CALL", "amount": {**ZERO, "value": 1}}}):
            self.offer = offer
            self.assertFalse(self.search()["ok"])
        self.assertTrue(all(c.args[1] == "/v1/inspect" for c in self.request.call_args_list))

    def test_unknown_billing_stops_remaining_platforms_and_no_cache(self):
        for receipt in ({"billing": None}, {"billing": {"reportedCost": {**BILL["reportedCost"], "value": 1}}},
                        {"cost": {**ZERO, "value": 1}}, {"price": None}, {"provider": "other"}):
            self.receipt = receipt
            self.request.reset_mock()
            result = self.search(platform="all")
            self.assertFalse(result["ok"])
            self.assertEqual(self.request.call_count, 2)
            self.assertNotIn("cost_usd", result["platforms"]["youtube"])

    def test_only_poll_same_run(self):
        self.receipt = {"status": "PENDING"}
        with patch.object(st.monid, "_poll_status", return_value=(200, {"runId": "wrong-run"})) as poll, \
                patch.object(st.time, "sleep"):
            self.assertFalse(self.search()["ok"])
            self.assertEqual(poll.call_args.args[1], "same-run")
            self.assertEqual(self.request.call_count, 2)

    def test_bad_query_partial_without_data_leak(self):
        self.output = {"query": "different", "videos": []}
        self.assertFalse(self.search()["ok"])
        self.output = {"query": "AI", "posts": []}
        out = self.search(platform="all", days=30)
        self.assertTrue(out["partial"])
        self.assertTrue(out["platforms"]["reddit"]["ok"])
        self.assertFalse(out["platforms"]["youtube"]["ok"])
        self.assertEqual(self.request.call_args.args[2]["input"]["body"]["postedWithin"], "this-month")

    def test_date_groups_and_cache(self):
        today = dt.datetime.now(st.TZ).date()
        def video(i, days):
            ident = VIDEO[:-1] + str(i)
            return {"id": ident, "url": URL[:-1] + str(i), "title": "sample",
                    "postedAt": (today - dt.timedelta(days=days)).isoformat() + "T09:00:00Z" if days is not None else None}
        self.output["videos"] = [video(1, 6), video(2, 7), video(3, None), video(4, -1), video(1, 6)]
        out = self.search()["platforms"]["youtube"]
        self.assertEqual([len(out[k]) for k in ("recent", "older", "unknown_date")], [1, 1, 1])
        self.assertIsNone(out["recent"][0]["views"])
        self.assertTrue(self.search()["platforms"]["youtube"]["cached"])
        self.assertEqual(self.request.call_count, 2)

    def test_parent_and_comment_privacy(self):
        args = {"platform": "youtube", "url": "https://youtu.be/" + VIDEO + "?si=private"}
        self.output = {"videoId": "different", "comments": []}
        self.assertFalse(st.run("read_social_comments", args)["ok"])
        self.output = {"videoId": VIDEO, "comments": [
            {"id": "a", "text": "Why? user@example.org", "author": "user"},
            {"id": "b", "text": "[removed]"}, {"id": "c", "text": "bot", "author": "AutoModerator"}]}
        out = st.run("read_social_comments", args)
        self.assertEqual(self.request.call_args.args[2]["input"]["body"]["video"], URL)
        self.assertEqual(out["comments"], [{"id": "C01", "text": "Why? …", "published_date": None, "likes": None}])

    def test_channel_and_sample_size(self):
        self.output = {"channelId": CHANNEL, "videos": [
            {"id": VIDEO[:-1] + str(i), "title": "demo", "url": URL[:-1] + str(i),
             "durationSeconds": length, "views": views, "channel": {"id": CHANNEL},
             "author": {"handle": "demo"}} for i, (length, views) in enumerate(
                [(419, 15), (420, 22), (450, 19), (600, 360), (500, None)])]}
        self.assertFalse(st.run("get_youtube_benchmark", {"channel": "@wrong"})["ok"])
        out = st.run("get_youtube_benchmark", {"channel": "@Demo"})
        self.assertEqual(out["groups"]["at_least_7_min"]["median_views"], 22)
        self.assertIsNone(out["groups"]["under_7_min"]["median_views"])

    def test_research_validates_all_inputs_before_search(self):
        for extra in ({"channel": "bad"}, {"channel": None}, {"channel": "@wxc_secret"},
                      {"query": "x@company.com"}, {"audience": "private"}, {"platform": "youtube"},
                      {"days": 1}, {"limit": 50}):
            with self.assertRaises(st.InvalidInput):
                st.run("research_social_topics", {"query": "AI", **extra})
        self.request.assert_not_called()

    def test_research_grounding_and_cache_isolation(self):
        today = dt.datetime.now(st.TZ).date().isoformat()
        rows = [{"title": title, "url": URL[:-1] + str(i), "comments": n, "published_date": date}
                for i, (title, n, date) in enumerate([
                    ("paid ads", 1000, today), ("AI tips", 2, today), ("AI", 21, today),
                    ("AI past", 2000, "2000-01-01"), ("AI undated", 5000, None)])]
        comments = [{"id": "C01", "text": "question?"}]
        def collect(platform, op, body, date, *, deadline):
            if op == "search":
                return rows, True
            if op == "channel-videos":
                self.assertEqual(body["channel"], "@demo")
                return [{"duration_seconds": 420, "views": n} for n in (10, 100, 30)], False
            self.assertEqual(body["post" if platform == "reddit" else "video"], rows[2]["url"])
            return comments, False
        with patch.object(st, "_collect", side_effect=collect) as call:
            out = st.run("research_social_topics", {"query": "AI", "channel": "@demo"})
        self.assertEqual(call.call_count, 7)
        self.assertEqual(len({c.kwargs["deadline"] for c in call.call_args_list}), 1)
        self.assertEqual(call.call_args_list[3].args[1], "channel-videos")
        self.assertFalse(out["partial"])
        self.assertEqual(out["recent_count"], 9)
        self.assertEqual(out["title_matches"], ["Y02", "Y03", "T02", "T03", "R02", "R03"])
        self.assertEqual(out["comment_count"], 3)
        self.assertEqual(out["benchmark"]["groups"]["at_least_7_min"]["median_views"], 30)
        for platform, bucket in out["platforms"].items():
            ref = platform[0].upper() + "03"
            self.assertEqual(bucket["discussion"]["source"], ref)
            self.assertEqual(bucket["discussion"]["comments"][0]["id"], ref + "-C01")
            self.assertNotIn("ref", bucket["older"][0])
            self.assertNotIn("ref", bucket["unknown_date"][0])
        self.assertTrue(all("ref" not in row for row in rows))
        self.assertEqual(comments[0]["id"], "C01")

    def test_research_stops_on_uncertain_receipt_preserving_sources(self):
        date = dt.datetime.now(st.TZ).date().isoformat()
        row = {"title": "AI", "url": URL, "comments": 1, "published_date": date}
        with patch.object(st, "_collect", side_effect=[([row], False), st.Stop("限流")]) as call:
            out = st.run("research_social_topics", {"query": "AI", "channel": "@demo"})
        self.assertEqual(call.call_count, 2)
        self.assertTrue(out["stopped"] and out["partial"] and out["ok"])
        self.assertEqual(out["title_matches"], ["Y01"])
        self.assertEqual(out["comment_count"], 0)
        self.assertNotIn("benchmark", out)
        self.assertIn("限流", out["gaps"][0])

    def test_research_does_not_expand_unrelated_or_empty_results(self):
        self.output["videos"] = [{"id": VIDEO, "title": "Paid ads", "url": URL, "comments": 1,
                                  "postedAt": dt.datetime.now(st.TZ).isoformat()}]
        out = st.run("research_social_topics", {"query": "AI"})
        self.assertEqual(out["title_matches"], [])
        self.assertIn("不能据此推荐", out["summary"])
        self.assertEqual(self.request.call_count, 6)

    def test_research_stops_before_submit_when_budget_expires(self):
        with patch.object(st.time, "monotonic", return_value=100):
            with self.assertRaises(st.Stop):
                st._fetch("demo", "/free/youtube/search", {"query": "AI"}, 100)
        self.assertEqual(self.request.call_count, 1)
        self.assertEqual(self.request.call_args.args[1], "/v1/inspect")

    def test_rate_limit_or_timeout_no_retry(self):
        self.request.side_effect = [(429, {})]
        self.assertFalse(self.search(platform="all")["ok"])
        self.request.side_effect = TimeoutError("secret")
        out = self.search(platform="all")
        self.assertNotIn("secret", str(out))
        self.assertEqual(self.request.call_count, 2)


class SponsoredFree(unittest.TestCase):
    def test_service_credential_only_no_paid_reservation(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "WXCOLLECT_ACCOUNT": "learner", "WXCOLLECT_SPONSORED_MEMBER": "1", "CREDENTIALS_DIRECTORY": folder
        }), patch.object(st.monid, "sponsored_limit_micro_usd", return_value=0) as budget, \
                patch.object(st, "_fetch", return_value={"query": "test", "videos": []}) as fetch:
            args = {"platform": "youtube", "query": "test"}
            self.assertFalse(st.run("search_social_topics", args)["ok"])
            fetch.assert_not_called()
            Path(folder, "sponsored-monid").write_text("test-scoped")
            out = st.run("search_social_topics", args)
            self.assertEqual(out["platforms"]["youtube"]["cost_usd"], 0)
            self.assertEqual(fetch.call_args.args[0], "test-scoped")
            budget.assert_not_called()
            st._cache.clear()
