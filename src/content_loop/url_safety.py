"""Public HTTP(S) URL validation and SSRF-safe fetching for multi-tenant external sources.

Protects RSS, Podcast, audio enclosure, Bilibili subtitle, and GitHub raw downloads against:
- Non-HTTP(S) schemes (file://, ftp://, gopher://, data:, etc.) and embedded credentials
- Loopback, RFC1918 private, link-local, cloud metadata (169.254.169.254 / 100.100.100.200),
  CGNAT (100.64.0.0/10), multicast, reserved, and unspecified addresses
- IPv6 loopback (::1), unique-local (fc00::/7), link-local (fe80::/10), NAT64 (64:ff9b::/96),
  6to4, Teredo, and IPv4-mapped IPv6 (e.g. ::ffff:127.0.0.1)
- Integer/hex/octal/short-form IP obfuscations (2130706433, 0x7f000001, 0177.0.0.1, 127.1)
- DNS records resolving (even partially) to any non-public IP
- Open redirects (301/302/303/307/308) hopping from a public host to an internal/private target
- Unbounded response bodies or slow-stream timeouts
"""
from __future__ import annotations

import ipaddress
from pathlib import Path
import re
import socket
import tempfile
import time
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests

MAX_URL_LENGTH = 8192
MAX_REDIRECT_HOPS = 5
MAX_TEXT_RESPONSE_BYTES = 10 * 1024 * 1024
MAX_AUDIO_RESPONSE_BYTES = 200 * 1024 * 1024

_CONTROL_OR_SPACE_RE = re.compile(r"[\s\\\x00-\x1f\x7f]")
_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_ALPHA_TLD_RE = re.compile(r"^(?:[a-z]{2,63}|xn--[a-z0-9-]{2,59})$")
_RESERVED_TLDS = frozenset({
    "localhost",
    "local",
    "internal",
    "lan",
    "home",
    "corp",
    "localdomain",
    "invalid",
    "onion",
})
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

_BLOCKED_IPV4_NETS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),   # CGNAT & Alibaba Cloud metadata 100.100.100.200
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),  # Link-local & cloud metadata 169.254.169.254
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
)

_BLOCKED_IPV6_NETS = (
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("::/96"),           # Deprecated IPv4-compatible IPv6
    ipaddress.ip_network("64:ff9b::/96"),    # NAT64 well-known prefix
    ipaddress.ip_network("64:ff9b:1::/48"),  # NAT64 local-use prefix
    ipaddress.ip_network("100::/64"),        # Discard-only
    ipaddress.ip_network("2001:db8::/32"),   # Documentation
    ipaddress.ip_network("fc00::/7"),        # Unique local
    ipaddress.ip_network("fe80::/10"),       # Link-local
    ipaddress.ip_network("ff00::/8"),        # Multicast
)


class UnsafeURLError(ValueError):
    """Raised when an external URL fails SSRF, scheme, redirect, or size guardrails."""


def is_public_ip(value: str | ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True iff the IPv4/IPv6 address (and any embedded IPv4) is globally routable."""
    try:
        addr = ipaddress.ip_address(value) if isinstance(value, str) else value
    except ValueError:
        return False

    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return is_public_ip(addr.ipv4_mapped)
        if addr.sixtofour is not None:
            return is_public_ip(addr.sixtofour)
        if addr.teredo is not None:
            server_ip, client_ip = addr.teredo
            return is_public_ip(server_ip) and is_public_ip(client_ip)
        if any(addr in net for net in _BLOCKED_IPV6_NETS):
            return False
    else:
        if any(addr in net for net in _BLOCKED_IPV4_NETS):
            return False

    if (
        not addr.is_global
        or addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    ):
        return False
    return True


def resolve_public_ips(host: str, port: int) -> list[str]:
    """Resolve hostname via DNS and verify every returned IPv4/IPv6 record is public."""
    try:
        records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise UnsafeURLError(f"无法解析目标域名：{host}") from exc

    if not records:
        raise UnsafeURLError(f"目标域名未返回可用地址：{host}")

    resolved: list[str] = []
    for family, _socktype, _proto, _canon, sockaddr in records:
        if family not in (socket.AF_INET, socket.AF_INET6) or not sockaddr:
            continue
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        if not is_public_ip(raw_ip):
            raise UnsafeURLError("目标域名解析到了本机、内网或保留地址，已拒绝访问")
        if raw_ip not in resolved:
            resolved.append(raw_ip)

    if not resolved:
        raise UnsafeURLError(f"目标域名未返回有效公网 IP：{host}")
    return resolved


def validate_public_http_url(value: str, *, resolve_dns: bool = True) -> tuple[str, str, int]:
    """Validate URL syntax, host/IP rules, and (when resolve_dns=True) all DNS A/AAAA records."""
    if not isinstance(value, str):
        raise UnsafeURLError("url 必须是有效的公开 HTTP(S) 链接")
    clean = value.strip()
    if not clean or len(clean) > MAX_URL_LENGTH or _CONTROL_OR_SPACE_RE.search(clean):
        raise UnsafeURLError("url 必须是有效的公开 HTTP(S) 链接")

    try:
        parsed = urlsplit(clean)
        scheme = parsed.scheme.lower()
        raw_host = parsed.hostname or ""
        port = parsed.port
    except ValueError as exc:
        raise UnsafeURLError("url 格式无效") from exc

    if scheme not in {"http", "https"} or not raw_host:
        raise UnsafeURLError("url 只允许公开的 http 或 https 链接")
    if parsed.username is not None or parsed.password is not None:
        raise UnsafeURLError("url 不允许包含账号或密码凭证")
    if "%" in raw_host:
        raise UnsafeURLError("url 主机名格式无效")

    effective_port = port if port is not None else (443 if scheme == "https" else 80)
    if not 1 <= effective_port <= 65535:
        raise UnsafeURLError("url 端口超出有效范围")

    host = raw_host.rstrip(".").lower()
    if not host:
        raise UnsafeURLError("url 主机名不能为空")

    # Literal IPv4 or IPv6 address
    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if not is_public_ip(literal_ip):
            raise UnsafeURLError("url 不允许指向本机、私网或保留 IP 地址")
        return clean, host, effective_port

    # Domain name validation (blocks localhost, .local, octal/hex/integer IPv4 notations)
    try:
        ascii_host = host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise UnsafeURLError("url 域名编码无效") from exc

    labels = ascii_host.split(".")
    if (
        len(labels) < 2
        or len(ascii_host) > 253
        or any(not _LABEL_RE.fullmatch(label) for label in labels)
        or not _ALPHA_TLD_RE.fullmatch(labels[-1])
        or labels[-1] in _RESERVED_TLDS
        or ascii_host.endswith(".home.arpa")
    ):
        raise UnsafeURLError("url 只允许公开互联网域名，不接受本机或内网主机名")

    if resolve_dns:
        resolve_public_ips(ascii_host, effective_port)

    return clean, ascii_host, effective_port


def _verify_connected_peer(response: Any) -> None:
    """Defense-in-depth against DNS rebinding: check actual connected peer IP if exposed."""
    try:
        raw = getattr(response, "raw", None)
        conn = getattr(raw, "_connection", None)
        sock = getattr(conn, "sock", None)
        if sock is None or not hasattr(sock, "getpeername"):
            return
        peer = sock.getpeername()
        if isinstance(peer, tuple) and peer:
            peer_ip = str(peer[0]).split("%", 1)[0]
            if not is_public_ip(peer_ip):
                raise UnsafeURLError("连接目标实际落在本机或私网地址，已中止读取")
    except UnsafeURLError:
        raise
    except Exception:
        # Mock responses or closed sockets may not expose an OS peer tuple.
        return


def _origin_key(url: str) -> tuple[str, str, int]:
    parsed = urlsplit(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").rstrip(".").lower()
    port = parsed.port or (443 if scheme == "https" else 80)
    return scheme, host, port


def _strip_cross_origin_sensitive_headers(headers: dict[str, str] | None) -> dict[str, str]:
    if not headers:
        return {}
    blocked = {"authorization", "cookie", "proxy-authorization"}
    return {k: v for k, v in headers.items() if k.lower() not in blocked}


def _read_bounded_bytes(response: Any, *, max_bytes: int, deadline: float) -> bytes:
    cl_raw = (response.headers.get("Content-Length") or response.headers.get("content-length") or "").strip() if hasattr(response, "headers") and isinstance(response.headers, dict | requests.structures.CaseInsensitiveDict) else ""
    if cl_raw.isdigit() and int(cl_raw) > max_bytes:
        raise UnsafeURLError(f"目标响应体积超出安全上限（>{max_bytes} 字节）")

    buf = bytearray()
    iter_content = getattr(response, "iter_content", None)
    if callable(iter_content):
        chunks = iter_content(chunk_size=65536)
        if hasattr(chunks, "__iter__"):
            for chunk in chunks:
                if time.monotonic() >= deadline:
                    raise requests.Timeout("读取外部响应超时")
                if not chunk:
                    continue
                data = chunk.encode("utf-8") if isinstance(chunk, str) else bytes(chunk)
                if len(buf) + len(data) > max_bytes:
                    raise UnsafeURLError(f"目标响应体积超出安全上限（>{max_bytes} 字节）")
                buf.extend(data)
            return bytes(buf)

    content = getattr(response, "content", None)
    if isinstance(content, (bytes, bytearray)):
        if len(content) > max_bytes:
            raise UnsafeURLError(f"目标响应体积超出安全上限（>{max_bytes} 字节）")
        return bytes(content)
    text = getattr(response, "text", "")
    raw = str(text or "").encode("utf-8")
    if len(raw) > max_bytes:
        raise UnsafeURLError(f"目标响应体积超出安全上限（>{max_bytes} 字节）")
    return raw


def safe_http_get_bytes(
    session: requests.Session,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
    max_bytes: int = MAX_TEXT_RESPONSE_BYTES,
    max_redirects: int = MAX_REDIRECT_HOPS,
) -> tuple[bytes, Any]:
    """Perform an SSRF-safe GET with DNS verification, manual hop-by-hop redirects, and size cap."""
    current_url = url
    req_headers = dict(headers or {})
    deadline = time.monotonic() + max(1.0, float(timeout))
    initial_origin: tuple[str, str, int] | None = None

    for hop in range(max_redirects + 1):
        clean_url, _host, _port = validate_public_http_url(current_url, resolve_dns=True)
        cur_origin = _origin_key(clean_url)
        if initial_origin is None:
            initial_origin = cur_origin
        elif cur_origin != initial_origin:
            req_headers = _strip_cross_origin_sensitive_headers(req_headers)

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise requests.Timeout("请求外部链接超时")
        per_hop_timeout = (min(10.0, remaining), min(float(timeout), remaining))

        response = session.get(
            clean_url,
            params=params if hop == 0 else None,
            headers=req_headers or None,
            timeout=per_hop_timeout,
            allow_redirects=False,
            stream=True,
        )
        try:
            _verify_connected_peer(response)
            status_code = getattr(response, "status_code", 200)
            if isinstance(status_code, int) and status_code in _REDIRECT_STATUSES:
                location = ""
                if hasattr(response, "headers") and response.headers is not None:
                    location = str(response.headers.get("Location") or response.headers.get("location") or "").strip()
                response.close()
                if not location:
                    raise UnsafeURLError("外部链接返回了缺少目标地址的重定向响应")
                if hop >= max_redirects:
                    raise UnsafeURLError(f"外部链接重定向次数超过上限（>{max_redirects} 次）")
                current_url = urljoin(clean_url, location)
                continue

            if hasattr(response, "raise_for_status"):
                response.raise_for_status()
            body = _read_bounded_bytes(response, max_bytes=max_bytes, deadline=deadline)
            return body, response
        except BaseException:
            if hasattr(response, "close"):
                response.close()
            raise
        finally:
            if hasattr(response, "close"):
                response.close()

    raise UnsafeURLError(f"外部链接重定向次数超过上限（>{max_redirects} 次）")


def safe_http_download(
    session: requests.Session,
    url: str,
    dest: Path,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 120.0,
    max_bytes: int = MAX_AUDIO_RESPONSE_BYTES,
    max_redirects: int = MAX_REDIRECT_HOPS,
) -> Path:
    """Download a public HTTP(S) media file safely with hop-by-hop redirect validation and size cap."""
    current_url = url
    req_headers = {"Accept": "*/*", **(headers or {})}
    deadline = time.monotonic() + max(1.0, float(timeout))
    initial_origin: tuple[str, str, int] | None = None

    for hop in range(max_redirects + 1):
        clean_url, _host, _port = validate_public_http_url(current_url, resolve_dns=True)
        cur_origin = _origin_key(clean_url)
        if initial_origin is None:
            initial_origin = cur_origin
        elif cur_origin != initial_origin:
            req_headers = {"Accept": "*/*", **_strip_cross_origin_sensitive_headers(req_headers)}

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise requests.Timeout("下载外部媒体文件超时")
        per_hop_timeout = (min(10.0, remaining), min(float(timeout), remaining))

        response = session.get(
            clean_url,
            headers=req_headers,
            timeout=per_hop_timeout,
            allow_redirects=False,
            stream=True,
        )
        tmp_path: Path | None = None
        try:
            _verify_connected_peer(response)
            status_code = getattr(response, "status_code", 200)
            if isinstance(status_code, int) and status_code in _REDIRECT_STATUSES:
                location = ""
                if hasattr(response, "headers") and response.headers is not None:
                    location = str(response.headers.get("Location") or response.headers.get("location") or "").strip()
                response.close()
                if not location:
                    raise UnsafeURLError("媒体下载链接返回了无效重定向")
                if hop >= max_redirects:
                    raise UnsafeURLError(f"媒体下载重定向次数超过上限（>{max_redirects} 次）")
                current_url = urljoin(clean_url, location)
                continue

            if hasattr(response, "raise_for_status"):
                response.raise_for_status()

            cl_raw = (response.headers.get("Content-Length") or response.headers.get("content-length") or "").strip() if hasattr(response, "headers") and response.headers is not None else ""
            if cl_raw.isdigit() and int(cl_raw) > max_bytes:
                raise UnsafeURLError(f"媒体文件体积超出安全上限（>{max_bytes} 字节）")

            dest.parent.mkdir(parents=True, exist_ok=True)
            total = 0
            with tempfile.NamedTemporaryFile(delete=False, dir=str(dest.parent), suffix=".part") as tmp:
                tmp_path = Path(tmp.name)
                for chunk in response.iter_content(chunk_size=256 * 1024):
                    if time.monotonic() >= deadline:
                        raise requests.Timeout("下载外部媒体文件超时")
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > max_bytes:
                        raise UnsafeURLError(f"媒体文件体积超出安全上限（>{max_bytes} 字节）")
                    tmp.write(chunk)
            tmp_path.replace(dest)
            tmp_path = None
            return dest
        finally:
            if hasattr(response, "close"):
                response.close()
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    raise UnsafeURLError(f"媒体下载重定向次数超过上限（>{max_redirects} 次）")
