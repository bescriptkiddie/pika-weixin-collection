"""Bounded calls to the YouMind file and public-search APIs used by this worker."""
from __future__ import annotations

import json
import os
import re
import stat
import time
import unicodedata
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qs, urlsplit

import requests
from audit import public_article_url

URL = "https://youmind.com/openapi/v1/"
ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
MAX_RESPONSE = 6 * 1024 * 1024
ERRORS = {
    "unconfigured": "当前站内账号尚未配置可读的 YouMind 密钥。",
    "search_denied": "YouMind 公开检索入口拒绝了本次请求。",
    "forbidden": "YouMind 未允许读取或写入此资料。",
    "authentication": "当前账号的 YouMind 密钥未通过验证。",
    "quota": "YouMind 额度不足，未能完成这次请求。",
    "rate_limit": "YouMind 提示请求频率受限。",
    "timeout": "YouMind 读取超时。",
    "connection": "服务器未能连接 YouMind 官方 API。",
    "proxy": "服务器配置的 YouMind 专用代理不可用。",
    "tls": "服务器未能验证 YouMind 的 HTTPS 安全连接。",
    "provider": "YouMind 请求未完成。",
    "size": "YouMind 返回内容超出本次读取上限。",
}
FATAL = {"authentication", "forbidden", "quota", "rate_limit", "unconfigured"}


class ProviderError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(ERRORS[code])


KEY_PATTERN = re.compile(r"sk-ym-[A-Za-z0-9_.=-]{8,500}")


def member_key_path():
    return Path.home() / ".config" / "wxcollect" / "youmind.key"


def save_member_key(key):
    if os.environ.get("WX_PUBLIC_YOUMIND_KEY_FILE"):
        raise PermissionError("此账号的密钥由部署配置管理")
    if not isinstance(key, str) or not KEY_PATTERN.fullmatch(key.strip()):
        raise ValueError("请输入有效的 YouMind API Key")
    path = member_key_path()
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    path.parent.chmod(0o700)
    tmp = None
    try:
        with NamedTemporaryFile(mode="w", encoding="ascii", dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            f.write(key.strip() + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


def worker_key():
    path = os.environ.get("WX_PUBLIC_YOUMIND_KEY_FILE") or str(member_key_path())
    if not path or not os.path.isabs(path):
        raise ProviderError("unconfigured")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            mode = os.fstat(fd).st_mode
            if not stat.S_ISREG(mode) or mode & 0o027:
                raise ProviderError("unconfigured")
            key = f.read(1025).strip().decode("ascii")
        if not KEY_PATTERN.fullmatch(key):
            raise ProviderError("unconfigured")
        return key
    except (OSError, UnicodeError, ValueError):
        raise ProviderError("unconfigured") from None


def public_wechat_link(url):
    clean = public_article_url(url)
    if clean and "/s?" in clean:
        try:
            checksum = parse_qs(urlsplit(url).query, max_num_fields=100).get("chksm", [])
        except ValueError:
            return clean
        if len(checksum) == 1 and re.fullmatch(r"[0-9a-fA-F]{8,128}", checksum[0]):
            return clean + "&chksm=" + checksum[0]
    return clean


def identity(url):
    clean = public_article_url(url)
    if not clean:
        return ""
    params = parse_qs(urlsplit(clean).query)
    if all(params.get(k) for k in ("__biz", "mid", "idx")):
        return "wx:" + ":".join(params[k][0] for k in ("__biz", "mid", "idx"))
    return clean


def article_id(url):
    return sha256(identity(url).encode()).hexdigest()[:32]


def norm(value):
    return "".join(unicodedata.normalize("NFKC", value).casefold().split())


# Original YouMind import receipt from 2026-09-16. Its independently recorded
# author, original URL and normalized body still matched the V3 getFile result
# on 2026-12-06, despite Markdown-formatting changes and removal of webpage metadata.
HISTORICAL_BODIES = {
    ("https://mp.weixin.qq.com/s?__biz=Mzg2MzcyODQ5MQ%3D%3D&mid=2247502582"
     "&idx=1&sn=4a56c8e420950ce86c3f1594199f136c"): (
        "叶小钗", "OpenClaw 创始人吹的 Loop 工程到底是个撒？不用写提示词了？",
        "9bf7809a201a6780722c18665026f5784954044a1ca035ff04468ea122784ac1",
    ),
    ("https://mp.weixin.qq.com/s?__biz=Mzg2MzcyODQ5MQ%3D%3D&mid=2247503327"
     "&idx=1&sn=bfd389ee8ee9e202e1d7bf7e5e5d031e"): (
        "叶小钗", "AI 把代码写快了 10 倍，为什么交付只快了 18%？",
        "ab8b4b9e2e993bdbc83d4268a4c76a896061947317c509e542a3a829761a993a",
    ),
    "https://mp.weixin.qq.com/s/QwKRfirqYWaHHjYJDvvUBQ": (
        "叶小钗", "当 WorkBuddy 接入 Jonex：本体论让企业 Agent 开始真正理解业务",
        "7f699ffd08cbf615ce1e43627ea87df50d5ce961cf24313cc5488a56086f3864",
    )
}


def fingerprint(body):
    text = re.sub(r"<br\s*/?\s*>", "", body, flags=re.IGNORECASE)
    text = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = "".join(c for c in unicodedata.normalize("NFKC",text) if c.isalnum()).casefold()
    return sha256(text.encode()).hexdigest()


def file_sources(file):
    page = file.get("webpage")
    page = page if isinstance(page,dict) else {}
    meta = file.get("metadata")
    meta = meta if isinstance(meta,dict) else {}
    content = meta.get("content")
    content = content if isinstance(content,dict) else {}
    values = [page.get("url"),page.get("normalizedUrl"),file.get("url")]
    for fields in (meta,content):
        values.extend(fields.get(k) for k in ("source_url","original_url","canonical_url","sourceUrl","originalUrl"))
    for link in (file.get("links") or []):
        if isinstance(link,dict) and link.get("rel") in ("source","original","canonical","source_url","original_url"):
            values.append(link.get("href"))
    return [u for u in values if isinstance(u,str) and u.startswith(("http://","https://"))]


class YouMind:
    def __init__(self, key, deadline):
        self.session = requests.Session()
        self.session.trust_env = False
        proxy = os.environ.get("WX_PUBLIC_YOUMIND_PROXY")
        if proxy:
            try:
                destination = urlsplit(proxy)
                valid_proxy = destination.scheme in ("http","https") and destination.hostname
                destination.port  # reject non-numeric or out-of-range ports
            except ValueError:
                valid_proxy = False
            if not valid_proxy:
                raise ProviderError("proxy")
            self.session.proxies.update({"https":proxy})
        self.session.headers.update({"x-api-key": key, "Accept":"application/json"})
        self.deadline = deadline
        self.board = None
        self.files = {}
        self.group = None

    def close(self):
        self.session.close()

    def call(self, name, payload):
        if name not in ("getDefaultBoard","listFiles","createFileByUrl","getFile","webSearch"):
            raise ProviderError("provider")
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise ProviderError("timeout")
        try:
            with self.session.post(URL + name, json=payload, allow_redirects=False, verify=True, stream=True,
                                   timeout=(min(5, remaining), min(18, remaining))) as response:
                status = response.status_code
                if status >= 300:
                    raise ProviderError({401:"authentication", 403:"search_denied" if name == "webSearch" else "forbidden", 402:"quota",
                                         429:"rate_limit"}.get(status,"provider"))
                data = bytearray()
                for chunk in response.iter_content(65536):
                    if time.monotonic() >= self.deadline:
                        raise ProviderError("timeout")
                    data.extend(chunk)
                    if len(data) > MAX_RESPONSE:
                        raise ProviderError("size")
                result = json.loads(data)
                if not isinstance(result, (list,dict)) or isinstance(result, dict) and result.get("error"):
                    raise ProviderError("provider")
                return result
        except requests.exceptions.SSLError:
            raise ProviderError("tls") from None
        except requests.exceptions.ProxyError:
            raise ProviderError("proxy") from None
        except requests.Timeout:
            raise ProviderError("timeout") from None
        except (requests.ConnectionError, requests.exceptions.ChunkedEncodingError):
            raise ProviderError("connection") from None
        except (requests.RequestException, ValueError):
            raise ProviderError("provider") from None

    def search(self, query):
        return self.call("webSearch", {"query":query, "category":"general"})

    def load_board(self):
        if self.board:
            return
        board = self.call("getDefaultBoard", {})
        board_id = board.get("id") if isinstance(board, dict) else None
        if not isinstance(board_id, str) or not ID.fullmatch(board_id):
            raise ProviderError("provider")
        listing = self.call("listFiles", {"boardId": board_id})
        if isinstance(listing, dict):
            listing = listing.get("data", listing)
        if isinstance(listing, dict):
            listing = (listing.get("files") or listing.get("items") or []) + (listing.get("groups") or [])
        if not isinstance(listing, list):
            raise ProviderError("provider")
        for file in listing:
            if not isinstance(file, dict) or not ID.fullmatch(str(file.get("id") or "")):
                continue
            sources = file_sources(file)
            for url in sources:
                if identity(url):
                    self.files[identity(url)] = file["id"]
            # Never request a different user's file by a stored provider ID.
            # Identify a legacy document only among this key's returned board items.
            if not sources and file.get("type") == "document" and isinstance(file.get("content"),str):
                for url, (_,title,digest) in HISTORICAL_BODIES.items():
                    if file.get("title") == title and fingerprint(file["content"]) == digest:
                        self.files[identity(url)] = file["id"]
            if file.get("type") == "group" and str(file.get("name") or file.get("title")).lower() == "inbox":
                self.group = file["id"]
        self.board = board_id

    def create(self, url):
        payload = {"boardId": self.board, "url": url}
        if self.group:
            payload["parentGroupId"] = self.group
        result = self.call("createFileByUrl", payload)
        file_id = result.get("id") if isinstance(result, dict) else None
        if not isinstance(file_id, str) or not ID.fullmatch(file_id):
            raise ProviderError("provider")
        return file_id

    def read(self, file_id):
        for attempt in range(6):
            if attempt:
                left = self.deadline - time.monotonic()
                if left <= 0:
                    break
                time.sleep(min(left, 2))
            file = self.call("getFile", {"id": file_id})
            if not isinstance(file, dict) or file.get("id") != file_id:
                raise ProviderError("provider")
            if file.get("status") in ("fetching","processing","pending","queued"):
                continue
            if file.get("status") in ("fetch-failed","failed","error"):
                raise ProviderError("provider")
            return file
        raise ProviderError("timeout")


def inspect_article(account, candidate, file, *, bound_url=None):
    """Only the body of a verified matching WeChat source can be persisted."""
    title = str(file.get("title") or "")[:500].strip()
    authors = [a["name"].strip() for a in (file.get("authors") or [])
               if isinstance(a, dict) and isinstance(a.get("name"), str) and a["name"].strip()]
    source_urls = file_sources(file)
    target_id = identity(candidate["url"])
    explicit_source = any(identity(u) == target_id for u in source_urls)
    bound = bool(target_id and identity(bound_url or "") == target_id)
    original = explicit_source or (not source_urls and bound)
    if not source_urls and original:
        source_urls = [bound_url]
    page = file.get("webpage") if isinstance(file.get("webpage"),dict) else {}
    body = file.get("content")
    body = body.strip() if isinstance(body, str) else ""
    plain = re.sub(r"!\[[^\]]*\]\([^)]+\)|https?://[^\s)]+|<[^>]{1,200}>", " ", body)
    words = re.findall(r"[\u3400-\u9fff]|[^\W_\u3400-\u9fff]+", plain)
    chars = sum(map(len, words))
    author = "、".join(authors)[:300]
    result = dict(title=title or str(candidate.get("title") or ""), author=author, word_count=len(words),
                  status="needs_review", reason="", content="")
    receipt = HISTORICAL_BODIES.get(public_article_url(candidate["url"]))
    legacy_match = (receipt and title == receipt[1] and bool(body) and fingerprint(body) == receipt[2])
    expected_title = norm(str(candidate.get("title") or ""))
    actual_title = norm(title)
    title_matches = (min(len(expected_title),len(actual_title)) >= 6
                     and (expected_title in actual_title or actual_title in expected_title))
    if file.get("type") not in ("article","document","webpage") or not original:
        reason = "YouMind 文件类型或返回的微信原链无法核对。"
    elif re.search(r"环境异常|验证后即可继续访问|访问过于频繁|完成验证后即可|请完成下方验证|该内容已被发布者删除",title+"\n"+plain[:400]) or title in {"微信公众平台", "微信测试", "验证", "访问验证","安全验证","访问受限","微信安全中心","微信公众平台测试"}:
        reason = "返回微信验证、测试或下架页面。"
    elif receipt and (norm(account) != norm(receipt[0]) or not legacy_match
                       or authors and norm(receipt[0]) not in {norm(a) for a in authors}):
        reason = "历史微信原文的署名或内容指纹不符，需独立确认。"
    elif not explicit_source and not legacy_match and not title_matches:
        reason = "文件缺少原始来源元数据，文章标题也无法与发现记录核对。"
    elif not title or chars < 200 or len(body.encode()) > 2 * 1024 * 1024:
        reason = "可读正文不足或超出读取上限。"
    elif re.search(r"^(?:[【\[（( ]*(?:转载|转发|摘编|摘要|内容提要|AI总结|AI摘要|文章摘要))", title) or re.search(
            r"(?:^|\n)\s*(?:[>#*\s]*)(?:本文[系为]?转载|转载自|原文转载自|文章来源[：:]|原文作者[：:]|本文转自|以下为(?:文章)?摘要|摘要[：:])",
            plain[:1500]) or any(norm(body) == norm(v) for group in (file,page) for k in ("summary","excerpt","abstract","description")
                           if isinstance((v := group.get(k)),str) and v):
        reason = "检测到转载、摘要或转述标记。"
    else:
        target = norm(account)
        publisher = str(page.get("siteName") or file.get("siteName") or "").strip()
        trusted_biz = candidate.get("expected_biz")
        matches_biz = trusted_biz and candidate.get("attribution") in ("publisher_source_anchor","historical_account_biz") and any(
            parse_qs(urlsplit(public_article_url(u or "")).query).get("__biz") == [trusted_biz] for u in source_urls)
        historical_author = receipt[0] if legacy_match else ""
        if authors and target not in {norm(a) for a in authors} and publisher and norm(publisher) not in (target,"微信公众平台",""):
            reason = "返回的作者及发布方与所选公众号不符。"
        elif target not in {norm(a) for a in authors} and norm(publisher) != target and not matches_biz and norm(historical_author) != target:
            reason = "原文元数据不足以确认所属公众号。"
        else:
            result.update(status="verified", author=author or historical_author or publisher or account,
                          reason="已核对历史原始回执与正文指纹。" if legacy_match else "已核对微信原链、可读正文及归属。",
                          content=body)
            return result
    result["reason"] = reason
    return result
