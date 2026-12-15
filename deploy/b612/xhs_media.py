"""Xiaohongshu (小红书) collection, caching, spend guardrails, and $0 public hot-trend snapshot.

Dual-engine Monid routing + $0 public complement:
1. Primary low-cost engine: `everyinfra` ($0.005556 PER_CALL) for keyword search, creator search,
   creator timelines, and full note detail / comments when a full link with `xsec_token` is present.
2. App-protocol fallback & short-link engine: `tikhub` `app_v2` ($0.01 PER_CALL) for `xhslink.com` /
   `xhslink.cn` mobile share links, bare 24-hex `note_id` without `xsec_token`, or fallback.
3. Hard safety guardrails:
   - Strictly allows ONLY whitelisted `PER_CALL` endpoints with `0 < micro_usd <= 10,000` ($0.01).
   - Explicitly blocks `PER_RESULT` / `PER_UNIT_MATRIX` endpoints (such as `/xiaohongshu/trending`
     and `/xiaohongshu/comments_batch`).
   - Multi-tenant key isolation via `monid_reader._key()`: external non-admin workspaces never
     touch `/etc/wxcollect/monid/api-key` or `WXCOLLECT_MONID_KEY_FILE`.
   - Durable SQLite reservation in `api_calls` BEFORE every `POST /v1/run`.
4. Free ($0) third-party hot-search snapshot (`46.la/tool/xiaohongshu-hot`) with 10-minute SQLite
   cache and graceful degradation (never bypasses CAPTCHA, login, or anti-bot walls).
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from html import unescape
from html.parser import HTMLParser
import json
import re
import threading
import time
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
import requests

from monid_reader import (
    PROCESSING,
    budget_exhausted_reason,
    final_receipt,
    sponsored_member,
    RUN_ID,
    _key as monid_api_key,
    _poll_status,
    _request as monid_http_request,
    member_monid_key_path,
    missing_monid_key_reason,
    monid_configured,
    system_monid_managed,
)
import public_collection
from public_collection import CN_TZ, stamp
from public_reader import normalized
from src.content_loop.url_safety import UnsafeURLError, safe_http_get_bytes

PROVIDER_EVERYINFRA = "everyinfra"
PROVIDER_TIKHUB = "tikhub"

MAX_CALL_MICRO_USD = 10_000  # Default hard ceiling: $0.01 per call
MAX_PGY_SQUARE_MICRO_USD = 20_000  # PGY Content Square leaderboard (up to 34 hot notes/call): $0.02 per call

EP_EI_SEARCH = "/xiaohongshu/search"
EP_EI_SEARCH_USERS = "/xiaohongshu/search_users"
EP_EI_PROFILE = "/xiaohongshu/profile"
EP_EI_USER_POSTS = "/xiaohongshu/user_posts"
EP_EI_NOTE = "/xiaohongshu/note"
EP_EI_COMMENTS = "/xiaohongshu/comments"
EP_EI_PGY_SQUARE = "/xiaohongshu/pgy_content_square"

EP_TH_SEARCH_NOTES = "/api/v1/xiaohongshu/app_v2/search_notes"
EP_TH_SEARCH_USERS = "/api/v1/xiaohongshu/app_v2/search_users"
EP_TH_USER_NOTES = "/api/v1/xiaohongshu/app_v2/get_user_posted_notes"
EP_TH_IMAGE_NOTE = "/api/v1/xiaohongshu/app_v2/get_image_note_detail"
EP_TH_VIDEO_NOTE = "/api/v1/xiaohongshu/app_v2/get_video_note_detail"
EP_TH_NOTE_COMMENTS = "/api/v1/xiaohongshu/app_v2/get_note_comments"
EP_TH_WEB_NOTE = "/api/v1/xiaohongshu/web_v3/fetch_note_detail"
EP_TH_PGY_SQUARE = "/api/v1/xiaohongshu/pgy/get_content_square"

# Explicitly forbidden PER_RESULT endpoints on everyinfra
BLOCKED_PER_RESULT_ENDPOINTS = frozenset({
    (PROVIDER_EVERYINFRA, "/xiaohongshu/trending"),
    (PROVIDER_EVERYINFRA, "/xiaohongshu/comments_batch"),
})

# Only fixed PER_CALL endpoints are eligible, mapped to default input section.
ALLOWED_XHS_ENDPOINTS: dict[tuple[str, str], str] = {
    (PROVIDER_EVERYINFRA, EP_EI_SEARCH): "body",
    (PROVIDER_EVERYINFRA, EP_EI_SEARCH_USERS): "body",
    (PROVIDER_EVERYINFRA, EP_EI_PROFILE): "body",
    (PROVIDER_EVERYINFRA, EP_EI_USER_POSTS): "body",
    (PROVIDER_EVERYINFRA, EP_EI_NOTE): "body",
    (PROVIDER_EVERYINFRA, EP_EI_COMMENTS): "body",
    (PROVIDER_EVERYINFRA, EP_EI_PGY_SQUARE): "body",
    (PROVIDER_TIKHUB, EP_TH_SEARCH_NOTES): "queryParams",
    (PROVIDER_TIKHUB, EP_TH_SEARCH_USERS): "queryParams",
    (PROVIDER_TIKHUB, EP_TH_USER_NOTES): "queryParams",
    (PROVIDER_TIKHUB, EP_TH_IMAGE_NOTE): "queryParams",
    (PROVIDER_TIKHUB, EP_TH_VIDEO_NOTE): "queryParams",
    (PROVIDER_TIKHUB, EP_TH_NOTE_COMMENTS): "queryParams",
    (PROVIDER_TIKHUB, EP_TH_WEB_NOTE): "queryParams",
    (PROVIDER_TIKHUB, EP_TH_PGY_SQUARE): "body",
}

ENDPOINT_MAX_MICRO_USD: dict[tuple[str, str], int] = {
    (PROVIDER_EVERYINFRA, EP_EI_PGY_SQUARE): 16_000,
    (PROVIDER_TIKHUB, EP_TH_PGY_SQUARE): MAX_PGY_SQUARE_MICRO_USD,
}


def _endpoint_max_micro_usd(provider: str, endpoint: str) -> int:
    return ENDPOINT_MAX_MICRO_USD.get((provider, endpoint), MAX_CALL_MICRO_USD)

XHS_HEX_ID_RE = re.compile(r"^[0-9a-fA-F]{24}$")
XHSLINK_EXTRACT_RE = re.compile(r"https?://(?:www\.)?xhslink\.(?:com|cn)/[A-Za-z0-9/_-]+")
XHS_WEB_URL_EXTRACT_RE = re.compile(r"https?://(?:www\.)?xiaohongshu\.com/[^\s\"'<>]+")
TAG_RE = re.compile(r"<[^>]{1,200}>")
HASHTAG_RE = re.compile(r"#([^#\s\[\]]{1,40})(?:\[话题\])?#?")

HOT_SOURCE_URL = "https://www.46.la/tool/xiaohongshu-hot"
HOT_METRIC_MEANING = "第三方页面展示值；统计口径未验证"
HOT_CACHE_TTL_SECONDS = 600
HOT_MAX_HTML_BYTES = 5 * 1024 * 1024
HOT_BASE_WARNINGS = [
    "本数据为第三方公开聚合网页快照，不代表小红书官方热搜榜或官方认证指标。",
    "热度值保留页面展示原文，统计口径未验证，不能等同于搜索量、点赞或收藏数。",
]

_offer_cache: dict[tuple[str, str], dict[str, Any]] = {}
_offer_lock = threading.Lock()

router = APIRouter(prefix="/api/xhs")


def strip_html(value: Any) -> str:
    raw = str(value or "")
    if not raw:
        return ""
    cleaned = unescape(TAG_RE.sub("", raw))
    return re.sub(r"[ \t\r\f\v]+", " ", cleaned).strip()


def format_timestamp(value: Any) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1_000_000_000_000:
            ts /= 1000.0
        if ts > 1_000_000_000:
            return datetime.fromtimestamp(ts, tz=CN_TZ).strftime("%Y-%m-%d %H:%M:%S")
    raw = str(value).strip()
    if raw.isdigit():
        num = int(raw)
        if num > 1_000_000_000_000:
            num //= 1000
        if num > 1_000_000_000:
            return datetime.fromtimestamp(num, tz=CN_TZ).strftime("%Y-%m-%d %H:%M:%S")
    if "T" in raw and len(raw) >= 19:
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                return dt.astimezone(CN_TZ).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            pass
    return raw[:64]


def _safe_int(value: Any) -> int:
    if value is None or value == "" or isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return max(0, int(value))
    text = str(value).strip().replace(",", "")
    if not text:
        return 0
    mult = 1
    if text.endswith(("万", "w", "W")):
        mult = 10_000
        text = text[:-1].strip()
    elif text.endswith(("亿",)):
        mult = 100_000_000
        text = text[:-1].strip()
    elif text.endswith("+"):
        text = text[:-1].strip()
    try:
        return max(0, int(float(text) * mult))
    except ValueError:
        return 0


def _ceil_micro_usd(amount: Any) -> int | None:
    """Parse Monid USD price/cost into integer micro-USD, rounding sub-micro fractions up."""
    if not isinstance(amount, dict) or amount.get("currency") != "USD":
        return None
    raw_val = amount.get("value")
    if raw_val is None or isinstance(raw_val, bool):
        return None
    try:
        dec = Decimal(str(raw_val)) * Decimal(1_000_000)
        if not dec.is_finite() or dec < 0 or dec > 2**62:
            return None
        return int(dec.to_integral_value(rounding=ROUND_CEILING))
    except (ValueError, InvalidOperation):
        return None


def _inspect_xhs_offer(
    key: str,
    provider: str,
    endpoint: str,
    deadline: float,
) -> dict[str, Any] | None:
    """Verify endpoint is whitelisted, fixed PER_CALL, and <= $0.01 (10,000 micro-USD)."""
    pair = (provider, endpoint)
    if pair in BLOCKED_PER_RESULT_ENDPOINTS or pair not in ALLOWED_XHS_ENDPOINTS:
        return None

    now = time.monotonic()
    with _offer_lock:
        cached = _offer_cache.get(pair)
        if not sponsored_member() and cached is not None and now - float(cached["cached_at"]) < 600.0:
            return cached

    code, offer = monid_http_request(
        key,
        "/v1/inspect",
        {"provider": provider, "endpoint": endpoint},
        deadline,
    )
    if code != 200 or not isinstance(offer, dict):
        return None
    if offer.get("provider") != provider or offer.get("endpoint") != endpoint:
        return None

    price = offer.get("price")
    if not isinstance(price, dict) or price.get("type") != "PER_CALL":
        return None
    unit_micro = _ceil_micro_usd(price.get("amount"))
    max_micro = _endpoint_max_micro_usd(provider, endpoint)
    if unit_micro is None or not (0 < unit_micro <= max_micro):
        return None

    default_mode = ALLOWED_XHS_ENDPOINTS[pair]
    inp = offer.get("input") if isinstance(offer.get("input"), dict) else {}
    if isinstance(inp.get("queryParams"), dict) and not isinstance(inp.get("body"), dict):
        input_mode = "queryParams"
    elif isinstance(inp.get("body"), dict) and not isinstance(inp.get("queryParams"), dict):
        input_mode = "body"
    else:
        input_mode = default_mode

    sec = inp.get(input_mode) if isinstance(inp.get(input_mode), dict) else {}
    props = sec.get("properties") if isinstance(sec.get("properties"), dict) else {}

    entry = {
        "unit_micro_usd": unit_micro,
        "input_mode": input_mode,
        "properties": props,
        "cached_at": now,
    }
    with _offer_lock:
        _offer_cache[pair] = entry
    return entry


def _adapt_params_to_schema(params: dict[str, Any], properties: dict[str, Any]) -> dict[str, Any]:
    """Adapt common parameter aliases if `/v1/inspect` exposes explicit schema property names."""
    if not properties:
        return {k: v for k, v in params.items() if v is not None and v != ""}

    out: dict[str, Any] = {}
    alias_groups = (
        ("keyword", "query", "q"),
        ("url", "note_url", "link"),
        ("sort", "sort_by", "sort_type"),
        ("content_type", "note_type"),
        ("date_range", "time_filter"),
    )
    mapped_keys: set[str] = set()
    for group in alias_groups:
        present = next((k for k in group if k in params and params[k] not in (None, "")), None)
        if not present:
            continue
        target = present if present in properties else next((k for k in group if k in properties), present)
        val = params[present]
        prop_schema = properties.get(target) if isinstance(properties.get(target), dict) else {}
        enum_vals = prop_schema.get("enum") if isinstance(prop_schema.get("enum"), list) else None
        if enum_vals and val not in enum_vals:
            # Skip optional filter enum mismatch rather than sending an invalid enum
            mapped_keys.add(present)
            continue
        out[target] = val
        mapped_keys.add(present)

    for k, v in params.items():
        if k in mapped_keys or v is None or v == "":
            continue
        if not properties or k in properties:
            out[k] = v
    return out


def run_monid_xhs(
    service: public_collection.Collection,
    kind: str,
    provider: str,
    endpoint: str,
    params: dict[str, Any],
    *,
    run_id: str | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    """Verify PER_CALL <= $0.01 contract, reserve micro-USD, submit POST /v1/run, and poll."""
    pair = (provider, endpoint)
    if pair in BLOCKED_PER_RESULT_ENDPOINTS:
        return {"ok": False, "reason": "该上游接口为按条计费（PER_RESULT），已被系统安全策略硬阻断"}
    if pair not in ALLOWED_XHS_ENDPOINTS:
        return {"ok": False, "reason": "该上游小红书接口不在安全白名单内，已拒绝调用"}

    key = monid_api_key()
    if not key:
        return {"ok": False, "missing_key": True, "reason": missing_monid_key_reason("小红书")}

    effective_deadline = min(deadline if deadline is not None else float("inf"), time.monotonic() + 55.0)
    try:
        offer = _inspect_xhs_offer(key, provider, endpoint, effective_deadline)
    except Exception:
        return {"ok": False, "reason": "上游单价查询超时或网络异常，未发起扣费请求"}

    if not offer:
        return {"ok": False, "reason": "上游接口计费模式或单价核验未通过（仅允许核价通过的固定单次收费），已停止调用"}

    unit_micro = int(offer["unit_micro_usd"])
    call_id = service.reserve_api_call(
        kind,
        f"{provider}:{endpoint}",
        run_id=run_id,
        micro_usd=unit_micro,
    )
    if not call_id:
        return {"ok": False, "budget_exhausted": True, "reason": budget_exhausted_reason()}

    adapted = _adapt_params_to_schema(params, offer["properties"])
    input_mode = str(offer["input_mode"])
    remote_id = ""
    try:
        payload = {
            "provider": provider,
            "endpoint": endpoint,
            "input": {input_mode: adapted},
        }
        code, data = monid_http_request(key, "/v1/run", payload, effective_deadline)
        remote_id = str(data.get("runId") or "").strip()
        if not RUN_ID.fullmatch(remote_id):
            service.update_api_call(call_id, status="unknown", cost_micro_usd=None)
            return {"ok": False, "reason": f"上游未返回有效任务编号（HTTP {code}）"}
        service.update_api_call(call_id, status="submitted", remote_run_id=remote_id)

        while code in (200, 202) and data.get("status") in PROCESSING:
            left = effective_deadline - time.monotonic()
            if left < 1.0:
                raise TimeoutError
            time.sleep(min(2.0, left))
            code, data = _poll_status(key, remote_id, effective_deadline)
    except Exception:
        service.update_api_call(call_id, status="unknown", remote_run_id=remote_id)
        return {"ok": False, "reason": "上游请求超时或中断，请稍后重试"}

    if sponsored_member() and not final_receipt(data, remote_id):
        service.update_api_call(call_id, status="unknown", remote_run_id=remote_id)
        return {"ok": False, "reason": "未收到匹配的最终回执，费用待核对。"}
    state = str(data.get("status") or "")
    cost = _ceil_micro_usd(data.get("cost"))
    max_micro = _endpoint_max_micro_usd(provider, endpoint)
    if cost is not None and cost > max_micro:
        service.update_api_call(call_id, status="failed", cost_micro_usd=cost, remote_run_id=remote_id)
        return {"ok": False, "reason": "上游账单超过单次安全上限，已中止调用"}

    provider_resp = data.get("providerResponse") if isinstance(data.get("providerResponse"), dict) else {}
    provider_http = provider_resp.get("httpStatus")
    if code != 200 or state not in {"COMPLETED", "SUCCEEDED"} or provider_http != 200:
        service.update_api_call(
            call_id,
            status="failed",
            cost_micro_usd=cost if sponsored_member() or cost is not None else (
                0 if state in {"FAILED", "ERROR", "CANCELLED", "CANCELED"} else None
            ),
            remote_run_id=remote_id,
        )
        return {"ok": False, "reason": f"上游未返回有效数据（状态 {state or code}）"}

    actual_cost = cost if cost is not None else unit_micro
    service.update_api_call(call_id, status="completed", cost_micro_usd=cost if sponsored_member() else actual_cost, remote_run_id=remote_id)
    output = data.get("output") if isinstance(data.get("output"), (dict, list)) else {}
    return {
        "ok": True,
        "provider": provider,
        "endpoint": endpoint,
        "output": output,
        "cost_micro_usd": actual_cost,
        "cost_cents": actual_cost / 10000.0,
        "remote_run_id": remote_id,
    }


# ── Input Parsing (Note URLs, xhslink Share Text, Creator Profiles) ──────────

def parse_xhs_note_target(
    *,
    note_id: str = "",
    url: str = "",
    share_text: str = "",
) -> dict[str, str]:
    """Extract canonical note_id, xsec_token, web_url, and/or xhslink share_url."""
    clean_nid = str(note_id or "").strip()
    if clean_nid and not XHS_HEX_ID_RE.fullmatch(clean_nid):
        raise HTTPException(422, "note_id 须为 24 位十六进制小红书笔记 ID")

    combined = " ".join(part.strip() for part in (share_text, url) if part and part.strip())
    share_match = XHSLINK_EXTRACT_RE.search(combined)
    share_url = share_match.group(0) if share_match else ""

    web_url = ""
    xsec_token = ""
    web_match = XHS_WEB_URL_EXTRACT_RE.search(combined)
    if web_match:
        candidate_url = web_match.group(0).rstrip(".,;!?，。；！？)）】")
        parsed = urlsplit(candidate_url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme in {"http", "https"} and host in {"xiaohongshu.com", "www.xiaohongshu.com"}:
            qs = parse_qs(parsed.query)
            tok = (qs.get("xsec_token") or [""])[0].strip()
            if tok and re.fullmatch(r"[A-Za-z0-9_=.-]{8,256}", tok):
                xsec_token = tok
            segments = [seg for seg in parsed.path.split("/") if seg]
            extracted_id = ""
            if len(segments) >= 2 and segments[0] in {"explore", "item"} and XHS_HEX_ID_RE.fullmatch(segments[1]):
                extracted_id = segments[1].lower()
            elif len(segments) >= 3 and segments[0] == "discovery" and segments[1] == "item" and XHS_HEX_ID_RE.fullmatch(segments[2]):
                extracted_id = segments[2].lower()
            elif len(segments) >= 4 and segments[0] == "user" and segments[1] == "profile" and XHS_HEX_ID_RE.fullmatch(segments[3]):
                extracted_id = segments[3].lower()
            if extracted_id:
                clean_nid = clean_nid.lower() or extracted_id
                web_url = f"https://www.xiaohongshu.com/explore/{clean_nid}"
                if xsec_token:
                    xsec_src = (qs.get("xsec_source") or ["pc_feed"])[0].strip()
                    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", xsec_src):
                        xsec_src = "pc_feed"
                    web_url = f"{web_url}?xsec_token={quote(xsec_token, safe='')}&xsec_source={xsec_src}"
    elif url.strip() and not share_url:
        # User passed a non-Xiaohongshu URL or bare ID in url field
        raw_u = url.strip()
        if XHS_HEX_ID_RE.fullmatch(raw_u):
            clean_nid = clean_nid.lower() or raw_u.lower()
        else:
            raise HTTPException(422, "仅支持小红书网页链接（xiaohongshu.com）、分享短链（xhslink.com）或 24 位笔记 ID")

    if share_text.strip() and not (share_url or web_url or clean_nid):
        raw_s = share_text.strip()
        if XHS_HEX_ID_RE.fullmatch(raw_s):
            clean_nid = raw_s.lower()
        else:
            raise HTTPException(422, "未能从分享文本中提取有效的 xhslink.com 短链或小红书链接")

    clean_nid = clean_nid.lower()
    if clean_nid and not web_url:
        web_url = f"https://www.xiaohongshu.com/explore/{clean_nid}"

    if not (clean_nid or share_url):
        raise HTTPException(422, "请至少提供小红书笔记 ID、网页链接或 xhslink.com 分享口令之一")

    return {
        "note_id": clean_nid,
        "web_url": web_url,
        "xsec_token": xsec_token,
        "share_url": share_url,
    }


def parse_xhs_creator_target(creator: str) -> dict[str, str]:
    """Parse creator input into share_url, 24-hex user_id, or search nickname/keyword."""
    raw = str(creator or "").strip()
    if not 1 <= len(raw) <= 500 or re.search(r"[\x00-\x1f\x7f]", raw):
        raise HTTPException(422, "请输入有效的小红书博主名称、主页链接或分享短链")

    share_match = XHSLINK_EXTRACT_RE.search(raw)
    if share_match:
        return {"mode": "share_url", "share_url": share_match.group(0), "user_id": "", "keyword": ""}

    if XHS_HEX_ID_RE.fullmatch(raw):
        return {"mode": "user_id", "user_id": raw.lower(), "share_url": "", "keyword": ""}

    web_match = XHS_WEB_URL_EXTRACT_RE.search(raw)
    if web_match:
        parsed = urlsplit(web_match.group(0).rstrip(".,;!?，。；！？)）】"))
        host = (parsed.hostname or "").lower()
        if parsed.scheme in {"http", "https"} and host in {"xiaohongshu.com", "www.xiaohongshu.com"}:
            segments = [seg for seg in parsed.path.split("/") if seg]
            if len(segments) >= 3 and segments[0] == "user" and segments[1] == "profile" and XHS_HEX_ID_RE.fullmatch(segments[2]):
                return {"mode": "user_id", "user_id": segments[2].lower(), "share_url": "", "keyword": ""}
        raise HTTPException(422, "小红书博主主页链接格式须为 https://www.xiaohongshu.com/user/profile/<24位ID>")

    if raw.startswith(("http://", "https://")):
        raise HTTPException(422, "仅支持小红书博主主页链接（xiaohongshu.com/user/profile/...）或 xhslink.com 分享链接")

    if len(raw) > 100:
        raise HTTPException(422, "博主名称长度不能超过 100 个字符")
    return {"mode": "keyword", "keyword": raw, "user_id": "", "share_url": ""}


# ── Response Normalizers (everyinfra + tikhub app_v2) ────────────────────────

def _unwrap_data(output: Any) -> Any:
    cur = output
    for _ in range(3):
        if isinstance(cur, dict) and isinstance(cur.get("data"), (dict, list)) and len(cur) <= 6:
            cur = cur["data"]
        else:
            break
    return cur


def _extract_images(raw: dict[str, Any]) -> list[str]:
    urls: list[str] = []
    candidates = (
        raw.get("images")
        or raw.get("image_list")
        or raw.get("images_list")
        or raw.get("image_urls")
        or raw.get("noteImages")
        or []
    )
    if isinstance(candidates, list):
        for item in candidates:
            u = ""
            if isinstance(item, str):
                u = item.strip()
            elif isinstance(item, dict):
                info_first = (
                    item.get("info_list", [{}])[0].get("url")
                    if isinstance(item.get("info_list"), list) and item.get("info_list") and isinstance(item["info_list"][0], dict)
                    else ""
                )
                u = str(
                    item.get("url_size_large")
                    or item.get("url_default")
                    or item.get("imageUrl")
                    or item.get("url")
                    or item.get("original")
                    or info_first
                    or ""
                ).strip()
            if u.startswith(("http://", "https://")) and u not in urls:
                urls.append(u)
    return urls[:36]


def _extract_video_url(raw: dict[str, Any]) -> str:
    for key in ("video_url", "videoUrl", "video_play_url", "media_url"):
        val = str(raw.get(key) or "").strip()
        if val.startswith(("http://", "https://")):
            return val
    video = raw.get("video") or raw.get("video_info_v2") or raw.get("video_info")
    if isinstance(video, dict):
        for key in ("url", "play_url", "master_url"):
            val = str(video.get(key) or "").strip()
            if val.startswith(("http://", "https://")):
                return val
        media = video.get("media") if isinstance(video.get("media"), dict) else {}
        stream = media.get("stream") if isinstance(media.get("stream"), dict) else {}
        for codec in ("h264", "h265", "av1"):
            tracks = stream.get(codec)
            if isinstance(tracks, list) and tracks and isinstance(tracks[0], dict):
                val = str(tracks[0].get("master_url") or (tracks[0].get("backup_urls") or [""])[0] or "").strip()
                if val.startswith(("http://", "https://")):
                    return val
    return ""


def _extract_tags(raw: dict[str, Any], text: str) -> list[str]:
    tags: list[str] = []
    for key in ("topics", "tags", "tag_list", "hash_tag"):
        arr = raw.get(key)
        if isinstance(arr, list):
            for entry in arr:
                name = ""
                if isinstance(entry, str):
                    name = entry.strip().lstrip("#")
                elif isinstance(entry, dict):
                    name = str(entry.get("name") or entry.get("title") or "").strip().lstrip("#")
                if name and name not in tags:
                    tags.append(name[:40])
    for match in HASHTAG_RE.finditer(text or ""):
        tag = match.group(1).strip()
        if tag and tag not in tags:
            tags.append(tag[:40])
    return tags[:20]


def _normalize_xhs_note(
    raw_input: dict[str, Any],
    *,
    provider: str,
    source_mode: str,
    is_full_detail: bool,
    fallback_user: dict[str, str] | None = None,
    fallback_share_url: str = "",
) -> dict[str, Any] | None:
    if not isinstance(raw_input, dict):
        return None
    raw = raw_input.get("note") if isinstance(raw_input.get("note"), dict) else raw_input
    if isinstance(raw_input.get("noteInfo"), dict):
        raw = {**raw_input, **raw_input["noteInfo"]}
    if isinstance(raw.get("note_card"), dict):
        card = raw["note_card"]
        raw = {**raw, **card}

    nid = str(
        raw.get("note_id")
        or raw.get("noteId")
        or raw.get("id")
        or raw_input.get("note_id")
        or raw_input.get("noteId")
        or raw_input.get("id")
        or ""
    ).strip().lower()
    if not XHS_HEX_ID_RE.fullmatch(nid):
        # Try extracting from url field
        u_raw = str(raw.get("url") or raw.get("note_url") or raw.get("noteLink") or "").strip()
        m = re.search(r"/([0-9a-fA-F]{24})(?:[/?#]|$)", u_raw)
        if m:
            nid = m.group(1).lower()
    if not XHS_HEX_ID_RE.fullmatch(nid):
        return None

    user_obj = (
        raw.get("userInfo")
        if isinstance(raw.get("userInfo"), dict)
        else raw_input.get("userInfo")
        if isinstance(raw_input.get("userInfo"), dict)
        else raw.get("author")
        if isinstance(raw.get("author"), dict)
        else raw.get("user")
        if isinstance(raw.get("user"), dict)
        else {}
    )
    fb = fallback_user or {}
    user_id = str(
        user_obj.get("user_id")
        or user_obj.get("userId")
        or user_obj.get("userid")
        or user_obj.get("id")
        or raw.get("author_id")
        or raw.get("authorUserId")
        or raw.get("user_id")
        or fb.get("user_id")
        or ""
    ).strip().lower()
    nickname = strip_html(
        user_obj.get("nickname")
        or user_obj.get("nickName")
        or user_obj.get("name")
        or raw.get("author_name")
        or raw.get("authorNickname")
        or raw.get("nickname")
        or fb.get("nickname")
        or ""
    )
    red_id = str(
        user_obj.get("red_id")
        or user_obj.get("redId")
        or raw.get("author_red_id")
        or raw.get("authorRedId")
        or raw.get("red_id")
        or fb.get("red_id")
        or ""
    ).strip()
    avatar_url = str(
        user_obj.get("avatar_url")
        or user_obj.get("avatar")
        or user_obj.get("images")
        or user_obj.get("image")
        or raw.get("avatar_url")
        or raw.get("authorImage")
        or fb.get("avatar_url")
        or ""
    ).strip()
    author_followers = _safe_int(
        user_obj.get("fansNum") if user_obj.get("fansNum") is not None else
        user_obj.get("follower_count") if user_obj.get("follower_count") is not None else
        user_obj.get("fans") if user_obj.get("fans") is not None else
        raw.get("author_follower_count") if raw.get("author_follower_count") is not None else
        raw.get("fansNum")
    )

    title = strip_html(raw.get("title") or raw.get("display_title") or "")
    body = strip_html(
        raw.get("body")
        or raw.get("desc")
        or raw.get("description")
        or raw.get("content")
        or raw.get("excerpt")
        or raw.get("text")
        or ""
    )
    if not title and body:
        title = body.splitlines()[0][:80]

    raw_type = str(raw.get("type") or raw.get("note_type") or raw.get("noteType") or raw.get("content_type") or "").lower()
    is_video_flag = (
        raw.get("is_video") is True
        or str(raw.get("is_video") or "").lower() == "true"
        or raw.get("noteType") == 2
        or raw_type == "2"
        or _safe_int(raw.get("videoDuration")) > 0
    )
    video_url = _extract_video_url(raw)
    note_type = "video" if (is_video_flag or raw_type in {"video", "视频", "视频笔记"} or bool(video_url)) else "normal"

    images = _extract_images(raw)
    cover = ""
    if isinstance(raw.get("cover"), dict):
        cover = str(raw["cover"].get("url_default") or raw["cover"].get("url") or "").strip()
    elif isinstance(raw.get("cover"), str):
        cover = raw["cover"].strip()
    if not cover:
        cover = str(raw.get("cover_url") or raw.get("image_url") or raw.get("image") or "").strip()
    cover_url = cover or (images[0] if images else "")

    interact = raw.get("interact_info") if isinstance(raw.get("interact_info"), dict) else {}
    counts = raw.get("counts") if isinstance(raw.get("counts"), dict) else {}
    like_count = _safe_int(
        raw.get("like_count") if raw.get("like_count") is not None else
        raw.get("likeNum") if raw.get("likeNum") is not None else
        raw.get("likeCount") if raw.get("likeCount") is not None else
        raw.get("likes") if raw.get("likes") is not None else
        raw.get("liked_count") if raw.get("liked_count") is not None else
        interact.get("liked_count") if interact.get("liked_count") is not None else
        counts.get("likes")
    )
    collect_count = _safe_int(
        raw.get("collect_count") if raw.get("collect_count") is not None else
        raw.get("favNum") if raw.get("favNum") is not None else
        raw.get("collectCount") if raw.get("collectCount") is not None else
        raw.get("saves") if raw.get("saves") is not None else
        raw.get("collected_count") if raw.get("collected_count") is not None else
        interact.get("collected_count") if interact.get("collected_count") is not None else
        counts.get("saves")
    )
    comment_count = _safe_int(
        raw.get("comments") if not isinstance(raw.get("comments"), list) and raw.get("comments") is not None else
        raw.get("cmtNum") if raw.get("cmtNum") is not None else
        raw.get("commentCount") if raw.get("commentCount") is not None else
        raw.get("comments_count") if raw.get("comments_count") is not None else
        raw.get("comment_count") if raw.get("comment_count") is not None else
        interact.get("comment_count") if interact.get("comment_count") is not None else
        counts.get("comments")
    )
    share_count = _safe_int(
        raw.get("shares") if raw.get("shares") is not None else
        raw.get("shareCount") if raw.get("shareCount") is not None else
        raw.get("shared_count") if raw.get("shared_count") is not None else
        raw.get("share_count") if raw.get("share_count") is not None else
        interact.get("share_count") if interact.get("share_count") is not None else
        counts.get("shares")
    )
    read_count = _safe_int(
        raw.get("readNum") if raw.get("readNum") is not None else
        raw.get("read_count") if raw.get("read_count") is not None else
        raw.get("view_count")
    )

    xsec_token = str(raw.get("xsec_token") or raw.get("xsecToken") or raw_input.get("xsec_token") or "").strip()
    raw_url = str(raw.get("url") or raw.get("note_url") or raw.get("noteLink") or "").strip()
    if raw_url.startswith(("http://", "https://")) and "xiaohongshu.com" in raw_url:
        if not xsec_token:
            qs = parse_qs(urlsplit(raw_url).query)
            xsec_token = (qs.get("xsec_token") or [""])[0].strip()
        note_url = raw_url
    else:
        note_url = f"https://www.xiaohongshu.com/explore/{nid}"
        if xsec_token:
            note_url = f"{note_url}?xsec_token={xsec_token}&xsec_source=pc_feed"

    share_info = raw.get("share_info") if isinstance(raw.get("share_info"), dict) else {}
    share_url = fallback_share_url or str(share_info.get("link") or "").strip()
    publish_time = format_timestamp(
        raw.get("notePublishTime")
        or raw.get("posted_at")
        or raw.get("createdUtc")
        or raw.get("time")
        or raw.get("publish_time")
        or raw.get("published_at")
        or raw.get("create_time")
        or raw.get("last_update_time")
    )
    raw_loc = strip_html(raw.get("ip_location") or "") if raw.get("ip_location") is not None else ""
    ip_location = "" if raw_loc.lower() == "none" else raw_loc
    tags = _extract_tags(raw, body)

    return {
        "note_id": nid,
        "note_type": note_type,
        "url": note_url[:1024],
        "share_url": share_url[:512],
        "xsec_token": xsec_token[:256],
        "user_id": user_id[:64],
        "nickname": nickname[:160],
        "red_id": red_id[:80],
        "avatar_url": avatar_url[:1024],
        "title": title[:500],
        "content": body,
        "has_full_text": 1 if (is_full_detail and bool(body or images or video_url)) else 0,
        "tags": tags,
        "images": images,
        "video_url": video_url[:2048],
        "cover_url": cover_url[:1024],
        "comments": [],
        "publish_time": publish_time,
        "ip_location": ip_location[:80],
        "like_count": like_count,
        "collect_count": collect_count,
        "comment_count": comment_count,
        "share_count": share_count,
        "read_count": read_count,
        "author_followers": author_followers,
        "source_provider": provider,
        "source_mode": source_mode,
        "fetched_at": stamp(),
    }


def _extract_note_items(output: Any) -> list[dict[str, Any]]:
    data = _unwrap_data(output)
    if isinstance(data, list):
        # tikhub app_v2 image/video detail sometimes returns data=[{note_list: [...]}]
        if len(data) == 1 and isinstance(data[0], dict) and isinstance(data[0].get("note_list"), list):
            return [x for x in data[0]["note_list"] if isinstance(x, dict)]
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("items", "notes", "posts", "results", "note_list", "noteList"):
            arr = data.get(key)
            if isinstance(arr, list):
                return [x for x in arr if isinstance(x, dict)]
            if isinstance(arr, dict) and any(k in arr for k in ("note_id", "noteId", "id", "note", "noteInfo", "note_card", "text", "desc", "body")):
                return [arr]
        if any(k in data for k in ("note_id", "noteId", "id", "note", "noteInfo", "note_card", "text", "desc", "body")):
            return [data]
    return []


def _extract_user_items(output: Any) -> list[dict[str, Any]]:
    data = _unwrap_data(output)
    raw_list: list[Any] = []
    if isinstance(data, list):
        raw_list = data
    elif isinstance(data, dict):
        for key in ("users", "items", "results", "user_list"):
            if isinstance(data.get(key), list):
                raw_list = data[key]
                break
    users: list[dict[str, Any]] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        u = item.get("user") if isinstance(item.get("user"), dict) else item
        uid = str(u.get("user_id") or u.get("userid") or u.get("id") or "").strip().lower()
        if not XHS_HEX_ID_RE.fullmatch(uid):
            u_link = str(u.get("url") or u.get("profile_url") or "")
            m = re.search(r"/user/profile/([0-9a-fA-F]{24})", u_link)
            if m:
                uid = m.group(1).lower()
        nick = strip_html(u.get("nickname") or u.get("name") or u.get("title") or "")
        if not XHS_HEX_ID_RE.fullmatch(uid) or not nick:
            continue
        users.append({
            "user_id": uid,
            "nickname": nick,
            "red_id": str(u.get("red_id") or u.get("redId") or "").strip(),
            "signature": strip_html(u.get("desc") or u.get("signature") or u.get("sub_title") or ""),
            "avatar_url": str(u.get("avatar_url") or u.get("avatar") or u.get("image") or u.get("images") or "").strip(),
            "followers": _safe_int(u.get("follower_count") or u.get("fans") or u.get("followers")),
        })
    return users


def _extract_comments(output: Any) -> list[dict[str, Any]]:
    data = _unwrap_data(output)
    raw_list: list[Any] = []
    if isinstance(data, list):
        raw_list = data
    elif isinstance(data, dict):
        for key in ("comments", "items", "results"):
            if isinstance(data.get(key), list):
                raw_list = data[key]
                break
    comments: list[dict[str, Any]] = []
    for item in raw_list[:20]:
        if not isinstance(item, dict):
            continue
        text = strip_html(item.get("content") or item.get("text") or "")
        if not text:
            continue
        u = item.get("user") if isinstance(item.get("user"), dict) else item.get("user_info") if isinstance(item.get("user_info"), dict) else {}
        author = strip_html(u.get("nickname") or u.get("name") or item.get("author") or "")
        comments.append({
            "comment_id": str(item.get("id") or item.get("comment_id") or "")[:64],
            "author": author[:120],
            "content": text[:1000],
            "like_count": _safe_int(item.get("like_count") or item.get("likes")),
            "create_time": format_timestamp(item.get("create_time") or item.get("time")),
            "ip_location": strip_html(item.get("ip_location") or "")[:60],
        })
    return comments


# ── SQLite Persistence & Views ───────────────────────────────────────────────

def _parse_json_list(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return parsed
        except ValueError:
            pass
    return []


def _note_age_days(publish_time_str: Any, now_dt: datetime | None = None) -> float | None:
    raw = str(publish_time_str or "").strip()
    if not raw:
        return None
    ref = now_dt or datetime.now(CN_TZ)
    dt: datetime | None = None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(raw[:19], fmt).replace(tzinfo=CN_TZ)
            break
        except ValueError:
            continue
    if dt is None:
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            dt = parsed.astimezone(CN_TZ) if parsed.tzinfo else parsed.replace(tzinfo=CN_TZ)
        except ValueError:
            return None
    return round(max(0.0, (ref - dt).total_seconds() / 86400.0), 2)


def _public_note_view(row: dict[str, Any], *, include_full: bool = False) -> dict[str, Any]:
    tags = _parse_json_list(row.get("tags_json", row.get("tags")))
    images = _parse_json_list(row.get("images_json", row.get("images")))
    comments = _parse_json_list(row.get("comments_json", row.get("comments")))
    content = str(row.get("content") or "")
    likes = int(row.get("like_count") or 0)
    saves = int(row.get("collect_count") or 0)
    reads = int(row.get("read_count") or 0)
    followers = int(row.get("author_followers") or 0)
    pub_str = row.get("publish_time") or ""
    out = {
        "note_id": row["note_id"],
        "note_type": row.get("note_type") or "normal",
        "url": row.get("url") or f"https://www.xiaohongshu.com/explore/{row['note_id']}",
        "share_url": row.get("share_url") or "",
        "user_id": row.get("user_id") or "",
        "nickname": row.get("nickname") or "",
        "red_id": row.get("red_id") or "",
        "author_followers": followers,
        "title": row.get("title") or "",
        "content": content if include_full else content[:600],
        "has_full_text": bool(row.get("has_full_text")),
        "tags": tags,
        "image_count": len(images),
        "cover_url": row.get("cover_url") or (images[0] if images else ""),
        "publish_time": pub_str,
        "age_days": _note_age_days(pub_str),
        "ip_location": row.get("ip_location") or "",
        "like_count": likes,
        "collect_count": saves,
        "comment_count": int(row.get("comment_count") or 0),
        "share_count": int(row.get("share_count") or 0),
        "read_count": reads,
        "like_to_follower_ratio": round(likes / followers, 3) if followers > 0 else 0.0,
        "save_to_follower_ratio": round(saves / followers, 3) if followers > 0 else 0.0,
        "source_provider": row.get("source_provider") or "",
        "source_mode": row.get("source_mode") or "",
        "fetched_at": row.get("fetched_at") or "",
    }
    if include_full:
        out["images"] = images
        out["video_url"] = row.get("video_url") or ""
        out["comments"] = comments
    return out


def _upsert_xhs_note(db: Any, note: dict[str, Any], *, include_full: bool = False) -> dict[str, Any]:
    existing_row = db.execute("SELECT * FROM xhs_notes WHERE note_id=?", (note["note_id"],)).fetchone()
    existing = dict(existing_row) if existing_row else {}

    # Never downgrade an already-archived full-text note to a search/timeline excerpt!
    prev_full = int(existing.get("has_full_text") or 0)
    new_full = int(note.get("has_full_text") or 0)
    keep_prev_body = bool(prev_full and not new_full and existing.get("content"))

    merged_content = str(existing["content"]) if keep_prev_body else (note["content"] or str(existing.get("content") or ""))
    merged_full_flag = 1 if (prev_full or new_full) else 0

    prev_images = _parse_json_list(existing.get("images_json"))
    merged_images = note["images"] if (new_full and note["images"]) else (note["images"] or prev_images)
    if keep_prev_body and prev_images:
        merged_images = prev_images

    prev_tags = _parse_json_list(existing.get("tags_json"))
    merged_tags = list(dict.fromkeys([*(note.get("tags") or []), *prev_tags]))[:20]

    prev_comments = _parse_json_list(existing.get("comments_json"))
    merged_comments = note["comments"] if note.get("comments") else prev_comments

    xsec_token = note["xsec_token"] or str(existing.get("xsec_token") or "")
    url_val = note["url"] if note["xsec_token"] else (str(existing.get("url") or "") if existing.get("xsec_token") else note["url"])

    new_reads = int(note.get("read_count") or 0)
    prev_reads = int(existing.get("read_count") or 0)
    new_followers = int(note.get("author_followers") or 0)
    prev_followers = int(existing.get("author_followers") or 0)

    record = {
        "note_id": note["note_id"],
        "note_type": note["note_type"] or existing.get("note_type") or "normal",
        "url": url_val or f"https://www.xiaohongshu.com/explore/{note['note_id']}",
        "share_url": note["share_url"] or str(existing.get("share_url") or ""),
        "xsec_token": xsec_token,
        "user_id": note["user_id"] or str(existing.get("user_id") or ""),
        "nickname": note["nickname"] or str(existing.get("nickname") or ""),
        "red_id": note["red_id"] or str(existing.get("red_id") or ""),
        "avatar_url": note["avatar_url"] or str(existing.get("avatar_url") or ""),
        "title": note["title"] or str(existing.get("title") or ""),
        "content": merged_content,
        "has_full_text": merged_full_flag,
        "tags_json": json.dumps(merged_tags, ensure_ascii=False),
        "images_json": json.dumps(merged_images, ensure_ascii=False),
        "video_url": note["video_url"] or str(existing.get("video_url") or ""),
        "cover_url": note["cover_url"] or str(existing.get("cover_url") or ""),
        "comments_json": json.dumps(merged_comments, ensure_ascii=False),
        "publish_time": note["publish_time"] or str(existing.get("publish_time") or ""),
        "ip_location": note["ip_location"] or str(existing.get("ip_location") or ""),
        "like_count": max(int(note["like_count"]), int(existing.get("like_count") or 0)) if not new_full else int(note["like_count"]),
        "collect_count": max(int(note["collect_count"]), int(existing.get("collect_count") or 0)) if not new_full else int(note["collect_count"]),
        "comment_count": max(int(note["comment_count"]), int(existing.get("comment_count") or 0)) if not new_full else int(note["comment_count"]),
        "share_count": max(int(note["share_count"]), int(existing.get("share_count") or 0)) if not new_full else int(note["share_count"]),
        "read_count": max(new_reads, prev_reads),
        "author_followers": new_followers if new_followers > 0 else prev_followers,
        "source_provider": note["source_provider"] or str(existing.get("source_provider") or ""),
        "source_mode": note["source_mode"] or str(existing.get("source_mode") or ""),
        "fetched_at": note["fetched_at"],
    }

    db.execute(
        """INSERT OR REPLACE INTO xhs_notes(
               note_id, note_type, url, share_url, xsec_token, user_id, nickname, red_id, avatar_url,
               title, content, has_full_text, tags_json, images_json, video_url, cover_url, comments_json,
               publish_time, ip_location, like_count, collect_count, comment_count, share_count,
               read_count, author_followers,
               source_provider, source_mode, fetched_at
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            record["note_id"],
            record["note_type"],
            record["url"],
            record["share_url"],
            record["xsec_token"],
            record["user_id"],
            record["nickname"],
            record["red_id"],
            record["avatar_url"],
            record["title"],
            record["content"],
            record["has_full_text"],
            record["tags_json"],
            record["images_json"],
            record["video_url"],
            record["cover_url"],
            record["comments_json"],
            record["publish_time"],
            record["ip_location"],
            record["like_count"],
            record["collect_count"],
            record["comment_count"],
            record["share_count"],
            record["read_count"],
            record["author_followers"],
            record["source_provider"],
            record["source_mode"],
            record["fetched_at"],
        ),
    )
    return _public_note_view(record, include_full=include_full)


def _save_xhs_profile(service: public_collection.Collection, user: dict[str, Any], query_alias: str = "") -> None:
    uid = str(user.get("user_id") or "").strip().lower()
    nick = str(user.get("nickname") or "").strip()
    if not XHS_HEX_ID_RE.fullmatch(uid) or not nick:
        return
    red_id = str(user.get("red_id") or "").strip()
    sig = str(user.get("signature") or "")
    avatar = str(user.get("avatar_url") or "")
    keys = {normalized(nick)}
    if query_alias and normalized(query_alias):
        keys.add(normalized(query_alias))
    if red_id and normalized(red_id):
        keys.add(normalized(red_id))
    with service.db() as db:
        for qk in keys:
            if not qk:
                continue
            db.execute(
                """INSERT OR REPLACE INTO wechat_profiles(
                       kind, query_norm, nickname, username, alias, signature, avatar_url, extra_json, updated_at
                   ) VALUES ('xhs', ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    qk,
                    nick[:160],
                    uid,
                    red_id[:160],
                    sig[:600],
                    avatar[:1024],
                    json.dumps({"followers": user.get("followers", 0)}, ensure_ascii=False),
                    stamp(),
                ),
            )


def _get_cached_xhs_profile(service: public_collection.Collection, query_name: str) -> dict[str, Any] | None:
    qk = normalized(query_name)
    if not qk:
        return None
    service.setup()
    with service.db() as db:
        row = db.execute(
            "SELECT * FROM wechat_profiles WHERE kind='xhs' AND query_norm=?",
            (qk,),
        ).fetchone()
    return dict(row) if row else None


# ── Public Operations (Used by FastAPI Routes & MCP Server) ──────────────────

_ARCHIVE_SORT_SQL = {
    "latest": "publish_time DESC, fetched_at DESC",
    "hot": "like_count DESC, collect_count DESC, publish_time DESC",
    "most_saved": "collect_count DESC, like_count DESC, publish_time DESC",
    "most_read": "read_count DESC, like_count DESC, publish_time DESC",
}


def list_archived_xhs_notes(
    service: public_collection.Collection,
    *,
    creator: str = "",
    query: str = "",
    note_type: str = "",
    has_full_text_only: bool = False,
    include_content: bool = False,
    sort: str = "latest",
    min_likes: int = 0,
    min_saves: int = 0,
    max_publish_days: int = 0,
    limit: int = 20,
) -> dict[str, Any]:
    service.setup()
    clauses: list[str] = []
    params: list[Any] = []
    c_clean = creator.strip()
    q_clean = query.strip()
    t_clean = note_type.strip().lower()
    order_sql = _ARCHIVE_SORT_SQL.get(sort.strip().lower(), _ARCHIVE_SORT_SQL["latest"])

    if c_clean:
        clauses.append("(LOWER(nickname) LIKE ? OR LOWER(user_id) = ? OR LOWER(red_id) = ?)")
        params.extend([f"%{c_clean.lower()}%", c_clean.lower(), c_clean.lower()])
    if q_clean:
        for token in re.split(r"[\s,，]+", q_clean)[:6]:
            if not token:
                continue
            clauses.append("(LOWER(title) LIKE ? OR LOWER(content) LIKE ? OR LOWER(tags_json) LIKE ? OR LOWER(nickname) LIKE ?)")
            pat = f"%{token.lower()}%"
            params.extend([pat, pat, pat, pat])
    if t_clean in {"normal", "video"}:
        clauses.append("note_type = ?")
        params.append(t_clean)
    if has_full_text_only:
        clauses.append("has_full_text = 1")
    if int(min_likes or 0) > 0:
        clauses.append("like_count >= ?")
        params.append(int(min_likes))
    if int(min_saves or 0) > 0:
        clauses.append("collect_count >= ?")
        params.append(int(min_saves))
    if int(max_publish_days or 0) > 0:
        cutoff = datetime.fromtimestamp(
            datetime.now(CN_TZ).timestamp() - int(max_publish_days) * 86400.0,
            tz=CN_TZ,
        ).strftime("%Y-%m-%d %H:%M:%S")
        clauses.append("publish_time >= ?")
        params.append(cutoff)

    where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    capped_limit = max(1, min(200, int(limit)))

    with service.db() as db:
        total = db.execute(f"SELECT COUNT(*) FROM xhs_notes{where_sql}", tuple(params)).fetchone()[0]
        rows = db.execute(
            f"SELECT * FROM xhs_notes{where_sql} ORDER BY {order_sql} LIMIT ?",
            (*params, capped_limit),
        ).fetchall()
        creator_rows = db.execute(
            """SELECT nickname, user_id, red_id, COUNT(*) AS note_count,
                      SUM(CASE WHEN has_full_text=1 THEN 1 ELSE 0 END) AS full_text_count,
                      MAX(publish_time) AS latest_publish_time
               FROM xhs_notes
               WHERE nickname != ''
               GROUP BY nickname, user_id
               ORDER BY note_count DESC, latest_publish_time DESC
               LIMIT 50"""
        ).fetchall()

    return {
        "total": int(total),
        "creators": [dict(r) for r in creator_rows],
        "items": [_public_note_view(dict(r), include_full=include_content) for r in rows],
    }


def get_archived_xhs_note(service: public_collection.Collection, note_id: str) -> dict[str, Any] | None:
    nid = str(note_id or "").strip().lower()
    if not XHS_HEX_ID_RE.fullmatch(nid):
        return None
    service.setup()
    with service.db() as db:
        row = db.execute("SELECT * FROM xhs_notes WHERE note_id=?", (nid,)).fetchone()
    return _public_note_view(dict(row), include_full=True) if row else None


def collect_xhs_creator(service: public_collection.Collection, creator: str) -> dict[str, Any]:
    target = parse_xhs_creator_target(creator)
    if not monid_configured():
        raise HTTPException(503, missing_monid_key_reason("小红书"))

    cost_cents = 0.0
    profile_info: dict[str, Any] = {
        "user_id": target.get("user_id", ""),
        "nickname": "",
        "red_id": "",
        "signature": "",
        "avatar_url": "",
    }

    # Path A: Mobile xhslink.com share link -> direct 1-call resolution via tikhub app_v2
    if target["mode"] == "share_url":
        res = run_monid_xhs(
            service,
            "xhs_creator_notes",
            PROVIDER_TIKHUB,
            EP_TH_USER_NOTES,
            {"share_text": target["share_url"]},
        )
        if not res.get("ok"):
            status_code = 503 if res.get("missing_key") else 502
            raise HTTPException(status_code, str(res.get("reason") or "小红书博主分享链接解析未完成"))
        cost_cents += float(res.get("cost_cents") or 0)
        raw_notes = _extract_note_items(res.get("output"))
        used_provider = PROVIDER_TIKHUB
    else:
        # Path B: Resolve nickname -> 24-hex user_id (cached $0, else everyinfra $0.0056 -> tikhub fallback)
        user_id = target["user_id"]
        if target["mode"] == "keyword":
            cached_prof = _get_cached_xhs_profile(service, target["keyword"])
            if cached_prof and XHS_HEX_ID_RE.fullmatch(str(cached_prof.get("username") or "")):
                user_id = str(cached_prof["username"]).lower()
                profile_info.update({
                    "user_id": user_id,
                    "nickname": cached_prof.get("nickname") or "",
                    "red_id": cached_prof.get("alias") or "",
                    "signature": cached_prof.get("signature") or "",
                    "avatar_url": cached_prof.get("avatar_url") or "",
                })
            else:
                u_res = run_monid_xhs(
                    service,
                    "xhs_search_users",
                    PROVIDER_EVERYINFRA,
                    EP_EI_SEARCH_USERS,
                    {"keyword": target["keyword"]},
                )
                if not u_res.get("ok") and not u_res.get("missing_key") and not u_res.get("budget_exhausted"):
                    u_res = run_monid_xhs(
                        service,
                        "xhs_search_users",
                        PROVIDER_TIKHUB,
                        EP_TH_SEARCH_USERS,
                        {"keyword": target["keyword"], "page": 1},
                    )
                if not u_res.get("ok"):
                    status_code = 503 if u_res.get("missing_key") else 502
                    raise HTTPException(status_code, str(u_res.get("reason") or "搜索小红书博主未完成"))
                cost_cents += float(u_res.get("cost_cents") or 0)
                users = _extract_user_items(u_res.get("output"))
                if not users:
                    raise HTTPException(404, f"未在小红书找到匹配的公开博主：{target['keyword']}")
                kw_norm = normalized(target["keyword"])
                chosen = next((u for u in users if normalized(u["nickname"]) == kw_norm or normalized(u["red_id"]) == kw_norm), users[0])
                user_id = chosen["user_id"]
                profile_info.update(chosen)
                for u in users[:5]:
                    _save_xhs_profile(service, u)
                _save_xhs_profile(service, chosen, query_alias=target["keyword"])

        # Fetch creator timeline notes: primary everyinfra ($0.0056), fallback tikhub app_v2 ($0.01)
        res = run_monid_xhs(
            service,
            "xhs_creator_notes",
            PROVIDER_EVERYINFRA,
            EP_EI_USER_POSTS,
            {"user_id": user_id},
        )
        used_provider = PROVIDER_EVERYINFRA
        if not res.get("ok") and not res.get("missing_key") and not res.get("budget_exhausted"):
            res = run_monid_xhs(
                service,
                "xhs_creator_notes",
                PROVIDER_TIKHUB,
                EP_TH_USER_NOTES,
                {"user_id": user_id},
            )
            used_provider = PROVIDER_TIKHUB
        if not res.get("ok"):
            status_code = 503 if res.get("missing_key") else 502
            raise HTTPException(status_code, str(res.get("reason") or "拉取小红书博主作品未完成"))
        cost_cents += float(res.get("cost_cents") or 0)
        raw_notes = _extract_note_items(res.get("output"))

    saved_items: list[dict[str, Any]] = []
    with service.db() as db:
        for raw_n in raw_notes:
            norm_n = _normalize_xhs_note(
                raw_n,
                provider=used_provider,
                source_mode="creator_timeline",
                is_full_detail=False,
                fallback_user=profile_info,
            )
            if not norm_n:
                continue
            if not profile_info.get("nickname") and norm_n.get("nickname"):
                profile_info["nickname"] = norm_n["nickname"]
            if not profile_info.get("user_id") and norm_n.get("user_id"):
                profile_info["user_id"] = norm_n["user_id"]
            saved_items.append(_upsert_xhs_note(db, norm_n, include_full=False))

    if profile_info.get("user_id") and profile_info.get("nickname"):
        _save_xhs_profile(service, profile_info, query_alias=target.get("keyword", ""))

    return {
        "ok": True,
        "creator": {
            "user_id": profile_info.get("user_id") or "",
            "nickname": profile_info.get("nickname") or target.get("keyword") or "",
            "red_id": profile_info.get("red_id") or "",
            "signature": profile_info.get("signature") or "",
            "avatar_url": profile_info.get("avatar_url") or "",
        },
        "provider": used_provider,
        "fetched_count": len(saved_items),
        "cost_cents": round(cost_cents, 4),
        "items": saved_items,
    }


_EI_SORT_MAP = {
    "general": "relevance",
    "latest": "newest",
    "hot": "most_liked",
    "most_saved": "most_collected",
    "most_commented": "most_commented",
}
_EI_DATE_MAP = {
    "all": "any_time",
    "day": "last_24_hours",
    "week": "last_7_days",
    "month": "last_30_days",
    "half_year": "last_6_months",
}
_EI_TYPE_MAP = {
    "all": "all",
    "normal": "image",
    "video": "video",
}
_TH_SORT_MAP = {
    "general": "general",
    "latest": "time_descending",
    "hot": "popularity_descending",
    "most_saved": "collect_descending",
    "most_commented": "comment_descending",
}
_TH_DATE_MAP = {
    "all": "不限",
    "day": "一天内",
    "week": "一周内",
    "month": "半年内",
    "half_year": "半年内",
}
_TH_TYPE_MAP = {
    "all": "不限",
    "normal": "普通笔记",
    "video": "视频笔记",
}
_PGY_SEARCH_SORT_MAP = {
    "general": "premium_imp_num",
    "latest": "premium_read_num",
    "hot": "premium_like_num",
    "most_saved": "premium_fav_num",
    "most_commented": "premium_cmt_num",
}
_PGY_SEARCH_WINDOW_MAP = {
    "day": 3,
    "week": 7,
    "month": 30,
    "half_year": 30,
    "all": 30,
}
_PGY_BOARD_MAP = {
    "hot": (1, "小红书热门"),
    "product_seeding": (2, "产品种草"),
    "ecommerce": (3, "电商推广"),
    "sponsored": (4, "蒲公英合作"),
    "lead_generation": (5, "客资收集"),
    "ecommerce_hot": (6, "电商热门"),
}
_PGY_HOT_SORT_MAP = {
    "likes": "premium_like_num",
    "saves": "premium_fav_num",
    "reads": "premium_read_num",
    "impressions": "premium_imp_num",
    "comments": "premium_cmt_num",
    "engage_rate": "premium_engage_rate",
}


def _normalize_batch_keywords(raw: str) -> str:
    tokens = [t.strip() for t in re.split(r"[,，;；、]+", str(raw or "").strip()) if t.strip()]
    return ",".join(tokens)


def _filter_post_items(
    items: list[dict[str, Any]],
    *,
    min_likes: int = 0,
    min_saves: int = 0,
    max_publish_days: int = 0,
    low_follower_viral_only: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    within_7d = 0
    within_30d = 0
    over_1000_likes = 0
    max_likes = 0
    max_saves = 0
    max_reads = 0
    filtered: list[dict[str, Any]] = []

    for it in items:
        likes = int(it.get("like_count") or 0)
        saves = int(it.get("collect_count") or 0)
        reads = int(it.get("read_count") or 0)
        followers = int(it.get("author_followers") or 0)
        age = it.get("age_days")
        if isinstance(age, (int, float)):
            if age <= 7.5:
                within_7d += 1
            if age <= 30.5:
                within_30d += 1
        if likes >= 1000:
            over_1000_likes += 1
        max_likes = max(max_likes, likes)
        max_saves = max(max_saves, saves)
        max_reads = max(max_reads, reads)

        if min_likes > 0 and likes < min_likes:
            continue
        if min_saves > 0 and saves < min_saves:
            continue
        if max_publish_days > 0 and isinstance(age, (int, float)) and age > float(max_publish_days) + 0.5:
            continue
        if low_follower_viral_only:
            is_low_fan_hit = (
                (followers > 0 and (likes >= followers * 0.3 or saves >= followers * 0.3))
                or (0 < followers <= 10_000 and (likes >= 100 or saves >= 100 or reads >= 3000))
            )
            if not is_low_fan_hit:
                continue
        filtered.append(it)

    stats = {
        "raw_fetched_count": len(items),
        "matched_count": len(filtered),
        "published_within_7d_count": within_7d,
        "published_within_30d_count": within_30d,
        "over_1000_likes_count": over_1000_likes,
        "max_likes_in_batch": max_likes,
        "max_saves_in_batch": max_saves,
        "max_reads_in_batch": max_reads,
    }
    return filtered, stats


def discover_xhs_hot_notes(
    service: public_collection.Collection,
    *,
    keywords: str = "",
    board: str = "hot",
    window_days: int = 7,
    sort: str = "likes",
    category: str = "",
    note_type: str = "all",
    max_publish_days: int = 0,
    min_likes: int = 0,
    min_saves: int = 0,
    low_follower_viral_only: bool = False,
    page: int = 1,
) -> dict[str, Any]:
    """Discover recent viral Xiaohongshu notes via Pugongying Content Square (supports 3/7/14/30d window & batch keywords)."""
    kw = _normalize_batch_keywords(keywords)
    if len(kw) > 100 or re.search(r"[\x00-\x1f\x7f]", kw):
        raise HTTPException(422, "搜索关键词总长度不能超过 100 字（支持英文逗号分隔多词）")
    if board not in _PGY_BOARD_MAP:
        raise HTTPException(422, f"不支持的榜单类型：{board}")
    if int(window_days) not in {3, 7, 14, 30}:
        raise HTTPException(422, "热点统计窗口 window_days 仅支持 3、7、14 或 30 天")
    if sort not in _PGY_HOT_SORT_MAP:
        raise HTTPException(422, f"不支持的排序指标：{sort}")
    if note_type not in {"all", "normal", "video"}:
        raise HTTPException(422, "笔记类型筛选参数无效")
    page_num = max(1, min(3, int(page or 1)))
    if not monid_configured():
        raise HTTPException(503, missing_monid_key_reason("小红书"))

    biz_type, board_label = _PGY_BOARD_MAP[board]
    pgy_body: dict[str, Any] = {
        "biz_type": biz_type,
        "date_range": int(window_days),
        "order_by": _PGY_HOT_SORT_MAP[sort],
        "page_num": page_num,
        "page_size": 34,
    }
    if kw:
        pgy_body["search_word"] = kw
    if note_type == "normal":
        pgy_body["note_type"] = 1
    elif note_type == "video":
        pgy_body["note_type"] = 2

    cat = str(category or "").strip()
    if cat:
        if len(cat) > 60 or re.search(r"[\x00-\x1f\x7f]", cat):
            raise HTTPException(422, "类目参数无效")
        if biz_type == 1:
            pgy_body["category"] = cat if "#" in cat else f"内容类目#{cat}"
        else:
            pgy_body["industry"] = cat

    res = run_monid_xhs(service, "xhs_pgy_hot_square", PROVIDER_TIKHUB, EP_TH_PGY_SQUARE, pgy_body)
    used_provider = PROVIDER_TIKHUB
    source_mode = f"pgy_hot_{window_days}d"
    cost_cents = float(res.get("cost_cents") or 0)

    if not res.get("ok") and kw and not res.get("missing_key") and not res.get("budget_exhausted"):
        first_kw = kw.split(",")[0].strip()
        res = run_monid_xhs(
            service,
            "xhs_pgy_hot_square",
            PROVIDER_EVERYINFRA,
            EP_EI_PGY_SQUARE,
            {"keyword": first_kw},
        )
        used_provider = PROVIDER_EVERYINFRA
        source_mode = "pgy_hot_fallback"
        cost_cents += float(res.get("cost_cents") or 0)

    if not res.get("ok"):
        status_code = 503 if res.get("missing_key") else 502
        raise HTTPException(status_code, str(res.get("reason") or "小红书近期热门爆文榜查询未完成"))

    raw_items = _extract_note_items(res.get("output"))
    saved_items: list[dict[str, Any]] = []
    with service.db() as db:
        for raw_n in raw_items:
            norm_n = _normalize_xhs_note(
                raw_n,
                provider=used_provider,
                source_mode=source_mode,
                is_full_detail=False,
            )
            if norm_n:
                saved_items.append(_upsert_xhs_note(db, norm_n, include_full=False))

    if sort == "likes":
        saved_items.sort(key=lambda x: (int(x.get("like_count") or 0), int(x.get("collect_count") or 0)), reverse=True)
    elif sort == "saves":
        saved_items.sort(key=lambda x: (int(x.get("collect_count") or 0), int(x.get("like_count") or 0)), reverse=True)
    elif sort == "reads":
        saved_items.sort(key=lambda x: (int(x.get("read_count") or 0), int(x.get("like_count") or 0)), reverse=True)
    elif sort == "comments":
        saved_items.sort(key=lambda x: (int(x.get("comment_count") or 0), int(x.get("like_count") or 0)), reverse=True)

    filtered_items, stats = _filter_post_items(
        saved_items,
        min_likes=max(0, int(min_likes or 0)),
        min_saves=max(0, int(min_saves or 0)),
        max_publish_days=max(0, int(max_publish_days or 0)),
        low_follower_viral_only=bool(low_follower_viral_only),
    )

    return {
        "ok": True,
        "board": board,
        "board_label": board_label,
        "keywords": kw,
        "window_days": int(window_days),
        "window_meaning": (
            f"小红书蒲公英「{board_label}」近 {int(window_days)} 日真实起量热门榜"
            + (f"（并已按真实发布时间严格过滤 <= {int(max_publish_days)} 天新发笔记）" if int(max_publish_days or 0) > 0 else "（每条均带精确 publish_time 与 age_days，既有新发爆款也含近几日重新起量的长尾高藏帖）")
        ),
        "sort": sort,
        "provider": used_provider,
        "source_mode": source_mode,
        "fetched_count": len(filtered_items),
        "cost_cents": round(cost_cents, 4),
        "stats": stats,
        "items": filtered_items,
    }


def search_xhs_by_keyword(
    service: public_collection.Collection,
    keyword: str,
    *,
    sort: str = "general",
    note_type: str = "all",
    publish_time: str = "all",
    min_likes: int = 0,
    min_saves: int = 0,
    max_publish_days: int = 0,
) -> dict[str, Any]:
    kw = str(keyword or "").strip()
    if not 1 <= len(kw) <= 100 or re.search(r"[\x00-\x1f\x7f]", kw):
        raise HTTPException(422, "请输入有效的小红书搜索关键词（1–100 字）")
    if sort not in _EI_SORT_MAP:
        raise HTTPException(422, "排序参数无效")
    if note_type not in _EI_TYPE_MAP:
        raise HTTPException(422, "笔记类型筛选参数无效")
    if publish_time not in _EI_DATE_MAP:
        raise HTTPException(422, "发布时间筛选参数无效")
    if not monid_configured():
        raise HTTPException(503, missing_monid_key_reason("小红书"))

    ei_params: dict[str, Any] = {"keyword": kw}
    if publish_time != "all":
        ei_params["date_range"] = _EI_DATE_MAP[publish_time]
    if sort != "general":
        ei_params["sort"] = _EI_SORT_MAP[sort]
    if note_type != "all":
        ei_params["content_type"] = _EI_TYPE_MAP[note_type]

    res = run_monid_xhs(service, "xhs_search_notes", PROVIDER_EVERYINFRA, EP_EI_SEARCH, ei_params)
    used_provider = PROVIDER_EVERYINFRA
    source_mode = "keyword_search"
    cost_cents = float(res.get("cost_cents") or 0)

    # Fallback 1: TikHub Pugongying Content Square (stable ~6s, 34 hot notes/call with real read_count & fans)
    if not res.get("ok") and not res.get("missing_key") and not res.get("budget_exhausted"):
        pgy_body: dict[str, Any] = {
            "biz_type": 1,
            "date_range": _PGY_SEARCH_WINDOW_MAP[publish_time],
            "order_by": _PGY_SEARCH_SORT_MAP[sort],
            "search_word": _normalize_batch_keywords(kw),
            "page_num": 1,
            "page_size": 34,
        }
        if note_type == "normal":
            pgy_body["note_type"] = 1
        elif note_type == "video":
            pgy_body["note_type"] = 2
        res = run_monid_xhs(service, "xhs_search_notes", PROVIDER_TIKHUB, EP_TH_PGY_SQUARE, pgy_body)
        used_provider = PROVIDER_TIKHUB
        source_mode = "pgy_hot_search_fallback"
        cost_cents += float(res.get("cost_cents") or 0)

    # Fallback 2: EveryInfra Pugongying Content Square (stable ~14s, 20 notes/call, handles narrow long-tail phrases)
    if not res.get("ok") and not res.get("missing_key") and not res.get("budget_exhausted"):
        res = run_monid_xhs(
            service,
            "xhs_search_notes",
            PROVIDER_EVERYINFRA,
            EP_EI_PGY_SQUARE,
            {"keyword": kw.split(",")[0].strip()},
        )
        used_provider = PROVIDER_EVERYINFRA
        source_mode = "ei_pgy_search_fallback"
        cost_cents += float(res.get("cost_cents") or 0)

    # Fallback 3: TikHub app_v2 search_notes
    if not res.get("ok") and not res.get("missing_key") and not res.get("budget_exhausted"):
        th_params = {
            "keyword": kw,
            "page": 1,
            "sort_type": _TH_SORT_MAP[sort],
            "note_type": _TH_TYPE_MAP[note_type],
            "time_filter": _TH_DATE_MAP[publish_time],
        }
        res = run_monid_xhs(service, "xhs_search_notes", PROVIDER_TIKHUB, EP_TH_SEARCH_NOTES, th_params)
        used_provider = PROVIDER_TIKHUB
        source_mode = "app_v2_search_fallback"
        cost_cents += float(res.get("cost_cents") or 0)

    if not res.get("ok"):
        status_code = 503 if res.get("missing_key") else 502
        raise HTTPException(status_code, str(res.get("reason") or "小红书关键词搜索未完成"))

    raw_items = _extract_note_items(res.get("output"))
    saved_items: list[dict[str, Any]] = []
    with service.db() as db:
        for raw_n in raw_items:
            norm_n = _normalize_xhs_note(
                raw_n,
                provider=used_provider,
                source_mode=source_mode,
                is_full_detail=False,
            )
            if norm_n:
                saved_items.append(_upsert_xhs_note(db, norm_n, include_full=False))

    if sort == "latest":
        saved_items.sort(key=lambda x: str(x.get("publish_time") or ""), reverse=True)
    elif sort == "hot":
        saved_items.sort(key=lambda x: (int(x.get("like_count") or 0), int(x.get("collect_count") or 0)), reverse=True)
    elif sort == "most_saved":
        saved_items.sort(key=lambda x: (int(x.get("collect_count") or 0), int(x.get("like_count") or 0)), reverse=True)
    elif sort == "most_commented":
        saved_items.sort(key=lambda x: (int(x.get("comment_count") or 0), int(x.get("like_count") or 0)), reverse=True)

    filtered_items, stats = _filter_post_items(
        saved_items,
        min_likes=max(0, int(min_likes or 0)),
        min_saves=max(0, int(min_saves or 0)),
        max_publish_days=max(0, int(max_publish_days or 0)),
    )

    return {
        "ok": True,
        "keyword": kw,
        "provider": used_provider,
        "source_mode": source_mode,
        "fetched_count": len(filtered_items),
        "cost_cents": round(cost_cents, 4),
        "stats": stats,
        "items": filtered_items,
    }


def fetch_xhs_note_detail(
    service: public_collection.Collection,
    *,
    note_id: str = "",
    url: str = "",
    share_text: str = "",
    include_comments: bool = False,
    force_refresh: bool = False,
) -> dict[str, Any]:
    target = parse_xhs_note_target(note_id=note_id, url=url, share_text=share_text)
    nid = target["note_id"]
    share_url = target["share_url"]
    xsec_token = target["xsec_token"]
    web_url = target["web_url"]

    service.setup()
    cached_row: dict[str, Any] | None = None
    with service.db() as db:
        row = None
        if nid:
            row = db.execute("SELECT * FROM xhs_notes WHERE note_id=?", (nid,)).fetchone()
        elif share_url:
            row = db.execute("SELECT * FROM xhs_notes WHERE share_url=? LIMIT 1", (share_url,)).fetchone()
        if row is not None:
            cached_row = dict(row)

    if cached_row is not None:
        nid = nid or str(cached_row["note_id"])
        if not xsec_token and cached_row.get("xsec_token"):
            xsec_token = str(cached_row["xsec_token"])
            web_url = str(cached_row.get("url") or f"https://www.xiaohongshu.com/explore/{nid}?xsec_token={xsec_token}")
        has_cached_comments = bool(_parse_json_list(cached_row.get("comments_json")))
        if not force_refresh and cached_row.get("has_full_text") and (not include_comments or has_cached_comments):
            return {
                "ok": True,
                "cached": True,
                "provider": cached_row.get("source_provider") or "cache",
                "cost_cents": 0.0,
                "note": _public_note_view(cached_row, include_full=True),
            }

    if not monid_configured():
        raise HTTPException(503, missing_monid_key_reason("小红书"))

    cost_cents = 0.0
    norm_note: dict[str, Any] | None = None
    used_provider = ""

    # Route 1: Full web URL with xsec_token (and no xhslink short link) -> everyinfra ($0.0056)
    if web_url and xsec_token and not share_url:
        res = run_monid_xhs(service, "xhs_note_detail", PROVIDER_EVERYINFRA, EP_EI_NOTE, {"url": web_url})
        cost_cents += float(res.get("cost_cents") or 0)
        if res.get("ok"):
            items = _extract_note_items(res.get("output"))
            if items:
                norm_note = _normalize_xhs_note(
                    items[0],
                    provider=PROVIDER_EVERYINFRA,
                    source_mode="note_detail",
                    is_full_detail=True,
                )
                used_provider = PROVIDER_EVERYINFRA
        elif res.get("missing_key") or res.get("budget_exhausted"):
            status_code = 503 if res.get("missing_key") else 502
            raise HTTPException(status_code, str(res.get("reason")))

    # Route 2: xhslink.com mobile share link OR bare note_id (or fallback when xsec_token expired) -> tikhub app_v2 ($0.01)
    if norm_note is None:
        th_query: dict[str, Any] = {"share_text": share_url} if share_url else {"note_id": nid}
        prefer_video = bool(cached_row and cached_row.get("note_type") == "video")
        ep_order = [EP_TH_VIDEO_NOTE, EP_TH_IMAGE_NOTE] if prefer_video else [EP_TH_IMAGE_NOTE, EP_TH_VIDEO_NOTE]
        last_reason = ""
        for idx, ep in enumerate(ep_order):
            res = run_monid_xhs(service, "xhs_note_detail", PROVIDER_TIKHUB, ep, th_query)
            cost_cents += float(res.get("cost_cents") or 0)
            if res.get("ok"):
                items = _extract_note_items(res.get("output"))
                if items:
                    candidate = _normalize_xhs_note(
                        items[0],
                        provider=PROVIDER_TIKHUB,
                        source_mode="note_detail",
                        is_full_detail=True,
                        fallback_share_url=share_url,
                    )
                    if candidate and (candidate["content"] or candidate["images"] or candidate["video_url"] or idx == 1):
                        norm_note = candidate
                        used_provider = PROVIDER_TIKHUB
                        break
            else:
                last_reason = str(res.get("reason") or "")
                if res.get("missing_key") or res.get("budget_exhausted"):
                    status_code = 503 if res.get("missing_key") else 502
                    raise HTTPException(status_code, last_reason)
        if norm_note is None:
            raise HTTPException(502, last_reason or "未能获取该小红书笔记的详情内容")

    if include_comments:
        c_res: dict[str, Any]
        if used_provider == PROVIDER_EVERYINFRA and web_url and xsec_token:
            c_res = run_monid_xhs(service, "xhs_note_comments", PROVIDER_EVERYINFRA, EP_EI_COMMENTS, {"url": web_url})
        else:
            c_query = {"share_text": share_url} if share_url else {"note_id": norm_note["note_id"]}
            c_res = run_monid_xhs(service, "xhs_note_comments", PROVIDER_TIKHUB, EP_TH_NOTE_COMMENTS, c_query)
        cost_cents += float(c_res.get("cost_cents") or 0)
        if c_res.get("ok"):
            norm_note["comments"] = _extract_comments(c_res.get("output"))

    with service.db() as db:
        saved_view = _upsert_xhs_note(db, norm_note, include_full=True)

    return {
        "ok": True,
        "cached": False,
        "provider": used_provider,
        "cost_cents": round(cost_cents, 4),
        "note": saved_view,
    }


# ── $0 Public Third-Party Hot Trends Snapshot (46.la) ────────────────────────

def _clean_cell_text(parts: list[str]) -> str:
    return re.sub(r"\s+", " ", "".join(parts)).strip()


class _HotRankingParser(HTMLParser):
    """Read only tbody#hot-list and #update-time; ignore scripts, styles, and unrelated tables."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.table_open = False
        self.table_count = 0
        self.row: list[dict[str, Any]] | None = None
        self.cell: dict[str, Any] | None = None
        self.rows: list[list[dict[str, Any]]] = []
        self.update_depth = 0
        self.update_text: list[str] = []
        self.ignored_depth = 0
        self.issues: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag in {"script", "style"}:
            self.ignored_depth += 1
        if self.update_depth:
            if tag not in {"br", "img", "input", "hr", "meta", "link"}:
                self.update_depth += 1
        elif attributes.get("id") == "update-time":
            self.update_depth = 1
        if tag == "tbody" and attributes.get("id") == "hot-list":
            self.table_open = True
            self.table_count += 1
        elif self.table_open and tag == "tr":
            if self.row is not None:
                self.issues.append("榜单存在未闭合的行，已跳过该行。")
            self.row = []
            self.cell = None
        elif self.row is not None and tag == "td":
            if self.cell is not None:
                self.issues.append("榜单单元格结构异常。")
            self.cell = {"text": [], "links": []}
            self.row.append(self.cell)
        elif self.cell is not None and tag == "a":
            self.cell["links"].append(attributes.get("href") or "")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"}:
            self.ignored_depth = max(0, self.ignored_depth - 1)
        if self.update_depth:
            self.update_depth -= 1
        if tag == "td":
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None
            self.cell = None
        elif tag == "tbody" and self.table_open:
            if self.row is not None:
                self.issues.append("榜单存在未闭合的行，已跳过该行。")
            self.table_open = False
            self.row = None
            self.cell = None

    def handle_data(self, data: str) -> None:
        if self.ignored_depth:
            return
        if self.update_depth:
            self.update_text.append(data)
        if self.cell is not None:
            self.cell["text"].append(data)


def parse_public_hot_ranking_html(html_text: str, limit: int = 20) -> tuple[list[dict[str, Any]], str, list[str]]:
    """Parse 46.la public Xiaohongshu hot-search HTML snapshot without fabricating missing ranks."""
    parser = _HotRankingParser()
    parser.feed(html_text)
    parser.close()
    issues = list(parser.issues)
    updated_raw = _clean_cell_text(parser.update_text)
    if parser.table_count != 1:
        return [], updated_raw, issues + ["未找到唯一的 tbody#hot-list，公开聚合页可能处于维护、验证页或结构已变更。"]
    if parser.table_open or parser.row is not None:
        return [], updated_raw, issues + ["榜单 HTML 未完整闭合，拒绝使用截断页面。"]

    candidates: list[dict[str, Any]] = []
    for row_index, row in enumerate(parser.rows, start=1):
        if len(row) != 3:
            issues.append(f"第 {row_index} 行不是三列结构，已跳过。")
            continue
        rank_raw, topic, heat_raw = [_clean_cell_text(cell["text"]) for cell in row]
        links = row[1]["links"]
        if not re.fullmatch(r"[1-9][0-9]*", rank_raw) or not topic or not heat_raw or len(links) != 1:
            issues.append(f"第 {row_index} 行缺少有效序号、话题、链接或热度原文，已跳过。")
            continue
        topic_url = str(links[0]).strip()
        try:
            u = urlsplit(topic_url)
            valid_url = (
                u.scheme in {"https", "http"}
                and (u.hostname or "").lower() in {"xiaohongshu.com", "www.xiaohongshu.com"}
                and not u.username
                and not u.password
            )
        except ValueError:
            valid_url = False
        if not valid_url:
            issues.append(f"第 {row_index} 行不是有效的小红书公开话题链接，已跳过。")
            continue
        candidates.append({
            "rank": int(rank_raw),
            "topic": topic,
            "topic_url": topic_url,
            "heat_raw": heat_raw,
            "metric_meaning": HOT_METRIC_MEANING,
        })

    rank_counts = Counter(item["rank"] for item in candidates)
    duplicate_ranks = sorted(r for r, c in rank_counts.items() if c > 1)
    if duplicate_ranks:
        issues.append(f"检测到重复序号并已剔除：{duplicate_ranks}。")
    capped = max(1, min(50, int(limit)))
    items = sorted(
        (item for item in candidates if item["rank"] <= capped and rank_counts[item["rank"]] == 1),
        key=lambda item: item["rank"],
    )
    return items, updated_raw, issues


def _fetch_public_hot_html(session: requests.Session | None = None) -> str:
    own_session = session is None
    sess = session or requests.Session()
    if own_session:
        sess.trust_env = False
    try:
        body, resp = safe_http_get_bytes(
            sess,
            HOT_SOURCE_URL,
            headers={
                "User-Agent": "WXCollect-HotTrends/1.0 (public snapshot)",
                "Accept": "text/html",
                "Accept-Encoding": "identity",
            },
            timeout=15.0,
            max_bytes=HOT_MAX_HTML_BYTES,
            max_redirects=2,
        )
        content_type = ""
        if hasattr(resp, "headers") and resp.headers is not None:
            content_type = str(resp.headers.get("Content-Type") or resp.headers.get("content-type") or "")
        m = re.search(r"charset=([A-Za-z0-9._-]+)", content_type, re.IGNORECASE)
        encoding = m.group(1) if m else "utf-8"
        try:
            return body.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            return body.decode("utf-8", errors="replace")
    finally:
        if own_session:
            sess.close()


def _filter_hot_items(items: list[dict[str, Any]], keyword: str, limit: int) -> list[dict[str, Any]]:
    sliced = [item for item in items if int(item.get("rank") or 0) <= limit]
    kw = keyword.strip().lower()
    if not kw:
        return sliced
    # Preserve original ranks per xhs-public-hotspot-collector contract
    return [item for item in sliced if kw in str(item.get("topic") or "").lower()]


def fetch_xhs_hot_trends(
    service: public_collection.Collection,
    *,
    limit: int = 20,
    keyword: str = "",
    force_refresh: bool = False,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Fetch $0 public third-party Xiaohongshu hot-search snapshot with cache & graceful degradation."""
    capped_limit = max(1, min(50, int(limit)))
    kw = str(keyword or "").strip()
    if len(kw) > 60 or re.search(r"[\x00-\x1f\x7f]", kw):
        raise HTTPException(422, "筛选关键词长度不能超过 60 字")

    service.setup()
    cached_snap: dict[str, Any] | None = None
    with service.db() as db:
        row = db.execute("SELECT * FROM xhs_hot_snapshots WHERE id = 1").fetchone()
        if row is not None:
            cached_snap = dict(row)

    now_utc = datetime.now(timezone.utc)
    if cached_snap and not force_refresh:
        try:
            obs_dt = datetime.fromisoformat(str(cached_snap["observed_at"]).replace("Z", "+00:00"))
            age_sec = (now_utc - obs_dt).total_seconds()
        except ValueError:
            age_sec = HOT_CACHE_TTL_SECONDS + 1
        cached_items = _parse_json_list(cached_snap.get("items_json"))
        if age_sec < HOT_CACHE_TTL_SECONDS and cached_items:
            filtered = _filter_hot_items(cached_items, kw, capped_limit)
            return {
                "ok": True,
                "title": "第三方小红书热搜快照（非官方榜单）",
                "status": cached_snap["status"],
                "cached": True,
                "stale_cache": False,
                "cost_cents": 0.0,
                "source_url": cached_snap["source_url"],
                "observed_at": cached_snap["observed_at"],
                "page_updated_raw": cached_snap["page_updated_raw"],
                "requested_limit": capped_limit,
                "keyword": kw,
                "count": len(filtered),
                "items": filtered,
                "warnings": _parse_json_list(cached_snap.get("warnings_json")) or list(HOT_BASE_WARNINGS),
            }

    observed_iso = now_utc.isoformat(timespec="seconds").replace("+00:00", "Z")
    fetch_error = ""
    items: list[dict[str, Any]] = []
    updated_raw = ""
    issues: list[str] = []

    try:
        html_text = _fetch_public_hot_html(session=session)
        items, updated_raw, issues = parse_public_hot_ranking_html(html_text, limit=50)
    except (requests.RequestException, UnsafeURLError, OSError, ValueError) as exc:
        fetch_error = f"读取第三方热搜公开页未成功（{type(exc).__name__}），未执行任何反爬绕过。"

    warnings = [*HOT_BASE_WARNINGS, *issues]
    if fetch_error:
        warnings.append(fetch_error)

    if items:
        status = "partial" if issues else "complete"
        with service.db() as db:
            db.execute(
                """INSERT OR REPLACE INTO xhs_hot_snapshots(
                       id, source_url, observed_at, page_updated_raw, status, items_json, warnings_json
                   ) VALUES (1, ?, ?, ?, ?, ?, ?)""",
                (
                    HOT_SOURCE_URL,
                    observed_iso,
                    updated_raw[:120],
                    status,
                    json.dumps(items, ensure_ascii=False),
                    json.dumps(warnings, ensure_ascii=False),
                ),
            )
        filtered = _filter_hot_items(items, kw, capped_limit)
        return {
            "ok": True,
            "title": "第三方小红书热搜快照（非官方榜单）",
            "status": status,
            "cached": False,
            "stale_cache": False,
            "cost_cents": 0.0,
            "source_url": HOT_SOURCE_URL,
            "observed_at": observed_iso,
            "page_updated_raw": updated_raw,
            "requested_limit": capped_limit,
            "keyword": kw,
            "count": len(filtered),
            "items": filtered,
            "warnings": warnings,
        }

    # Graceful degradation: return previous cached snapshot marked stale if available, else clean empty degraded result
    if cached_snap and _parse_json_list(cached_snap.get("items_json")):
        stale_items = _filter_hot_items(_parse_json_list(cached_snap["items_json"]), kw, capped_limit)
        degraded_warnings = [
            "本次刷新公开热搜页未能取得新快照，已优雅降级返回最近一次本地缓存快照。",
            *warnings,
        ]
        return {
            "ok": True,
            "title": "第三方小红书热搜快照（非官方榜单 · 历史缓存降级）",
            "status": "degraded_stale_cache",
            "cached": True,
            "stale_cache": True,
            "cost_cents": 0.0,
            "source_url": cached_snap["source_url"],
            "observed_at": cached_snap["observed_at"],
            "page_updated_raw": cached_snap["page_updated_raw"],
            "requested_limit": capped_limit,
            "keyword": kw,
            "count": len(stale_items),
            "items": stale_items,
            "warnings": degraded_warnings,
        }

    return {
        "ok": True,
        "title": "第三方小红书热搜快照（暂未取得有效榜单）",
        "status": "degraded_empty",
        "cached": False,
        "stale_cache": False,
        "cost_cents": 0.0,
        "source_url": HOT_SOURCE_URL,
        "observed_at": observed_iso,
        "page_updated_raw": updated_raw,
        "requested_limit": capped_limit,
        "keyword": kw,
        "count": 0,
        "items": [],
        "warnings": warnings,
    }


# ── FastAPI Routes (/api/xhs/*) ──────────────────────────────────────────────

class CollectXhsCreatorPayload(BaseModel):
    creator: str = Field(min_length=1, max_length=500)


class SearchXhsPayload(BaseModel):
    keyword: str = Field(min_length=1, max_length=100)
    sort: str = Field(default="general")
    note_type: str = Field(default="all")
    publish_time: str = Field(default="all")
    min_likes: int = Field(default=0, ge=0)
    min_saves: int = Field(default=0, ge=0)
    max_publish_days: int = Field(default=0, ge=0, le=3650)


class DiscoverXhsHotPayload(BaseModel):
    keywords: str = Field(default="", max_length=100)
    board: str = Field(default="hot")
    window_days: int = Field(default=7)
    sort: str = Field(default="likes")
    category: str = Field(default="", max_length=60)
    note_type: str = Field(default="all")
    max_publish_days: int = Field(default=0, ge=0, le=3650)
    min_likes: int = Field(default=0, ge=0)
    min_saves: int = Field(default=0, ge=0)
    low_follower_viral_only: bool = Field(default=False)
    page: int = Field(default=1, ge=1, le=3)


class FetchXhsDetailPayload(BaseModel):
    note_id: str = Field(default="", max_length=64)
    url: str = Field(default="", max_length=2048)
    share_text: str = Field(default="", max_length=1024)
    include_comments: bool = Field(default=False)
    force_refresh: bool = Field(default=False)


@router.get("/status")
def xhs_status():
    service = public_collection.store()
    spend = service.spend_summary()
    archive = list_archived_xhs_notes(service, limit=1)
    managed_by_deploy = system_monid_managed()
    return {
        "configured": monid_configured(),
        "sponsored_quota": spend.get("sponsored_quota"),
        "can_configure_member_key": not managed_by_deploy,
        "has_member_key": member_monid_key_path().is_file(),
        "total_notes": archive["total"],
        "creators": archive["creators"],
        "daily_limit_cents": spend["daily_limit_cents"],
        "daily_used_cents": spend["daily_used_cents"],
        "monthly_limit_cents": spend["monthly_limit_cents"],
        "monthly_used_cents": spend["monthly_used_cents"],
    }


@router.get("/notes")
def get_xhs_notes(
    creator: str = "",
    q: str = "",
    note_type: str = "",
    has_full_text_only: bool = False,
    limit: int = Query(50, ge=1, le=200),
):
    return list_archived_xhs_notes(
        public_collection.store(),
        creator=creator,
        query=q,
        note_type=note_type,
        has_full_text_only=has_full_text_only,
        limit=limit,
    )


@router.get("/notes/{note_id}")
def get_xhs_note_item(note_id: str):
    found = get_archived_xhs_note(public_collection.store(), note_id)
    if not found:
        raise HTTPException(404, "未找到该小红书笔记记录")
    return found


@router.post("/collect-creator")
def post_collect_xhs_creator(payload: CollectXhsCreatorPayload):
    return collect_xhs_creator(public_collection.store(), payload.creator)


@router.post("/search")
def post_search_xhs(payload: SearchXhsPayload):
    return search_xhs_by_keyword(
        public_collection.store(),
        payload.keyword,
        sort=payload.sort,
        note_type=payload.note_type,
        publish_time=payload.publish_time,
        min_likes=payload.min_likes,
        min_saves=payload.min_saves,
        max_publish_days=payload.max_publish_days,
    )


@router.post("/discover-hot")
def post_discover_xhs_hot(payload: DiscoverXhsHotPayload):
    return discover_xhs_hot_notes(
        public_collection.store(),
        keywords=payload.keywords,
        board=payload.board,
        window_days=payload.window_days,
        sort=payload.sort,
        category=payload.category,
        note_type=payload.note_type,
        max_publish_days=payload.max_publish_days,
        min_likes=payload.min_likes,
        min_saves=payload.min_saves,
        low_follower_viral_only=payload.low_follower_viral_only,
        page=payload.page,
    )


@router.post("/fetch-detail")
def post_fetch_xhs_detail(payload: FetchXhsDetailPayload):
    return fetch_xhs_note_detail(
        public_collection.store(),
        note_id=payload.note_id,
        url=payload.url,
        share_text=payload.share_text,
        include_comments=payload.include_comments,
        force_refresh=payload.force_refresh,
    )


@router.get("/hot-trends")
def get_xhs_hot_trends_route(
    limit: int = Query(20, ge=1, le=50),
    keyword: str = "",
    force_refresh: bool = False,
):
    return fetch_xhs_hot_trends(
        public_collection.store(),
        limit=limit,
        keyword=keyword,
        force_refresh=force_refresh,
    )
