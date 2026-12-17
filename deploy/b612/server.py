"""Serve the two article indexes and cover images needed by the collection UI."""
import asyncio
from contextlib import asynccontextmanager
import os
import re
import signal
import stat
import time
from pathlib import Path

from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse

# Initialize the shared store before concurrent first requests.
import src.content_loop
import api as backend_api
from api import app
import public_collection
import social_topics
from public_collection import router as public_collection_router
from wechat_media import router as channels_router
from xhs_media import router as xhs_router
from mcp_server import router as mcp_router

app.include_router(public_collection_router)
app.include_router(channels_router)
app.include_router(xhs_router)
app.include_router(mcp_router)

DATA = Path("/var/lib/wxcollect/data")
COVER_NAME = re.compile(r"[a-zA-Z0-9_-]{1,240}[.]jpg")
OPEN_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
OPEN_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
IDLE_SECONDS = int(os.environ.get("WX_MEMBER_IDLE_SECONDS", "1200"))
_last_request_at = time.monotonic()


# Members work with their own WeChat sources. Other integrations belong to the administrator.
MEMBER_API = re.compile(
    r"/api/(?:accounts(?:/[^/]+(?:/corpus)?)?|auth/(?:status|check|login(?:/(?:status|cancel))?|qrcode|credentials(?:/[^/]+)?)|"
    r"crawl(?:/(?:schedule|policy|status))?|cache/(?:preview|clear)|covers/refill(?:/preview)?|"
    r"articles/remove|logs|monitor/(?:activity|subscriptions)|"
    r"channels/(?:status|provider-key|videos(?:/[A-Za-z0-9_-]+)?|collect-creator|search|fetch-detail)|"
    r"social-topics/research|"
    r"xhs/(?:status|notes(?:/[0-9a-fA-F]{24})?|collect-creator|search|fetch-detail|hot-trends)|"
    r"public-collection/(?:status|settings|schedule|articles(?:/[a-f0-9]+)?|"
    r"runs(?:/[a-f0-9-]+(?:/(?:reconcile|articles/[a-f0-9]+))?)?))"
)


def member_can_idle_exit() -> bool:
    if os.environ.get("WXCOLLECT_ACCOUNT", "pika") == "pika" or IDLE_SECONDS <= 0:
        return False
    if time.monotonic() - _last_request_at < IDLE_SECONDS:
        return False
    if backend_api._schedule_state.get("enabled") or backend_api._crawl_state.get("running"):
        return False
    if backend_api._login_state.get("running"):
        return False
    service = public_collection.store()
    if getattr(service, "has_active_work", lambda: False)():
        return False
    return True


async def _idle_reaper():
    check_interval = max(1.0, min(60.0, IDLE_SECONDS / 4))
    while True:
        await asyncio.sleep(check_interval)
        if member_can_idle_exit():
            os.kill(os.getpid(), signal.SIGTERM)
            return


_orig_lifespan = app.router.lifespan_context


@asynccontextmanager
async def _server_lifespan(application):
    async with _orig_lifespan(application):
        pub_service = public_collection.store()
        pub_service.start_scheduler()
        task = None
        if os.environ.get("WXCOLLECT_ACCOUNT", "pika") != "pika" and IDLE_SECONDS > 0:
            task = asyncio.create_task(_idle_reaper())
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
            pub_service.stop_scheduler()


app.router.lifespan_context = _server_lifespan


@app.middleware("http")
async def worker_permissions(request: Request, call_next):
    global _last_request_at
    _last_request_at = time.monotonic()
    path = request.url.path
    if os.environ.get("WXCOLLECT_ACCOUNT", "pika") != "pika":
        if not (MEMBER_API.fullmatch(path) or path in ("/mcp", "/mcp/") or path.startswith("/data/")):
            return JSONResponse({"detail": "此功能仅对站点管理员开放。"}, 403)
    return await call_next(request)


@app.post("/api/social-topics/research", include_in_schema=False)
def research_topics(args: dict):
    """Same workspace and free-only contract as MCP. Creative context stays in the browser."""
    if set(args) - {"query", "channel"}:
        raise HTTPException(400, "只接受公开搜索词和可选对标频道。")
    try:
        result = social_topics.run("research_social_topics", {**args, "days": 7, "limit": 10})
    except social_topics.InvalidInput as exc:
        raise HTTPException(400, str(exc)) from None
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


def read_data(directory: Path, filename: str, mime_type: str) -> Response:
    try:
        directory_fd = os.open(directory, OPEN_DIR)
        try:
            file_fd = os.open(filename, OPEN_FILE, dir_fd=directory_fd)
            with os.fdopen(file_fd, "rb") as handle:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    raise HTTPException(404)
                return Response(handle.read(), media_type=mime_type)
        finally:
            os.close(directory_fd)
    except OSError as exc:
        raise HTTPException(404) from exc


@app.get("/data/message_info.json", include_in_schema=False)
def messages():
    return read_data(DATA, "message_info.json", "application/json")


@app.get("/data/name2fakeid.json", include_in_schema=False)
def account_names():
    return read_data(DATA, "name2fakeid.json", "application/json")


@app.get("/data/covers/{filename}", include_in_schema=False)
def cover(filename: str):
    if not COVER_NAME.fullmatch(filename):
        raise HTTPException(404)
    return read_data(DATA / "covers", filename, "image/jpeg")
