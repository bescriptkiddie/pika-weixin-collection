"""Sanctioned Monid (TikHub + EveryInfra) fallback for Bilibili space, video, and spoken subtitles.

Used automatically when direct public `api.bilibili.com` requests hit cloud-IP HTTP 412
precondition gates or lack login-gated AI spoken subtitles, without requiring personal
Bilibili cookies or bypassing anti-bot controls.

Guardrails:
- Strictly allows ONLY whitelisted fixed `PER_CALL` endpoints (`<= $0.001` / call).
- Explicitly blocks `PER_RESULT` endpoints (such as `everyinfra:/bilibili/user_posts`).
- Multi-tenant isolation via `monid_reader._key()` (sponsored workers only receive their service credential).
- Durable SQLite reservation in `api_calls` via `public_collection.store().reserve_api_call()`.
"""
from __future__ import annotations

from datetime import datetime
import re
import threading
import time
from typing import Any

from monid_reader import (
    PROCESSING,
    budget_exhausted_reason,
    final_receipt,
    sponsored_member,
    RUN_ID,
    _key as monid_api_key,
    _poll_status,
    _request as monid_http_request,
    monid_configured,
)
import public_collection
from xhs_media import MAX_CALL_MICRO_USD, _ceil_micro_usd

PROVIDER_TIKHUB = "tikhub"
PROVIDER_EVERYINFRA = "everyinfra"

EP_TH_BILI_USER_VIDEOS = "/api/v1/bilibili/web/fetch_user_post_videos"  # PER_CALL $0.001
EP_TH_BILI_ONE_VIDEO = "/api/v1/bilibili/web/fetch_one_video"           # PER_CALL $0.001
EP_TH_BILI_USER_PROFILE = "/api/v1/bilibili/web/fetch_user_profile"     # PER_CALL $0.001
EP_EI_BILI_VIDEO = "/bilibili/video"                                    # PER_CALL $0.000556
EP_EI_BILI_SUBTITLES = "/bilibili/subtitles"                            # PER_CALL $0.000792

BLOCKED_PER_RESULT_ENDPOINTS = frozenset({
    (PROVIDER_EVERYINFRA, "/bilibili/user_posts"),
})

ALLOWED_BILI_ENDPOINTS: dict[tuple[str, str], str] = {
    (PROVIDER_TIKHUB, EP_TH_BILI_USER_VIDEOS): "queryParams",
    (PROVIDER_TIKHUB, EP_TH_BILI_ONE_VIDEO): "queryParams",
    (PROVIDER_TIKHUB, EP_TH_BILI_USER_PROFILE): "queryParams",
    (PROVIDER_EVERYINFRA, EP_EI_BILI_VIDEO): "body",
    (PROVIDER_EVERYINFRA, EP_EI_BILI_SUBTITLES): "body",
}

_bili_offer_cache: dict[tuple[str, str], dict[str, Any]] = {}
_bili_offer_lock = threading.Lock()


def bilibili_monid_available() -> bool:
    return monid_configured()


def _inspect_bili_offer(key: str, provider: str, endpoint: str, deadline: float) -> dict[str, Any] | None:
    pair = (provider, endpoint)
    if pair in BLOCKED_PER_RESULT_ENDPOINTS or pair not in ALLOWED_BILI_ENDPOINTS:
        return None
    now = time.monotonic()
    with _bili_offer_lock:
        cached = _bili_offer_cache.get(pair)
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
    if unit_micro is None or not (0 < unit_micro <= MAX_CALL_MICRO_USD):
        return None

    input_mode = ALLOWED_BILI_ENDPOINTS[pair]
    entry = {
        "unit_micro_usd": unit_micro,
        "input_mode": input_mode,
        "cached_at": now,
    }
    with _bili_offer_lock:
        _bili_offer_cache[pair] = entry
    return entry


def run_monid_bili(
    kind: str,
    provider: str,
    endpoint: str,
    params: dict[str, Any],
    *,
    service: public_collection.Collection | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    pair = (provider, endpoint)
    if pair in BLOCKED_PER_RESULT_ENDPOINTS:
        return {"ok": False, "reason": "B站按条计费接口已被安全策略硬阻断"}
    if pair not in ALLOWED_BILI_ENDPOINTS:
        return {"ok": False, "reason": "B站上游接口不在安全白名单内"}

    key = monid_api_key()
    if not key:
        return {"ok": False, "missing_key": True, "reason": "当前工作区未配置采集密钥"}

    svc = service or public_collection.store()
    effective_deadline = min(deadline if deadline is not None else float("inf"), time.monotonic() + 45.0)
    try:
        offer = _inspect_bili_offer(key, provider, endpoint, effective_deadline)
    except Exception:
        return {"ok": False, "reason": "B站上游单价核验网络超时"}

    if not offer:
        return {"ok": False, "reason": "B站上游单价核验未通过（仅放行 PER_CALL 且 <= $0.01）"}

    unit_micro = int(offer["unit_micro_usd"])
    call_id = svc.reserve_api_call(kind, f"{provider}:{endpoint}", micro_usd=unit_micro)
    if not call_id:
        return {"ok": False, "budget_exhausted": True, "reason": budget_exhausted_reason()}

    input_mode = str(offer["input_mode"])
    remote_id = ""
    try:
        payload = {"provider": provider, "endpoint": endpoint, "input": {input_mode: params}}
        code, data = monid_http_request(key, "/v1/run", payload, effective_deadline)
        remote_id = str(data.get("runId") or "").strip()
        if not RUN_ID.fullmatch(remote_id):
            svc.update_api_call(call_id, status="unknown", cost_micro_usd=None)
            return {"ok": False, "reason": f"B站上游未返回有效任务号（HTTP {code}）"}
        svc.update_api_call(call_id, status="submitted", remote_run_id=remote_id)

        while code in (200, 202) and data.get("status") in PROCESSING:
            left = effective_deadline - time.monotonic()
            if left < 1.0:
                raise TimeoutError
            time.sleep(min(1.5, left))
            code, data = _poll_status(key, remote_id, effective_deadline)
    except Exception:
        svc.update_api_call(call_id, status="unknown", remote_run_id=remote_id)
        return {"ok": False, "reason": "B站上游请求超时或中断"}

    if sponsored_member() and not final_receipt(data, remote_id):
        svc.update_api_call(call_id, status="unknown", remote_run_id=remote_id)
        return {"ok": False, "reason": "未收到匹配的最终回执，费用待核对。"}
    state = str(data.get("status") or "")
    cost = _ceil_micro_usd(data.get("cost"))
    if cost is not None and cost > MAX_CALL_MICRO_USD:
        svc.update_api_call(call_id, status="failed", cost_micro_usd=cost, remote_run_id=remote_id)
        return {"ok": False, "reason": "B站上游账单超出安全上限"}

    provider_resp = data.get("providerResponse") if isinstance(data.get("providerResponse"), dict) else {}
    provider_http = provider_resp.get("httpStatus")
    if code != 200 or state not in {"COMPLETED", "SUCCEEDED"} or provider_http != 200:
        svc.update_api_call(
            call_id,
            status="failed",
            cost_micro_usd=cost if sponsored_member() or cost is not None else (
                0 if state in {"FAILED", "ERROR", "CANCELLED", "CANCELED"} else None
            ),
            remote_run_id=remote_id,
        )
        return {"ok": False, "reason": f"B站上游未返回有效数据（{state or code}）"}

    actual_cost = cost if cost is not None else unit_micro
    svc.update_api_call(call_id, status="completed", cost_micro_usd=cost if sponsored_member() else actual_cost, remote_run_id=remote_id)
    return {
        "ok": True,
        "output": data.get("output"),
        "cost_micro_usd": actual_cost,
        "remote_run_id": remote_id,
    }


def _parse_duration_seconds(raw: Any) -> int:
    if isinstance(raw, (int, float)):
        return max(0, int(raw))
    text = str(raw or "").strip()
    if not text:
        return 0
    if text.isdigit():
        return int(text)
    parts = text.split(":")
    if all(p.isdigit() for p in parts):
        sec = 0
        for p in parts:
            sec = sec * 60 + int(p)
        return sec
    return 0


def _unwrap_bili_data(output: Any) -> dict[str, Any]:
    cur = output
    for _ in range(3):
        if isinstance(cur, dict) and isinstance(cur.get("data"), dict):
            cur = cur["data"]
        else:
            break
    return cur if isinstance(cur, dict) else {}


def fetch_space_videos_via_monid(
    mid: str,
    *,
    max_items: int = 100,
    service: public_collection.Collection | None = None,
) -> dict[str, Any]:
    """Fetch up to `max_items` Bilibili uploader videos via TikHub ($0.001/page of 50)."""
    clean_mid = str(mid or "").strip()
    if not clean_mid.isdigit():
        return {"ok": False, "archives": [], "total": 0, "author": "", "reason": "无效的 B站 UP主 mid"}

    capped = max(1, min(200, int(max_items)))
    page_size = min(50, max(25, capped))
    max_pages = max(1, (capped + page_size - 1) // page_size)
    archives: list[dict[str, Any]] = []
    total = 0
    author_name = ""

    for pn in range(1, max_pages + 1):
        res = run_monid_bili(
            "bili_space_videos",
            PROVIDER_TIKHUB,
            EP_TH_BILI_USER_VIDEOS,
            {"uid": clean_mid, "pn": pn, "ps": page_size, "order": "pubdate"},
            service=service,
        )
        if not res.get("ok"):
            if archives:
                break
            return {"ok": False, "archives": [], "total": 0, "author": "", "reason": str(res.get("reason") or "")}

        data = _unwrap_bili_data(res.get("output"))
        page_info = data.get("page") if isinstance(data.get("page"), dict) else {}
        if page_info.get("count"):
            try:
                total = int(page_info["count"])
            except (TypeError, ValueError):
                pass
        vlist = (data.get("list") or {}).get("vlist") if isinstance(data.get("list"), dict) else data.get("vlist")
        if not isinstance(vlist, list) or not vlist:
            break

        for v in vlist:
            if not isinstance(v, dict):
                continue
            bvid = str(v.get("bvid") or "").strip()
            if not bvid:
                continue
            v_author = str(v.get("author") or "").strip()
            if v_author and not author_name:
                author_name = v_author
            pic = str(v.get("pic") or "").strip()
            if pic.startswith("//"):
                pic = "https:" + pic
            archives.append({
                "bvid": bvid,
                "aid": v.get("aid"),
                "title": str(v.get("title") or bvid).strip(),
                "url": f"https://www.bilibili.com/video/{bvid}/",
                "pubdate": v.get("created") or v.get("pubdate"),
                "duration": _parse_duration_seconds(v.get("length") or v.get("duration")),
                "cover": pic,
                "desc": str(v.get("description") or v.get("desc") or "").strip(),
                "author": v_author,
                "play": v.get("play"),
                "comment_count": v.get("comment") or v.get("video_review"),
                "mid": clean_mid,
                "series_id": "",
                "series_name": "",
                "fetch_mode": "monid_tikhub_space",
            })
        if len(archives) >= capped or (total and len(archives) >= total) or len(vlist) < page_size:
            break

    return {
        "ok": bool(archives),
        "archives": archives[:capped],
        "total": total or len(archives),
        "author": author_name,
        "reason": "" if archives else "未获取到该 UP 主的公开视频列表",
    }


def fetch_video_metadata_via_monid(
    bvid: str,
    *,
    service: public_collection.Collection | None = None,
) -> dict[str, Any] | None:
    """Fetch single Bilibili video metadata via TikHub ($0.001) or EveryInfra ($0.000556)."""
    clean_bvid = str(bvid or "").strip()
    if not re.fullmatch(r"BV[0-9A-Za-z]+", clean_bvid):
        return None

    res = run_monid_bili(
        "bili_one_video",
        PROVIDER_TIKHUB,
        EP_TH_BILI_ONE_VIDEO,
        {"bv_id": clean_bvid},
        service=service,
    )
    if res.get("ok"):
        data = _unwrap_bili_data(res.get("output"))
        if data.get("bvid") or data.get("title"):
            pages = data.get("pages") if isinstance(data.get("pages"), list) else []
            cid = data.get("cid") or (pages[0].get("cid") if pages and isinstance(pages[0], dict) else 0)
            pic = str(data.get("pic") or "").strip()
            if pic.startswith("//"):
                pic = "https:" + pic
            return {
                **data,
                "bvid": str(data.get("bvid") or clean_bvid),
                "cid": cid or 0,
                "pic": pic,
            }

    # Fallback to everyinfra /bilibili/video ($0.000556)
    ei = run_monid_bili(
        "bili_one_video",
        PROVIDER_EVERYINFRA,
        EP_EI_BILI_VIDEO,
        {"url": f"https://www.bilibili.com/video/{clean_bvid}"},
        service=service,
    )
    if ei.get("ok"):
        out = ei.get("output") if isinstance(ei.get("output"), dict) else {}
        item = out.get("results")
        if isinstance(item, list) and item:
            item = item[0]
        if isinstance(item, dict) and (item.get("title") or item.get("id")):
            pub_ts = 0
            posted_at = str(item.get("posted_at") or "").strip()
            if posted_at:
                try:
                    pub_ts = int(datetime.fromisoformat(posted_at.replace("Z", "+00:00")).timestamp())
                except ValueError:
                    pub_ts = 0
            return {
                "bvid": clean_bvid,
                "aid": 0,
                "cid": 0,
                "title": str(item.get("title") or clean_bvid),
                "desc": str(item.get("text") or ""),
                "pubdate": pub_ts,
                "duration": _parse_duration_seconds(item.get("duration_seconds") or item.get("duration_sec")),
                "pic": str(item.get("thumbnail_url") or ""),
                "owner": {"name": str(item.get("author_name") or "")},
            }
    return None


def fetch_subtitles_via_monid(
    bvid: str,
    *,
    service: public_collection.Collection | None = None,
) -> tuple[str, list[dict[str, Any]], str, str]:
    """Fetch timed spoken subtitles of a Bilibili video via EveryInfra ($0.000792 PER_CALL)."""
    clean_bvid = str(bvid or "").strip()
    if not re.fullmatch(r"BV[0-9A-Za-z]+", clean_bvid):
        return "", [], "", ""

    video_url = f"https://www.bilibili.com/video/{clean_bvid}"
    res = run_monid_bili(
        "bili_video_subtitles",
        PROVIDER_EVERYINFRA,
        EP_EI_BILI_SUBTITLES,
        {"url": video_url},
        service=service,
    )
    if not res.get("ok"):
        return "", [], "", ""

    out = res.get("output") if isinstance(res.get("output"), dict) else {}
    item = out.get("results")
    if isinstance(item, list) and item:
        item = item[0]
    if not isinstance(item, dict):
        item = out

    raw_segments = item.get("segments") if isinstance(item.get("segments"), list) else []
    segments: list[dict[str, Any]] = []
    lines: list[str] = []
    for seg in raw_segments:
        if not isinstance(seg, dict):
            continue
        txt = str(seg.get("text") or seg.get("content") or "").strip()
        if not txt:
            continue
        start = float(seg.get("start") or seg.get("from") or seg.get("start_sec") or 0.0)
        end = float(seg.get("end") or seg.get("to") or seg.get("end_sec") or start)
        segments.append({"start": start, "end": end, "text": txt})
        lines.append(txt)

    full_text = "\n".join(lines).strip() or str(item.get("text") or "").strip()
    if not full_text:
        return "", [], "", ""

    import json as _json

    raw_json = _json.dumps(
        {
            "provider": "everyinfra:/bilibili/subtitles",
            "bvid": clean_bvid,
            "language": item.get("language") or "zh",
            "segments": segments,
            "text": full_text,
        },
        ensure_ascii=False,
        indent=2,
    )
    return full_text, segments, f"monid://everyinfra/bilibili/subtitles/{clean_bvid}", raw_json
