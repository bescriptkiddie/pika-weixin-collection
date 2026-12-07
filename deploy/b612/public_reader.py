"""Read explicitly public WeChat article HTML and verify its publishing account."""
from __future__ import annotations

import re
import time
import unicodedata
from urllib.parse import urljoin, urlsplit

from lxml import etree, html
import requests

from public_discovery import article_identity, canonical_article


MAX_BYTES = 5 * 1024 * 1024
BLOCKS = {"article", "blockquote", "br", "dd", "div", "dl", "dt", "figcaption", "h1", "h2",
          "h3", "h4", "h5", "h6", "hr", "li", "ol", "p", "pre", "section", "table", "td", "th", "tr", "ul"}
EXCLUDED = {"form", "iframe", "noscript", "object", "script", "style", "svg", "template"}
HIDDEN_STYLE = re.compile(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?)(?:\s*!important)?\s*(?:;|$)", re.I)
VERIFY = re.compile(r"环境异常|访问(?:过于频繁|操作频繁|异常)|(?:完成|进行|通过)(?:下方|安全|身份|人机)?验证后|滑动验证|verify (?:you are|that you are) human", re.I)
DELETED = re.compile(r"该(?:内容|文章)已被(?:发布者)?删除|此内容(?:因违规)?无法查看|此(?:文章|内容)已被屏蔽|此帐号已被屏蔽|已停止访问该页面")
PAY = re.compile(r"付费(?:后|可)(?:继续)?(?:阅读|查看)(?:全文|全部|剩余)|付费阅读全文|试读(?:部分)?已结束|支付后继续阅读|本篇内容(?:需|为)付费")
LOGIN = re.compile(r"(?:登录|登陆)后(?:可|才能|才可|继续)?(?:查看|阅读)|请先(?:登录|登陆)(?:微信)?(?:后|以)(?:查看|阅读)")
SUMMARY = re.compile(r"^\s*[【\[（(\s]*(?:AI\s*(?:摘要|总结)|文章摘要|内容提要|摘要[：:】\]])", re.I)
REPOST = re.compile(r"^\s*(?:[【\[（(]\s*(?:转载|转发|摘编)|(?:本文(?:系|为)?转载自|本文转自|转载自)[：:\s]?)")
PLACEHOLDER = re.compile(r"^(?:正文|正文暂无|暂无(?:内容|正文)?|敬请期待|加载中|正在加载|点击(?:下方)?(?:查看|阅读)原文|阅读全文|测试(?:文章|内容)?|占位(?:符)?)[。.!！…\s]*$",re.I)
WORD = re.compile(r"[\u3400-\u9fff]|[^\W_\u3400-\u9fff]+", re.UNICODE)


def normalized(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def result(url, title="", *, status="failed", reason="", stop=False):
    return {"url":url, "source_url":url, "title":title, "status":status, "publisher":"", "author":"",
            "word_count":0, "content":"", "body_source":"wechat_public_html", "reason":reason, "stop_source":stop, "attempted":False}


def hidden(node):
    return ("hidden" in node.attrib or node.get("aria-hidden","").lower() == "true"
            or HIDDEN_STYLE.search(node.get("style","")) is not None)


def page_text(root, *, skip=None):
    """Extract visible text once per node, retaining block boundaries."""
    chunks = []
    def walk(node):
        tag = node.tag
        if not isinstance(tag,str) or node is skip or tag in EXCLUDED or hidden(node):
            return
        if tag in BLOCKS:
            chunks.append("\n")
        if node.text:
            chunks.append(node.text)
        for child in node:
            walk(child)
            if child.tail:
                chunks.append(child.tail)
        if tag in BLOCKS:
            chunks.append("\n")
    walk(root)
    lines = [re.sub(r"[^\S\n]+", " ", line).strip() for line in "".join(chunks).replace("\u200b","").splitlines()]
    return "\n\n".join(line for line in lines if line)


def first_text(root, xpath):
    for node in root.xpath(xpath):
        if isinstance(node, str):
            text = node.strip()
        elif not any(hidden(e) for e in (node, *node.iterancestors())):
            text = " ".join(page_text(node).split())
        else:
            continue
        if text:
            return text
    return ""


def parse_wechat_page(account, candidate, data, source_url):
    requested = canonical_article(candidate.get("url"))
    source_url = canonical_article(source_url)
    out = result(requested, str(candidate.get("title") or "")[:500], status="needs_review")
    if not requested or not source_url or len(data) > MAX_BYTES:
        out.update(status="failed",reason="原链或响应大小无法核验")
        return out
    out.update(source_url=source_url, attempted=True)
    try:
        root = html.fromstring(data, parser=html.HTMLParser(encoding="utf-8", remove_comments=True, no_network=True))
    except (etree.Error, ValueError):
        out.update(status="failed",reason="公开页面不是可解析的文章 HTML")
        return out
    bodies = root.xpath('//*[@id="js_content"]')
    body = bodies[0] if len(bodies) == 1 else None
    title = first_text(root, '//*[@id="activity-name"]') or first_text(root, '//meta[@property="og:title"]/@content')
    # The site wrapper carries access notices. An article discussing verification or
    # subscriptions does not itself require verification or payment.
    shell = page_text(root, skip=body)
    gate = shell + "\n" + (title or first_text(root, "//title"))
    verify_node = root.xpath('//*[@id="verify_form" or @id="js_verify" or @id="js_wx_verify"]')
    if VERIFY.search(gate) or any(not any(hidden(e) for e in (n, *n.iterancestors())) for n in verify_node):
        out.update(status="failed",reason="微信要求安全验证，已停止访问该来源",stop_source=True)
        return out
    for pattern, reason in ((DELETED,"文章已删除、下架或不可公开查看"),(PAY,"微信提示原文需要付费"),
                            (LOGIN,"微信要求登录后阅读全文")):
        if pattern.search(gate):
            out.update(status="failed",reason=reason)
            return out
    if title:
        out["title"] = title[:500]
    if body is None or any(hidden(e) for e in (body, *body.iterancestors())):
        out["reason"] = "公开 HTML 未提供可见的唯一正文区域"
        return out
    # A canonical tag that explicitly points at a different known article signals a mismatch.
    for ref in root.xpath('//link[@rel="canonical"]/@href | //meta[@property="og:url"]/@content'):
        bound = canonical_article(ref)
        if bound and article_identity(bound) not in (article_identity(requested),article_identity(source_url)):
            # WeChat also publishes short/long aliases of the same article. Without a binding, defer.
            out["reason"] = "页面标注的原链与请求文章不一致"
            return out

    publisher = first_text(root, '//*[@id="js_name"]')
    if not publisher:
        publisher = first_text(root, '//*[@id="profileBt"]//*[contains(concat(" ",normalize-space(@class)," "), " rich_media_meta_link ")]')
    author = first_text(root, '//*[@id="js_author_name" or @id="js_author"]') or first_text(root, '//meta[@name="author"]/@content')
    if not author:
        author = first_text(root, '//*[@id="meta_content"]/span[not(@id) and contains(concat(" ",normalize-space(@class)," ")," rich_media_meta_text ") and not(*)]')
        if author in {"原创","转载","编辑","作者"}:
            author = ""
    out.update(publisher=publisher[:160],author=author[:160])
    if not publisher or (account and normalized(publisher) != normalized(account)):
        out["reason"] = "微信页面未明确标注发布公众号" if not publisher else "微信页面标注的发布公众号与所选账号不一致"
        return out
    text = page_text(body)
    words = WORD.findall(text)
    out["word_count"] = len(words)
    label = first_text(root,'//*[@id="copyright_logo" or @id="js_copyright_logo"]')
    last_lines = "\n".join(text.splitlines()[-4:])
    if PAY.search(last_lines) or LOGIN.search(last_lines):
        out.update(status="failed",reason="页面仅展示试读或需登录的片段")
    elif not title or title in {"微信公众平台","安全验证","微信测试"}:
        out["reason"] = "无法核对文章标题"
    elif SUMMARY.search(title) or SUMMARY.search(text[:120]):
        out["reason"] = "仅可确认摘要，未确认独立正文"
    elif REPOST.search(title) or REPOST.search(text[:200]) or "转载" in label:
        out["reason"] = "微信页标注为转载，无法确认为该账号原文"
    elif not words:
        out["reason"] = "原文没有可读文字，可能是纯图片或视频"
    elif PLACEHOLDER.fullmatch(text) or normalized(text) == normalized(title):
        out["reason"] = "正文区域只有占位提示或重复标题"
    elif (not re.search(r"[。！？.!?]", text)
          and not any(n.tag in ("p","section","blockquote","li","pre","td") and page_text(n).strip()
                      for n in body.iterdescendants() if isinstance(n.tag,str)
                      and not any(hidden(e) for e in (n, *n.iterancestors())))):
        out["reason"] = "页面只有零散文字，缺少可核实的正文段落"
    else:
        out.update(status="verified",reason="已核对微信原文页面、发布公众号和可见正文",content=text)
    return out


def read_wechat_article(account, candidate, *, deadline=None):
    """Perform only ordinary HTTPS requests to canonical public article URLs."""
    initial = canonical_article(candidate.get("url"))
    out = result(initial,str(candidate.get("title") or "")[:500])
    if not initial:
        out["reason"] = "仅支持公开微信文章原链"
        return out
    url = initial
    deadline = min(deadline if deadline is not None else float("inf"), time.monotonic()+20)
    try:
        with requests.Session() as session:
            session.trust_env = False
            session.headers.update({"User-Agent":"WXCollect-PublicReader/1.0","Accept":"text/html"})
            for hop in range(2):
                left = deadline - time.monotonic()
                if left <= 0:
                    raise requests.Timeout()
                session.cookies.clear()
                out["attempted"] = True
                with session.get(url, allow_redirects=False, verify=True, stream=True,
                                 timeout=(min(5,left),min(10,left))) as response:
                    code = response.status_code
                    if code in (401,403,429):
                        out.update(reason="微信限制当前公开请求，已停止访问该来源",stop_source=True)
                        return out
                    if code in (301,302,303,307,308):
                        target = urljoin(url,response.headers.get("Location",""))
                        try:
                            parts = urlsplit(target)
                        except ValueError:
                            out["reason"] = "微信返回无效跳转"
                            return out
                        if parts.hostname == "mp.weixin.qq.com" and re.search(r"captcha|verify|wappoc|wap_verify|/login",parts.path,re.I):
                            out.update(reason="微信要求安全验证或登录，已停止访问该来源",stop_source=True)
                            return out
                        following = canonical_article(target)
                        if not following or hop or following == url:
                            out["reason"] = "跳转目标不是可直接核实的微信原文"
                            return out
                        # Only a same-identity redirect or an official short -> full URL may be followed.
                        if article_identity(url) != article_identity(following) and not ("/s/" in url and "/s?" in following):
                            out["reason"] = "跳转指向不同文章"
                            return out
                        url = following
                        continue
                    if code != 200:
                        out["reason"] = f"微信公开页面返回 HTTP {code}"
                        return out
                    if response.headers.get("Content-Type","").split(";")[0].strip().lower() not in ("text/html","application/xhtml+xml"):
                        out["reason"] = "微信返回的内容类型不是文章 HTML"
                        return out
                    data = bytearray()
                    for chunk in response.iter_content(65536):
                        if time.monotonic() >= deadline:
                            raise requests.Timeout()
                        if len(data)+len(chunk)>MAX_BYTES:
                            out["reason"] = "公开页面超出读取上限"
                            return out
                        data.extend(chunk)
                    return parse_wechat_page(account,candidate,bytes(data),url)
    except requests.Timeout:
        out["reason"] = "读取微信公开页面超时"
    except (requests.RequestException,ValueError):
        out["reason"] = "服务器未能读取微信公开页面"
    return out
