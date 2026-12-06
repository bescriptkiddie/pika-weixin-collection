from unittest import TestCase
from unittest.mock import MagicMock, patch

import requests
from public_reader import MAX_BYTES, parse_wechat_page, read_wechat_article


URL="https://mp.weixin.qq.com/s/abcdef123456"
ITEM={"url":URL,"title":"候选标题"}
TEXT="社区志愿者记录了每周读书活动的内容，整理了一份实践记录。"
PUB="测试出版社"


def article(body=None, *, publisher=PUB,author="现场记者",extra="",title="周末读书活动实践记录",style=""):
    content=body if body is not None else "<section><p>"+TEXT*3+"</p><p>"+TEXT*2+"</p></section>"
    return f"""<html><head><title>{title}</title></head><body>{extra}
        <h1 id="activity-name">{title}</h1>
        <div id="meta_content"><span id="js_author_name">{author}</span><a id="js_name">{publisher}</a></div>
        <div id="js_content" style="{style}">{content}</div></body></html>""".encode()


def get_page(html):
    return parse_wechat_page(PUB,ITEM,html,URL)


def response(code=200,body=b"",**headers):
    value=MagicMock()
    reply=value.__enter__.return_value
    reply.status_code=code
    reply.headers={"Content-Type":"text/html; charset=utf-8",**headers}
    reply.iter_content.return_value=[body]
    return value


class ReaderTests(TestCase):
    def test_visible_body_and_publisher_are_independent_of_author(self):
        page=article("<section><p>"+TEXT*4+"</p><p>结尾。<script>SECRET</script></p><div hidden>hidden text</div></section>")
        r=get_page(page)
        self.assertEqual((r["status"],r["publisher"],r["author"]),("verified",PUB,"现场记者"))
        self.assertEqual(r["content"],TEXT*4+"\n\n结尾。")
        wrong=get_page(article(publisher="其他名称",author=PUB))
        self.assertEqual(wrong["status"],"needs_review")
        self.assertFalse(wrong["content"])
        self.assertFalse(get_page(article(publisher=""))["content"])

    def test_complete_short_article_image_and_placeholder(self):
        short = "今天小组把昨天的采访笔记整理好了，留给下周来访的同学。"
        r = get_page(article(body="<p>"+short+"</p>",extra=f'<meta property="og:description" content="{short}">'))
        self.assertEqual((r["status"],r["content"]),("verified",short))
        for fragment in ('<p><img src="https://example.org/image"></p>', '<p>敬请期待……</p>', '<p>正在加载</p>'):
            self.assertEqual(get_page(article(body=fragment))["status"],"needs_review")
        with patch.object(requests.Session,"get") as fetch:
            self.assertFalse(read_wechat_article(PUB,ITEM,deadline=0)["attempted"])
            fetch.assert_not_called()

    def test_access_gates_blocked(self):
        for extra in ("<p>当前环境异常，请完成验证后继续访问</p>",'<form id="verify_form"></form>',
                      "<h2>该内容已被发布者删除</h2>","<p>登录后才能阅读全文</p>","<div>付费阅读全文</div>"):
            with self.subTest(extra=extra):
                r=get_page(article(extra=extra))
                self.assertEqual((r["status"],r["content"]),("failed",""))
        r=get_page(article(extra="<p>环境异常</p>"))
        self.assertTrue(r["stop_source"])
        hidden=get_page(article(style="display: none"))
        self.assertFalse(hidden["content"])
        text=get_page(article("<p>"+TEXT*4+"</p><p>付费后阅读全部内容</p>"))
        self.assertEqual(text["status"],"failed")
        # A discussion of verification in a full article is not a page challenge.
        self.assertEqual(get_page(article("<p>系统提示环境异常的原因："+TEXT*4+"</p>"))["status"],"verified")

    def test_summary_reprint_and_canonical_conflict(self):
        for doc in (article(title="【摘要】示例"), article(body="本文转载自 另一作者。"+TEXT*6),
                    article(extra='<meta property="og:url" content="https://mp.weixin.qq.com/s/otherArticle">'),
                    article(body="只有四个字"), b"<html><meta name='description' content='summary'></html>"):
            with self.subTest(case=doc[:40]):
                value=get_page(doc)
                self.assertFalse(value["content"])
                self.assertEqual(value["status"],"needs_review")

    def test_transport_is_single_request_on_challenge_or_private_redirect(self):
        for answer,stop in ((response(302,Location="https://mp.weixin.qq.com/mp/wappoc_appmsgcaptcha?token=test"),True),
                            (response(302,Location="https://127.0.0.1/x"),False),(response(403),True),(response(429),True),
                            (response(200,article(extra="<span>环境异常</span>")),True)):
            with self.subTest(stop=stop),patch.object(requests.Session,"get",return_value=answer) as fetch:
                r=read_wechat_article(PUB,ITEM)
                fetch.assert_called_once()
                self.assertTrue(r["attempted"])
                self.assertTrue(fetch.call_args.kwargs["verify"])
                self.assertFalse(fetch.call_args.kwargs["allow_redirects"])
                self.assertEqual((r["status"],r["stop_source"],r["content"]),("failed",stop,""))

    def test_permitted_official_redirect_and_size_limit(self):
        long="https://mp.weixin.qq.com/s?__biz=ABCDE&mid=123&idx=1&sn="+"a"*32
        with patch.object(requests.Session,"get",side_effect=[response(302,Location=long),response(200,article())]) as fetch:
            r=read_wechat_article(PUB,ITEM)
            self.assertEqual((fetch.call_count,r["status"],r["url"],r["source_url"]),(2,"verified",URL,long))
        with patch.object(requests.Session,"get",return_value=response(200,b"a"*(MAX_BYTES+1))):
            self.assertFalse(read_wechat_article(PUB,ITEM)["content"])
        with patch.object(requests.Session,"get",side_effect=requests.Timeout) as fetch:
            self.assertFalse(read_wechat_article(PUB,ITEM)["content"])
            fetch.assert_called_once()

    def test_reject_unsafe_and_strip_private_query_before_get(self):
        for url in ("http://mp.weixin.qq.com/s/abcdef123","https://localhost/s/abcdef123",
                    "https://mp.weixin.qq.com@evil.example/s/abcdef123", "https://mp.weixin.qq.com/mp/wappoc_appmsgcaptcha"):
            with patch.object(requests.Session,"get") as fetch:
                self.assertEqual(read_wechat_article(PUB,{"url":url})["status"],"failed")
                fetch.assert_not_called()
        with patch.object(requests.Session,"get",return_value=response(200,article())) as fetch:
            r=read_wechat_article(PUB,{"url":URL+"?pass_ticket=secret"})
            self.assertEqual(r["status"],"verified")
            self.assertEqual(fetch.call_args.args[0],URL)
