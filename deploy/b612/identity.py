"""B612 account and session service. Bind only on loopback behind nginx."""
import argparse
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import sqlite3
import stat
import sys
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr

DB = Path(os.environ.get("WX_IDENTITY_DB", "/var/lib/wxcollect-identity/identity.sqlite3"))
ORIGIN = os.environ.get("WX_PUBLIC_ORIGIN", "https://wxcollect.ocworld.online").rstrip("/")
ALLOWED_ORIGINS = {ORIGIN}
if os.environ.get("WX_ALLOW_LOCAL_TUNNEL") == "1":
    ALLOWED_ORIGINS.update({"http://127.0.0.1:43139", "http://localhost:43139"})
PROVISION_SIGNAL = os.environ.get("WX_PROVISION_SIGNAL")
WORKER_SOCKET_DIR = os.environ.get("WX_WORKER_SOCKET_DIR")
COOKIE = "__Host-wxcollect_session"
SESSION_TTL = 7 * 86400
LOGIN_WINDOW = 900
LOGIN_IP_LIMIT = 40
LOGIN_ACCOUNT_LIMIT = 12
REGISTER_WINDOW = 3600
REGISTER_IP_LIMIT = 3
REGISTER_GLOBAL_LIMIT = 15
DEFAULT_MAX_MEMBERS = int(os.environ.get("WX_MAX_MEMBERS", "60"))
NAME_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,31}$"
REGISTER_NAME_PATTERN = r"^[a-z0-9][a-z0-9_-]{2,31}$"
RESERVED_NAMES = {"pika", "admin", "root", "system", "all", "wxcollect", "wxidentity"}
MCP_TOKEN_PATTERN = re.compile(r"^wxc_[A-Za-z0-9_-]{43}$")
MAX_MCP_TOKENS_PER_USER = 5
MAX_LIMIT_CENTS = 900_719_925_474  # micro-USD values must remain JS safe integers


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Login(Payload):
    username: str = Field(pattern=NAME_PATTERN)
    password: SecretStr = Field(min_length=1, max_length=256)


class NewUser(Login):
    password: SecretStr = Field(min_length=8, max_length=256)


class EditUser(Payload):
    enabled: bool | None = None
    password: SecretStr | None = Field(default=None, min_length=8, max_length=256)


class ChangePassword(Payload):
    current_password: SecretStr = Field(min_length=1, max_length=256)
    new_password: SecretStr = Field(min_length=8, max_length=256)


class RegisterUser(Payload):
    username: str = Field(pattern=REGISTER_NAME_PATTERN)
    password: SecretStr = Field(min_length=8, max_length=256)
    invite_code: SecretStr | None = Field(default=None, max_length=64)


class RegistrationSettings(Payload):
    registration_open: bool | None = None
    invite_code: SecretStr | None = Field(default=None, max_length=64)
    max_members: int | None = Field(default=None, ge=1, le=500)


class AllowanceEdit(Payload):
    limit_cents: int = Field(ge=0, le=MAX_LIMIT_CENTS)
    previous_limit_cents: int = Field(ge=0, le=MAX_LIMIT_CENTS)


class NewMcpToken(Payload):
    name: str = Field(default="WorkBuddy", min_length=1, max_length=40)


@contextmanager
def database(write=False):
    conn = sqlite3.connect(DB, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        if write:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        if write:
            conn.commit()
    finally:
        conn.close()  # Also rolls back an incomplete write.


def initialize():
    DB.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(DB, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    with database() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                username TEXT PRIMARY KEY, role TEXT NOT NULL CHECK(role IN ('admin','member')),
                enabled INTEGER NOT NULL CHECK(enabled IN (0,1)), pw TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                digest TEXT PRIMARY KEY, username TEXT NOT NULL REFERENCES users(username),
                expires INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS session_user ON sessions(username);
            CREATE INDEX IF NOT EXISTS session_expiry ON sessions(expires);
            CREATE TABLE IF NOT EXISTS limits (
                key TEXT PRIMARY KEY, started INTEGER NOT NULL, attempts INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS limit_start ON limits(started);
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY, value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS mcp_tokens (
                id TEXT PRIMARY KEY,
                username TEXT NOT NULL REFERENCES users(username),
                name TEXT NOT NULL,
                prefix TEXT NOT NULL,
                digest TEXT NOT NULL UNIQUE,
                created_at INTEGER NOT NULL,
                last_used_at INTEGER
            );
            CREATE INDEX IF NOT EXISTS mcp_token_user ON mcp_tokens(username);
            CREATE TABLE IF NOT EXISTS member_allowances (
                username TEXT PRIMARY KEY REFERENCES users(username),
                limit_cents INTEGER NOT NULL CHECK(limit_cents >= 0)
            );
            CREATE TABLE IF NOT EXISTS allowance_changes (
                id INTEGER PRIMARY KEY, username TEXT NOT NULL REFERENCES users(username),
                actor TEXT NOT NULL, previous_cents INTEGER NOT NULL, limit_cents INTEGER NOT NULL,
                changed_at INTEGER NOT NULL
            );
        """)
        with database(write=True) as wconn:
            for k, v in (
                ("registration_open", "1"),
                ("invite_code", ""),
                ("max_members", str(max(1, DEFAULT_MAX_MEMBERS))),
            ):
                wconn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v))


def hash_password(password, salt=None):
    salt = secrets.token_bytes(16) if salt is None else salt
    key = hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=1, maxmem=67108864)
    return f"s1.{salt.hex()}.{key.hex()}"


# Match the cost of looking up a real account without creating an account or session.
DUMMY_HASH = "s1." + "00" * 16 + "." + "00" * 64


def matches(password, encoded):
    salt = bytes.fromhex(encoded.split(".")[1])
    return hmac.compare_digest(hash_password(password, salt), encoded)


@asynccontextmanager
async def lifespan(app):
    initialize()
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def guard_origin(request: Request, call_next):
    if request.method not in {"GET", "HEAD", "OPTIONS"} and request.headers.get("origin") not in ALLOWED_ORIGINS:
        return JSONResponse({"detail": "请从采集站点操作。"}, 403)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    # FastAPI's default validation response may echo the invalid password.
    return JSONResponse({"detail": "请检查输入。用户名限小写字母、数字、下划线和短横线（注册需 3–32 位，首位为字母或数字）；密码需 8–256 位。"}, 422)


def get_setting(conn, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def charge_window_limit(conn, key: str, limit: int, window: int, message: str) -> int:
    now = int(time.time())
    conn.execute("DELETE FROM limits WHERE key=? AND started<=?", (key, now - window))
    row = conn.execute("SELECT attempts, started FROM limits WHERE key=?", (key,)).fetchone()
    if row and row["attempts"] >= limit:
        remaining = max(1, row["started"] + window - now)
        raise HTTPException(429, message, headers={"Retry-After": str(remaining)})
    conn.execute("""
        INSERT INTO limits(key, started, attempts) VALUES (?, ?, 1)
        ON CONFLICT(key) DO UPDATE SET attempts=attempts+1
    """, (key, now))
    return row["started"] if row else now


def public_user(row):
    return {"username": row["username"], "role": row["role"], "enabled": bool(row["enabled"])}


def list_accounts(conn):
    return [public_user(row) for row in conn.execute("SELECT username, role, enabled FROM users ORDER BY username")]


def notify_provisioner():
    if PROVISION_SIGNAL:
        try:
            Path(PROVISION_SIGNAL).touch()
        except OSError:
            # The periodic reconciliation also reads committed account state.
            logging.getLogger(__name__).error("Unable to notify the worker provisioner")


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def session_digest(request):
    token = request.cookies.get(COOKIE, "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise HTTPException(401, "请先登录。")
    return digest(token)


def current_user(conn, request, *, admin=False):
    row = conn.execute("""
        SELECT u.* FROM sessions s JOIN users u ON u.username=s.username
        WHERE s.digest=? AND s.expires>? AND u.enabled=1
    """, (session_digest(request), int(time.time()))).fetchone()
    if row is None:
        raise HTTPException(401, "请重新登录。")
    if admin and row["role"] != "admin":
        raise HTTPException(403, "仅管理员可执行此操作。")
    return row


def client_ip(request):
    peer = request.client.host if request.client else ""
    if peer in {"127.0.0.1", "::1"}:
        candidate = request.headers.get("x-real-ip", peer)
        try:
            return str(ipaddress.ip_address(candidate))
        except ValueError:
            pass
    return peer


def reserve_login(conn, username, ip):
    now = int(time.time())
    conn.execute("DELETE FROM limits WHERE started<=?", (now - LOGIN_WINDOW,))
    reservations = []
    for key, limit in (("ip/" + ip, LOGIN_IP_LIMIT), ("user/" + username, LOGIN_ACCOUNT_LIMIT)):
        row = conn.execute("SELECT attempts, started FROM limits WHERE key=?", (key,)).fetchone()
        if row and row["attempts"] >= limit:
            remaining = max(1, row["started"] + LOGIN_WINDOW - now)
            raise HTTPException(429, "尝试过多，请稍后再试。", headers={"Retry-After": str(remaining)})
        conn.execute("""
            INSERT INTO limits(key, started, attempts) VALUES (?, ?, 1)
            ON CONFLICT(key) DO UPDATE SET attempts=attempts+1
        """, (key, now))
        reservations.append((key, row["started"] if row else now))
    return reservations


def wait_for_worker(username):
    path = Path(WORKER_SOCKET_DIR) / (username + ".sock")
    deadline = time.monotonic() + 8
    while True:
        try:
            if stat.S_ISSOCK(path.lstat().st_mode):
                return True
        except FileNotFoundError:
            pass
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.15, remaining))


@app.post("/api/site/login")
def login(data: Login, request: Request, response: Response):
    # Charge the attempt before computing the hash, including failed logins.
    with database(write=True) as conn:
        reservations = reserve_login(conn, data.username, client_ip(request))
        original = conn.execute("SELECT role, enabled, pw FROM users WHERE username=?", (data.username,)).fetchone()
    encoded = original["pw"] if original else DUMMY_HASH
    if not matches(data.password.get_secret_value(), encoded) or original is None or not original["enabled"]:
        raise HTTPException(401, "账号或密码有误。")
    ready = not WORKER_SOCKET_DIR or original["role"] == "admin" or wait_for_worker(data.username)
    now = int(time.time())
    with database(write=True) as conn:
        # Recheck after hashing and optional provisioning delay.
        row = conn.execute("SELECT * FROM users WHERE username=? AND pw=? AND enabled=1",
                           (data.username, encoded)).fetchone()
        if row is None:
            raise HTTPException(401, "账号或密码有误。")
        # Undo only this successful credential check's reservations, including the IP.
        # A newer window or concurrent failed attempts for the same keys must survive.
        conn.executemany("UPDATE limits SET attempts=attempts-1 WHERE key=? AND started=? AND attempts>0",
                         reservations)
        if ready:
            conn.execute("DELETE FROM sessions WHERE expires<=?", (now,))
            token = secrets.token_urlsafe(32)
            # A login in the same browser replaces its old session.
            previous = request.cookies.get(COOKIE, "")
            if re.fullmatch(r"[A-Za-z0-9_-]{43}", previous):
                conn.execute("DELETE FROM sessions WHERE digest=?", (digest(previous),))
            conn.execute("INSERT INTO sessions VALUES(?,?,?)", (digest(token), data.username, now + SESSION_TTL))
    if not ready:
        raise HTTPException(503, "账号工作区正在准备，请稍后重试。", headers={"Retry-After": "5"})
    response.set_cookie(COOKIE, token, max_age=SESSION_TTL, path="/", secure=True, httponly=True, samesite="lax")
    return public_user(row)


def clear_cookie(response):
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="lax")


@app.post("/api/site/logout", status_code=204)
def logout(request: Request):
    with database(write=True) as conn:
        conn.execute("DELETE FROM sessions WHERE digest=?", (session_digest(request),))
    response = Response(status_code=204)
    clear_cookie(response)
    return response


@app.get("/api/site/me")
def me(request: Request):
    with database() as conn:
        return public_user(current_user(conn, request))


@app.get("/api/site/auth-config")
def auth_config():
    with database() as conn:
        open_flag = get_setting(conn, "registration_open", "1") == "1"
        invite = get_setting(conn, "invite_code", "")
        return {"registration_open": open_flag, "requires_invite_code": bool(invite)}


@app.post("/api/site/register", status_code=201)
def register(data: RegisterUser, request: Request, response: Response):
    ip = client_ip(request)
    with database(write=True) as conn:
        if get_setting(conn, "registration_open", "1") != "1":
            raise HTTPException(403, "当前暂未开放自助注册，请联系管理员开通。")
        charge_window_limit(conn, "reg-attempt/" + ip, LOGIN_ACCOUNT_LIMIT, LOGIN_WINDOW, "尝试过多，请稍后再试。")
        expected_invite = get_setting(conn, "invite_code", "")
        if expected_invite:
            provided = (data.invite_code.get_secret_value() if data.invite_code is not None else "").strip()
            if not provided or not hmac.compare_digest(provided.encode("utf-8"), expected_invite.encode("utf-8")):
                raise HTTPException(403, "邀请码无效，请核对后重试。")
        if data.username in RESERVED_NAMES or conn.execute("SELECT 1 FROM users WHERE username=?", (data.username,)).fetchone():
            raise HTTPException(409, "该用户名已被占用，请换一个。")
        max_members = int(get_setting(conn, "max_members", str(DEFAULT_MAX_MEMBERS)) or DEFAULT_MAX_MEMBERS)
        member_count = conn.execute("SELECT COUNT(*) FROM users WHERE role='member'").fetchone()[0]
        if member_count >= max_members:
            raise HTTPException(403, "当前体验账号名额已满，请联系管理员。")
        charge_window_limit(conn, "reg-ip/" + ip, REGISTER_IP_LIMIT, REGISTER_WINDOW, "同一网络注册过于频繁，请稍后再试。")
        charge_window_limit(conn, "reg-global", REGISTER_GLOBAL_LIMIT, REGISTER_WINDOW, "当前注册人数较多，请稍后再试。")
        encoded = hash_password(data.password.get_secret_value())
        conn.execute("INSERT INTO users VALUES(?, 'member', 1, ?)", (data.username, encoded))
    notify_provisioner()
    ready = not WORKER_SOCKET_DIR or wait_for_worker(data.username)
    authenticated = False
    if ready:
        now = int(time.time())
        with database(write=True) as conn:
            row = conn.execute("SELECT * FROM users WHERE username=? AND pw=? AND enabled=1",
                               (data.username, encoded)).fetchone()
            if row is not None:
                conn.execute("DELETE FROM sessions WHERE expires<=?", (now,))
                token = secrets.token_urlsafe(32)
                previous = request.cookies.get(COOKIE, "")
                if re.fullmatch(r"[A-Za-z0-9_-]{43}", previous):
                    conn.execute("DELETE FROM sessions WHERE digest=?", (digest(previous),))
                conn.execute("INSERT INTO sessions VALUES(?,?,?)", (digest(token), data.username, now + SESSION_TTL))
                response.set_cookie(COOKIE, token, max_age=SESSION_TTL, path="/", secure=True, httponly=True, samesite="lax")
                authenticated = True
    return {"username": data.username, "role": "member", "enabled": True, "authenticated": authenticated}


@app.get("/api/site/registration")
def get_registration_settings(request: Request):
    with database() as conn:
        current_user(conn, request, admin=True)
        member_count = conn.execute("SELECT COUNT(*) FROM users WHERE role='member'").fetchone()[0]
        return {
            "registration_open": get_setting(conn, "registration_open", "1") == "1",
            "requires_invite_code": bool(get_setting(conn, "invite_code", "")),
            "max_members": int(get_setting(conn, "max_members", str(DEFAULT_MAX_MEMBERS)) or DEFAULT_MAX_MEMBERS),
            "member_count": member_count,
        }


@app.patch("/api/site/registration")
def update_registration_settings(data: RegistrationSettings, request: Request):
    if data.registration_open is None and data.invite_code is None and data.max_members is None:
        raise HTTPException(422, "请选择要更改的注册设置。")
    with database(write=True) as conn:
        current_user(conn, request, admin=True)
        if data.registration_open is not None:
            conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES ('registration_open', ?)",
                         ("1" if data.registration_open else "0",))
        if data.invite_code is not None:
            code = data.invite_code.get_secret_value().strip()
            conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES ('invite_code', ?)", (code,))
        if data.max_members is not None:
            conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES ('max_members', ?)", (str(data.max_members),))
        member_count = conn.execute("SELECT COUNT(*) FROM users WHERE role='member'").fetchone()[0]
        return {
            "registration_open": get_setting(conn, "registration_open", "1") == "1",
            "requires_invite_code": bool(get_setting(conn, "invite_code", "")),
            "max_members": int(get_setting(conn, "max_members", str(DEFAULT_MAX_MEMBERS)) or DEFAULT_MAX_MEMBERS),
            "member_count": member_count,
        }


@app.get("/internal/authorize")
def authorize(request: Request):
    with database() as conn:
        row = current_user(conn, request)
        return Response(status_code=204, headers={"X-Wx-Account": row["username"], "X-Wx-Role": row["role"]})


def parse_bearer_mcp_token(request: Request) -> str:
    raw_auth = (request.headers.get("authorization") or "").strip()
    if not raw_auth:
        raise HTTPException(401, "缺少 Authorization: Bearer <MCP密钥> 请求头。")
    parts = raw_auth.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not MCP_TOKEN_PATTERN.fullmatch(parts[1].strip()):
        raise HTTPException(401, "MCP 密钥格式无效。")
    return parts[1].strip()


@app.get("/internal/authorize-mcp")
def authorize_mcp(request: Request):
    token = parse_bearer_mcp_token(request)
    token_digest = digest(token)
    ip = client_ip(request)
    now = int(time.time())
    with database() as conn:
        row = conn.execute("""
            SELECT t.id, t.last_used_at, u.username, u.role
            FROM mcp_tokens t JOIN users u ON u.username=t.username
            WHERE t.digest=? AND u.enabled=1
        """, (token_digest,)).fetchone()
    if row is None:
        with database(write=True) as wconn:
            charge_window_limit(wconn, "mcp-fail/" + ip, 60, LOGIN_WINDOW, "无效密钥尝试过多，请稍后再试。")
        raise HTTPException(401, "MCP 密钥无效或所属账号已停用。")
    if WORKER_SOCKET_DIR and row["role"] != "admin" and not wait_for_worker(row["username"]):
        raise HTTPException(503, "账号采集工作区正在唤醒，请稍后重试。", headers={"Retry-After": "3"})
    if row["last_used_at"] is None or now - int(row["last_used_at"]) >= 60:
        try:
            with database(write=True) as wconn:
                wconn.execute("UPDATE mcp_tokens SET last_used_at=? WHERE id=?", (now, row["id"]))
        except sqlite3.Error:
            pass
    return Response(status_code=204, headers={"X-Wx-Account": row["username"], "X-Wx-Role": row["role"]})


@app.get("/api/site/mcp-tokens")
def list_mcp_tokens(request: Request):
    with database() as conn:
        actor = current_user(conn, request)
        rows = conn.execute("""
            SELECT id, name, prefix, created_at, last_used_at
            FROM mcp_tokens WHERE username=? ORDER BY created_at DESC, id DESC
        """, (actor["username"],)).fetchall()
        return {
            "endpoint": ORIGIN + "/mcp",
            "username": actor["username"],
            "max_tokens": MAX_MCP_TOKENS_PER_USER,
            "tokens": [dict(r) for r in rows],
        }


@app.post("/api/site/mcp-tokens", status_code=201)
def create_mcp_token(data: NewMcpToken, request: Request):
    clean_name = re.sub(r"[\x00-\x1f\x7f]+", "", data.name).strip()
    if not clean_name:
        raise HTTPException(422, "请填写密钥备注名称。")
    raw_token = "wxc_" + secrets.token_urlsafe(32)
    token_id = secrets.token_hex(8)
    prefix = raw_token[:10] + "…" + raw_token[-4:]
    now = int(time.time())
    with database(write=True) as conn:
        actor = current_user(conn, request)
        existing = conn.execute("SELECT COUNT(*) FROM mcp_tokens WHERE username=?", (actor["username"],)).fetchone()[0]
        if existing >= MAX_MCP_TOKENS_PER_USER:
            raise HTTPException(409, f"最多同时保留 {MAX_MCP_TOKENS_PER_USER} 个 MCP 密钥，请先撤销旧密钥。")
        conn.execute(
            "INSERT INTO mcp_tokens(id, username, name, prefix, digest, created_at, last_used_at) VALUES (?,?,?,?,?,?,NULL)",
            (token_id, actor["username"], clean_name, prefix, digest(raw_token), now),
        )
    return {
        "id": token_id,
        "name": clean_name,
        "prefix": prefix,
        "created_at": now,
        "last_used_at": None,
        "token": raw_token,
        "endpoint": ORIGIN + "/mcp",
    }


@app.delete("/api/site/mcp-tokens/{token_id}", status_code=204)
def delete_mcp_token(token_id: str, request: Request):
    if not re.fullmatch(r"[0-9a-f]{16}", token_id):
        raise HTTPException(404, "MCP 密钥不存在。")
    with database(write=True) as conn:
        actor = current_user(conn, request)
        removed = conn.execute("DELETE FROM mcp_tokens WHERE id=? AND username=?", (token_id, actor["username"])).rowcount
        if not removed:
            raise HTTPException(404, "MCP 密钥不存在。")
    return Response(status_code=204)


def member_limit_cents(conn, username, *, active_only=False):
    row = conn.execute("""
        SELECT u.enabled, COALESCE(a.limit_cents, 0) AS cents
        FROM users u LEFT JOIN member_allowances a USING(username)
        WHERE u.role='member' AND u.username=?
    """, (username,)).fetchone()
    if row is None:
        raise HTTPException(404, "成员账号不存在。")
    return row["cents"] if not active_only or row["enabled"] else 0


def set_member_limit(conn, username, actor, edit):
    """Caller holds BEGIN IMMEDIATE. This edits the ceiling only, never the usage ledger."""
    before = member_limit_cents(conn, username)
    if before != edit.previous_limit_cents:
        raise HTTPException(409, "额度已变动，请刷新后再修改。")
    if before == edit.limit_cents:
        return
    conn.execute("""
        INSERT INTO member_allowances(username,limit_cents) VALUES(?,?)
        ON CONFLICT(username) DO UPDATE SET limit_cents=excluded.limit_cents
    """, (username, edit.limit_cents))
    conn.execute("""
        INSERT INTO allowance_changes(username,actor,previous_cents,limit_cents,changed_at)
        VALUES(?,?,?,?,?)
    """, (username, actor, before, edit.limit_cents, int(time.time())))


@app.get("/internal/member-limit/{username}")
def worker_limit(username: str, request: Request):
    # Bound exclusively to loopback, outside the public /api/site/ prefix.
    if not request.client or request.client.host != "127.0.0.1":
        raise HTTPException(403)
    with database() as conn:
        return {"limit_cents": member_limit_cents(conn, username, active_only=True)}


@app.patch("/api/site/member-quotas/{username}")
def edit_member_quota(username: str, data: AllowanceEdit, request: Request):
    with database(write=True) as conn:
        actor = current_user(conn, request, admin=True)
        set_member_limit(conn, username, actor["username"], data)
    return {"ok": True}


@app.get("/api/site/users")
def users(request: Request):
    with database() as conn:
        current_user(conn, request, admin=True)
        return {"users": list_accounts(conn)}


@app.post("/api/site/users", status_code=201)
def create_user(data: NewUser, request: Request):
    with database(write=True) as conn:
        current_user(conn, request, admin=True)
        if data.username == "pika" or conn.execute("SELECT 1 FROM users WHERE username=?", (data.username,)).fetchone():
            raise HTTPException(409, "用户名已存在。")
        conn.execute("INSERT INTO users VALUES(?, 'member', 1, ?)",
                     (data.username, hash_password(data.password.get_secret_value())))
    notify_provisioner()
    return {"username": data.username, "role": "member", "enabled": True}


@app.patch("/api/site/users/{username}")
def edit_user(username: str, data: EditUser, request: Request):
    with database(write=True) as conn:
        current_user(conn, request, admin=True)
        row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if row is None:
            raise HTTPException(404, "账号不存在。")
        if row["role"] == "admin":
            raise HTTPException(403, "管理员请在个人设置中更改密码。")
        if data.enabled is None and data.password is None:
            raise HTTPException(422, "请选择要更改的设置。")
        updated_password = hash_password(data.password.get_secret_value()) if data.password is not None else row["pw"]
        enabled = bool(row["enabled"]) if data.enabled is None else data.enabled
        conn.execute("UPDATE users SET pw=?, enabled=? WHERE username=?", (updated_password, enabled, username))
        if data.password is not None or not enabled:
            conn.execute("DELETE FROM sessions WHERE username=?", (username,))
        if data.password is not None:
            conn.execute("DELETE FROM limits WHERE key=?", ("user/" + username,))
    if enabled != bool(row["enabled"]):
        notify_provisioner()
    return {"username": username, "role": row["role"], "enabled": enabled}


@app.post("/api/site/password", status_code=204)
def change_password(data: ChangePassword, request: Request):
    with database(write=True) as conn:
        row = current_user(conn, request)
        if not matches(data.current_password.get_secret_value(), row["pw"]):
            raise HTTPException(403, "当前密码有误。")
        conn.execute("UPDATE users SET pw=? WHERE username=?", (hash_password(data.new_password.get_secret_value()), row["username"]))
        conn.execute("DELETE FROM sessions WHERE username=?", (row["username"],))
    response = Response(status_code=204)
    clear_cookie(response)
    return response


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("bootstrap-admin", "active-users"))
    args = parser.parse_args()
    initialize()
    if args.command == "active-users":
        with database() as conn:
            print(json.dumps([r[0] for r in conn.execute("SELECT username FROM users WHERE enabled=1 ORDER BY username")]))
        return
    with database(write=True) as conn:
        if conn.execute("SELECT 1 FROM users WHERE username='pika'").fetchone():
            print("管理员已存在。")
            return
        password = sys.stdin.readline().rstrip("\r\n")
        if not 1 <= len(password) <= 256:
            parser.exit(1, "请从标准输入提供原管理员密码。\n")
        conn.execute("INSERT INTO users VALUES('pika', 'admin', 1, ?)", (hash_password(password),))
    notify_provisioner()
    print("管理员已初始化。")


if __name__ == "__main__":
    main()
