"""Read one WeChat article through Monid, with one durable reservation per submission."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from http.client import HTTPConnection, HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import re
import time

from public_discovery import article_identity, canonical_article
from public_reader import DELETED, LOGIN, MAX_BYTES, PAY, PLACEHOLDER, REPOST, SUMMARY, VERIFY, WORD, normalized, result


ENDPOINT = "/api/v1/wechat_mp/v2/fetch_article_detail_h5"
UNIT_MICRO_USD = 10_000
RUN_ID = re.compile(r"[a-zA-Z0-9_-]{4,128}")
PROCESSING = {"PENDING", "QUEUED", "RUNNING", "PROCESSING", "STARTING", "CREATED", "IN_PROGRESS"}
FINAL_STATES = frozenset({"COMPLETED", "SUCCEEDED", "FAILED", "ERROR", "CANCELLED", "CANCELED", "STOPPED", "TIMED_OUT"})
MAX_RESPONSE_BYTES = 24 * 1024 * 1024
ARTICLE_TIMEOUT = 110
STATUS_TIMEOUT = 12
ADMIN_ACCOUNT = "pika"
ADMIN_MONID_KEY_PATH = Path("/etc/wxcollect/monid/api-key")


def is_admin_workspace() -> bool:
    return os.environ.get("WXCOLLECT_ACCOUNT", ADMIN_ACCOUNT).strip() == ADMIN_ACCOUNT


def member_monid_key_path() -> Path:
    return Path.home() / ".config" / "wxcollect" / "monid.key"


def sponsored_member() -> bool:
    # Explicit per-worker setting, never derived from a client or from an API key.
    return not is_admin_workspace() and os.environ.get("WXCOLLECT_SPONSORED_MEMBER") == "1"


def sponsored_limit_micro_usd() -> int:
    """Read the current ceiling, never an allowance supplied by an MCP client."""
    username = os.environ.get("WXCOLLECT_ACCOUNT", "")
    if not sponsored_member() or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", username):
        return 0
    conn = HTTPConnection("127.0.0.1", 43140, timeout=1.5)
    try:
        conn.request("GET", "/internal/member-limit/" + username)
        response = conn.getresponse()
        if response.status != 200:
            raise OSError("allowance service unavailable")
        cents = json.loads(response.read(1024))["limit_cents"]
        if type(cents) is not int or not 0 <= cents <= 900_719_925_474:
            raise OSError("invalid allowance")
        return cents * 10_000
    except (HTTPException, KeyError, ValueError, TypeError) as exc:
        raise OSError("allowance lookup failed") from exc
    finally:
        conn.close()


def final_receipt(data, run_id):
    return data.get("runId") == run_id and data.get("status") in FINAL_STATES


def budget_exhausted_reason() -> str:
    if sponsored_member():
        return "本次采集所需费用超过本轮上限或账号剩余额度。可调用 list_accounts 查看已用、待结算和可用金额，免费查库仍可用。"
    return "本轮或今日/本月采集额度已达上限，已跳过付费请求"


def system_monid_managed() -> bool:
    if sponsored_member():
        return True
    if not is_admin_workspace():
        return False
    env_path = os.environ.get("WXCOLLECT_MONID_KEY_FILE", "").strip()
    if env_path:
        return Path(env_path).is_file()
    return ADMIN_MONID_KEY_PATH.is_file()


def missing_monid_key_reason(platform_label: str = "实时数据") -> str:
    if sponsored_member():
        return "站主提供的采集服务暂不可用，请联系站主。免费查库仍可用。"
    if not is_admin_workspace():
        return (
            f"当前账号未开通或未配置自有采集密钥，无法发起{platform_label}付费实时抓取（不会消耗站点公共额度）。"
            "你仍可免费检索当前工作区已存内容与公开热榜，或在采集设置中填入你自己的采集密钥后再试。"
        )
    return f"当前工作区尚未配置可用的{platform_label}数据采集密钥"


def _key():
    candidates = []
    if sponsored_member():
        # systemd supplies a read-only, service-scoped credential. Fail closed if
        # the credential is missing, even if a former personal key remains.
        directory = os.environ.get("CREDENTIALS_DIRECTORY", "")
        if not directory or not Path(directory).is_absolute():
            return ""
        candidates.append(Path(directory) / "sponsored-monid")
    elif is_admin_workspace():
        env_path = os.environ.get("WXCOLLECT_MONID_KEY_FILE")
        if env_path:
            candidates.append(Path(env_path))
        else:
            candidates.append(ADMIN_MONID_KEY_PATH)
            candidates.append(member_monid_key_path())
    else:
        # Strict multi-tenant isolation: external member workspaces must never read or probe
        # admin/system Monid credentials (/etc/wxcollect/monid/api-key or WXCOLLECT_MONID_KEY_FILE).
        candidates.append(member_monid_key_path())
    for path in candidates:
        try:
            with path.open("r", encoding="ascii") as f:
                key = f.read(4097).strip()
            if 0 < len(key) <= 4096 and re.fullmatch(r"[!-~]+", key):
                return key
        except (OSError, UnicodeError):
            continue
    return ""


def monid_configured():
    return bool(_key())


def _request(key, path, payload, deadline):
    # http.client neither follows redirects nor retries POSTs. The host is fixed.
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError
    conn = HTTPSConnection("api.monid.ai", timeout=min(65, left))
    try:
        body = None if payload is None else json.dumps(payload).encode()
        conn.request("GET" if payload is None else "POST", path, body, headers={
            "Authorization": "Bearer " + key, "Content-Type": "application/json", "Accept": "application/json",
            "User-Agent": "WXCollect/1.0",
        })
        response = conn.getresponse()
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("oversize Monid response")
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeError):
            data = {}
        return response.status, data if isinstance(data, dict) else {}
    finally:
        conn.close()



def _poll_status(key, run_id, deadline):
    """GET only. Transient status failures never trigger a second paid submission."""
    path = "/v1/runs/" + run_id
    for attempt in range(3):
        try:
            code, data = _request(key, path, None, min(deadline, time.monotonic()+STATUS_TIMEOUT))
        except (OSError, HTTPException):
            if attempt == 2:
                raise
        else:
            if code not in (408, 500, 502, 503, 504) or attempt == 2:
                return code, data
        delay = 1 + attempt
        if time.monotonic() + delay >= deadline:
            raise TimeoutError
        time.sleep(delay)


def _output_failure(output):
    if not isinstance(output, dict) or not output:
        return "Monid 上游返回空结果，未取得正文"
    if not output.get("content"):
        message = _string(output, "message")
        if "请求参数可能有误" in message or "invalid parameter" in message.casefold():
            return "供应商提示链接参数可能无效，未返回正文"
        if not output.get("url"):
            return "Monid 上游未返回原链和正文"
        return "Monid 上游未返回正文"
    return ""


def _micro_usd(amount):
    if not isinstance(amount, dict) or amount.get("currency") != "USD":
        return None
    try:
        value = Decimal(str(amount.get("value"))) * 1_000_000
        if value.is_finite() and 0 <= value <= 2**63 - 1 and value == value.to_integral_value():
            return int(value)
    except (ValueError, InvalidOperation):
        pass
    return None


def _same_article(url, other):
    parsed = canonical_article(other)
    return bool(parsed and article_identity(url) == article_identity(parsed))


def _string(mapping, name):
    value = mapping.get(name)
    return value.strip() if isinstance(value, str) else ""


def _verify(account, out, data):
    output = data.get("output")
    if not canonical_article(output.get("url")):
        return "Monid 未返回可核验的微信原链"
    if not _same_article(out["url"], output.get("url")):
        return "Monid 返回的微信原链与本次请求不一致"
    item = output.get("content")
    if not isinstance(item, dict) or _string(item, "_content_type").lower() != "article":
        return "Monid 未返回可核验的微信文章类型"
    title, publisher = _string(item, "title"), _string(item, "nick_name")
    if not publisher or (account and normalized(account) != normalized(publisher)):
        return "Monid 未返回明确的发布公众号" if not publisher else "Monid 返回的微信发布公众号与所选账号不一致"
    if not title or title in {"微信公众平台", "安全验证", "微信测试"}:
        return "Monid 未返回有效的微信文章标题"
    out.update(title=title[:500], publisher=publisher[:160], author=_string(item, "author")[:160])
    content = _string(item, "content_text")
    if not content or len(content.encode()) > MAX_BYTES:
        return "Monid 未返回有效长度的正文"
    if SUMMARY.search(title) or SUMMARY.search(content[:120]):
        return "Monid 返回的内容标为摘要"
    if REPOST.search(title) or REPOST.search(content[:200]):
        return "微信文章标注为转载，无法核验为该账号原文"
    if (PAY.search(title) or LOGIN.search(title) or PAY.search(content[-260:]) or LOGIN.search(content[-260:])):
        return "微信文章仅展示试读或登录提示"
    if (VERIFY.search(title) or DELETED.search(title)
            or len(content) < 300 and (VERIFY.search(content) or DELETED.search(content))):
        return "微信文章显示访问验证或已删除提示"
    words = WORD.findall(content)
    if (not words or normalized(content) == normalized(title) or PLACEHOLDER.fullmatch(content)
            or not re.search(r"[。！？.…!?\n]", content)):
        return "Monid 没有返回可核实的正文段落"
    # content_text is the provider's plain-text body. It separates published paragraphs
    # with whitespace; keep all characters while restoring readable paragraph breaks.
    text = re.sub(r"(?<=[。！？；：…])[^\S\n]+|(?<=\.\.\.)[^\S\n]+", "\n\n", content)
    out.update(status="verified", content=text, word_count=len(words))
    return ""


def read_monid_article(account, candidate, *, deadline, before_submit, on_run_id, run_id=None):
    """Reserve via before_submit() before the single POST. A saved run_id only triggers GET."""
    deadline = min(deadline, time.monotonic() + ARTICLE_TIMEOUT)
    url = canonical_article(candidate.get("url"))
    out = result(url, str(candidate.get("title") or "")[:500])
    out.update(body_source="monid_wechat", monid_status="pending" if run_id else "not_submitted",
               monid_submitted=bool(run_id), monid_cost_micro_usd=None if run_id else 0,
               monid_run_id=run_id or "")
    if not url or (run_id is not None and not RUN_ID.fullmatch(run_id)):
        out["reason"] = "微信原链或 Monid 任务编号无效"
        return out
    key = _key()
    if not key:
        out["reason"] = missing_monid_key_reason("公众号") if sponsored_member() else "当前站内账号未配置可用的 Monid 密钥"
        return out
    contract = {"provider": "tikhub", "endpoint": ENDPOINT}
    try:
        if not run_id:
            code, offer = _request(key, "/v1/inspect", contract, deadline)
            price = offer.get("price")
            if (code != 200 or offer.get("provider") != "tikhub" or offer.get("endpoint") != ENDPOINT
                    or not isinstance(price, dict) or price.get("type") != "PER_CALL"
                    or _micro_usd(price.get("amount")) != UNIT_MICRO_USD):
                out["reason"] = "无法确认 Monid 的单次固定报价为 0.01 美元"
                return out
            if time.monotonic() >= deadline:
                out["reason"] = "任务时限已到，未提交 Monid"
                return out
            if not before_submit():
                out["reason"] = "本次预算已用尽或该原链已有提交记录"
                return out
            out.update(monid_submitted=True, monid_status="pending", monid_cost_micro_usd=None, attempted=True)
            payload = {**contract, "input": {"body": {"url": url, "raw": False}}}
            code, data = _request(key, "/v1/run", payload, deadline)
            run_id = _string(data, "runId")
            if not RUN_ID.fullmatch(run_id):
                out["reason"] = f"Monid 未返回有效任务编号（HTTP {code}），费用待核对"
                return out
            out["monid_run_id"] = run_id
            on_run_id(run_id)
        else:
            code, data = _poll_status(key, run_id, deadline)
        while code in (200, 202) and data.get("status") in PROCESSING:
            left = deadline - time.monotonic()
            if left < 1:
                raise TimeoutError
            time.sleep(min(2, left))
            code, data = _poll_status(key, run_id, deadline)
    except (OSError, HTTPException, ValueError):
        out["reason"] = ("Monid 请求中断，收费结果待核对" if out["monid_submitted"]
                         else "Monid 单价查询失败，未提交付费请求")
        return out

    if (data.get("runId") != run_id or data.get("provider") != "tikhub"
            or data.get("endpoint") != ENDPOINT):
        out["reason"] = f"Monid 回执身份未核实（HTTP {code}），费用待核对"
        return out
    input_body = data.get("input")
    if isinstance(input_body, dict):
        body = input_body.get("body")
        if not isinstance(body, dict) or not _same_article(url, body.get("url")):
            out["reason"] = "Monid 回执与请求原链未匹配，费用待核对"
            return out
    state = data.get("status")
    if state not in FINAL_STATES:
        out["reason"] = f"Monid 未返回最终任务回执（HTTP {code}），费用待核对"
        return out
    cost = _micro_usd(data.get("cost"))
    out.update(monid_cost_micro_usd=cost, monid_status="failed")
    if cost is not None and cost > UNIT_MICRO_USD:
        out["reason"] = "Monid 账单高于单次报价，请核对"
        return out
    provider = data.get("providerResponse")
    provider_status = provider.get("httpStatus") if isinstance(provider, dict) else None
    if code != 200 or state not in {"COMPLETED", "SUCCEEDED"} or provider_status != 200:
        out["reason"] = f"Monid 未取得微信正文（任务 {state}，上游 HTTP {provider_status or '未知'}）"
        return out
    reason = _output_failure(data.get("output"))
    if reason:
        out["reason"] = reason
        return out
    reason = _verify(account, out, data)
    if reason:
        out.update(status="needs_review", monid_status="needs_review", reason=reason)
    else:
        out.update(monid_status="verified", reason="Monid 返回的微信原链、发布公众号和正文已核验")
    return out
