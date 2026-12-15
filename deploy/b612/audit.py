"""Worker-local record of subscription changes and actual crawl outcomes."""
import json
import os
import re
import sqlite3
import stat
import tempfile
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, unquote_plus, urlencode, urlsplit
from uuid import uuid4


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


QUOTA_SNAPSHOT = "sponsored-quota.json"
QUOTA_FIELDS = ("limit_micro_usd", "used_micro_usd", "pending_micro_usd", "remaining_micro_usd")


def publish_sponsored_quota(owner, quota):
    """An accounting summary for the read-only dashboard. Never used for admission."""
    path = Path(os.environ["WXCOLLECT_AUDIT_DB"]).with_name(QUOTA_SNAPSHOT)
    if path.parent.name != owner:
        raise ValueError("quota owner mismatch")
    payload = {"owner": owner, "quota": {field: quota[field] for field in QUOTA_FIELDS}}
    fd, tmp = tempfile.mkstemp(prefix=".quota-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o640)  # audit directory inherits wxidentity group
            json.dump(payload, stream)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def read_sponsored_quota(audits, owner):
    """Do not follow member-written links or consume arbitrary files in the identity service."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", owner):
        return None
    try:
        fd = os.open(audits / owner / QUOTA_SNAPSHOT, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return None
            payload = json.loads(stream.read(2049))
        if not isinstance(payload, dict) or payload.get("owner") != owner:
            return None
        quota = payload.get("quota")
        if not isinstance(quota, dict) or any(type(quota.get(f)) is not int or not 0 <= quota[f] <= 2**63 - 1 for f in QUOTA_FIELDS):
            return None
        limit, used, pending, remaining = (quota[f] for f in QUOTA_FIELDS)
        if remaining != max(0, limit - used - pending):
            return None
        return {field: quota[field] for field in QUOTA_FIELDS}
    except (OSError, ValueError, RecursionError):
        return None


def has_body(value):
    return isinstance(value, list) and any(isinstance(p, str) and p.strip() for p in value)


def public_article_url(value):
    # Keep only WeChat's public short link or stable article identifiers.
    try:
        url = urlsplit(str(value or ""))
    except ValueError:
        return ""
    if url.netloc.lower() != "mp.weixin.qq.com" or url.scheme not in {"https", "http"}:
        return ""
    if re.fullmatch(r"/s/[A-Za-z0-9_-]+", url.path):
        return "https://mp.weixin.qq.com" + url.path
    if url.path != "/s":
        return ""
    ids = dict(parse_qsl(url.query))
    keys = ("__biz", "mid", "idx", "sn")
    valid = {k: ids[k] for k in keys if k in ids and re.fullmatch(r"[A-Za-z0-9_+=/-]{1,160}", ids[k])}
    if "__biz" not in valid or "mid" not in valid:
        return ""
    return "https://mp.weixin.qq.com/s?" + urlencode(valid)


SENSITIVE = re.compile(
    r"(?:^|[^a-z0-9_])(?:access_token|refresh_token|token|cookie|set-cookie|authorization|"
    r"pass_ticket|appmsg_token|wx_header|sessionid|session_id|slave_sid|key|ticket|password|wx_session|"
    r"api[_-]?key|secret)[\s'\"]*[:=]",
    re.IGNORECASE,
)
SECRET_FIELD = re.compile(
    r"cookie|password|authorization|secret|token|pass_ticket|sessionid|session_id|slave_sid|api[_-]?key",
    re.IGNORECASE,
)


def safe_log(value):
    """Filter labelled credentials and signed request URLs in old and new operation logs."""
    if isinstance(value, dict):
        return {k: safe_log(v) for k, v in value.items() if not SECRET_FIELD.search(str(k))}
    if isinstance(value, list):
        return [safe_log(v) for v in value]
    if isinstance(value, str) and SENSITIVE.search(unquote_plus(value)):
        return "原始信息含请求凭据，已省略"
    return value


def brief_articles(rows):
    return [{"id": str(row.get("id") or ""), "title": str(row.get("title") or ""),
             "link": public_article_url(row.get("link"))} for row in rows]


class Audit:
    def __init__(self, root, username):
        self.root = Path(root)
        self.path = Path(os.environ.get("WXCOLLECT_AUDIT_DB") or (self.root / "monitor.sqlite3"))
        self.username = username
        if not username:
            raise ValueError("WXCOLLECT_ACCOUNT must be configured for this worker")

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def load_json(self, name):
        path = self.root / name
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))

    def initialize(self):
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS owner (username TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS migrations (name TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS crawl_tasks (
                    task_id TEXT PRIMARY KEY, started_at TEXT NOT NULL, cooldown_until TEXT
                );
                CREATE TABLE IF NOT EXISTS mirror (pending INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS subscriptions (
                    account TEXT PRIMARY KEY, fakeid TEXT NOT NULL, added_at TEXT
                );
                CREATE TABLE IF NOT EXISTS activity (
                    id INTEGER PRIMARY KEY, type TEXT NOT NULL, account TEXT, fakeid TEXT,
                    credential TEXT, task_id TEXT, trigger TEXT NOT NULL, status TEXT NOT NULL,
                    started_at TEXT NOT NULL, finished_at TEXT, reason TEXT,
                    articles TEXT NOT NULL DEFAULT '[]', planned TEXT NOT NULL DEFAULT '[]',
                    UNIQUE(task_id,account)
                );
                CREATE INDEX IF NOT EXISTS activity_time ON activity(started_at DESC,id DESC);
            """)
            db.execute("BEGIN IMMEDIATE")
            owner = db.execute("SELECT username FROM owner").fetchone()
            if owner is None:
                db.execute("INSERT INTO owner VALUES (?)", (self.username,))
                db.execute("INSERT INTO mirror VALUES (0)")
            elif owner[0] != self.username:
                raise RuntimeError("monitor database belongs to a different worker")
            pending = db.execute("SELECT pending FROM mirror").fetchone()[0]
            if not pending:
                existing = dict(db.execute("SELECT account,fakeid FROM subscriptions"))
                actual = self.load_json("name2fakeid.json")
                for name in existing.keys() - actual.keys():
                    db.execute("DELETE FROM subscriptions WHERE account=?", (name,))
                for name, fakeid in actual.items():
                    if name not in existing or existing[name] != fakeid:
                        db.execute("INSERT OR REPLACE INTO subscriptions VALUES (?,?,NULL)", (name, fakeid))
            self._import_crawl_tasks(db)
            interrupted = db.execute("SELECT * FROM activity WHERE status IN ('pending','running')").fetchall()
            if interrupted:
                saved = self.load_json("message_info.json")
                bodies = self.load_json("message_detail_text.json")
                for row in interrupted:
                    ids = {a["id"] for a in saved.get(row["account"], {}).get("blogs", [])}
                    articles = [dict(a, content_ok=has_body(bodies.get(a["id"])))
                                for a in json.loads(row["planned"]) if a["id"] in ids]
                    db.execute("""UPDATE activity SET status='interrupted',finished_at=?,reason=?,
                               articles=?,planned='[]' WHERE id=?""",
                               (now(), "采集进程已重启，任务中断", json.dumps(articles), row["id"]))
        if os.environ.get("WXCOLLECT_AUDIT_DB"):
            self.path.chmod(0o640)
        if pending:
            self.project_subscriptions()

    def project_subscriptions(self):
        # SQLite is authoritative after the one-time import. Repair the JSON mirror on restart.
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            data = dict(db.execute("SELECT account,fakeid FROM subscriptions ORDER BY rowid"))
            path = self.root / "name2fakeid.json"
            tmp = self.root / ".name2fakeid.monitor.tmp"
            with tmp.open("w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            db.execute("UPDATE mirror SET pending=0")

    def change(self, name, fakeid, *, remove=False):
        stamp = now()
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT fakeid FROM subscriptions WHERE account=?", (name,)).fetchone()
            if remove:
                if old is None:
                    return False
                fakeid = old[0]
                db.execute("DELETE FROM subscriptions WHERE account=?", (name,))
                kind, status = "unsubscribe", "removed"
            else:
                if old is not None:
                    return False
                db.execute("INSERT INTO subscriptions VALUES (?,?,?)", (name, fakeid, stamp))
                kind, status = "subscribe", "added"
            db.execute("UPDATE mirror SET pending=1")
            db.execute("""INSERT INTO activity(type,account,fakeid,trigger,status,started_at,finished_at)
                          VALUES (?,?,?,'manual',?,?,?)""", (kind, name, fakeid, status, stamp, stamp))
        self.project_subscriptions()
        return True

    def enqueue(self, trigger, credential, targets, skip=None):
        task = uuid4().hex
        stamp = now()
        reason = skip or (None if targets else "当前没有监听公众号")
        status = "skipped" if reason else "pending"
        with self.connection() as db:
            if skip is None:
                db.execute("INSERT INTO crawl_tasks(task_id,started_at) VALUES (?,?)", (task, stamp))
            for name, fakeid in (targets.items() or [(None, None)]):
                db.execute("""INSERT INTO activity(type,account,fakeid,credential,task_id,trigger,status,
                              started_at,finished_at,reason) VALUES ('crawl',?,?,?,?,?,?,?,?,?)""",
                           (name, fakeid, credential, task, trigger, status, stamp,
                            stamp if reason else None, reason))
        return task

    def start_target(self, task, name):
        with self.connection() as db:
            db.execute("""UPDATE activity SET status='running',started_at=?
                          WHERE task_id=? AND account=? AND status='pending'""", (now(), task, name))

    def stage(self, task, name, articles):
        with self.connection() as db:
            db.execute("UPDATE activity SET planned=? WHERE task_id=? AND account=?",
                       (json.dumps(brief_articles(articles), ensure_ascii=False), task, name))

    def finish(self, task, name, status, reason=None, articles=()):
        # A NULL target finishes all remaining rows, preserving completed targets.
        with self.connection() as db:
            db.execute("""UPDATE activity SET status=?,finished_at=?,reason=?,articles=?,planned='[]'
                          WHERE task_id=? AND (? IS NULL OR account=?) AND status IN ('running','pending')""",
                       (status, now(), reason, json.dumps(articles, ensure_ascii=False), task, name, name))

    def _import_crawl_tasks(self, db):
        # Older audit rows include rejected HTTP/scheduler attempts as well as admitted tasks.
        if db.execute("SELECT 1 FROM migrations WHERE name='crawl_tasks_v1'").fetchone():
            return
        db.execute("""
            INSERT OR IGNORE INTO crawl_tasks(task_id,started_at)
            SELECT task_id,min(started_at) FROM activity WHERE type='crawl' AND task_id IS NOT NULL
            GROUP BY task_id HAVING sum(CASE WHEN status='skipped' AND
                (reason='上一次采集仍在进行' OR reason LIKE '微信频率限制冷却中，约%')
                THEN 0 ELSE 1 END)>0 ORDER BY min(id)
        """)
        # Old cooldown policy was global. Recover it only from a corroborating target log entry.
        logs = self.root / "operation_logs.jsonl"
        if logs.is_file():
            with logs.open(encoding="utf-8") as stream:
                for line in stream:
                    try:
                        entry = json.loads(line)
                        details = entry.get("details") or {}
                        if entry.get("type") != "crawl_error" or not details.get("cooldown_until") or not details.get("account"):
                            continue
                        when = datetime.fromisoformat(entry["timestamp"]).astimezone()
                        deadline = datetime.fromisoformat(details["cooldown_until"]).astimezone().isoformat()
                    except (AttributeError, KeyError, TypeError, ValueError):
                        continue
                    matches = db.execute("""
                        SELECT task_id FROM activity WHERE type='crawl' AND status='error' AND account=?
                        AND reason='微信请求频率受限' AND CAST(strftime('%s', finished_at) AS INTEGER)=?
                    """, (details["account"], int(when.timestamp()))).fetchall()
                    if len(matches) == 1:
                        db.execute("UPDATE crawl_tasks SET cooldown_until=? WHERE task_id=?", (deadline, matches[0][0]))
        db.execute("INSERT INTO migrations VALUES ('crawl_tasks_v1')")

    def set_cooldown(self, task, until):
        with self.connection() as db:
            db.execute("UPDATE crawl_tasks SET cooldown_until=? WHERE task_id=?", (until, task))

    def task_status(self, task=None, policy_until=None):
        with self.connection() as db:
            db.execute("BEGIN")
            if task is None:
                meta = db.execute("SELECT * FROM crawl_tasks ORDER BY rowid DESC LIMIT 1").fetchone()
            else:
                meta = db.execute("SELECT * FROM crawl_tasks WHERE task_id=?", (task,)).fetchone()
            if meta is None:
                return None
            rows = db.execute("""SELECT account,status,reason,finished_at,json_array_length(articles) AS n
                                 FROM activity WHERE task_id=? ORDER BY id""", (meta["task_id"],)).fetchall()
        statuses = Counter(r["status"] for r in rows if r["account"] is not None)
        pending = statuses["pending"]
        running = statuses["running"]
        total = sum(statuses.values())
        errors = []
        preflight_limited = False
        rate_limited = bool(meta["cooldown_until"])
        for row in rows:
            reason = row["reason"] or ""
            if reason == "微信预检请求频率受限":
                preflight_limited = True
            if "频率受限" in reason:
                rate_limited = True
            if row["status"] in ("error", "auth_failed", "interrupted", "partial") and reason:
                errors.append(safe_log(f'{row["account"]}：{reason}' if row["account"] else reason))
        if preflight_limited:
            errors.append("微信预检请求频率受限，本轮未请求目标公众号")
        deadline = meta["cooldown_until"]
        if not policy_until or not deadline or datetime.fromisoformat(policy_until).astimezone() != datetime.fromisoformat(deadline):
            deadline = None
        active = bool(pending or running)
        finished = max((r["finished_at"] for r in rows if r["finished_at"]), default=None)
        def local_time(value):
            return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M:%S") if value else ""
        return {
            "running": active, "total": total, "done": total - pending - running,
            "current": next((r["account"] for r in rows if r["status"] == "running"), ""),
            "started_at": local_time(meta["started_at"]), "finished_at": local_time(finished) if not active else "",
            "errors": errors, "new_articles": sum(r["n"] for r in rows), "auth_error": bool(statuses["auth_failed"]),
            "result": {"task_id": meta["task_id"], "target_count": total,
                       "failed_count": statuses["error"] + statuses["auth_failed"],
                       "skipped_count": statuses["skipped"], "completed_count": statuses["success"] + statuses["no_new"],
                       "interrupted_count": statuses["interrupted"], "pending_count": pending, "running_count": running,
                       "partial_count": statuses["partial"], "rate_limited": rate_limited, "cooldown_until": deadline},
        }

    def page(self, table, offset=0, limit=50):
        return query_page(self.path, table, offset, limit, expected_user=self.username)


def query_page(db_path, table, offset=0, limit=50, *, expected_user=None):
    """Read an existing worker audit database. Never create a file or start a worker."""
    if offset < 0 or not 1 <= limit <= 200:
        raise ValueError("invalid page")
    if table == "activity":
        select = """SELECT id,type,account,fakeid,credential,task_id,trigger,status,started_at,
                    finished_at,reason,articles FROM activity ORDER BY started_at DESC,id DESC"""
    elif table == "subscriptions":
        select = "SELECT account,fakeid,added_at FROM subscriptions ORDER BY account"
    else:
        raise ValueError("invalid table")
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    from contextlib import closing
    with closing(sqlite3.connect(uri, uri=True, timeout=15)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        owner = db.execute("SELECT username FROM owner").fetchone()[0]
        if expected_user is not None and owner != expected_user:
            raise ValueError("monitor database belongs to a different worker")
        total = db.execute("SELECT count(*) FROM " + table).fetchone()[0]
        items = []
        for row in db.execute(select + " LIMIT ? OFFSET ?", (limit, offset)):
            item = dict(row, user=owner)
            if table == "activity":
                item["articles"] = [dict(article, link=public_article_url(article.get("link")))
                                    for article in json.loads(item["articles"])]
            items.append(item)
    return {"items": items, "total": total, "offset": offset, "limit": limit}
