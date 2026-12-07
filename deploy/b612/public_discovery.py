"""Find original WeChat article links from public search, keeping attribution evidence."""
import json
import re
import shutil
import subprocess
from html import unescape
from itertools import islice
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from lxml import etree, html

# Only these ordinary publication pages may be fetched. Search results never
# choose the network host of an unrestricted fetch, even through HTTP redirects.
PUBLISHER_PATHS = {
    "www.huxiu.com": re.compile(r"/article/[0-9]+[.]html"),
    "www.woshipm.com": re.compile(r"/[a-zA-Z0-9_-]+/[0-9]+[.]html"),
    "www.aixq.cn": re.compile(r"/[0-9]+(?:[.]html|/)?"),
}
SOURCE_LABEL = r"(?:本文(?:来自|转载自)|文章来源|原文来自|内容来源|首发于|来源|转自|来自|首发)"
WX_LABEL = r"(?:微信公众[号平]台?|微信公众号|公众号|微信号)?"
SOURCE_RANK = {"publisher_source": 0, "historical_verified_link": 1, "public_directory": 2,
               "historical_source_lead": 3, "public_search": 4}
HISTORICAL_BIZ = {"叶小钗": "Mzg2MzcyODQ5MQ=="}
# 2026-09-16 local research receipts, with the original links and their provenance.
HISTORICAL_LINKS = {
    "叶小钗": [
        (
            'OpenClaw 创始人吹的 Loop 工程到底是个撒？不用写提示词了？',
            'https://mp.weixin.qq.com/s?__biz=Mzg2MzcyODQ5MQ%3D%3D&chksm=cf6fdf0d1428d7f3f75202c5480916244750485d5e61b62591791737776be0202f96b90e604b&idx=1&mid=2247502582&sn=4a56c8e420950ce86c3f1594199f136c',
            'https://www.huxiu.com/article/4868924.html',
        ),
        (
            'AI 把代码写快了10倍，为什么交付只快了18%？',
            'https://mp.weixin.qq.com/s?__biz=Mzg2MzcyODQ5MQ%3D%3D&chksm=cf4172c67ae60fe28886af48b84206c4125a1068009649e8fe8093e016e16179063bfe55fada&idx=1&mid=2247503327&sn=bfd389ee8ee9e202e1d7bf7e5e5d031e',
            'https://www.huxiu.com/article/4877517.html',
        ),
        (
            '当 WorkBuddy 接入 Jonex：本体论让企业 Agent 开始真正理解业务',
            'https://mp.weixin.qq.com/s/QwKRfirqYWaHHjYJDvvUBQ',
            'https://mp.weixin.qq.com/s/QwKRfirqYWaHHjYJDvvUBQ',
        ),
        (
            '瑟瑟发抖，WorkBuddy 培训结束后，老板开始用 AI Coding 亲自做产品了',
            'https://mp.weixin.qq.com/s?__biz=Mzg2MzcyODQ5MQ%3D%3D&chksm=cf6394b45ee152f6e6dda4ab5258685e364cbb003e5172896f799efb1e5e2d0f09c888643816&idx=1&mid=2247503922&sn=3e8b57e6dcef35d66581d5265d617858',
            'https://www.huxiu.com/article/4886006.html?type=text',
        ),
    ],
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def public_read(url, max_bytes=2_000_000):
    parts = safe_parts(url)
    fixed_apis = {("cn.bing.com", "/search"), ("www.bing.com", "/search"), ("api.github.com", "/search/issues")}
    if not parts or ((parts.hostname, parts.path) not in fixed_apis and not publisher_page(url)):
        raise ValueError("unsupported public source")
    request = Request(url, headers={"User-Agent": "WXCollect/1.0 (public article discovery)"})
    with build_opener(NoRedirect()).open(request, timeout=7) as response:
        body = response.read(max_bytes + 1)
    if len(body) > max_bytes:
        raise ValueError("public page too large")
    return body


def safe_parts(value):
    if not isinstance(value, str) or len(value) > 4096 or re.search(r"[\x00-\x20\\\x7f]", value):
        return None
    try:
        parts = urlsplit(value)
        if parts.scheme != "https" or parts.username is not None or parts.password is not None or parts.port is not None:
            return None
        if parts.netloc.lower() != parts.hostname:
            return None
        return parts
    except ValueError:
        return None


def canonical_article(value):
    parts = safe_parts(value)
    if not parts or parts.hostname != "mp.weixin.qq.com":
        return ""
    if re.fullmatch(r"/s/[A-Za-z0-9_-]{8,128}", parts.path):
        return "https://mp.weixin.qq.com" + parts.path
    if parts.path != "/s":
        return ""
    try:
        query = parse_qs(parts.query, keep_blank_values=True, max_num_fields=100)
    except ValueError:
        return ""
    identity = {}
    for key, pattern in (("__biz", r"[A-Za-z0-9+/=_-]{5,128}"), ("mid", r"[0-9]{1,20}"),
                         ("idx", r"[0-9]{1,5}"), ("sn", r"[0-9a-fA-F]{32}")):
        values = query.get(key, [])
        if len(values) != 1 or not re.fullmatch(pattern, values[0]):
            return ""
        identity[key] = values[0]
    checksums = query.get("chksm", [])
    if len(checksums) == 1 and re.fullmatch(r"[0-9a-fA-F]{8,128}", checksums[0]):
        identity["chksm"] = checksums[0]
    return "https://mp.weixin.qq.com/s?" + urlencode(identity)


def article_identity(url):
    """Key for an already validated URL; sn and chksm describe a link version."""
    parts = urlsplit(url)
    if parts.path != "/s":
        return ("short", parts.path)
    fields = parse_qs(parts.query)
    return ("long", fields["__biz"][0], fields["mid"][0], fields["idx"][0])


def publisher_page(value):
    parts = safe_parts(value)
    if parts and parts.hostname in PUBLISHER_PATHS and PUBLISHER_PATHS[parts.hostname].fullmatch(parts.path):
        return urlunsplit(("https", parts.hostname, parts.path, "", ""))
    return ""


def publisher_links(account, document):
    doc = html.fromstring(document, parser=html.HTMLParser(encoding="utf-8", no_network=True, recover=True))
    account_label = re.compile(SOURCE_LABEL + r"[:：]?" + WX_LABEL + r"[:：「“]?" + re.escape(account)
                               + r"(?=$|[\s，。；：:、,;（(「」“”《》])")
    title = " ".join(doc.xpath("string(//title)").split())[:240]
    for a in doc.xpath("//a[@href]"):
        url = canonical_article(a.get("href"))
        if not url:
            continue
        parent = a.getparent()
        text = "".join(a.itertext()).strip()
        for _ in range(2):
            if parent is None:
                break
            line = " ".join("".join(parent.itertext()).split())
            # Bind the link to the author/source statement, not another link in
            # the same paragraph or a related article in the page footer.
            if len(line) <= 350 and account_label.search(re.sub(r"\s*([:：])\s*", r"\1", line).replace(" ", "")):
                only_link = len(parent.xpath(".//a[@href]")) == 1
                if text == account or (only_link and text in {"原文", "原文链接", "查看原文", "微信公众号", "来源"}):
                    yield url, title
                    break
            parent = parent.getparent()


def bing_search(query):
    params = urlencode({"q": query, "format": "rss", "setlang": "zh-Hans"})
    last_err = None
    for host in ("cn.bing.com", "www.bing.com"):
        try:
            uri = f"https://{host}/search?{params}"
            root = etree.fromstring(public_read(uri, 512_000), parser=etree.XMLParser(resolve_entities=False, no_network=True))
            if root.tag != "rss":
                raise ValueError("invalid search response")
            return [{"url": row.findtext("link"), "title": row.findtext("title"), "description": row.findtext("description")}
                    for row in root.findall("./channel/item")]
        except Exception as exc:
            last_err = exc
    raise last_err or ValueError("invalid search response")


def cli_search(query):
    output = subprocess.run(["youmind", "call", "webSearch", json.dumps({"query": query}, ensure_ascii=False)],
                            capture_output=True, check=True, timeout=35)
    return json.loads(output.stdout)


def search_rows(payload):
    # YouMind webSearch returns {providerId, results:[{url,title,description}]}.
    if isinstance(payload, dict):
        if isinstance(payload.get("data"), dict) and "results" not in payload:
            payload = payload["data"]
        payload = payload.get("results")
    if not isinstance(payload, list):
        raise ValueError("invalid search response")
    return [row for row in payload[:30] if isinstance(row, dict)]


def directory_links(account):
    # A public submission is a lead. Require its account-name field, since
    # search also returns unrelated submissions that mention a name in prose.
    args = {"q": f'repo:ttttmr/Wechat2RSS "{account}" is:issue', "per_page": 12}
    data = json.loads(public_read("https://api.github.com/search/issues?" + urlencode(args), 800_000))
    if not isinstance(data.get("items"), list):
        raise ValueError("invalid directory response")
    for item in data["items"][:12]:
        evidence = item.get("html_url", "")
        if not re.fullmatch(r"https://github[.]com/ttttmr/Wechat2RSS/issues/[0-9]+", evidence):
            continue
        body = (item.get("body") or "")[:60_000]
        fields = re.split(r"^#{2,4} +([^\r\n]+)\r?$", body, flags=re.M)
        sections = {k.strip(): v.strip() for k, v in zip(fields[1::2], fields[2::2])}
        if sections.get("公众号名称") != account:
            continue
        article_lines = sections.get("文章地址") or sections.get("文章链接") or ""
        for line in article_lines.splitlines():
            for match in re.finditer(r"https://mp[.]weixin[.]qq[.]com/s(?:[/?][A-Za-z0-9_~=%&;/+?\-]+)", line):
                url = canonical_article(unescape(match.group()))
                if url:
                    title = line[match.end():].strip(" 　()（）-：:，、[]")
                    yield url, title[:160], evidence


def historical_rows(account, prior_candidates):
    """The caller supplies account-scoped records from the current member's store."""
    for row in islice(prior_candidates, 32):
        if not isinstance(row, dict) or row.get("account") != account:
            continue
        original = canonical_article(row.get("url"))
        evidence = publisher_page(row.get("evidence_url"))
        if not original:
            continue
        if row.get("status") == "verified" and account in (row.get("publisher"), row.get("author")):
            provenance = "previous_verified_publisher" if row.get("publisher") == account else "previous_verified_author"
            yield row.get("title"), original, evidence or original, provenance
        elif evidence and ((row.get("source"), row.get("attribution")) in {
                    ("publisher_source", "publisher_source_anchor"),
                    ("historical_source_lead", "previous_publisher_anchor")}):
            # The anchor was seen in a past job. This is not evidence that its body was acquired.
            yield row.get("title"), original, evidence, "previous_publisher_anchor"
    for title, raw_url, evidence in HISTORICAL_LINKS.get(account, []):
        yield title, canonical_article(raw_url), evidence, "historical_account_biz"


def discover_articles(account, *, search=None, limit=12, directory=directory_links, builtin_only=False,
                      prior_candidates=(), known_body_urls=()):
    """Return candidates and evidence, never equating a search hit with a verified author."""
    if not isinstance(account, str) or not 1 <= len(account.strip()) <= 100 or re.search(r"[\x00-\x1f\x7f]", account):
        raise ValueError("请输入有效公众号名称")
    account = account.strip()
    limit = max(1, min(30, int(limit)))
    queries = [f'"{account}" 微信公众号 site:mp.weixin.qq.com/s', f'"{account}" 微信公众号 原文 来源']
    providers = []
    if not builtin_only and (search is not None or shutil.which("youmind")):
        providers.append(("YouMind", search or cli_search))
    providers.append(("Bing", bing_search))
    candidates, warnings, inspected = {}, [], set()
    restricted_hosts = set()
    observed_anchors = set()
    readable_pages = set()
    historical = list(historical_rows(account, prior_candidates))
    old_ids = {article_identity(url) for _, url, _, _ in historical if url}
    source_status = {"YouMind": "skipped", "Bing": "skipped"}
    completed = 0
    had_error = False

    def add(url, title, source, evidence, attribution, biz=None, provider=None):
        if biz and "/s?" in url and parse_qs(urlsplit(url).query).get("__biz") != [biz]:
            return
        item = {"url": url, "title": str(title or "")[:240], "source": source, "evidence_url": evidence,
                "attribution": attribution, "expected_biz": biz, "discovery_provider": provider}
        key = article_identity(url)
        previous = candidates.get(key)
        if previous is None:
            candidates[key] = item
            return
        preferred, other = previous, item
        if SOURCE_RANK[source] < SOURCE_RANK[previous["source"]]:
            preferred, other = item, previous
        # Keep a checksum only when it was published with this exact sn.
        # Never synthesize a new URL by splicing fields from different versions.
        preferred_fields = parse_qs(urlsplit(preferred["url"]).query)
        other_fields = parse_qs(urlsplit(other["url"]).query)
        if ("chksm" not in preferred_fields and "chksm" in other_fields
                and preferred_fields.get("sn") == other_fields.get("sn")):
            preferred["url"] = other["url"]
        candidates[key] = preferred

    def read_source(page):
        hostname = urlsplit(page).hostname
        if page in inspected or hostname in restricted_hosts or len(inspected) >= (10 if builtin_only else 5):
            return []
        inspected.add(page)
        try:
            document = public_read(page)
            # Ordinary publisher pages sometimes serve a verification interstitial with HTTP 200.
            # Stop using this host for the run without attempting to complete the challenge.
            lower = document[:20000].lower()
            if (any(marker in lower for marker in (b"cf-chl-", b"checking your browser",
                                                    b"captcha-delivery.com", b"<title>just a moment"))
                    or (b"captcha" in lower and "访问验证".encode() in lower)):
                restricted_hosts.add(hostname)
                warnings.append("部分公开刊载页需要访问验证。")
                return []
            links = list(publisher_links(account, document))
            readable_pages.add(page)
            observed_anchors.update(article_identity(url) for url, _ in links)
            return links
        except HTTPError as exc:
            if exc.code in (401, 403, 429):
                restricted_hosts.add(hostname)
            warnings.append("部分公开刊载页无法读取。")
        except (ValueError, OSError, etree.Error):
            warnings.append("部分公开刊载页无法读取。")
        return []

    # If a provider rejects the request, do not query that endpoint again for
    # this run. The next provider only handles searches that are still pending.
    for engine, lookup in providers:
        if completed == len(queries):
            break
        provider_count = 0
        for query in queries[completed:]:
            try:
                rows = search_rows(lookup(query))
            except Exception:
                source_status[engine] = "partial" if provider_count else "unavailable"
                warnings.append(f"{engine} 公开检索未完成。")
                had_error = True
                break
            provider_count += 1
            completed += 1
            source_status[engine] = "ok"
            for row in rows:
                direct = canonical_article(row.get("url"))
                if direct:
                    add(direct, row.get("title"), "public_search", direct, "unverified",
                        HISTORICAL_BIZ.get(account), engine)
                    continue
                page = publisher_page(row.get("url"))
                if page:
                    for url, title in read_source(page):
                        add(url, title, "publisher_source", page, "publisher_source_anchor",
                            HISTORICAL_BIZ.get(account), engine)

    primary_hits = len(candidates)
    directory_status = "skipped"
    if builtin_only or had_error or not any(c["source"] == "publisher_source" for c in candidates.values()):
        try:
            for url, title, evidence in directory(account):
                add(url, title, "public_directory", evidence, "directory_submission", HISTORICAL_BIZ.get(account), "GitHub")
            directory_status = "ok"
        except (ValueError, OSError, TypeError):
            warnings.append("公开推荐目录暂不可用。")
            directory_status = "unavailable"
    live_ids = set(candidates)
    for title, url, evidence, attribution in historical:
        if url:
            kind = "historical_source_lead" if attribution == "previous_publisher_anchor" else "historical_verified_link"
            add(url, title, kind, evidence, attribution, HISTORICAL_BIZ.get(account), "历史归档")
    # Only a fresh, matching source anchor counts as a live result. Mark already
    # known links separately so rediscovery cannot be mistaken for a new article.
    if builtin_only:
        for _, _, evidence, _ in historical:
            page = publisher_page(evidence)
            if not page:
                continue
            for url, title in read_source(page):
                key = article_identity(url)
                add(url, title, "publisher_source", page, "publisher_source_anchor",
                    HISTORICAL_BIZ.get(account), "公开刊载页")
                if key in candidates:
                    live_ids.add(key)
    if builtin_only:
        # A directory may successfully report no matches. A confirmed anchor
        # fetched in this run is live evidence even if both indexes failed.
        responded = completed > 0 or directory_status == "ok" or bool(live_ids)
        incomplete = had_error or directory_status == "unavailable" or readable_pages != inspected
        status = "unavailable" if not responded else "partial" if incomplete else "ok"
    else:
        status = "unavailable" if not completed else "partial" if had_error else "ok"
    attempted = [provider for provider, state in source_status.items() if state != "skipped"]
    if len(attempted) > 1 and source_status["Bing"] == "ok":
        warnings.append("已使用 Bing 完成后备公开检索。")
    source_status["GitHub"] = directory_status
    cached_ids = set()
    for stored_url in known_body_urls:
        url = canonical_article(stored_url)
        if url:
            cached_ids.add(article_identity(url))

    def selection_order(key):
        if key in cached_ids:
            priority = 2
        elif key in live_ids:
            priority = 0
        else:
            priority = 1
        return priority, SOURCE_RANK[candidates[key]["source"]]

    ranked = []
    for key in sorted(candidates, key=selection_order)[:limit]:
        item = candidates[key]
        ranked.append(item)
        item["found_in_current_search"] = key in live_ids
        item["historical_evidence_refreshed"] = key in old_ids and key in observed_anchors
    return {"candidates": ranked, "search_status": status, "search_provider": " / ".join(attempted), "source_status": source_status,
            "primary_search_candidates": primary_hits, "directory_status": directory_status,
            "live_candidate_count": len(live_ids), "warnings": list(dict.fromkeys(warnings))}
