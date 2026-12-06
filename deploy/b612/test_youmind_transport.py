import time
import unittest
from unittest.mock import MagicMock, patch

import requests

from youmind_client import HISTORICAL_BODIES, ProviderError, YouMind, fingerprint, identity, inspect_article, public_wechat_link


class TransportTests(unittest.TestCase):
    def test_document_receipt_must_bind_source_and_verify_attribution(self):
        account = "某公众号"
        url = "https://mp.weixin.qq.com/s?__biz=ABCDE&mid=123&idx=1&sn=" + "a"*32
        title = "技术文章中的详细介绍与案例"
        body = ("这是从公开来源读回的文章内容，包含案例与实验的具体步骤。\n\n" * 12)
        file = {"type":"document","title":title,"content":body,"links":[{"rel":"open_in_browser","href":"https://youmind.com/boards/abc"}],"metadata":{"content":{"line_count":24}}}
        candidate = {"url":url,"title":title,"attribution":"historical_account_biz","expected_biz":"ABCDE"}
        self.assertEqual(inspect_article(account,candidate,file)["status"],"needs_review")
        self.assertEqual(inspect_article(account,candidate,file,bound_url=url)["status"],"verified")
        for candidate2,file2 in ((dict(candidate,expected_biz="WRONG"),file),
                                 (candidate,dict(file,title="微信公众平台",content="完成验证后即可继续访问"+body)),
                                 (candidate,dict(file,links=[{"rel":"original","href":"https://example.org/other"}])),
                                 (candidate,dict(file,title="标题不匹配")),
                                 (dict(candidate,attribution="unverified"),dict(file,content=account+body))):
            self.assertEqual(inspect_article(account,candidate2,file2,bound_url=url)["status"],"needs_review")
        short="https://mp.weixin.qq.com/s/verifiedExample"
        archive={short:(account,title,fingerprint(body))}
        with patch("youmind_client.HISTORICAL_BODIES",archive):
            c = {"url":short,"title":title}
            self.assertEqual(inspect_article(account,c,file,bound_url=short)["status"],"verified")
            self.assertEqual(inspect_article(account,c,dict(file,content=body+"换掉内容"),bound_url=short)["status"],"needs_review")
            self.assertEqual(inspect_article("不同公众号",c,file,bound_url=short)["status"],"needs_review")

    def test_all_three_archive_fingerprints_are_required_for_bound_documents(self):
        self.assertEqual(len(HISTORICAL_BODIES),3)
        self.assertEqual(fingerprint("正文<br />段落"),fingerprint("正文\n段落"))
        for url,(author,title,digest) in HISTORICAL_BODIES.items():
            candidate = {"url":url,"title":title,"attribution":"historical_account_biz","expected_biz":"Mzg2MzcyODQ5MQ=="}
            doc = {"type":"document","title":title,"content":"用于回归测试的合成正文。" * 60}
            with self.subTest(title=title), patch("youmind_client.fingerprint",return_value=digest):
                self.assertEqual(inspect_article(author,candidate,doc,bound_url=url)["status"],"verified")
                self.assertEqual(inspect_article(author,candidate,doc,bound_url="https://mp.weixin.qq.com/s/Other")["status"],"needs_review")
                self.assertEqual(inspect_article("另一公众号",candidate,doc,bound_url=url)["status"],"needs_review")
                self.assertEqual(inspect_article(author,candidate,dict(doc,authors=[{"name":"另一作者"}]),bound_url=url)["status"],"needs_review")
            self.assertEqual(inspect_article(author,candidate,doc,bound_url=url)["status"],"needs_review")

    def test_chksm_public_id(self):
        base = "https://mp.weixin.qq.com/s?__biz=ABCDE&mid=123&idx=1&sn=" + "a"*32
        url=base+"&chksm=ABCDEF012345&pass_ticket=SECRET"
        self.assertEqual(public_wechat_link(url),base+"&chksm=ABCDEF012345")
        self.assertEqual(identity(base),identity(url))
        self.assertEqual(public_wechat_link(base+"&chksm=invalid-checksum"),base)

    def test_fixed_tls_create_is_not_retried_and_errors_are_sanitized(self):
        client = YouMind("test-key", time.monotonic() + 10)
        self.addCleanup(client.close)
        self.assertFalse(client.session.trust_env)
        self.assertEqual(client.session.get_adapter("https://youmind.com").max_retries.total, 0)
        for error, code in [
            (requests.ConnectionError("network secret"), "connection"),
            (requests.exceptions.ProxyError("proxy secret"), "proxy"),
            (requests.exceptions.SSLError("tls secret"), "tls"),
            (requests.Timeout("timeout secret"), "timeout"),
        ]:
            with self.subTest(code=code), patch.object(client.session, "post", side_effect=error) as post:
                with self.assertRaises(ProviderError) as caught:
                    client.create("https://mp.weixin.qq.com/s/Example")
                self.assertEqual(caught.exception.code, code)
                self.assertNotIn("secret", str(caught.exception))
                post.assert_called_once()
                self.assertEqual(post.call_args.args[0], "https://youmind.com/openapi/v1/createFileByUrl")
                self.assertTrue(post.call_args.kwargs["verify"])
                self.assertFalse(post.call_args.kwargs["allow_redirects"])

    def test_provider_quota_and_denied_search_are_distinct(self):
        client = YouMind("test-key", time.monotonic() + 10)
        self.addCleanup(client.close)
        for status, op, code in [(402,"createFileByUrl","quota"), (401,"webSearch","authentication"),
                                 (403,"webSearch","search_denied"), (429,"getFile","rate_limit")]:
            response = MagicMock()
            response.__enter__.return_value.status_code = status
            with self.subTest(status=status), patch.object(client.session, "post", return_value=response) as post:
                with self.assertRaises(ProviderError) as caught:
                    client.call(op,{})
                self.assertEqual(caught.exception.code,code)
                post.assert_called_once()
