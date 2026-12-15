"""WeChat Official Account (公众号) discovery & WeChat Channels (视频号) collection via Monid/TikHub.

All upstream calls enforce:
1. Fixed PER_CALL = $0.01 (10,000 micro-USD) contract verification via /v1/inspect
2. Durable SQLite reservation in `api_calls` BEFORE every POST /v1/run
3. Unified daily & monthly spend caps shared with `public_collection.py`
4. Workspace-local caching of resolved `gh_...` / `v2_...@finder` profiles and collected videos
"""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
from html import unescape
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from monid_reader import (
    PROCESSING,
    budget_exhausted_reason,
    final_receipt,
    sponsored_member,
    RUN_ID,
    UNIT_MICRO_USD,
    _key as monid_api_key,
    _micro_usd,
    _poll_status,
    _request as monid_http_request,
    member_monid_key_path,
    missing_monid_key_reason,
    monid_configured,
    system_monid_managed,
)
import public_collection
from public_collection import CN_TZ, LIMIT, article_id, stamp
from public_discovery import canonical_article
from public_reader import normalized

PROVIDER = "tikhub"
EP_SEARCH = "/api/v1/wechat_search/v2/fetch_search"
EP_MP_ARTICLES = "/api/v1/wechat_mp/v2/fetch_account_articles"
EP_SEARCH_VIDEOS = "/api/v1/wechat_search/v2/fetch_search_videos"
EP_CHANNELS_USER_VIDEOS = "/api/v1/wechat_channels/v2/fetch_user_videos"
EP_CHANNELS_VIDEO_DETAIL = "/api/v1/wechat_channels/v2/fetch_video_detail"
EP_CHANNELS_ID_TO_USER = "/api/v1/wechat_channels/v2/fetch_channel_id_to_username"

ALLOWED_ENDPOINTS = {
    EP_SEARCH,
    EP_MP_ARTICLES,
    EP_SEARCH_VIDEOS,
    EP_CHANNELS_USER_VIDEOS,
    EP_CHANNELS_VIDEO_DETAIL,
    EP_CHANNELS_ID_TO_USER,
}

TAG_RE = re.compile(r"<[^>]{1,200}>")
FINDER_RE = re.compile(r"^v2_[0-9a-fA-F]+@finder$")
SPH_ID_RE = re.compile(r"^sph[A-Za-z0-9_-]{4,64}$")
SHARE_URL_RE = re.compile(r"^https?://weixin\.qq\.com/sph/[A-Za-z0-9]+/?$")
OBJECT_ID_RE = re.compile(r"^[0-9]{10,30}$")

_price_cache: dict[str, float] = {}
_price_lock = threading.Lock()

router = APIRouter(prefix="/api/channels")


def normalize_mp_article_url(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    trimmed = value.strip()
    if "#" in trimmed and trimmed.lower().startswith(("https://mp.weixin.qq.com/s", "http://mp.weixin.qq.com/s")):
        trimmed = trimmed.split("#", 1)[0]
    if trimmed.lower().startswith("http://mp.weixin.qq.com/s"):
        trimmed = "https://" + trimmed[7:]
    return canonical_article(trimmed)


def strip_html(value: Any) -> str:
    raw = str(value or "")
    if not raw:
        return ""
    cleaned = unescape(TAG_RE.sub("", raw))
    return re.sub(r"[ \t\r\f\v]+", " ", cleaned).strip()


def format_timestamp(value: Any) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, (int, float)) and value > 1_000_000_000:
        return datetime.fromtimestamp(float(value), tz=CN_TZ).strftime("%Y-%m-%d %H:%M:%S")
    raw = str(value).strip()
    if raw.isdigit() and int(raw) > 1_000_000_000:
        return datetime.fromtimestamp(int(raw), tz=CN_TZ).strftime("%Y-%m-%d %H:%M:%S")
    return raw[:64]


def _verify_fixed_one_cent_offer(key: str, endpoint: str, deadline: float) -> bool:
    if endpoint not in ALLOWED_ENDPOINTS:
        return False
    now = time.monotonic()
    with _price_lock:
        cached_at = _price_cache.get(endpoint)
        if not sponsored_member() and cached_at is not None and now - cached_at < 600:
            return True
    code, offer = monid_http_request(key, "/v1/inspect", {"provider": PROVIDER, "endpoint": endpoint}, deadline)
    price = offer.get("price") if isinstance(offer, dict) else None
    ok = (
        code == 200
        and offer.get("provider") == PROVIDER
        and offer.get("endpoint") == endpoint
        and isinstance(price, dict)
        and price.get("type") == "PER_CALL"
        and _micro_usd(price.get("amount")) == UNIT_MICRO_USD
    )
    if ok:
        with _price_lock:
            _price_cache[endpoint] = now
    return ok


def run_tikhub(
    service: public_collection.Collection,
    kind: str,
    endpoint: str,
    body: dict[str, Any],
    *,
    run_id: str | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    """Verify $0.01 fixed price, durably reserve 1 cent, submit POST /v1/run, and poll to completion."""
    key = monid_api_key()
    if not key:
        return {"ok": False, "reason": missing_monid_key_reason("视频号")}

    effective_deadline = min(deadline if deadline is not None else float("inf"), time.monotonic() + 55.0)
    try:
        if not _verify_fixed_one_cent_offer(key, endpoint, effective_deadline):
            return {"ok": False, "reason": "上游接口单价核验未通过，已停止调用"}
    except Exception:
        return {"ok": False, "reason": "上游单价查询超时或网络异常，未发起扣费请求"}

    call_id = service.reserve_api_call(kind, endpoint, run_id=run_id, cents=1)
    if not call_id:
        return {"ok": False, "reason": budget_exhausted_reason()}

    remote_id = ""
    try:
        payload = {"provider": PROVIDER, "endpoint": endpoint, "input": {"body": body}}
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
    cost = _micro_usd(data.get("cost"))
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

    actual_cost = cost if cost is not None else UNIT_MICRO_USD
    service.update_api_call(call_id, status="completed", cost_micro_usd=cost if sponsored_member() else actual_cost, remote_run_id=remote_id)
    output = data.get("output") if isinstance(data.get("output"), dict) else {}
    return {
        "ok": True,
        "output": output,
        "cost_cents": actual_cost / 10000.0,
        "remote_run_id": remote_id,
    }


# ── Shared Profile Cache (公众号 gh_... & 视频号 v2_...@finder) ───────────────

def get_cached_profile(service: public_collection.Collection, kind: str, query_name: str) -> dict[str, Any] | None:
    qnorm = normalized(query_name)
    if not qnorm:
        return None
    service.setup()
    with service.db() as db:
        row = db.execute(
            "SELECT * FROM wechat_profiles WHERE kind=? AND query_norm=?",
            (kind, qnorm),
        ).fetchone()
    return dict(row) if row else None


def save_profile(
    service: public_collection.Collection,
    *,
    kind: str,
    query_norm: str,
    nickname: str,
    username: str,
    alias: str = "",
    signature: str = "",
    avatar_url: str = "",
    extra: dict[str, Any] | None = None,
) -> None:
    if not query_norm or not username:
        return
    with service.db() as db:
        db.execute(
            """INSERT OR REPLACE INTO wechat_profiles(kind, query_norm, nickname, username, alias, signature, avatar_url, extra_json, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                kind,
                query_norm,
                nickname[:160],
                username[:256],
                alias[:160],
                signature[:600],
                avatar_url[:1024],
                json.dumps(extra or {}, ensure_ascii=False),
                stamp(),
            ),
        )


def parse_and_cache_account_search(
    service: public_collection.Collection,
    query_name: str,
    items: list[Any],
) -> dict[str, list[dict[str, Any]]]:
    """Extract and cache both 公众号 and 视频号 accounts from WeChat Universal Search items."""
    qnorm = normalized(query_name)
    mp_list: list[dict[str, Any]] = []
    ch_list: list[dict[str, Any]] = []

    for raw in items:
        if not isinstance(raw, dict):
            continue
        acc_type = str(raw.get("accTypeName") or "").strip()
        ji = raw.get("jumpInfo") if isinstance(raw.get("jumpInfo"), dict) else {}
        notice = raw.get("noticeParam") if isinstance(raw.get("noticeParam"), dict) else {}
        uname = str(ji.get("userName") or notice.get("finderUsername") or "").strip()
        nick = strip_html(ji.get("nickName") or raw.get("title") or "")
        alias = str(ji.get("aliasName") or "").strip()

        if (acc_type == "公众号" or uname.startswith("gh_")) and not uname.endswith("@app"):
            acct_id = uname or alias
            if not acct_id or not nick:
                continue
            sig = strip_html(ji.get("signature") or raw.get("desc") or "")
            avatar = str(ji.get("headHDImgUrl") or ji.get("headImgUrl") or raw.get("iconUrl") or "")
            rec = {
                "nickname": nick,
                "username": acct_id,
                "alias": alias,
                "signature": sig,
                "avatar_url": avatar,
                "acct_desc": strip_html(raw.get("acctDesc") or ""),
                "extra_desc": strip_html(raw.get("extraDesc") or ""),
            }
            mp_list.append(rec)
            save_profile(
                service,
                kind="mp",
                query_norm=normalized(nick),
                nickname=nick,
                username=acct_id,
                alias=alias,
                signature=sig,
                avatar_url=avatar,
                extra={"acct_desc": rec["acct_desc"], "extra_desc": rec["extra_desc"]},
            )
            if alias:
                save_profile(
                    service,
                    kind="mp",
                    query_norm=normalized(alias),
                    nickname=nick,
                    username=acct_id,
                    alias=alias,
                    signature=sig,
                    avatar_url=avatar,
                )
        elif acc_type == "视频号" or FINDER_RE.fullmatch(uname):
            if not FINDER_RE.fullmatch(uname) or not nick:
                continue
            sig = strip_html(raw.get("desc") or "")
            avatar = str(raw.get("thumbUrl") or raw.get("iconUrl") or "")
            auth_info = strip_html(raw.get("authInfo") or "")
            rec = {
                "nickname": nick,
                "username": uname,
                "alias": "",
                "signature": sig,
                "avatar_url": avatar,
                "auth_info": auth_info,
            }
            ch_list.append(rec)
            save_profile(
                service,
                kind="channels",
                query_norm=normalized(nick),
                nickname=nick,
                username=uname,
                signature=sig,
                avatar_url=avatar,
                extra={"auth_info": auth_info},
            )

    # Also bind exact query match directly if unambiguous
    for kind, group in (("mp", mp_list), ("channels", ch_list)):
        exact = next((g for g in group if normalized(g["nickname"]) == qnorm or (g.get("alias") and normalized(g["alias"]) == qnorm)), None)
        if exact:
            save_profile(
                service,
                kind=kind,
                query_norm=qnorm,
                nickname=exact["nickname"],
                username=exact["username"],
                alias=exact.get("alias") or "",
                signature=exact["signature"],
                avatar_url=exact["avatar_url"],
            )

    return {"mp": mp_list, "channels": ch_list}


def _select_best_profile(candidates: list[dict[str, Any]], target_name: str) -> dict[str, Any] | None:
    tnorm = normalized(target_name)
    if not tnorm or not candidates:
        return None
    for item in candidates:
        if normalized(item["nickname"]) == tnorm or (item.get("alias") and normalized(item["alias"]) == tnorm):
            return item
    for item in candidates:
        nn = normalized(item["nickname"])
        if len(tnorm) >= 3 and (tnorm in nn or nn in tnorm):
            return item
    return None


# ── 公众号 (WeChat Official Account) Timeline Discovery ──────────────────────

def discover_mp_articles_via_monid(
    service: public_collection.Collection,
    run_id: str,
    account: str,
    deadline: float,
) -> tuple[dict[str, dict[str, Any]], str]:
    """Resolve Official Account gh_username and fetch its latest published mp.weixin.qq.com articles."""
    profile = get_cached_profile(service, "mp", account)
    if profile is None:
        if re.fullmatch(r"gh_[0-9a-fA-F]{8,32}", account.strip()):
            profile = {"nickname": account.strip(), "username": account.strip()}
        else:
            search_res = run_tikhub(
                service,
                "mp_account_search",
                EP_SEARCH,
                {"keyword": account, "business_type": "account", "raw": False},
                run_id=run_id,
                deadline=deadline,
            )
            if not search_res.get("ok"):
                return {}, str(search_res.get("reason") or "")
            items = (search_res.get("output") or {}).get("items")
            parsed = parse_and_cache_account_search(service, account, items if isinstance(items, list) else [])
            best = _select_best_profile(parsed["mp"], account)
            if best is None:
                return {}, f"微信搜一搜未找到名称匹配的公众号「{account}」"
            profile = best

    tl_res = run_tikhub(
        service,
        "mp_account_articles",
        EP_MP_ARTICLES,
        {"username": profile["username"], "raw": False},
        run_id=run_id,
        deadline=deadline,
    )
    if not tl_res.get("ok"):
        return {}, str(tl_res.get("reason") or "")

    articles = (tl_res.get("output") or {}).get("articles")
    if not isinstance(articles, list):
        return {}, ""

    discovered: dict[str, dict[str, Any]] = {}
    for art in articles:
        if not isinstance(art, dict):
            continue
        if art.get("is_paid") or art.get("is_pay_subscribe"):
            continue
        url = normalize_mp_article_url(art.get("url"))
        if not url:
            continue
        aid = article_id(url)
        if aid in discovered:
            continue
        title = strip_html(art.get("title") or "")[:240]
        discovered[aid] = {
            "url": url,
            "title": title,
            "source": "publisher_source",
            "evidence_url": url,
            "attribution": "publisher_source_anchor",
            "discovery_provider": "微信搜一搜",
            "found_in_current_search": True,
        }
        if len(discovered) >= LIMIT:
            break

    return discovered, ""


# ── 视频号 (WeChat Channels) Persistence & Collection ────────────────────────

def _make_video_id(object_id: str, export_id: str, share_url: str, fallback_doc: str = "") -> str:
    if object_id:
        return f"obj_{object_id}"
    seed = share_url or export_id or fallback_doc
    return "vid_" + sha256(seed.encode("utf-8")).hexdigest()[:24]


def _clean_nonce(raw_nonce: Any) -> str:
    val = str(raw_nonce or "").strip()
    if not val:
        return ""
    head = val.split("_", 1)[0]
    return head if head.isdigit() else ""


def _upsert_channel_video(db: Any, item: dict[str, Any]) -> dict[str, Any]:
    vid = item["video_id"]
    existing = db.execute("SELECT * FROM channel_videos WHERE video_id=?", (vid,)).fetchone()
    if existing is None and item.get("object_id"):
        existing = db.execute("SELECT * FROM channel_videos WHERE object_id=? LIMIT 1", (item["object_id"],)).fetchone()
        if existing is not None:
            vid = existing["video_id"]
            item["video_id"] = vid

    if existing is not None:
        merged = dict(existing)
        for k, v in item.items():
            if k == "video_id":
                continue
            if isinstance(v, int):
                if v > 0 or merged.get(k, 0) == 0:
                    merged[k] = v
            elif isinstance(v, str) and v:
                merged[k] = v
        merged["fetched_at"] = item["fetched_at"]
    else:
        merged = item

    db.execute(
        """INSERT OR REPLACE INTO channel_videos(
               video_id, object_id, object_nonce_id, export_id, share_url, finder_username, nickname,
               title, description, publish_time, duration_text, like_count, fav_count, forward_count,
               comment_count, cover_url, media_url, decode_key, source_mode, fetched_at
           ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            merged["video_id"],
            merged.get("object_id") or "",
            merged.get("object_nonce_id") or "",
            merged.get("export_id") or "",
            merged.get("share_url") or "",
            merged.get("finder_username") or "",
            merged.get("nickname") or "",
            merged.get("title") or "",
            merged.get("description") or "",
            merged.get("publish_time") or "",
            merged.get("duration_text") or "",
            int(merged.get("like_count") or 0),
            int(merged.get("fav_count") or 0),
            int(merged.get("forward_count") or 0),
            int(merged.get("comment_count") or 0),
            merged.get("cover_url") or "",
            merged.get("media_url") or "",
            merged.get("decode_key") or "",
            merged.get("source_mode") or "",
            merged["fetched_at"],
        ),
    )
    return _public_video_view(merged)


def _public_video_view(row: dict[str, Any], *, include_media: bool = False) -> dict[str, Any]:
    out = {
        "video_id": str(row.get("video_id") or ""),
        "object_id": str(row.get("object_id") or ""),
        "export_id": str(row.get("export_id") or ""),
        "share_url": str(row.get("share_url") or ""),
        "finder_username": str(row.get("finder_username") or ""),
        "nickname": str(row.get("nickname") or ""),
        "title": str(row.get("title") or ""),
        "description": str(row.get("description") or ""),
        "publish_time": str(row.get("publish_time") or ""),
        "duration_text": str(row.get("duration_text") or ""),
        "like_count": int(row.get("like_count") or 0),
        "fav_count": int(row.get("fav_count") or 0),
        "forward_count": int(row.get("forward_count") or 0),
        "comment_count": int(row.get("comment_count") or 0),
        "cover_url": str(row.get("cover_url") or ""),
        "has_media_stream": bool(row.get("media_url")),
        "source_mode": str(row.get("source_mode") or ""),
        "fetched_at": str(row.get("fetched_at") or ""),
    }
    if include_media:
        out["media_url"] = str(row.get("media_url") or "")
        out["decode_key"] = str(row.get("decode_key") or "")
    return out


def _normalize_timeline_video(raw: dict[str, Any], fallback_user: str, fallback_nick: str, mode: str) -> dict[str, Any] | None:
    obj_id = str(raw.get("id") or raw.get("object_id") or "").strip()
    export_id = str(raw.get("export_id") or raw.get("exportId") or "").strip()
    share_url = str(raw.get("share_url") or "").strip()
    if not (obj_id or export_id or share_url):
        return None
    desc = strip_html(raw.get("description") or raw.get("desc") or raw.get("title") or "")
    title = strip_html(raw.get("short_title") or raw.get("title") or "") or (desc.splitlines()[0][:80] if desc else "视频号动态")
    media = raw.get("media") if isinstance(raw.get("media"), dict) else {}
    dur_val = media.get("video_play_len") or media.get("duration") or raw.get("duration")
    dur_str = ""
    if isinstance(dur_val, (int, float)) and dur_val > 0:
        secs = int(dur_val)
        dur_str = f"{secs // 60:02d}:{secs % 60:02d}"
    elif isinstance(dur_val, str):
        dur_str = dur_val[:20]

    return {
        "video_id": _make_video_id(obj_id, export_id, share_url),
        "object_id": obj_id,
        "object_nonce_id": _clean_nonce(raw.get("object_nonce_id")),
        "export_id": export_id,
        "share_url": share_url,
        "finder_username": str(raw.get("username") or raw.get("author_username") or fallback_user).strip(),
        "nickname": strip_html(raw.get("nickname") or raw.get("author_nickname") or fallback_nick),
        "title": title[:300],
        "description": desc[:8000],
        "publish_time": format_timestamp(raw.get("create_time") or raw.get("publish_time")),
        "duration_text": dur_str,
        "like_count": int(raw.get("like_count") or 0),
        "fav_count": int(raw.get("fav_count") or 0),
        "forward_count": int(raw.get("forward_count") or 0),
        "comment_count": int(raw.get("comment_count") or 0),
        "cover_url": str(raw.get("cover_img_url") or media.get("thumb_url") or media.get("cover_url") or "")[:1024],
        "media_url": str(media.get("full_url") or media.get("url") or "")[:2048],
        "decode_key": str(media.get("decode_key") or "")[:128],
        "source_mode": mode,
        "fetched_at": stamp(),
    }


def _normalize_search_video(raw: dict[str, Any]) -> dict[str, Any] | None:
    # Skip account cards embedded inside fetch_search_videos results
    ji = raw.get("jumpInfo") if isinstance(raw.get("jumpInfo"), dict) else {}
    if FINDER_RE.fullmatch(str(ji.get("userName") or "")):
        return None
    export_id = str(raw.get("exportId") or raw.get("export_id") or "").strip()
    hash_doc = str(raw.get("hashDocID") or "").strip()
    doc_id = str(raw.get("docID") or "").strip()
    if not (export_id or hash_doc or doc_id):
        return None
    src = raw.get("source") if isinstance(raw.get("source"), dict) else {}
    nick = strip_html(src.get("title") or raw.get("nickName") or raw.get("author") or "")
    title = strip_html(raw.get("title") or "")
    desc = strip_html(raw.get("desc") or raw.get("description") or title)
    if not title:
        title = desc.splitlines()[0][:80] if desc else "视频号作品"
    return {
        "video_id": _make_video_id("", export_id, "", hash_doc or doc_id),
        "object_id": "",
        "object_nonce_id": "",
        "export_id": export_id,
        "share_url": "",
        "finder_username": "",
        "nickname": nick[:160],
        "title": title[:300],
        "description": desc[:8000],
        "publish_time": format_timestamp(raw.get("dateTime") or raw.get("createTime")),
        "duration_text": str(raw.get("duration") or "")[:20],
        "like_count": int(raw.get("likeCount") or raw.get("friendLikeCount") or 0),
        "fav_count": int(raw.get("favCount") or 0),
        "forward_count": int(raw.get("forwardCount") or 0),
        "comment_count": int(raw.get("commentCount") or 0),
        "cover_url": str(raw.get("image") or raw.get("thumbUrl") or "")[:1024],
        "media_url": "",
        "decode_key": "",
        "source_mode": "keyword_search",
        "fetched_at": stamp(),
    }


def list_archived_channel_videos(
    service: public_collection.Collection,
    *,
    creator: str = "",
    query: str = "",
    limit: int = 50,
) -> dict[str, Any]:
    service.setup()
    creator_kw = creator.strip().casefold()
    terms = [t.casefold() for t in query.strip().split() if t.strip()]
    limit = max(1, min(200, int(limit)))

    with service.db() as db:
        creator_rows = db.execute(
            """SELECT nickname, count(*) AS count
               FROM channel_videos WHERE nickname != ''
               GROUP BY nickname ORDER BY count DESC, nickname ASC"""
        ).fetchall()
        rows = db.execute("SELECT * FROM channel_videos ORDER BY rowid DESC").fetchall()

    matched: list[dict[str, Any]] = []
    for row in rows:
        rec = dict(row)
        nick = str(rec.get("nickname") or "")
        if creator_kw and creator_kw not in nick.casefold() and creator_kw not in str(rec.get("finder_username") or "").casefold():
            continue
        if terms:
            hay = "\n".join((nick, str(rec.get("title") or ""), str(rec.get("description") or ""))).casefold()
            if not all(t in hay for t in terms):
                continue
        matched.append(_public_video_view(rec))
        if len(matched) >= limit:
            break

    total_all = sum(r["count"] for r in creator_rows)
    return {
        "total": total_all,
        "filtered_count": len(matched),
        "creators": [dict(r) for r in creator_rows],
        "items": matched,
    }


def get_archived_channel_video(service: public_collection.Collection, video_id: str) -> dict[str, Any] | None:
    service.setup()
    vid = video_id.strip()
    if not vid:
        return None
    with service.db() as db:
        row = db.execute(
            "SELECT * FROM channel_videos WHERE video_id=? OR object_id=? OR export_id=? LIMIT 1",
            (vid, vid, vid),
        ).fetchone()
    return _public_video_view(dict(row), include_media=True) if row else None


def collect_channels_creator(service: public_collection.Collection, creator: str) -> dict[str, Any]:
    target = creator.strip()
    if not 1 <= len(target) <= 256 or re.search(r"[\x00-\x1f\x7f]", target):
        raise HTTPException(422, "请输入有效的视频号博主名称、sph 短号或 v2_...@finder 标识")
    if not monid_configured():
        raise HTTPException(503, missing_monid_key_reason("视频号"))

    cost_cents = 0.0
    finder_username = ""
    nickname = target
    profile_info: dict[str, Any] = {}

    if FINDER_RE.fullmatch(target):
        finder_username = target
    elif SPH_ID_RE.fullmatch(target):
        cached = get_cached_profile(service, "channels", target)
        if cached:
            finder_username = cached["username"]
            nickname = cached["nickname"]
            profile_info = cached
        else:
            conv = run_tikhub(service, "channels_id_to_user", EP_CHANNELS_ID_TO_USER, {"channel_id": target, "raw": False})
            if not conv.get("ok"):
                raise HTTPException(502, str(conv.get("reason") or "未能解析该视频号短 ID"))
            cost_cents += float(conv.get("cost_cents") or 0)
            out = conv.get("output") or {}
            uname = str(out.get("username") or out.get("finder_username") or "").strip()
            if not FINDER_RE.fullmatch(uname):
                raise HTTPException(404, f"未能将视频号 ID「{target}」解析为有效账号")
            finder_username = uname
            nickname = strip_html(out.get("nickname") or target)
            save_profile(service, kind="channels", query_norm=normalized(target), nickname=nickname, username=finder_username)
    else:
        cached = get_cached_profile(service, "channels", target)
        if cached:
            finder_username = cached["username"]
            nickname = cached["nickname"]
            profile_info = cached
        else:
            s_res = run_tikhub(
                service,
                "channels_account_search",
                EP_SEARCH,
                {"keyword": target, "business_type": "account", "raw": False},
            )
            if not s_res.get("ok"):
                raise HTTPException(502, str(s_res.get("reason") or "视频号账号检索未完成"))
            cost_cents += float(s_res.get("cost_cents") or 0)
            items = (s_res.get("output") or {}).get("items")
            parsed = parse_and_cache_account_search(service, target, items if isinstance(items, list) else [])
            best = _select_best_profile(parsed["channels"], target)
            if best is None:
                raise HTTPException(404, f"未找到名称匹配的视频号博主「{target}」")
            finder_username = best["username"]
            nickname = best["nickname"]
            profile_info = best

    v_res = run_tikhub(
        service,
        "channels_user_videos",
        EP_CHANNELS_USER_VIDEOS,
        {"username": finder_username, "raw": False},
    )
    if not v_res.get("ok"):
        raise HTTPException(502, str(v_res.get("reason") or "获取视频号作品列表未完成"))
    cost_cents += float(v_res.get("cost_cents") or 0)

    out = v_res.get("output") or {}
    actual_nick = strip_html(out.get("nickname") or nickname)
    raw_videos = out.get("videos") if isinstance(out.get("videos"), list) else []

    saved_items: list[dict[str, Any]] = []
    with service.db() as db:
        for raw_v in raw_videos:
            if not isinstance(raw_v, dict):
                continue
            norm_v = _normalize_timeline_video(raw_v, finder_username, actual_nick, "creator_timeline")
            if norm_v:
                saved_items.append(_upsert_channel_video(db, norm_v))

    return {
        "ok": True,
        "creator": {
            "nickname": actual_nick,
            "finder_username": finder_username,
            "signature": profile_info.get("signature") or "",
            "avatar_url": profile_info.get("avatar_url") or "",
        },
        "fetched_count": len(saved_items),
        "cost_cents": round(cost_cents, 2),
        "items": saved_items,
    }


def search_channels_by_keyword(
    service: public_collection.Collection,
    keyword: str,
    *,
    sort: str = "default",
    publish_time: str = "all",
    duration: str = "all",
) -> dict[str, Any]:
    kw = keyword.strip()
    if not 1 <= len(kw) <= 100 or re.search(r"[\x00-\x1f\x7f]", kw):
        raise HTTPException(422, "请输入有效的搜索关键词（1–100 字）")
    if sort not in {"default", "latest", "hot"}:
        raise HTTPException(422, "排序参数无效")
    if publish_time not in {"all", "day", "week", "half_year"}:
        raise HTTPException(422, "发布时间筛选参数无效")
    if duration not in {"all", "short", "medium", "long"}:
        raise HTTPException(422, "时长筛选参数无效")
    if not monid_configured():
        raise HTTPException(503, missing_monid_key_reason("视频号"))

    res = run_tikhub(
        service,
        "channels_search_videos",
        EP_SEARCH_VIDEOS,
        {
            "keyword": kw,
            "sort": sort,
            "publish_time": publish_time,
            "duration": duration,
            "raw": False,
        },
    )
    if not res.get("ok"):
        raise HTTPException(502, str(res.get("reason") or "视频号关键词搜索未完成"))

    out = res.get("output") or {}
    raw_items = out.get("items") if isinstance(out.get("items"), list) else []
    # Cache any creator profile cards included in the search response
    matched_profiles = parse_and_cache_account_search(service, kw, raw_items)["channels"]

    saved_items: list[dict[str, Any]] = []
    with service.db() as db:
        for raw_v in raw_items:
            if not isinstance(raw_v, dict):
                continue
            norm_v = _normalize_search_video(raw_v)
            if norm_v:
                saved_items.append(_upsert_channel_video(db, norm_v))

    return {
        "ok": True,
        "keyword": kw,
        "matched_creators": matched_profiles,
        "fetched_count": len(saved_items),
        "cost_cents": round(float(res.get("cost_cents") or 0), 2),
        "items": saved_items,
    }


def fetch_single_channels_video(
    service: public_collection.Collection,
    *,
    share_url: str = "",
    object_id: str = "",
    object_nonce_id: str = "",
    export_id: str = "",
) -> dict[str, Any]:
    s_url = share_url.strip()
    o_id = object_id.strip()
    n_id = _clean_nonce(object_nonce_id)
    e_id = export_id.strip()

    if o_id and not OBJECT_ID_RE.fullmatch(o_id):
        raise HTTPException(422, "object_id 须为纯数字编号")
    if s_url and not SHARE_URL_RE.fullmatch(s_url):
        raise HTTPException(422, "视频号分享链接格式须为 https://weixin.qq.com/sph/...")
    if e_id and not (e_id.startswith("export/") and len(e_id) <= 256):
        raise HTTPException(422, "export_id 格式无效")
    if not (o_id or e_id or s_url):
        raise HTTPException(422, "请至少提供视频号分享短链 share_url、object_id 或 export_id 之一")

    service.setup()
    with service.db() as db:
        cached = None
        if o_id:
            cached = db.execute("SELECT * FROM channel_videos WHERE object_id=? AND media_url != '' LIMIT 1", (o_id,)).fetchone()
        elif s_url:
            cached = db.execute("SELECT * FROM channel_videos WHERE share_url=? AND media_url != '' LIMIT 1", (s_url,)).fetchone()
        elif e_id:
            cached = db.execute("SELECT * FROM channel_videos WHERE export_id=? AND media_url != '' LIMIT 1", (e_id,)).fetchone()
    if cached is not None:
        return {"ok": True, "cached": True, "cost_cents": 0.0, "video": _public_video_view(dict(cached), include_media=True)}

    if not monid_configured():
        raise HTTPException(503, missing_monid_key_reason("视频号"))

    req_body: dict[str, Any] = {"raw": False}
    if o_id:
        req_body["object_id"] = o_id
        if n_id:
            req_body["object_nonce_id"] = n_id
    elif e_id:
        req_body["export_id"] = e_id
    else:
        req_body["share_url"] = s_url

    res = run_tikhub(service, "channels_video_detail", EP_CHANNELS_VIDEO_DETAIL, req_body)
    if not res.get("ok"):
        raise HTTPException(502, str(res.get("reason") or "获取视频号作品详情未完成"))

    out = res.get("output") or {}
    video_obj = out.get("video") if isinstance(out.get("video"), dict) else out
    norm_v = _normalize_timeline_video(video_obj, "", "", "video_detail")
    if not norm_v:
        raise HTTPException(502, "上游未返回可解析的视频号作品详情")
    if s_url and not norm_v["share_url"]:
        norm_v["share_url"] = s_url
    if e_id and not norm_v["export_id"]:
        norm_v["export_id"] = e_id

    with service.db() as db:
        _upsert_channel_video(db, norm_v)
        saved = db.execute("SELECT * FROM channel_videos WHERE video_id=?", (norm_v["video_id"],)).fetchone()

    return {
        "ok": True,
        "cached": False,
        "cost_cents": round(float(res.get("cost_cents") or 0), 2),
        "video": _public_video_view(dict(saved or norm_v), include_media=True),
    }


# ── FastAPI Routes (/api/channels/*) ─────────────────────────────────────────

class CollectCreatorPayload(BaseModel):
    creator: str = Field(min_length=1, max_length=256)


class SearchChannelsPayload(BaseModel):
    keyword: str = Field(min_length=1, max_length=100)
    sort: str = Field(default="default")
    publish_time: str = Field(default="all")
    duration: str = Field(default="all")


class FetchVideoDetailPayload(BaseModel):
    share_url: str = Field(default="", max_length=256)
    object_id: str = Field(default="", max_length=64)
    object_nonce_id: str = Field(default="", max_length=128)
    export_id: str = Field(default="", max_length=256)


class ProviderKeyPayload(BaseModel):
    api_key: str = Field(min_length=8, max_length=512)


@router.get("/status")
def channels_status():
    service = public_collection.store()
    spend = service.spend_summary()
    archive = list_archived_channel_videos(service, limit=1)
    managed_by_deploy = system_monid_managed()
    return {
        "configured": monid_configured(),
        "sponsored_quota": spend.get("sponsored_quota"),
        "can_configure_member_key": not managed_by_deploy,
        "has_member_key": member_monid_key_path().is_file(),
        "total_videos": archive["total"],
        "creators": archive["creators"],
        "daily_limit_cents": spend["daily_limit_cents"],
        "daily_used_cents": spend["daily_used_cents"],
        "monthly_limit_cents": spend["monthly_limit_cents"],
        "monthly_used_cents": spend["monthly_used_cents"],
    }


@router.put("/provider-key")
def save_member_provider_key(payload: ProviderKeyPayload):
    if system_monid_managed():
        raise HTTPException(403, "当前工作区的采集密钥由系统部署统一托管。")
    clean = payload.api_key.strip()
    if not re.fullmatch(r"[!-~]{12,512}", clean):
        raise HTTPException(422, "密钥格式无效。")
    target = member_monid_key_path()
    target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    target.parent.chmod(0o700)
    fd, tmp_name = tempfile.mkstemp(prefix=".monid-key-", dir=target.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(clean + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, target)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
    return {"ok": True, "configured": monid_configured()}


@router.delete("/provider-key", status_code=204)
def delete_member_provider_key():
    if system_monid_managed():
        raise HTTPException(403, "当前工作区的采集密钥由系统部署统一托管。")
    member_monid_key_path().unlink(missing_ok=True)


@router.get("/videos")
def get_channels_videos(creator: str = "", q: str = "", limit: int = Query(50, ge=1, le=200)):
    return list_archived_channel_videos(public_collection.store(), creator=creator, query=q, limit=limit)


@router.get("/videos/{video_id}")
def get_channels_video_item(video_id: str):
    found = get_archived_channel_video(public_collection.store(), video_id)
    if not found:
        raise HTTPException(404, "未找到该视频号记录")
    return found


@router.post("/collect-creator")
def post_collect_creator(payload: CollectCreatorPayload):
    return collect_channels_creator(public_collection.store(), payload.creator)


@router.post("/search")
def post_search_channels(payload: SearchChannelsPayload):
    return search_channels_by_keyword(
        public_collection.store(),
        payload.keyword,
        sort=payload.sort,
        publish_time=payload.publish_time,
        duration=payload.duration,
    )


@router.post("/fetch-detail")
def post_fetch_video_detail(payload: FetchVideoDetailPayload):
    return fetch_single_channels_video(
        public_collection.store(),
        share_url=payload.share_url,
        object_id=payload.object_id,
        object_nonce_id=payload.object_nonce_id,
        export_id=payload.export_id,
    )
