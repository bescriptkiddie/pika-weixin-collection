"""Account-scoped, read-only queries of the collectors' persistent monitor records."""
from heapq import merge
from itertools import islice
from pathlib import Path
import os
import sqlite3

from fastapi import HTTPException, Query, Request
from audit import query_page, read_sponsored_quota
from identity import app, current_user, database, list_accounts

AUDITS = Path(os.environ.get("WX_AUDITS_ROOT", "/var/lib/wxcollect-audit"))


@app.get("/api/site/member-quotas")
def member_quotas(request: Request):
    # Read only the four counters. Never wake every worker or open private workspaces.
    with database() as conn:
        current_user(conn, request, admin=True)
        members = conn.execute("""
            SELECT u.username, COALESCE(a.limit_cents, 0)
            FROM users u LEFT JOIN member_allowances a USING(username) WHERE u.role='member'
        """).fetchall()
    quotas = {}
    for name, cents in members:
        snapshot = read_sponsored_quota(AUDITS, name)
        limit = cents * 10_000
        used = snapshot["used_micro_usd"] if snapshot else 0
        pending = snapshot["pending_micro_usd"] if snapshot else 0
        quotas[name] = {
            "limit_micro_usd": limit, "used_micro_usd": used, "pending_micro_usd": pending,
            "remaining_micro_usd": max(0, limit - used - pending), "usage_synced": snapshot is not None,
        }
    return {"quotas": quotas}


def authorized_accounts(request, account):
    with database() as conn:
        actor = current_user(conn, request)
        if actor["role"] != "admin":
            if account and account != actor["username"]:
                raise HTTPException(403, "只能查看自己的监听记录。")
            return [actor["username"]]
        names = [row["username"] for row in list_accounts(conn)]
        if account and account not in names:
            raise HTTPException(404, "站内账号不存在。")
        return [account] if account else names


def read_page(username, table, offset, limit):
    path = AUDITS / username / "monitor.sqlite3"
    if not path.exists():  # A new account can have no collector history yet.
        return {"items": [], "total": 0, "offset": offset, "limit": limit}
    try:
        return query_page(path, table, offset=offset, limit=limit, expected_user=username)
    except (sqlite3.Error, ValueError, OSError) as error:
        raise HTTPException(503, "暂时无法读取监听记录，请稍后重试。") from error


def pages(username, table, first):
    page = first
    while page["items"]:
        yield from page["items"]
        offset = page["offset"] + len(page["items"])
        if offset >= first["total"]:
            return
        page = read_page(username, table, offset, page["limit"])


def monitor_page(request, table, account, offset, limit):
    names = authorized_accounts(request, account)
    if len(names) == 1:
        return read_page(names[0], table, offset, limit)
    streams = []
    total = 0
    for name in names:
        page = read_page(name, table, 0, min(limit + offset, 100))
        total += page["total"]
        streams.append(pages(name, table, page))
    if table == "activity":
        entries = merge(*streams, key=lambda row: (row["started_at"], row["user"], row["id"]), reverse=True)
    else:
        entries = merge(*streams, key=lambda row: (row["user"], row["account"]))
    return {"items": list(islice(entries, offset, offset + limit)), "total": total, "offset": offset, "limit": limit}


@app.get("/api/site/activity")
def activity(request: Request, account: str = "", offset: int = Query(0, ge=0),
             limit: int = Query(50, ge=1, le=200)):
    return monitor_page(request, "activity", account, offset, limit)


@app.get("/api/site/subscriptions")
def subscriptions(request: Request, account: str = "", offset: int = Query(0, ge=0),
                  limit: int = Query(50, ge=1, le=200)):
    return monitor_page(request, "subscriptions", account, offset, limit)
