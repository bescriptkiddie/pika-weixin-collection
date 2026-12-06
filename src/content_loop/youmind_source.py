"""Import already-fetched YouMind text; no network, local-file input, or AI calls.

The shared store lock serializes imports, WeChat/RSS upserts, and feedback in one
process. It is not an inter-process file lock.
"""
from __future__ import annotations

import ipaddress
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from . import store

MAX_BODY_BYTES = 2 * 1024 * 1024
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z")
_WARNINGS = [
    "YouMind 正文完整性尚未核验，可能缺失列表、表格或图片文字。",
    "published_at_raw 为来源原始值，未确认时区或公众号原发日期。",
]


def _text(payload: dict[str, Any], name: str, limit: int, *, required: bool = False) -> str:
    value = payload.get(name, "")
    if not isinstance(value, str):
        raise ValueError(f"{name} 必须是字符串")
    if len(value) > limit or "\x00" in value:
        raise ValueError(f"{name} 超出长度限制或包含空字符")
    if required and not value.strip():
        raise ValueError(f"{name} 不能为空")
    return value


def _identifier(value: str, name: str, *, optional: bool = False) -> str:
    if optional and not value:
        return ""
    if not _ID.fullmatch(value):
        raise ValueError(f"{name} 只能包含字母、数字、下划线和连字符，长度为 1–128")
    return value


def _public_source_url(value: str) -> tuple[str, str]:
    """Validate a public-form source reference without visiting/resolving it."""
    if len(value) > 8192 or re.search(r"[\s\\\x00-\x1f\x7f]", value):
        raise ValueError("url 必须是有效的公开 HTTP(S) 来源链接")
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").rstrip(".").lower()
        port = parsed.port
        if parsed.scheme not in ("http", "https") or not host:
            raise ValueError
        if parsed.username is not None or parsed.password is not None:
            raise ValueError
        if port is not None and not 1 <= port <= 65535:
            raise ValueError
        if "%" in host:
            raise ValueError
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            ascii_host = host.encode("idna").decode("ascii")
            labels = ascii_host.split(".")
            if (len(labels) < 2 or len(ascii_host) > 253
                    or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)
                    or labels[-1] in {"localhost", "local", "internal", "lan", "home", "test", "invalid"}
                    or all(re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)", label) for label in labels)):
                raise ValueError
        else:
            if not address.is_global:
                raise ValueError
    except (ValueError, UnicodeError):
        raise ValueError("url 只允许不含凭证的公开 HTTP(S) 链接，不接受本机或私网地址") from None
    return value, host


def normalize_youmind_item(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("请求体必须是对象")
    file_id = _identifier(_text(payload, "file_id", 128, required=True), "file_id")
    board_id = _identifier(_text(payload, "board_id", 128), "board_id", optional=True)
    url, host = _public_source_url(_text(payload, "url", 8192, required=True))
    title = _text(payload, "title", 2000, required=True)
    author = _text(payload, "author", 500)
    source_name = _text(payload, "source_name", 500) or author or host
    published_raw = _text(payload, "published_at_raw", 500)
    fetched_raw = _text(payload, "fetched_at", 500)
    integrity = payload.get("body_integrity", "unverified")
    if integrity != "unverified":
        raise ValueError("body_integrity 只能为 unverified，导入不能证明正文完整")
    body = _text(payload, "content_markdown", MAX_BODY_BYTES, required=True)
    if len(body.strip()) < 200:
        raise ValueError("content_markdown 至少需要 200 个正文字符")
    try:
        body_bytes = body.encode("utf-8")
    except UnicodeError:
        raise ValueError("content_markdown 不是有效 Unicode 文本") from None
    if len(body_bytes) > MAX_BODY_BYTES:
        raise ValueError("content_markdown 不能超过 2 MiB（UTF-8）")
    error_heading = re.compile(r"(?:http\s*)?500\s*[-:：]?\s*(?:internal server error|server error)\b|internal server error\b", re.I)
    leading = re.sub(r"<[^>]*>", " ", body[:2000]).lstrip(" \n\r\t#>*_-`")
    if error_heading.match(leading) or error_heading.match(title.strip()):
        raise ValueError("YouMind 返回的是 500 错误页，不能作为文章入库")

    source_type = "wechat_article" if host == "mp.weixin.qq.com" else "web_article"
    item_hash = store.content_hash(title, url, body)
    youmind_url = f"https://youmind.com/boards/{quote(board_id, safe='')}?file-id={quote(file_id, safe='')}" if board_id else ""
    imported_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    preview = re.sub(r"\s+", " ", body).strip()[:180]
    references = [{"type": "url", "url": url}]
    if youmind_url:
        references.append({"type": "youmind", "url": youmind_url, "file_id": file_id, "board_id": board_id})
    return {
        "id": f"youmind:{file_id}",
        "source_type": source_type,
        "source_id": f"youmind:{board_id or file_id}",
        "source_name": source_name,
        "title": title,
        "url": url,
        "author": author,
        "published_at": "",
        "published_at_raw": published_raw,
        "publication_date_verified": False,
        "fetched_at": imported_at,
        "summary": preview,
        "tags": [],
        "score": 0.0,
        "content_hash": item_hash,
        "dedupe_key": f"{source_type}:{item_hash[:16]}",
        "status": "candidate",
        "content_markdown": body,
        "references": references,
        "human_decision": "candidate",
        "feedback_notes": [],
        "metadata": {
            "origin": "youmind",
            "connector_type": "youmind",
            "youmind_file_id": file_id,
            "youmind_board_id": board_id,
            "youmind_url": youmind_url,
            "published_at_raw": published_raw,
            "publication_date_verified": False,
            "youmind_fetched_at_raw": fetched_raw,
            "fetched_at_source": "import_time_utc",
            "body_integrity": "unverified",
            "summary_kind": "source_excerpt",
        },
    }


def import_youmind_item(payload: dict[str, Any], *, path: str | Path | None = None) -> dict[str, Any]:
    """Import into the trusted store path; the API never accepts a local path."""
    item = normalize_youmind_item(payload)
    target = Path(path) if path is not None else store.CONTENT_ITEMS_FILE
    with store.CONTENT_ITEMS_LOCK:
        previous = next((row for row in store.read_jsonl(target) if row.get("id") == item["id"]), None)
        if previous:
            old_metadata = previous.get("metadata") if isinstance(previous.get("metadata"), dict) else {}
            item["metadata"] = {**old_metadata, **item["metadata"]}
        stable_fields = ("source_type", "source_id", "source_name", "title", "url", "author", "published_at",
                         "published_at_raw", "publication_date_verified", "content_hash", "content_markdown", "references")
        previous_metadata = old_metadata if previous else {}
        stable_metadata = {key: value for key, value in item["metadata"].items() if key != "youmind_fetched_at_raw"}
        unchanged = (previous is not None
                     and all(previous.get(key) == item.get(key) for key in stable_fields)
                     and all(previous_metadata.get(key) == value for key, value in stable_metadata.items()))
        if not unchanged:
            store.upsert_content_items([item], path=target)
        saved = next((row for row in store.read_jsonl(target) if row.get("id") == item["id"]), None)
        if not saved or any(saved.get(key) != item[key] for key in ("content_hash", "content_markdown", "source_type", "url")):
            raise RuntimeError("YouMind 入库后回读校验失败")
        metadata = saved["metadata"]
        return {
            "item_id": saved["id"],
            "imported": previous is None,
            "updated": previous is not None and not unchanged,
            "unchanged": unchanged,
            "body_characters": len(saved["content_markdown"]),
            "source_type": saved["source_type"],
            "content_hash": saved["content_hash"],
            "url": saved["url"],
            "youmind_file_id": metadata["youmind_file_id"],
            "youmind_board_id": metadata["youmind_board_id"],
            "youmind_url": metadata["youmind_url"],
            "published_at": saved["published_at"],
            "published_at_raw": saved["published_at_raw"],
            "publication_date_verified": False,
            "fetched_at": saved["fetched_at"],
            "body_integrity": "unverified",
            "readback_verified": True,
            "warnings": list(_WARNINGS),
        }
