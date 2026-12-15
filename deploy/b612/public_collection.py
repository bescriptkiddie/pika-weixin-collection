"""A manually triggered, worker-private public-link collection. No WeChat session is used."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from difflib import SequenceMatcher
from hashlib import sha256
import fcntl
import json
import logging
import os
from pathlib import Path
import random
import re
import sqlite3
import tempfile
import threading
import time
import unicodedata
from urllib.parse import urlsplit
from uuid import uuid4

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from public_discovery import article_identity, canonical_article, discover_articles, publisher_page
from public_reader import read_wechat_article
from monid_reader import (
    PROCESSING as MONID_PROCESSING, _key as monid_api_key, _poll_status as monid_poll_status,
    final_receipt, monid_configured, read_monid_article, sponsored_limit_micro_usd, sponsored_member,
)

LIMIT = 8
MAX_MONID_CENTS = 5
_QUOTA_PUBLISH_LOCK = threading.Lock()
DAILY_MONID_CENTS = int(os.environ.get("WXCOLLECT_DAILY_MONID_CENTS", "20"))
MONTHLY_MONID_CENTS = int(os.environ.get("WXCOLLECT_MONTHLY_MONID_CENTS", "200"))
CN_TZ = timezone(timedelta(hours=8))
TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
MEDIA_SUFFIX = re.compile(
    r"\s*[-_—｜|·]\s*(?:虎嗅网?|人人都是产品经理|36氪|少数派|知乎(?:专栏)?|博客园|掘金|CSDN|InfoQ|"
    r"腾讯云开发者社区|阿里云开发者社区|新浪(?:财经|新闻|科技|看点)?|网易(?:号|新闻)?|搜狐(?:号|新闻)?|"
    r"百家号|今日头条|界面新闻|钛媒体)\s*$",
    re.IGNORECASE,
)
router = APIRouter(prefix="/api/public-collection")
RUN_COLS = """r.id,r.account,r.mode,r.status,r.created_at,r.finished_at,r.message,r.search_status,r.warnings,r.live_candidate_count,r.source_status,
    r.parent_run,r.monid_budget_cents,
    ((SELECT COALESCE(SUM(s.monid_cost_micro_usd),0) FROM results s WHERE s.run_id=r.id)
     + (SELECT COALESCE(SUM(c.cost_micro_usd),0) FROM api_calls c WHERE c.run_id=r.id))/10000.0 AS monid_cost_cents,
    ((SELECT count(*) FROM results s WHERE s.run_id=r.id AND s.monid_cost_micro_usd IS NULL)
     + (SELECT count(*) FROM api_calls c WHERE c.run_id=r.id AND c.reserved_cents>0 AND c.cost_micro_usd IS NULL)) AS monid_pending_count,
    (SELECT count(*) FROM results s WHERE s.run_id=r.id AND s.body_source='monid_wechat' AND s.status='verified') AS monid_verified_count,
    (SELECT count(*) FROM results s WHERE s.run_id=r.id AND status='verified' AND body_source='wechat_public_html') AS direct_verified_count,
    (SELECT count(*) FROM results s WHERE s.run_id=r.id AND direct_attempted=1) AS direct_attempted_count,
    (SELECT count(*) FROM results s WHERE s.run_id=r.id AND status='skipped') AS skipped_count,
    (SELECT count(*) FROM results s WHERE s.run_id=r.id AND status IN ('failed','skipped','needs_review')) AS unread_count,
    CASE WHEN r.live_candidate_count IS NOT NULL AND NOT EXISTS
        (SELECT 1 FROM results s WHERE s.run_id=r.id AND found_in_current_search IS NULL) THEN
        (SELECT count(*) FROM results s WHERE s.run_id=r.id AND found_in_current_search=1) END AS live_selected_count,
    CASE WHEN r.live_candidate_count IS NOT NULL AND NOT EXISTS
        (SELECT 1 FROM results s WHERE s.run_id=r.id AND found_in_current_search IS NULL) THEN
        (SELECT count(*) FROM results s WHERE s.run_id=r.id AND found_in_current_search=0) END AS historical_candidate_count,
    (SELECT count(*) FROM results s WHERE s.run_id=r.id AND status='verified' AND body_source='local_verified') AS cached_verified_count,
    (SELECT count(*) FROM results s WHERE s.run_id=r.id AND status='verified'
         AND body_source IN ('youmind_created','youmind_existing')) AS youmind_verified_count,
    (SELECT count(*) FROM results s WHERE s.run_id=r.id) AS discovered_count,
    (SELECT count(*) FROM results s WHERE s.run_id=r.id AND status='verified') AS verified_count,
    (SELECT count(*) FROM results s WHERE s.run_id=r.id AND status='needs_review') AS review_count,
    (SELECT count(*) FROM results s WHERE s.run_id=r.id AND status IN ('failed','skipped')) AS failed_count"""
RESULT_COLS = "id,url,title,author,word_count,status,source,evidence_url,attribution,reason,fetched_at,found_in_current_search,body_source,direct_attempted,publisher,discovery_provider,historical_evidence_refreshed,direct_status,direct_reason,monid_status,monid_reason,monid_cost_micro_usd/10000.0 AS monid_cost_cents,monid_run_id"


def article_id(url):
    # Preserve the IDs of the previous collector for links already in the archive.
    key = article_identity(url)
    identity = "wx:" + ":".join(key[1:]) if key[0] == "long" else url
    return sha256(identity.encode()).hexdigest()[:32]


def public_evidence(value):
    # Directory search produces links to public Wechat2RSS issue submissions.
    if isinstance(value, str) and re.fullmatch(r"https://github[.]com/ttttmr/Wechat2RSS/issues/[1-9][0-9]*", value):
        return value
    return canonical_article(value) or publisher_page(value) or ""


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clean_article_title(title: str) -> str:
    raw = unicodedata.normalize("NFKC", str(title or "")).strip()
    raw = MEDIA_SUFFIX.sub("", raw)
    return re.sub(r"[\W_]+", "", raw.casefold(), flags=re.UNICODE)


SERIES_TOKENS = re.compile(r"\d+|[一二三四五六七八九十百千万上下前中后甲乙丙丁戊己庚辛壬癸]")


def titles_equivalent(a: str, b: str) -> bool:
    ca, cb = clean_article_title(a), clean_article_title(b)
    if len(ca) < 6 or len(cb) < 6:
        return False
    if ca == cb:
        return True
    if SERIES_TOKENS.findall(ca) != SERIES_TOKENS.findall(cb):
        return False
    shorter = min(len(ca), len(cb))
    if shorter >= 12 and (ca in cb or cb in ca):
        return True
    if shorter >= 12 and SequenceMatcher(None, ca, cb).ratio() >= 0.90:
        return True
    return False


def period_epoch_bounds(now_utc: datetime | None = None) -> tuple[int, int]:
    now_utc = now_utc or datetime.now(timezone.utc)
    local = now_utc.astimezone(CN_TZ)
    day_start = local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    month_start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    return int(day_start.timestamp()), int(month_start.timestamp())


def _spend_summary(db, sponsored):
    # One snapshot of both billing paths. Every reservation belongs to exactly
    # one funding source; older, self-funded entries default to sponsored=0.
    day, month = period_epoch_bounds()
    day_eff, day_used, month_eff, month_used, used, pending = db.execute("""
        WITH ledger(ts, cost, reserved) AS (
            SELECT CAST(strftime('%s', r.created_at) AS INTEGER), s.monid_cost_micro_usd,
                   s.monid_reserved_cents * 10000
              FROM results s LEFT JOIN runs r ON r.id = s.run_id
             WHERE s.sponsored = :sponsored AND s.monid_reserved_cents > 0
            UNION ALL
            SELECT CAST(strftime('%s', created_at) AS INTEGER), cost_micro_usd,
                   COALESCE(reserved_micro_usd, reserved_cents * 10000)
              FROM api_calls WHERE sponsored = :sponsored AND reserved_cents > 0
        )
        SELECT COALESCE(SUM(COALESCE(cost,reserved)) FILTER (WHERE ts >= :day), 0),
               COALESCE(SUM(cost) FILTER (WHERE ts >= :day), 0),
               COALESCE(SUM(COALESCE(cost,reserved)) FILTER (WHERE ts >= :month), 0),
               COALESCE(SUM(cost) FILTER (WHERE ts >= :month), 0),
               COALESCE(SUM(cost), 0),
               COALESCE(SUM(reserved) FILTER (WHERE cost IS NULL), 0)
          FROM ledger
    """, {"sponsored": int(sponsored), "day": day, "month": month}).fetchone()
    quota = None
    if sponsored:
        # Keep the period counters for older clients, but do not impose a
        # smaller daily cap or grant new credit when a calendar period rolls.
        # Read the current assignment inside the reservation transaction.
        # Missing or unreadable assignments grant no paid access. Never discard
        # pending charges or prior spend if the owner later lowers the limit.
        try:
            limit = sponsored_limit_micro_usd()
        except OSError:
            limit = 0
        if type(limit) is not int or limit < 0:
            limit = 0
        day_limit = month_limit = limit // 10000
        remaining = max(0, limit - used - pending)
        quota = {
            "limit_micro_usd": limit,
            "used_micro_usd": used,
            "pending_micro_usd": pending,
            "remaining_micro_usd": remaining,
        }
    else:
        day_limit = max(0, int(DAILY_MONID_CENTS))
        month_limit = max(0, int(MONTHLY_MONID_CENTS))
        remaining = max(0, min(day_limit * 10000 - day_eff, month_limit * 10000 - month_eff))
    return {
        "daily_limit_cents": day_limit,
        "daily_used_cents": day_used / 10000.0,
        "daily_effective_micro_usd": day_eff,
        "monthly_limit_cents": month_limit,
        "monthly_used_cents": month_used / 10000.0,
        "monthly_effective_micro_usd": month_eff,
        "effective_max_budget_cents": min(MAX_MONID_CENTS, remaining // 10000),
        "sponsored_quota": quota,
    }


def sponsored_quota(db):
    """Read the worker's current assigned total and its lifetime charges without writes."""
    return _spend_summary(db, True)["sponsored_quota"]


def _budget_block_reason(spend, amount):
    quota = spend["sponsored_quota"]
    if quota is not None:
        if quota["remaining_micro_usd"] < amount:
            return "站主提供的采集额度不足，已跳过付费调用。免费查询仍可使用。"
    elif spend["daily_effective_micro_usd"] + amount > spend["daily_limit_cents"] * 10000:
        return "今日 Monid 累计额度已达上限，已跳过付费调用"
    elif spend["monthly_effective_micro_usd"] + amount > spend["monthly_limit_cents"] * 10000:
        return "本月 Monid 累计额度已达上限，已跳过付费调用"
    return ""


class Collection:
    def __init__(self, data_dir, owner):
        self.root = Path(data_dir)
        self.owner = owner
        self.path = self.root / "public_collection.sqlite3"
        self.schedule_path = self.root / "public_collection_schedule.json"
        self._schema_lock = threading.Lock()
        self._schedule_lock = threading.Lock()
        self._scheduler: BackgroundScheduler | None = None
        self._scheduled_running = False
        self._initialized = False

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
            # Only publish committed state. The first setup also refreshes a
            # stale snapshot after restarts, even if migration was a no-op.
            if (not self._initialized or db.total_changes) and os.environ.get("WXCOLLECT_AUDIT_DB"):
                try:
                    if sponsored_member():
                        from audit import publish_sponsored_quota

                        with _QUOTA_PUBLISH_LOCK:
                            publish_sponsored_quota(self.owner, sponsored_quota(db))
                except Exception:
                    # A display failure must never invalidate a paid reservation.
                    logging.getLogger(__name__).warning("Unable to refresh sponsored quota snapshot", exc_info=True)
        finally:
            db.close()

    def setup(self):
        with self._schema_lock:
            if self._initialized:
                return
            self.root.mkdir(parents=True, exist_ok=True)
            with self.db() as db:
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS owner(username TEXT PRIMARY KEY);
                    CREATE TABLE IF NOT EXISTS runs(
                        id TEXT PRIMARY KEY,account TEXT NOT NULL,status TEXT NOT NULL,created_at TEXT NOT NULL,
                        finished_at TEXT,message TEXT NOT NULL,search_status TEXT NOT NULL DEFAULT '',
                        warnings TEXT NOT NULL DEFAULT '[]'
                    );
                    CREATE UNIQUE INDEX IF NOT EXISTS one_live_public_run ON runs((1)) WHERE status IN ('queued','running');
                    CREATE TABLE IF NOT EXISTS results(
                        run_id TEXT NOT NULL,id TEXT NOT NULL,url TEXT NOT NULL,title TEXT NOT NULL,author TEXT NOT NULL DEFAULT '',
                        word_count INTEGER NOT NULL DEFAULT 0,status TEXT NOT NULL,source TEXT NOT NULL,evidence_url TEXT NOT NULL,
                        attribution TEXT NOT NULL,reason TEXT NOT NULL DEFAULT '',fetched_at TEXT, PRIMARY KEY(run_id,id)
                    );
                    CREATE TABLE IF NOT EXISTS receipts(id TEXT PRIMARY KEY, remote_id TEXT);
                    CREATE TABLE IF NOT EXISTS articles(
                        account TEXT NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL, author TEXT NOT NULL,
                        word_count INTEGER NOT NULL, content TEXT NOT NULL, PRIMARY KEY(account,id)
                    );
                    CREATE TABLE IF NOT EXISTS api_calls(
                        id TEXT PRIMARY KEY,
                        run_id TEXT,
                        kind TEXT NOT NULL,
                        endpoint TEXT NOT NULL,
                        reserved_cents INTEGER NOT NULL DEFAULT 1,
                        cost_micro_usd INTEGER,
                        remote_run_id TEXT,
                        status TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS api_calls_run ON api_calls(run_id);
                    CREATE TABLE IF NOT EXISTS wechat_profiles(
                        kind TEXT NOT NULL,
                        query_norm TEXT NOT NULL,
                        nickname TEXT NOT NULL,
                        username TEXT NOT NULL,
                        alias TEXT NOT NULL DEFAULT '',
                        signature TEXT NOT NULL DEFAULT '',
                        avatar_url TEXT NOT NULL DEFAULT '',
                        extra_json TEXT NOT NULL DEFAULT '{}',
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY(kind, query_norm)
                    );
                    CREATE TABLE IF NOT EXISTS channel_videos(
                        video_id TEXT PRIMARY KEY,
                        object_id TEXT NOT NULL DEFAULT '',
                        object_nonce_id TEXT NOT NULL DEFAULT '',
                        export_id TEXT NOT NULL DEFAULT '',
                        share_url TEXT NOT NULL DEFAULT '',
                        finder_username TEXT NOT NULL DEFAULT '',
                        nickname TEXT NOT NULL DEFAULT '',
                        title TEXT NOT NULL DEFAULT '',
                        description TEXT NOT NULL DEFAULT '',
                        publish_time TEXT NOT NULL DEFAULT '',
                        duration_text TEXT NOT NULL DEFAULT '',
                        like_count INTEGER NOT NULL DEFAULT 0,
                        fav_count INTEGER NOT NULL DEFAULT 0,
                        forward_count INTEGER NOT NULL DEFAULT 0,
                        comment_count INTEGER NOT NULL DEFAULT 0,
                        cover_url TEXT NOT NULL DEFAULT '',
                        media_url TEXT NOT NULL DEFAULT '',
                        decode_key TEXT NOT NULL DEFAULT '',
                        source_mode TEXT NOT NULL DEFAULT '',
                        fetched_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS channel_videos_nick ON channel_videos(nickname);
                    CREATE TABLE IF NOT EXISTS xhs_notes(
                        note_id TEXT PRIMARY KEY,
                        note_type TEXT NOT NULL DEFAULT 'normal',
                        url TEXT NOT NULL DEFAULT '',
                        share_url TEXT NOT NULL DEFAULT '',
                        xsec_token TEXT NOT NULL DEFAULT '',
                        user_id TEXT NOT NULL DEFAULT '',
                        nickname TEXT NOT NULL DEFAULT '',
                        red_id TEXT NOT NULL DEFAULT '',
                        avatar_url TEXT NOT NULL DEFAULT '',
                        title TEXT NOT NULL DEFAULT '',
                        content TEXT NOT NULL DEFAULT '',
                        has_full_text INTEGER NOT NULL DEFAULT 0,
                        tags_json TEXT NOT NULL DEFAULT '[]',
                        images_json TEXT NOT NULL DEFAULT '[]',
                        video_url TEXT NOT NULL DEFAULT '',
                        cover_url TEXT NOT NULL DEFAULT '',
                        comments_json TEXT NOT NULL DEFAULT '[]',
                        publish_time TEXT NOT NULL DEFAULT '',
                        ip_location TEXT NOT NULL DEFAULT '',
                        like_count INTEGER NOT NULL DEFAULT 0,
                        collect_count INTEGER NOT NULL DEFAULT 0,
                        comment_count INTEGER NOT NULL DEFAULT 0,
                        share_count INTEGER NOT NULL DEFAULT 0,
                        read_count INTEGER NOT NULL DEFAULT 0,
                        author_followers INTEGER NOT NULL DEFAULT 0,
                        source_provider TEXT NOT NULL DEFAULT '',
                        source_mode TEXT NOT NULL DEFAULT '',
                        fetched_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS xhs_notes_nick ON xhs_notes(nickname);
                    CREATE INDEX IF NOT EXISTS xhs_notes_user ON xhs_notes(user_id);
                    CREATE TABLE IF NOT EXISTS xhs_hot_snapshots(
                        id INTEGER PRIMARY KEY CHECK (id = 1),
                        source_url TEXT NOT NULL,
                        observed_at TEXT NOT NULL,
                        page_updated_raw TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL,
                        items_json TEXT NOT NULL DEFAULT '[]',
                        warnings_json TEXT NOT NULL DEFAULT '[]'
                    );
                """)
                db.execute("BEGIN IMMEDIATE")
                existing = db.execute("SELECT username FROM owner").fetchone()
                if existing and existing[0] != self.owner:
                    raise RuntimeError("Public collection database owner mismatch")
                if not existing:
                    db.execute("INSERT INTO owner VALUES (?)",(self.owner,))
                additions = {
                    "runs": {"live_candidate_count":"INTEGER", "mode":"TEXT NOT NULL DEFAULT 'youmind'", "source_status":"TEXT",
                             "monid_budget_cents":"INTEGER", "parent_run":"TEXT"},
                    "api_calls": {"sponsored":"INTEGER NOT NULL DEFAULT 0",
                                  "reserved_micro_usd":"INTEGER"},
                    "results": {"sponsored":"INTEGER NOT NULL DEFAULT 0",
                                "found_in_current_search":"INTEGER", "body_source":"TEXT", "publisher":"TEXT",
                                "direct_attempted":"INTEGER", "discovery_provider":"TEXT", "historical_evidence_refreshed":"INTEGER",
                                "direct_status":"TEXT", "direct_reason":"TEXT NOT NULL DEFAULT ''",
                                "monid_reserved_cents":"INTEGER NOT NULL DEFAULT 0",
                                "monid_status":"TEXT NOT NULL DEFAULT 'not_used'", "monid_reason":"TEXT NOT NULL DEFAULT ''",
                                "monid_cost_micro_usd":"INTEGER DEFAULT 0", "monid_run_id":"TEXT"},
                    "articles": {"publisher":"TEXT", "original_body_source":"TEXT"},
                    "xhs_notes": {
                        "read_count": "INTEGER NOT NULL DEFAULT 0",
                        "author_followers": "INTEGER NOT NULL DEFAULT 0",
                    },
                }
                for table, columns in additions.items():
                    existing_columns = {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}
                    for column, kind in columns.items():
                        if column in existing_columns:
                            continue
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
                        if table == "results" and column == "body_source":
                            db.execute("""UPDATE results SET body_source='local_verified' WHERE status='verified'
                                          AND reason='已读取本账号此前核验的同一篇文章'""")
                        if table == "articles" and column == "original_body_source":
                            db.execute("""UPDATE articles SET original_body_source=(SELECT s.body_source FROM results s
                                JOIN runs r ON r.id=s.run_id WHERE s.id=articles.id AND r.account=articles.account
                                AND s.status='verified' AND s.body_source IN ('youmind_created','youmind_existing','wechat_public_html')
                                ORDER BY r.rowid LIMIT 1)""")
            self.path.chmod(0o600)
            self._initialized = True

    def claim(self):
        self.setup()
        lock = (self.root / ".public-collection.lock").open("a+")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            return None
        try:
            with self.db() as db:
                db.execute("""UPDATE results SET status='skipped',reason='上次任务中断',fetched_at=?
                    WHERE status IN ('pending','reading') AND run_id IN (SELECT id FROM runs WHERE status IN ('queued','running'))""",(stamp(),))
                db.execute("UPDATE runs SET status='interrupted',message='上次任务已中断',finished_at=? WHERE status IN ('queued','running')",(stamp(),))
            return lock
        except BaseException:
            lock.close()
            raise

    def restore(self):
        self.setup()
        with self.db() as db:
            if not db.execute("SELECT 1 FROM runs WHERE status IN ('queued','running') LIMIT 1").fetchone():
                return
        lock = self.claim()
        if lock:
            lock.close()

    def selected_candidates(self, db, account, parent, ids):
        if not parent and not ids:
            return None
        if not parent or not ids or len(ids) > LIMIT or len(set(ids)) != len(ids):
            raise HTTPException(422, "请指定同一历史任务中互不重复的待补文章")
        owner = db.execute("SELECT account,status FROM runs WHERE id=?", (parent,)).fetchone()
        if not owner or owner["account"] != account:
            raise HTTPException(404, "该公众号没有这个历史任务")
        if owner["status"] in ("queued", "running"):
            raise HTTPException(409, "历史任务尚未结束")
        candidates = {}
        for aid in ids:
            row = db.execute("""SELECT s.*, EXISTS(SELECT 1 FROM articles a WHERE a.id=s.id AND a.account=?) AS cached
                             FROM results s WHERE run_id=? AND id=?""", (account,parent,aid)).fetchone()
            if not row:
                raise HTTPException(422, "待补文章不属于指定任务")
            if row["status"] == "verified" or row["cached"]:
                raise HTTPException(409, "所选文章中已有核验正文")
            url = canonical_article(row["url"])
            if not url or article_id(url) != aid:
                raise HTTPException(422, "历史记录中的微信原链无法核验")
            candidates[aid] = dict(dict(row),url=url,found_in_current_search=False,historical_evidence_refreshed=False)
        return candidates

    def start(self, account, budget=0, parent=None, ids=None):
        lock = self.claim()
        if not lock:
            raise HTTPException(409, "已有公开链接采集任务正在进行")
        run = uuid4().hex
        try:
            with self.db() as db:
                if type(budget) is not int or not 0 <= budget <= MAX_MONID_CENTS:
                    raise HTTPException(422, "本次 Monid 预算必须在 0 至 5 美分之间")
                selected = self.selected_candidates(db, account, parent, ids)
                db.execute("""INSERT INTO runs(id,account,mode,status,created_at,message,monid_budget_cents,parent_run)
                           VALUES (?,?,'builtin','queued',?,'等待核验',?,?)""", (run, account, stamp(),budget,parent))
            initial = self.get(run)
            threading.Thread(target=self.execute,args=(run,account,lock,budget,selected),daemon=True).start()
        except BaseException:
            lock.close()
            raise
        return initial

    def get(self, run=None, limit=20):
        with self.db() as db:
            sql = "SELECT "+RUN_COLS+" FROM runs r"
            rows = db.execute(sql+" WHERE r.id=?", (run,)).fetchall() if run else db.execute(
                sql+" ORDER BY r.rowid DESC LIMIT ?", (limit,)).fetchall()
            items = [dict(row) for row in rows]
            for item in items:
                if item["monid_budget_cents"] is None:
                    for field in ("monid_cost_cents","monid_pending_count","monid_verified_count"):
                        item[field] = None
                item["warnings"] = json.loads(item["warnings"])
                if item["source_status"] is not None:
                    item["source_status"] = json.loads(item["source_status"])
            if run:
                if not items:
                    raise HTTPException(404,"任务不存在")
                items[0]["results"] = [dict(row) for row in db.execute(
                    "SELECT "+RESULT_COLS+""", (SELECT a.original_body_source FROM articles a
                    WHERE a.account=? AND a.id=s.id AND s.status='verified') AS original_body_source
                    FROM results s WHERE run_id=? ORDER BY rowid""", (items[0]["account"], run))]
                for row in items[0]["results"]:
                    if items[0]["monid_budget_cents"] is None:
                        for field in ("monid_status","monid_reason","monid_cost_cents","monid_run_id"):
                            row[field] = None
                    for flag in ("found_in_current_search","direct_attempted","historical_evidence_refreshed"):
                        if row[flag] is not None:
                            row[flag] = bool(row[flag])
                return items[0]
        return {"items":items}

    def body(self, run, article):
        with self.db() as db:
            row = db.execute("""SELECT a.id,a.title,a.url,a.author,a.word_count,a.content,a.publisher,a.original_body_source,s.source,s.body_source,s.found_in_current_search FROM articles a
                JOIN runs r ON r.account=a.account JOIN results s ON s.run_id=r.id AND s.id=a.id
                WHERE r.id=? AND a.id=? AND s.status='verified'""", (run, article)).fetchone()
            if not row:
                raise HTTPException(404,"该任务没有已核验的这篇正文")
            article_data = dict(row)
            if article_data["found_in_current_search"] is not None:
                article_data["found_in_current_search"] = bool(article_data["found_in_current_search"])
            return article_data

    def list_articles(self, account: str = "", query: str = "", limit: int = 100):
        self.setup()
        acct = account.strip()
        kw = query.strip().casefold()
        with self.db() as db:
            account_rows = db.execute("""
                SELECT account, count(*) AS count FROM articles GROUP BY account ORDER BY count DESC, account ASC
            """).fetchall()
            params: list = []
            where = ""
            if acct:
                where = "WHERE a.account=?"
                params.append(acct)
            rows = db.execute(f"""
                SELECT a.account, a.id, a.title, a.url, a.author, a.word_count, a.publisher, a.original_body_source,
                       (SELECT s.run_id FROM results s JOIN runs r ON r.id=s.run_id
                        WHERE r.account=a.account AND s.id=a.id AND s.status='verified'
                        ORDER BY r.rowid DESC LIMIT 1) AS latest_run_id,
                       (SELECT s.fetched_at FROM results s JOIN runs r ON r.id=s.run_id
                        WHERE r.account=a.account AND s.id=a.id AND s.status='verified'
                        ORDER BY r.rowid DESC LIMIT 1) AS fetched_at
                FROM articles a {where}
                ORDER BY a.rowid DESC
            """, params).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            if kw and kw not in item["title"].casefold() and kw not in item["account"].casefold() and kw not in (item.get("author") or "").casefold():
                continue
            items.append(item)
            if len(items) >= limit:
                break
        total_all = sum(r["count"] for r in account_rows)
        return {
            "total": total_all,
            "filtered_count": len(items),
            "accounts": [dict(r) for r in account_rows],
            "items": items,
        }

    def archived_body(self, article_id: str, account: str = ""):
        self.setup()
        acct = account.strip()
        with self.db() as db:
            if acct:
                row = db.execute("""
                    SELECT account, id, title, url, author, word_count, content, publisher, original_body_source
                    FROM articles WHERE id=? AND account=?
                """, (article_id, acct)).fetchone()
            else:
                row = db.execute("""
                    SELECT account, id, title, url, author, word_count, content, publisher, original_body_source
                    FROM articles WHERE id=? ORDER BY rowid DESC LIMIT 1
                """, (article_id,)).fetchone()
            if not row:
                raise HTTPException(404, "未找到已保存的核验正文")
            meta = db.execute("""
                SELECT s.run_id, s.source, s.body_source, s.found_in_current_search, s.fetched_at
                FROM results s JOIN runs r ON r.id=s.run_id
                WHERE r.account=? AND s.id=? AND s.status='verified'
                ORDER BY r.rowid DESC LIMIT 1
            """, (row["account"], row["id"])).fetchone()
        data = dict(row)
        if meta:
            data.update(
                latest_run_id=meta["run_id"],
                source=meta["source"],
                body_source=meta["body_source"] or data.get("original_body_source"),
                found_in_current_search=bool(meta["found_in_current_search"]) if meta["found_in_current_search"] is not None else None,
                fetched_at=meta["fetched_at"],
            )
        else:
            data.update(latest_run_id=None, source="historical_verified_link", body_source=data.get("original_body_source"), found_in_current_search=None, fetched_at=None)
        return data

    def spend_summary(self, db=None):
        self.setup()
        if db is not None:
            return _spend_summary(db, sponsored_member())
        with self.db() as conn:
            return _spend_summary(conn, sponsored_member())

    def existing_verified_title_match(self, account: str, candidate_title: str, *, exclude_id: str = "") -> str:
        if len(clean_article_title(candidate_title)) < 6:
            return ""
        with self.db() as db:
            rows = db.execute("SELECT id, title FROM articles WHERE account=?", (account,)).fetchall()
        for row in rows:
            if row["id"] != exclude_id and titles_equivalent(candidate_title, row["title"]):
                return row["title"]
        msg_file = self.root / "message_info.json"
        detail_file = self.root / "message_detail_text.json"
        if msg_file.is_file() and detail_file.is_file():
            try:
                msg_info = json.loads(msg_file.read_text(encoding="utf-8"))
                details = json.loads(detail_file.read_text(encoding="utf-8"))
                blogs = (msg_info.get(account) or {}).get("blogs") or []
                for blog in blogs:
                    if not isinstance(blog, dict) or blog.get("is_deleted"):
                        continue
                    bid = str(blog.get("id") or "")
                    body_lines = details.get(bid)
                    has_text = isinstance(body_lines, list) and any(isinstance(p, str) and p.strip() for p in body_lines)
                    btitle = str(blog.get("title") or "")
                    if has_text and titles_equivalent(candidate_title, btitle):
                        return btitle
            except (OSError, ValueError, TypeError):
                pass
        return ""

    def source_host_unreliable(self, db, account: str, item: dict) -> str:
        ev = str(item.get("evidence_url") or "")
        host = (urlsplit(ev).hostname or "").lower()
        if not host or host in ("mp.weixin.qq.com", "github.com"):
            return ""
        rows = db.execute("""
            SELECT s.monid_status, s.monid_reason FROM results s JOIN runs r ON r.id=s.run_id
            WHERE r.account=? AND s.monid_reserved_cents > 0 AND s.evidence_url LIKE ?
            ORDER BY r.rowid DESC, s.rowid DESC LIMIT 5
        """, (account, f"https://{host}/%")).fetchall()
        if len(rows) >= 3 and not any(r["monid_status"] == "verified" for r in rows):
            if all("链接参数可能无效" in (r["monid_reason"] or "") for r in rows[:3]):
                return host
        return ""

    def prior_candidates(self, account):
        # Read only this worker's same-account records. Preserve past public source
        # pages on failed candidates so they can be inspected again without assuming authorship.
        with self.db() as db:
            rows = db.execute("""WITH ranked AS (
                SELECT r.account,s.title,s.url,s.status,s.author,s.publisher,s.source,s.attribution,s.evidence_url,
                row_number() OVER (PARTITION BY s.id ORDER BY (s.source='publisher_source') DESC,
                (s.status='verified') DESC,r.rowid DESC) AS pick, r.rowid AS run_order
                FROM results s JOIN runs r ON s.run_id=r.id WHERE r.account=?)
                SELECT * FROM ranked WHERE pick=1 ORDER BY (source='publisher_source') DESC,run_order DESC LIMIT 32""",
                (account,)).fetchall()
            cached = db.execute("""SELECT id,title,url FROM articles
                WHERE account=? ORDER BY rowid DESC""", (account,)).fetchall()
        return [dict(row) for row in rows], {r["id"]:dict(r) for r in cached}

    @staticmethod
    def store_body(db, run, account, aid, item, result, source):
        db.execute("""INSERT OR IGNORE INTO articles(account,id,title,url,author,word_count,content,publisher,original_body_source)
            VALUES(?,?,?,?,?,?,?,?,?)""", (account,aid,result["title"],item["url"],result["author"],result["word_count"],
            result["content"],result["publisher"],source))
        db.execute("""UPDATE results SET status='verified',title=?,author=?,word_count=?,publisher=?,reason=?,
            fetched_at=?,body_source=? WHERE run_id=? AND id=?""", (result["title"],result["author"],result["word_count"],
            result["publisher"],result["reason"],stamp(),source,run,aid))

    def reconcile_unknown_api_calls(self, limit: int = 12) -> int:
        """Settle timed-out api_calls rows with a remote_run_id via $0 GET /v1/runs/{id} so $0 upstream errors free phantom reservations."""
        self.setup()
        sponsored = sponsored_member()
        with self.db() as db:
            pending = db.execute(
                """SELECT id, remote_run_id FROM api_calls
                   WHERE cost_micro_usd IS NULL AND sponsored = ?
                     AND (status IN ('unknown', 'submitted') OR sponsored=1)
                     AND remote_run_id IS NOT NULL
                     AND remote_run_id != ''
                   ORDER BY created_at DESC LIMIT ?""",
                (int(sponsored), max(1, min(30, int(limit)))),
            ).fetchall()
        if not pending:
            return 0
        key = monid_api_key()
        if not key:
            return 0
        settled = 0
        deadline = time.monotonic() + 15.0
        for row in pending:
            if time.monotonic() >= deadline:
                break
            rid = str(row["remote_run_id"] or "").strip()
            try:
                code, data = monid_poll_status(key, rid, deadline)
            except Exception:
                continue
            if code != 200 or not isinstance(data, dict):
                continue
            state = str(data.get("status") or "")
            if state in MONID_PROCESSING or not state:
                continue
            if sponsored and not final_receipt(data, rid):
                continue
            cost_obj = data.get("cost")
            settled_micro: int | None = None
            if isinstance(cost_obj, dict) and cost_obj.get("currency") == "USD" and cost_obj.get("value") is not None:
                try:
                    dec = Decimal(str(cost_obj["value"])) * Decimal(1_000_000)
                    if dec.is_finite() and dec >= 0:
                        settled_micro = int(dec.to_integral_value(rounding=ROUND_CEILING))
                except (ValueError, InvalidOperation):
                    settled_micro = None
            if not sponsored and settled_micro is None and state in {"FAILED", "ERROR", "CANCELLED", "CANCELED"}:
                settled_micro = 0
            if settled_micro is None:
                continue
            p_resp = data.get("providerResponse") if isinstance(data.get("providerResponse"), dict) else {}
            new_status = (
                "completed"
                if (state in {"COMPLETED", "SUCCEEDED"} and p_resp.get("httpStatus") == 200)
                else "failed"
            )
            self.update_api_call(str(row["id"]), status=new_status, cost_micro_usd=settled_micro, remote_run_id=rid)
            settled += 1
        return settled

    def reserve_api_call(
        self,
        kind: str,
        endpoint: str,
        *,
        run_id: str | None = None,
        cents: int = 1,
        micro_usd: int | None = None,
    ) -> str | None:
        self.setup()
        self.reconcile_unknown_api_calls(limit=10)
        effective_micro = micro_usd if (micro_usd is not None and micro_usd > 0) else max(1, cents) * 10000
        effective_cents = max(1, (effective_micro + 9999) // 10000)
        call_id = uuid4().hex
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if run_id is not None:
                budget = db.execute("SELECT monid_budget_cents FROM runs WHERE id=?", (run_id,)).fetchone()
                res_used = db.execute("SELECT COALESCE(SUM(monid_reserved_cents),0) FROM results WHERE run_id=?", (run_id,)).fetchone()[0]
                call_used = db.execute("SELECT COALESCE(SUM(reserved_cents),0) FROM api_calls WHERE run_id=?", (run_id,)).fetchone()[0]
                if not budget or (res_used + call_used + effective_cents) > (budget[0] or 0):
                    return None
            spend = self.spend_summary(db)
            if _budget_block_reason(spend, effective_micro):
                return None
            sponsored = spend["sponsored_quota"] is not None
            db.execute(
                """INSERT INTO api_calls(id, run_id, kind, endpoint, reserved_cents, cost_micro_usd, remote_run_id,
                                         status, created_at, sponsored, reserved_micro_usd)
                   VALUES (?, ?, ?, ?, ?, NULL, '', 'submitting', ?, ?, ?)""",
                (call_id, run_id, kind, endpoint, effective_cents, stamp(), int(sponsored),
                 effective_micro if sponsored else None),
            )
        return call_id

    def update_api_call(self, call_id: str, *, status: str, cost_micro_usd: int | None = None, remote_run_id: str | None = None) -> None:
        with self.db() as db:
            db.execute(
                """UPDATE api_calls
                   SET status=?,
                       cost_micro_usd=COALESCE(?, cost_micro_usd),
                       remote_run_id=CASE WHEN ? IS NOT NULL AND ? != '' THEN ? ELSE remote_run_id END
                   WHERE id=? AND (sponsored=0 OR cost_micro_usd IS NULL)""",
                (status, cost_micro_usd, remote_run_id, remote_run_id, remote_run_id, call_id),
            )

    def reserve_monid(self, run, account, aid):
        # Commit the reservation before any billable request. A lost response cannot free this slot.
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            budget = db.execute("SELECT monid_budget_cents FROM runs WHERE id=? AND account=?", (run,account)).fetchone()
            usage = db.execute("""SELECT COALESCE(SUM(monid_reserved_cents),0), MAX(monid_cost_micro_usd)
                                  FROM results WHERE run_id=?""", (run,)).fetchone()
            call_usage = db.execute("SELECT COALESCE(SUM(reserved_cents),0) FROM api_calls WHERE run_id=?", (run,)).fetchone()[0]
            if not budget or (usage[0] + call_usage) >= budget[0] or (usage[1] or 0) > 10000 or self.previous_monid(db, account, aid, run):
                return False
            spend = self.spend_summary(db)
            if _budget_block_reason(spend, 10000):
                return False
            return db.execute("""UPDATE results SET sponsored=?,monid_reserved_cents=1,status='reading',monid_status='submitting',
                monid_reason='已预留 1 美分，正在提交',monid_cost_micro_usd=NULL WHERE run_id=? AND id=?
                AND monid_reserved_cents=0 AND NOT EXISTS(SELECT 1 FROM articles WHERE account=? AND id=?)""",
                (int(spend["sponsored_quota"] is not None),run,aid,account,aid)).rowcount == 1

    @staticmethod
    def previous_monid(db, account, aid, run):
        return db.execute("""SELECT s.run_id,s.monid_run_id,s.monid_status,s.monid_cost_micro_usd,s.sponsored FROM results s
                JOIN runs r ON r.id=s.run_id WHERE r.account=? AND s.id=? AND s.run_id!=?
                AND s.monid_reserved_cents>0 AND (s.monid_cost_micro_usd IS NULL OR s.monid_cost_micro_usd>0
                OR s.monid_status IN ('submitting','submitted','unknown')) ORDER BY r.rowid DESC LIMIT 1""",
                (account,aid,run)).fetchone()

    def save_remote_id(self, run, aid, remote_id):
        with self.db() as db:
            db.execute("""UPDATE results SET monid_run_id=?,monid_status='submitted',monid_reason='已提交，等待结果'
                       WHERE run_id=? AND id=?""", (remote_id,run,aid))

    def skip_monid(self, run, aid, reason, remote=None):
        with self.db() as db:
            db.execute("""UPDATE results SET monid_status='skipped',monid_reason=?,monid_run_id=?
                          WHERE run_id=? AND id=?""", (reason,remote,run,aid))

    def write_monid_result(self, db, run, account, aid, item, result):
        confirmed = result["status"] == "verified" and bool(result.get("content"))
        provider_status = result["monid_status"]
        status = {"pending":"unknown","not_submitted":"skipped"}.get(provider_status,provider_status)
        reason = result["reason"]
        db.execute("""UPDATE results SET monid_status=?,monid_reason=?,monid_cost_micro_usd=COALESCE(?,monid_cost_micro_usd),
                   monid_run_id=COALESCE(?,monid_run_id) WHERE run_id=? AND id=?""",
                   (status,reason,result["monid_cost_micro_usd"],result.get("monid_run_id") or None,run,aid))
        if confirmed:
            self.store_body(db, run, account, aid, item, result, "monid_wechat")
        elif status != "skipped":
            db.execute("UPDATE results SET status=?,reason=?,fetched_at=? WHERE run_id=? AND id=?",
                       ("needs_review" if status=="needs_review" else "failed",reason,stamp(),run,aid))
        return confirmed

    @staticmethod
    def read_receipt(account, item, remote, deadline):
        # A reconciliation has no budget and no reservation callback. It only reads the persisted run ID.
        if not remote:
            raise ValueError("Cannot read an empty Monid run ID")
        return read_monid_article(account, item, deadline=deadline, run_id=remote,
                                  before_submit=lambda: False,on_run_id=lambda _: None)

    def reconcile(self, run):
        lock = self.claim()
        if not lock:
            raise HTTPException(409, "当前账号正在采集或核对费用，请稍后重试")
        try:
            with self.db() as db:
                owner = db.execute("SELECT account FROM runs WHERE id=?", (run,)).fetchone()
                if not owner:
                    raise HTTPException(404, "任务不存在")
                rows = db.execute("""SELECT id,url,title,status,monid_status,monid_cost_micro_usd,monid_run_id FROM results
                    WHERE run_id=? AND sponsored=? AND monid_reserved_cents=1 AND monid_run_id IS NOT NULL AND monid_run_id!=''
                    AND (monid_cost_micro_usd IS NULL OR monid_status IN ('unknown','submitting','submitted','failed','needs_review'))
                    ORDER BY (monid_cost_micro_usd IS NULL) DESC,rowid LIMIT ?""",(run,int(sponsored_member()),LIMIT)).fetchall()
            account = owner["account"]
            deadline = time.monotonic() + 75
            for row in rows:
                if time.monotonic() >= deadline:
                    break
                item = dict(row)
                url = canonical_article(item["url"])
                if not url or article_id(url) != item["id"]:
                    continue
                receipt = self.read_receipt(account, item, item["monid_run_id"], min(deadline,time.monotonic()+22))
                with self.db() as db:
                    # Transport errors do not invalidate saved bodies or a previously confirmed charge.
                    if row["status"] == "verified":
                        if receipt["monid_cost_micro_usd"] is not None:
                            db.execute("UPDATE results SET monid_cost_micro_usd=? WHERE run_id=? AND id=?",
                                       (receipt["monid_cost_micro_usd"],run,row["id"]))
                    elif receipt["monid_status"] != "pending" or row["monid_status"] in ("unknown","submitting","submitted"):
                        self.write_monid_result(db, run, account, row["id"], item, receipt)
                        self.finish_run(db, run, "")
            return self.get(run)
        finally:
            lock.close()

    def fallback(self, run, account, aid, item, deadline):
        with self.db() as db:
            previous = self.previous_monid(db, account, aid, run)
        charge_run = run
        remote = None
        if previous:
            if previous["sponsored"] != int(sponsored_member()):
                self.skip_monid(run, aid, "此前已使用其他付费账号提交过该原链，未重复收费。")
                return
            remote = previous["monid_run_id"]
            if not remote or (previous["monid_status"] not in ("submitting","submitted","unknown")
                              and previous["monid_cost_micro_usd"] is not None):
                self.skip_monid(run, aid, "此前已提交该微信原链，未重复收费；详情见原任务", remote)
                return
            charge_run = previous["run_id"]
        if not remote:
            dup_title = self.existing_verified_title_match(account, str(item.get("title") or ""), exclude_id=aid)
            if dup_title:
                self.skip_monid(run, aid, f"站内已有同题正文《{dup_title[:36]}》，已跳过付费调用")
                return
            with self.db() as db:
                run_meta = db.execute("SELECT monid_budget_cents, parent_run FROM runs WHERE id=?", (run,)).fetchone()
                if run_meta and run_meta["parent_run"] is None:
                    bad_host = self.source_host_unreliable(db, account, item)
                    if bad_host:
                        self.skip_monid(run, aid, f"来源站点（{bad_host}）近期原链连续失效，已跳过自动扣费")
                        return
                slots = db.execute("""SELECT monid_budget_cents
                      -(SELECT COALESCE(SUM(monid_reserved_cents),0) FROM results WHERE run_id=r.id)
                      -(SELECT COALESCE(SUM(reserved_cents),0) FROM api_calls WHERE run_id=r.id)
                      FROM runs r WHERE id=?""",(run,)).fetchone()[0]
                spend = self.spend_summary(db)
            if slots < 1:
                self.skip_monid(run, aid, "本轮 Monid 预算已用尽")
                return
            blocked = _budget_block_reason(spend, 10000)
            if blocked:
                self.skip_monid(run, aid, blocked)
                return
        try:
            if remote:
                result = self.read_receipt(account, item, remote, deadline)
            else:
                result = read_monid_article(account, item, deadline=deadline,
                    before_submit=lambda: self.reserve_monid(run, account, aid),
                    on_run_id=lambda rid: self.save_remote_id(run, aid, rid),run_id=None)
        except Exception:
            # Never repeat POST if the worker lost the response or could not journal the run ID.
            with self.db() as db:
                reserved = db.execute("SELECT monid_reserved_cents FROM results WHERE run_id=? AND id=?",
                                      (charge_run,aid)).fetchone()[0]
            result = {"status":"failed","reason":"Monid 未能完成请求，请检查任务记录",
                      "monid_status":"pending" if reserved else "not_submitted",
                      "monid_cost_micro_usd":None if reserved else 0}
        reason = result["reason"]
        with self.db() as db:
            confirmed = self.write_monid_result(db, charge_run, account, aid, item, result)
            if previous:
                db.execute("""UPDATE results SET monid_status='skipped',monid_reason=?,monid_run_id=? WHERE run_id=? AND id=?""",
                           ("已查询此前的 Monid 任务，本轮未收费："+reason,remote,run,aid))
                if confirmed:
                    self.store_body(db, run, account, aid, item, result, "local_verified")
                    self.finish_run(db, charge_run, "")
                else:
                    db.execute("UPDATE results SET reason=? WHERE run_id=? AND id=?",(reason,run,aid))

    def process_candidates(self, run, account, candidates, deadline, budget):
        pending = []
        with self.db() as db:
            for aid, item in candidates.items():
                cached = db.execute("SELECT title,author,word_count,publisher FROM articles WHERE account=? AND id=?",
                                    (account,aid)).fetchone()
                if cached:
                    db.execute("""UPDATE results SET title=?,author=?,word_count=?,publisher=?,status='verified',
                        direct_status='skipped',direct_reason='已读取已核验正文',
                        body_source='local_verified',reason='已读取本账号此前核验的同一篇文章',fetched_at=?
                        WHERE run_id=? AND id=?""", (*cached,stamp(),run,aid))
                else:
                    pending.append((aid,item))
        stop_reason = ""
        for aid, item in pending:
            expired = time.monotonic() >= deadline
            if expired or stop_reason:
                result = {"status":"skipped", "reason":"本次任务时限已到" if expired else stop_reason, "attempted":False}
            else:
                with self.db() as db:
                    db.execute("UPDATE results SET status='reading',direct_status='reading',direct_attempted=NULL WHERE run_id=? AND id=?",
                               (run,aid))
                result = read_wechat_article(account, item, deadline=deadline)
            verified = result["status"] == "verified" and bool(result.get("content"))
            state = result["status"] if result["status"] != "verified" or verified else "failed"
            reason = result["reason"]
            with self.db() as db:
                db.execute("""UPDATE results SET status=?,direct_status=?,direct_reason=?,direct_attempted=?,reason=?,fetched_at=?,
                              title=COALESCE(NULLIF(?,''),title),author=?,publisher=?,word_count=? WHERE run_id=? AND id=?""",
                           (state,state,reason,result.get("attempted"),reason,stamp(),result.get("title"),result.get("author") or "",
                            result.get("publisher"),result.get("word_count") or 0,run,aid))
                if verified:
                    self.store_body(db, run, account, aid, item, result, "wechat_public_html")
                if result.get("stop_source"):
                    stop_reason = f"本条未发起请求。此前微信原文读取已停止（{reason}）。"
                    stored = db.execute("SELECT warnings FROM runs WHERE id=?", (run,)).fetchone()
                    warnings = json.loads(stored["warnings"]) + [reason]
                    db.execute("UPDATE runs SET warnings=? WHERE id=?", (json.dumps(warnings,ensure_ascii=False),run))
            if verified or not budget:
                continue
            if expired or reason in ("文章已删除、下架或不可公开查看","微信提示原文需要付费","微信要求登录后阅读全文"):
                self.skip_monid(run, aid, reason)
                continue
            self.fallback(run, account, aid, item, deadline)

    def discover_candidates(self, account):
        prior, cached = self.prior_candidates(account)
        try:
            report = discover_articles(account, builtin_only=True, prior_candidates=prior,
                                       known_body_urls=(r["url"] for r in cached.values()), limit=LIMIT)
        except Exception:
            report = {"search_status":"unavailable", "candidates":[],
                      "warnings":["公开检索未完成，本次只能读回已保存的正文。"]}
        candidates = {}
        for candidate in report["candidates"]:
            url = canonical_article(candidate.get("url"))
            if not url:
                continue
            aid = article_id(url)
            if aid not in candidates or candidate.get("found_in_current_search") is True:
                candidates[aid] = dict(candidate, url=url)
        # New public links get available slots first, then earlier unread leads.
        # Archive records fill remaining slots and are also accessible through old runs.
        candidates = dict(sorted(candidates.items(), key=lambda pair: (
            pair[0] in cached, pair[1].get("found_in_current_search") is not True)))
        for aid, record in cached.items():
            if len(candidates) >= LIMIT:
                break
            url = canonical_article(record["url"])
            if aid not in candidates and url and article_id(url) == aid:
                candidates[aid] = {"url":url, "title":record["title"], "source":"historical_verified_link",
                    "evidence_url":url, "attribution":"previous_verified_archive","found_in_current_search":False}
        candidates = dict(list(candidates.items())[:LIMIT])
        return candidates, report

    def execute(self, run, account, lock, budget, selected):
        deadline = time.monotonic() + 180 + budget * 120
        failure = ""
        try:
            with self.db() as db:
                db.execute("UPDATE runs SET status='running',message='正在检索公开文章链接' WHERE id=?",(run,))
            if selected is None:
                candidates, report = self.discover_candidates(account)
                has_live = any(c.get("found_in_current_search") is True for c in candidates.values())
                if not has_live and budget > 0 and monid_configured():
                    import wechat_media
                    mp_found, mp_warn = wechat_media.discover_mp_articles_via_monid(self, run, account, deadline)
                    if mp_warn:
                        report.setdefault("warnings", []).append(mp_warn)
                    if mp_found:
                        merged = dict(mp_found)
                        for aid_k, item_v in candidates.items():
                            if len(merged) >= LIMIT:
                                break
                            if aid_k not in merged:
                                merged[aid_k] = item_v
                        candidates = dict(list(merged.items())[:LIMIT])
                        report["search_status"] = "ok"
                        report.setdefault("source_status", {})["微信搜一搜"] = "ok"
                        report["live_candidate_count"] = len(mp_found)
                    else:
                        report.setdefault("source_status", {})["微信搜一搜"] = "empty"
            else:
                candidates = selected
                report = {"search_status":"ok", "source_status":{"历史待补原链":"ok"}, "live_candidate_count":0}
            live_count = report.get("live_candidate_count")
            if type(live_count) is not int or live_count < 0:
                live_count = None
            with self.db() as db:
                db.execute("""UPDATE runs SET search_status=?,warnings=?,live_candidate_count=?,source_status=?,message='正在核验原文'
                              WHERE id=?""",
                           (report["search_status"],json.dumps(report.get("warnings",[]),ensure_ascii=False),live_count,
                            json.dumps(report.get("source_status",{}),ensure_ascii=False),run))
                for aid, item in candidates.items():
                    found = item.get("found_in_current_search")
                    db.execute("""INSERT INTO results(run_id,id,url,title,status,source,evidence_url,attribution,found_in_current_search,
                               discovery_provider,historical_evidence_refreshed,direct_attempted)
                               VALUES (?,?,?,?,'pending',?,?,?,?,?,?,0)""",
                               (run,aid,item["url"],str(item.get("title") or "")[:500],item["source"],
                                public_evidence(item.get("evidence_url")),item["attribution"],found if type(found) is bool else None,
                                item.get("discovery_provider"),item.get("historical_evidence_refreshed")))
            self.process_candidates(run, account, candidates, deadline, budget)
        except Exception:
            # Provider strings can contain sensitive request parameters, so do not retain them.
            failure = "公开链接采集未完成，请查看逐篇结果"
        finally:
            try:
                with self.db() as db:
                    db.execute("""UPDATE results SET status='skipped',reason=?,fetched_at=?
                               WHERE run_id=? AND status IN ('pending','reading')""",
                               (failure or "任务未完成",stamp(),run))
                    self.finish_run(db, run, failure)
            finally:
                lock.close()


    @staticmethod
    def finish_run(db, run, failure):
        row = db.execute("SELECT "+RUN_COLS+" FROM runs r WHERE r.id=?",(run,)).fetchone()
        if row["verified_count"]:
            partial = row["verified_count"] != row["discovered_count"] or row["search_status"] != "ok" or failure
            status = "partial" if partial else "completed"
            message = f"已核验 {row['verified_count']} 篇"
        elif row["discovered_count"]:
            status = "partial" if row["review_count"] and not failure else "failed"
            message = "未取得可确认归属的正文"
        elif row["search_status"] == "ok" and not failure:
            status, message = "completed","公开检索未发现可核验的微信原链"
        else:
            status, message = "failed","公开检索未完成，未取得可核验原链"
        db.execute("UPDATE runs SET status=?,message=?,finished_at=COALESCE(finished_at,?) WHERE id=?",
                   (status, failure or message,stamp(),run))

    # ── 低频免费公开巡检计划 ──────────────────────────────────────────────────
    def _default_schedule(self) -> dict:
        return {
            "enabled": False,
            "time": "09:30",
            "accounts": [],
            "last_run_at": "",
            "last_status": "idle",
            "last_message": "",
        }

    def read_schedule(self) -> dict:
        self.setup()
        state = self._default_schedule()
        if self.schedule_path.is_file():
            try:
                raw = json.loads(self.schedule_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    state["enabled"] = bool(raw.get("enabled", False))
                    t = str(raw.get("time") or "09:30")
                    state["time"] = t if TIME_RE.fullmatch(t) else "09:30"
                    accts = raw.get("accounts")
                    if isinstance(accts, list):
                        state["accounts"] = [
                            str(a).strip() for a in accts
                            if isinstance(a, str) and 1 <= len(a.strip()) <= 100 and not re.search(r"[\x00-\x1f\x7f]", a)
                        ][:10]
                    state["last_run_at"] = str(raw.get("last_run_at") or "")
                    state["last_status"] = str(raw.get("last_status") or "idle")
                    state["last_message"] = str(raw.get("last_message") or "")
            except (OSError, ValueError):
                pass
        suggestions: list[str] = []
        n2f = self.root / "name2fakeid.json"
        if n2f.is_file():
            try:
                mapping = json.loads(n2f.read_text(encoding="utf-8"))
                if isinstance(mapping, dict):
                    suggestions.extend(str(k).strip() for k in mapping.keys() if str(k).strip())
            except (OSError, ValueError):
                pass
        with self.db() as db:
            for (acct,) in db.execute("SELECT DISTINCT account FROM runs ORDER BY rowid DESC LIMIT 20"):
                if acct and acct not in suggestions:
                    suggestions.append(acct)
        state["suggested_accounts"] = suggestions[:20]
        return state

    def _write_schedule(self, data: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        payload = {k: data[k] for k in ("enabled", "time", "accounts", "last_run_at", "last_status", "last_message")}
        fd, tmp_name = tempfile.mkstemp(prefix=".pub-sched-", dir=self.root)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_name, self.schedule_path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    def update_schedule(self, enabled: bool, time_str: str, accounts: list[str]) -> dict:
        if not TIME_RE.fullmatch(time_str):
            raise HTTPException(422, "时间格式须为 HH:MM（00:00–23:59）")
        cleaned = []
        for raw in accounts:
            name = raw.strip()
            if not name:
                continue
            if len(name) > 100 or re.search(r"[\x00-\x1f\x7f]", name):
                raise HTTPException(422, "公众号名称包含无效字符")
            if name not in cleaned:
                cleaned.append(name)
        if len(cleaned) > 10:
            raise HTTPException(422, "每日公开巡检最多配置 10 个公众号")
        if enabled and not cleaned:
            raise HTTPException(422, "开启自动巡检前请至少填写 1 个公众号名称")
        with self._schedule_lock:
            current = self.read_schedule()
            current.update(enabled=enabled, time=time_str, accounts=cleaned)
            self._write_schedule(current)
            self._sync_scheduler_locked(current)
        return self.read_schedule()

    def _sync_scheduler_locked(self, state: dict) -> None:
        if not state.get("enabled"):
            if self._scheduler is not None and self._scheduler.get_job("daily-public-collection"):
                self._scheduler.remove_job("daily-public-collection")
            return
        if self._scheduler is None:
            self._scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
            self._scheduler.start()
        hour_s, min_s = state["time"].split(":")
        self._scheduler.add_job(
            self._run_scheduled_batch,
            trigger="cron",
            hour=int(hour_s),
            minute=int(min_s),
            jitter=240,
            id="daily-public-collection",
            replace_existing=True,
        )

    def start_scheduler(self) -> None:
        with self._schedule_lock:
            state = self.read_schedule()
            if state.get("enabled"):
                self._sync_scheduler_locked(state)

    def stop_scheduler(self) -> None:
        with self._schedule_lock:
            if self._scheduler is not None:
                self._scheduler.shutdown(wait=False)
                self._scheduler = None

    def _run_scheduled_batch(self) -> None:
        state = self.read_schedule()
        if not state.get("enabled") or not state.get("accounts"):
            return
        self._scheduled_running = True
        now_local = datetime.now(CN_TZ).strftime("%Y-%m-%d %H:%M:%S")
        with self._schedule_lock:
            state["last_run_at"] = now_local
            state["last_status"] = "running"
            state["last_message"] = "正在按计划巡检公开文章链接（仅免费直抓）"
            self._write_schedule(state)
        verified_total = 0
        completed_accounts = 0
        skipped_accounts = 0
        try:
            for idx, acct in enumerate(state["accounts"]):
                if idx > 0:
                    time.sleep(random.uniform(25.0, 45.0))
                lock = self.claim()
                if not lock:
                    skipped_accounts += 1
                    continue
                run_id = uuid4().hex
                with self.db() as db:
                    db.execute("""INSERT INTO runs(id,account,mode,status,created_at,message,monid_budget_cents,parent_run)
                                  VALUES (?,?,'builtin','queued',?,'定时公开巡检',0,NULL)""",
                               (run_id, acct, stamp()))
                self.execute(run_id, acct, lock, 0, None)
                detail = self.get(run_id)
                verified_total += int(detail.get("direct_verified_count") or 0)
                completed_accounts += 1
            with self._schedule_lock:
                latest = self.read_schedule()
                latest["last_status"] = "partial" if skipped_accounts else "completed"
                latest["last_message"] = f"已巡检 {completed_accounts} 个公众号，免费直抓新增 {verified_total} 篇" + (
                    f"，{skipped_accounts} 个因忙碌跳过" if skipped_accounts else ""
                )
                self._write_schedule(latest)
        except Exception:
            with self._schedule_lock:
                latest = self.read_schedule()
                latest["last_status"] = "failed"
                latest["last_message"] = "定时公开巡检未完全结束，请查看任务记录"
                self._write_schedule(latest)
        finally:
            self._scheduled_running = False

    def has_active_work(self) -> bool:
        self.setup()
        if self._scheduled_running:
            return True
        sched = self.read_schedule()
        if sched.get("enabled"):
            return True
        with self.db() as db:
            return db.execute("SELECT 1 FROM runs WHERE status IN ('queued','running') LIMIT 1").fetchone() is not None


class NewRun(BaseModel):
    account: str
    monid_budget_cents: int = Field(default=0, strict=True, ge=0, le=MAX_MONID_CENTS)
    parent_run: str | None = Field(default=None, min_length=1, max_length=64)
    article_ids: list[str] | None = Field(default=None, min_length=1, max_length=LIMIT)


class SchedulePayload(BaseModel):
    enabled: bool
    time: str = Field(default="09:30", min_length=5, max_length=5)
    accounts: list[str] = Field(default_factory=list, max_length=10)


_collection = None
_init_lock = threading.Lock()


def store():
    global _collection
    with _init_lock:
        if _collection is None:
            _collection = Collection(Path(__file__).parent / "data", os.environ.get("WXCOLLECT_ACCOUNT", "pika"))
    return _collection


@router.get("/status")
def capability():
    service = store()
    spend = service.spend_summary()
    configured = monid_configured()
    return {
        "configured": True,
        "reason": "",
        "max_articles": LIMIT,
        "can_configure": False,
        "mode": "builtin",
        "requires_key": False,
        "monid_configured": configured,
        "max_monid_budget_cents": MAX_MONID_CENTS,
        "effective_max_monid_budget_cents": spend["effective_max_budget_cents"] if configured else 0,
        "daily_monid_limit_cents": spend["daily_limit_cents"],
        "daily_monid_used_cents": spend["daily_used_cents"],
        "monthly_monid_limit_cents": spend["monthly_limit_cents"],
        "monthly_monid_used_cents": spend["monthly_used_cents"],
        **({"sponsored_quota": spend["sponsored_quota"]} if spend["sponsored_quota"] is not None else {}),
    }


@router.get("/schedule")
def get_public_schedule():
    return store().read_schedule()


@router.post("/schedule")
def save_public_schedule(payload: SchedulePayload):
    return store().update_schedule(payload.enabled, payload.time, payload.accounts)


@router.get("/articles")
def archived_articles(account: str = "", q: str = "", limit: int = Query(100, ge=1, le=300)):
    service = store()
    service.restore()
    return service.list_articles(account=account, query=q, limit=limit)


@router.get("/articles/{article_id}")
def archived_article_body(article_id: str, account: str = ""):
    service = store()
    service.restore()
    return service.archived_body(article_id, account=account)


@router.put("/settings")
def settings():
    raise HTTPException(410, "公开链接采集已使用内置服务，无需配置密钥。")


@router.post("/runs", status_code=202)
def start_run(payload: NewRun):
    account = payload.account.strip()
    if not 1 <= len(account) <= 100 or re.search(r"[\x00-\x1f\x7f]", account):
        raise HTTPException(422, "请输入有效的公众号名称")
    return store().start(account, payload.monid_budget_cents, payload.parent_run, payload.article_ids)


@router.get("/runs")
def runs(limit: int = Query(20, ge=1, le=100)):
    service = store()
    service.restore()
    return service.get(limit=limit)


@router.get("/runs/{run}")
def run_detail(run: str):
    service = store()
    service.restore()
    return service.get(run)


@router.post("/runs/{run}/reconcile")
def reconcile_run(run: str):
    return store().reconcile(run)


@router.get("/runs/{run}/articles/{article_id}")
def body(run: str, article_id: str):
    service = store()
    service.restore()
    return service.body(run,article_id)
