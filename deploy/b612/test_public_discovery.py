import json
from unittest import TestCase, main
from unittest.mock import patch

import public_discovery as d

ARTICLE = "https://mp.weixin.qq.com/s/QwKRfirqYWaHHjYJDvvUBQ"
PAGE = "https://www.huxiu.com/article/4868924.html"


class DiscoveryTest(TestCase):
    def test_validates_and_normalizes(self):
        self.assertEqual(d.canonical_article(ARTICLE + "?sessionid=ignored#fragment"), ARTICLE)
        for url in ("http://mp.weixin.qq.com/s/abcdefghijklmn", "https://mp.weixin.qq.com.example/s/abcdefghijklmn",
                    "https://mp.weixin.qq.com@localhost/s/abcdefghijklmn", "https://mp.weixin.qq.com:443/s/abcdefghijklmn",
                    "https://mp.weixin.qq.com/s?idx=1", "https://mp.weixin.qq.com/s/%2e%2e"):
            self.assertEqual(d.canonical_article(url), "")
        self.assertEqual(d.publisher_page(PAGE + "?x=123"), PAGE)
        for url in ("https://127.0.0.1/", "https://www.huxiu.com/redirect", "http://www.huxiu.com/article/1.html"):
            with self.assertRaises(ValueError):
                d.public_read(url)

    def test_long_link_keeps_only_valid_single_checksum(self):
        base = "https://mp.weixin.qq.com/s?__biz=abcdef&mid=123456&idx=1&sn=" + "a" * 32
        valid = base + "&chksm=ABCDef12"
        self.assertEqual(d.canonical_article(valid + "&scene=42&access_token=private"), valid)
        for extra in ("&chksm=123", "&chksm=abcdefg7", "&chksm=" + "a" * 129,
                      "&chksm=abcdef12&chksm=01234567", "&chksm=&chksm=01234567"):
            self.assertEqual(d.canonical_article(base + extra), base)
        for versions in ((base, valid), (valid, base)):
            search = lambda q: [{"url": u} for u in [*versions, base.replace("a" * 32, "b" * 32)]]
            r = d.discover_articles("范例", search=search, directory=lambda _: [])
            self.assertEqual(r["live_candidate_count"], 1)
            self.assertEqual([row["url"] for row in r["candidates"]], [valid])

    def test_real_source_anchor_required(self):
        page = f'<html><title>测试标题</title><p>本文来自微信公众号：<a href="{ARTICLE}">正确账号</a></p></html>'.encode()
        self.assertEqual(list(d.publisher_links("正确账号", page)), [(ARTICLE, "测试标题")])
        self.assertEqual(list(d.publisher_links("错误账号", page)), [])
        unrelated = f'<p>本文来自微信公众号：正确账号，另请阅读<a href="{ARTICLE}">他人稿件</a></p>'.encode()
        self.assertEqual(list(d.publisher_links("正确账号", unrelated)), [])

    def test_current_search_and_historical_pool_are_distinct(self):
        generic = "https://mp.weixin.qq.com/s/otherarticleabcdefghij"
        def search(query):
            return {"providerId": "brave", "results": [{"url": generic, "title": "related"},
                                                        {"url": generic + "?x=1", "title": "same"}]}
        r = d.discover_articles("叶小钗", search=search, directory=lambda _: [])
        self.assertEqual(r["live_candidate_count"], 1)
        self.assertEqual([x["source"] for x in r["candidates"]], ["public_search"] + ["historical_verified_link"] * 4)
        self.assertEqual([x["found_in_current_search"] for x in r["candidates"]], [True] + [False] * 4)
        with patch.object(d, "public_read", return_value=f'<p>来源：<a href="{ARTICLE}">叶小钗</a></p>'.encode()):
            preferred = d.discover_articles("叶小钗", search=lambda _: [{"url": generic}, {"url": PAGE}], limit=1,
                                            directory=lambda _: [])
        self.assertEqual(preferred["candidates"][0]["source"], "publisher_source")

    def test_selection_includes_ninth_live_link_before_eight_cached_bodies(self):
        old = [f"https://mp.weixin.qq.com/s/knownArticleNumber{i}" for i in range(8)]
        fresh = "https://mp.weixin.qq.com/s/newArticleAtEnd"
        prior = [{"account": "范例", "author": "范例", "status": "verified",
                  "url": url, "title": "旧正文"} for url in old]
        rows = [{"url": url} for url in old + [fresh]]
        cached = (url + "?from=archive" for url in old)
        with patch.object(d, "bing_search", return_value=rows):
            report = d.discover_articles("范例", builtin_only=True, directory=lambda _: [], limit=8,
                                         prior_candidates=prior, known_body_urls=cached)
        selected = [r["url"] for r in report["candidates"]]
        self.assertEqual(selected, [fresh, *old[:7]])
        self.assertEqual(report["live_candidate_count"], 9)
        self.assertTrue(all(r["found_in_current_search"] for r in report["candidates"]))

    def test_historical_unread_lead_precedes_cached_live_candidate(self):
        old = "https://mp.weixin.qq.com/s/knownArticleAlreadyRead"
        historical = "https://mp.weixin.qq.com/s/historicalToReadNow"
        prior = [{"account": "范例", "source": "publisher_source", "attribution": "publisher_source_anchor",
                  "evidence_url": PAGE, "url": historical, "status": "failed"}]
        with patch.object(d, "bing_search", return_value=[{"url": old}]), \
                patch.object(d, "public_read", return_value=b"<html></html>"):
            report = d.discover_articles("范例", builtin_only=True, directory=lambda _: [], limit=1,
                                         prior_candidates=prior, known_body_urls=[old])
        self.assertEqual(report["candidates"][0]["url"], historical)
        self.assertFalse(report["candidates"][0]["found_in_current_search"])

    def test_directory_checks_the_exact_account_field(self):
        evidence = "https://github.com/ttttmr/Wechat2RSS/issues/123"
        body = "### 公众号名称\r\n\r\n目标账号\r\n\r\n### 介绍\r\n其他账号\r\n### 文章地址\r\n" + ARTICLE
        doc = json.dumps({"items": [{"html_url": evidence, "body": body}]}).encode()
        with patch.object(d, "public_read", return_value=doc):
            self.assertEqual(list(d.directory_links("其他账号")), [])
            self.assertEqual(list(d.directory_links("目标账号")), [(ARTICLE, "", evidence)])

    def test_denied_search_falls_back_without_retrying_and_keeps_directory(self):
        from unittest.mock import Mock
        denied = Mock(side_effect=ValueError("denied"))
        fallback = Mock(return_value=[{"url": ARTICLE}])
        directory = Mock(return_value=[])
        with patch.object(d, "bing_search", fallback):
            r = d.discover_articles("范例", search=denied, directory=directory)
        self.assertEqual(denied.call_count, 1)
        self.assertEqual(fallback.call_count, 2)
        directory.assert_called_once_with("范例")
        self.assertEqual(r["source_status"], {"YouMind": "unavailable", "Bing": "ok", "GitHub": "ok"})
        self.assertEqual(r["search_status"], "partial")
        self.assertEqual(r["live_candidate_count"], 1)
        self.assertEqual(r["candidates"][0]["discovery_provider"], "Bing")

    def test_partial_provider_does_not_repeat_finished_query(self):
        from unittest.mock import Mock
        partial = Mock(side_effect=[{"results": []}, ValueError("denied")])
        fallback = Mock(return_value=[])
        with patch.object(d, "bing_search", fallback):
            r = d.discover_articles("叶小钗", search=partial, directory=lambda _: [])
        self.assertEqual(partial.call_count, 2)
        self.assertEqual(fallback.call_args_list, partial.call_args_list[1:])
        self.assertEqual(r["source_status"]["YouMind"], "partial")
        self.assertEqual(r["search_status"], "partial")
        self.assertEqual(r["live_candidate_count"], 0)
        self.assertEqual(len(r["candidates"]), 4)

    def test_builtin_never_uses_youmind_and_refreshes_member_receipts(self):
        from unittest.mock import Mock
        current = "https://mp.weixin.qq.com/s/exampleCurrentArticle"
        historical = "https://mp.weixin.qq.com/s/exampleHistoricalOnly"
        unrelated = "https://mp.weixin.qq.com/s/exampleOtherAccount"
        document = f'<html><p>来源：微信公众号：<a href="{current}">范例</a></p></html>'.encode()
        prior = [
            {"account": "范例", "source": "publisher_source", "attribution": "publisher_source_anchor",
             "status": "failed", "url": current, "evidence_url": PAGE},
            {"account": "范例", "author": "作者", "publisher": "范例", "status": "verified", "url": historical},
            {"account": "别的账号", "publisher": "范例", "status": "verified", "url": unrelated},
        ]
        never = Mock(side_effect=AssertionError("unexpected call"))
        with patch.object(d.shutil, "which", never), patch.object(d, "cli_search", never), \
                patch.object(d, "bing_search", return_value=[]), patch.object(d, "public_read", return_value=document):
            r = d.discover_articles("范例", search=never, builtin_only=True, prior_candidates=prior,
                                    directory=lambda _: [])
        never.assert_not_called()
        self.assertEqual(r["source_status"], {"YouMind": "skipped", "Bing": "ok", "GitHub": "ok"})
        self.assertEqual(r["live_candidate_count"], 1)
        self.assertEqual([i["url"] for i in r["candidates"]], [current, historical])
        self.assertTrue(r["candidates"][0]["historical_evidence_refreshed"])
        self.assertFalse(r["candidates"][1]["found_in_current_search"])

    def test_prior_denied_publisher_is_historical_only(self):
        prior = [{"account": "范例", "source": "publisher_source", "attribution": "publisher_source_anchor",
                  "url": ARTICLE, "evidence_url": PAGE, "status": "failed"},
                 {"account": "范例", "source": "publisher_source", "attribution": "publisher_source_anchor",
                  "url": ARTICLE, "evidence_url": PAGE.replace("4868924", "12345"), "status": "skipped"}]
        with patch.object(d, "bing_search", return_value=[]), \
                patch.object(d, "public_read", return_value="<p>访问验证</p><script>captcha</script>".encode()) as fetch:
            r = d.discover_articles("范例", builtin_only=True, prior_candidates=prior, directory=lambda _: [])
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(r["live_candidate_count"], 0)
        self.assertEqual(r["candidates"][0]["source"], "historical_source_lead")
        self.assertFalse(r["candidates"][0]["found_in_current_search"])

    def test_builtin_status_reflects_directory_and_current_source_readback(self):
        from unittest.mock import Mock
        items = [{"account": "范例", "source": "publisher_source", "attribution": "publisher_source_anchor",
                  "url": ARTICLE, "evidence_url": PAGE, "status": "skipped"}]
        doc = f'<p>来源：微信公众号：<a href="{ARTICLE}">范例</a></p>'.encode()
        for directory_ok, page_ok, expected_status, expected_live in [
                (True, True, "partial", 1), (True, False, "partial", 0),
                (False, True, "partial", 1), (False, False, "unavailable", 0)]:
            with self.subTest(directory_ok=directory_ok, page_ok=page_ok):
                directory = Mock(return_value=[]) if directory_ok else Mock(side_effect=OSError("unavailable"))
                page = Mock(return_value=doc) if page_ok else Mock(side_effect=OSError("unavailable"))
                with patch.object(d, "bing_search", side_effect=OSError("unavailable")), \
                        patch.object(d, "public_read", page):
                    report = d.discover_articles("范例", builtin_only=True, directory=directory, prior_candidates=items)
                self.assertEqual(report["search_status"], expected_status)
                self.assertEqual(report["live_candidate_count"], expected_live)
                self.assertEqual(len(report["candidates"]), 1)
                self.assertEqual(report["candidates"][0]["found_in_current_search"], bool(expected_live))

    def test_builtin_directory_failure_with_working_search_is_partial(self):
        from unittest.mock import Mock
        with patch.object(d, "bing_search", return_value=[]):
            report = d.discover_articles("范例", builtin_only=True, directory=Mock(side_effect=OSError()))
        self.assertEqual(report["search_status"], "partial")
        self.assertEqual(report["live_candidate_count"], 0)

    def test_search_error_is_visible_even_when_there_are_seeds(self):
        def search(_):
            raise OSError("private upstream details")
        with patch.object(d, "bing_search", side_effect=OSError("provider unavailable")):
            r = d.discover_articles("叶小钗", search=search, directory=lambda _: [])
        self.assertEqual((r["search_status"], r["live_candidate_count"], len(r["candidates"])),
                         ("unavailable", 0, 4))
        self.assertNotIn("private upstream details", str(r))


if __name__ == "__main__":
    main()
