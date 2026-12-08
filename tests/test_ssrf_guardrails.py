"""Comprehensive SSRF, DNS resolution, redirect-hop, and size-limit regression tests."""
from __future__ import annotations

import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from src.content_loop.external_sources import ExternalSourceImportError, parse_github_repo_url
from src.content_loop.media_sources import (
    MediaSourceImportError,
    _post_chat_completion,
    sync_podcast_feed_source,
    sync_rss_feed_source,
)
from src.content_loop.source_configs import SourceConfigError, build_media_source_config
from src.content_loop.url_safety import (
    UnsafeURLError,
    is_public_ip,
    safe_http_download,
    safe_http_get_bytes,
    validate_public_http_url,
)


def _fake_response(
    status_code: int = 200,
    body: bytes = b"",
    headers: dict[str, str] | None = None,
) -> Mock:
    resp = Mock()
    resp.status_code = status_code
    resp.headers = dict(headers or {})
    resp.content = body
    resp.iter_content.return_value = [body[:32], body[32:]] if body else []
    if status_code >= 400:
        err = requests.HTTPError(f"HTTP {status_code}")
        err.response = resp
        resp.raise_for_status.side_effect = err
    else:
        resp.raise_for_status.return_value = None
    return resp


def _public_addrinfo(ip: str = "93.184.216.34", port: int = 443):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    sockaddr = (ip, port, 0, 0) if family == socket.AF_INET6 else (ip, port)
    return [(family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr)]


class UrlSafetyGuardrailTests(unittest.TestCase):
    def test_rejects_non_http_schemes_and_credentials(self):
        bad_urls = [
            "file:///etc/passwd",
            "ftp://feeds.example.com/rss.xml",
            "gopher://127.0.0.1:43138/_GET",
            "data:application/rss+xml,<rss/>",
            "javascript:alert(1)",
            "ws://feeds.example.com/stream",
            "http://admin:secret@feeds.example.com/rss.xml",
            "https://user@feeds.example.com/rss.xml",
            "https://feeds.example.com\\@127.0.0.1/rss.xml",
        ]
        for url in bad_urls:
            with self.subTest(url=url):
                with self.assertRaises(UnsafeURLError):
                    validate_public_http_url(url, resolve_dns=False)

    def test_rejects_all_private_loopback_metadata_ipv6_and_mapped_variants(self):
        blocked_ips = [
            "127.0.0.1",
            "127.255.255.254",
            "0.0.0.0",
            "10.0.0.1",
            "100.64.0.1",
            "100.100.100.200",
            "169.254.169.254",
            "172.16.0.1",
            "172.31.255.255",
            "192.168.1.1",
            "198.18.0.1",
            "224.0.0.1",
            "255.255.255.255",
            "::1",
            "::",
            "::ffff:127.0.0.1",
            "::ffff:7f00:1",
            "::ffff:10.0.0.1",
            "::ffff:169.254.169.254",
            "::ffff:192.168.0.1",
            "fc00::1",
            "fd12:3456:789a::1",
            "fe80::1",
            "ff02::1",
            "64:ff9b::127.0.0.1",
            "2002:7f00:0001::",
            "2001:db8::1",
        ]
        for ip in blocked_ips:
            with self.subTest(ip=ip):
                self.assertFalse(is_public_ip(ip))

        self.assertTrue(is_public_ip("93.184.216.34"))
        self.assertTrue(is_public_ip("2606:2800:220:1:248:1893:25c8:1946"))

    def test_rejects_obfuscated_ip_and_local_hostnames_at_config_time(self):
        bad_urls = [
            "http://127.0.0.1:43138/api/accounts",
            "http://127.0.0.1:43140/internal/authorize-mcp",
            "http://[::1]:43138/api/accounts",
            "http://[::ffff:127.0.0.1]:43138/api/accounts",
            "http://[fe80::1%25lo0]/feed.xml",
            "http://localhost:43138/feed.xml",
            "http://localhost./feed.xml",
            "http://sub.localhost/feed.xml",
            "http://intranet.local/feed.xml",
            "http://service.internal/feed.xml",
            "http://nas.home.arpa/feed.xml",
            "http://2130706433/feed.xml",
            "http://0x7f000001/feed.xml",
            "http://0177.0.0.1/feed.xml",
            "http://0x7f.0.0.1/feed.xml",
            "http://127.1/feed.xml",
        ]
        for url in bad_urls:
            with self.subTest(url=url):
                with self.assertRaises(SourceConfigError):
                    build_media_source_config(url=url, source_type="rss_feed")
                with self.assertRaises(SourceConfigError):
                    build_media_source_config(url=url, source_type="podcast_feed")

    def test_blocks_dns_resolving_to_private_or_mixed_records_before_connect(self):
        session = Mock()
        mixed_records = _public_addrinfo("93.184.216.34", 443) + _public_addrinfo("::ffff:127.0.0.1", 443)
        with patch("src.content_loop.url_safety.socket.getaddrinfo", return_value=mixed_records):
            with self.assertRaises(UnsafeURLError):
                safe_http_get_bytes(session, "https://rebind.example.com/feed.xml")
        session.get.assert_not_called()

    def test_blocks_redirect_to_loopback_or_private_dns_without_following(self):
        session = Mock()
        session.get.return_value = _fake_response(
            302,
            headers={"Location": "http://127.0.0.1:43138/api/accounts"},
        )
        with patch("src.content_loop.url_safety.socket.getaddrinfo", return_value=_public_addrinfo("93.184.216.34", 443)):
            with self.assertRaises(UnsafeURLError):
                safe_http_get_bytes(session, "https://feeds.example.com/rss.xml")
        self.assertEqual(session.get.call_count, 1)
        self.assertFalse(session.get.call_args.kwargs["allow_redirects"])

        # Redirect to another hostname whose DNS resolves to private IPv4/IPv6
        session2 = Mock()
        session2.get.return_value = _fake_response(
            301,
            headers={"Location": "https://internal-hop.example.org/secret.xml"},
        )

        def fake_gai(host: str, port: int, type: int = 0):
            if host == "feeds.example.com":
                return _public_addrinfo("93.184.216.34", port)
            return _public_addrinfo("10.10.0.5", port)

        with patch("src.content_loop.url_safety.socket.getaddrinfo", side_effect=fake_gai):
            with self.assertRaises(UnsafeURLError):
                safe_http_get_bytes(session2, "https://feeds.example.com/rss.xml")
        self.assertEqual(session2.get.call_count, 1)

    def test_follows_safe_public_redirect_and_strips_cross_origin_credentials(self):
        session = Mock()
        xml_bytes = b'<?xml version="1.0" encoding="UTF-8"?><rss><channel><title>OK</title></channel></rss>'
        session.get.side_effect = [
            _fake_response(302, headers={"Location": "https://cdn.example.net/feed.xml"}),
            _fake_response(200, body=xml_bytes, headers={"Content-Type": "application/rss+xml; charset=utf-8"}),
        ]
        with patch("src.content_loop.url_safety.socket.getaddrinfo", return_value=_public_addrinfo("93.184.216.34", 443)):
            body, _ = safe_http_get_bytes(
                session,
                "https://feeds.example.com/rss.xml",
                headers={"Authorization": "Bearer secret", "Cookie": "sid=1", "Accept": "application/xml"},
            )
        self.assertEqual(body, xml_bytes)
        self.assertEqual(session.get.call_count, 2)
        second_headers = session.get.call_args_list[1].kwargs["headers"]
        self.assertNotIn("Authorization", second_headers)
        self.assertNotIn("Cookie", second_headers)
        self.assertEqual(second_headers["Accept"], "application/xml")

    def test_enforces_response_size_cap_and_cleans_partial_download(self):
        session = Mock()
        session.get.return_value = _fake_response(200, body=b"x" * 2048)
        with patch("src.content_loop.url_safety.socket.getaddrinfo", return_value=_public_addrinfo("93.184.216.34", 443)):
            with self.assertRaises(UnsafeURLError):
                safe_http_get_bytes(session, "https://feeds.example.com/huge.xml", max_bytes=512)

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "ep.mp3"
            dl_session = Mock()
            dl_session.get.return_value = _fake_response(200, body=b"a" * 2048)
            with patch("src.content_loop.url_safety.socket.getaddrinfo", return_value=_public_addrinfo("93.184.216.34", 443)):
                with self.assertRaises(UnsafeURLError):
                    safe_http_download(dl_session, "https://cdn.example.com/ep.mp3", dest, max_bytes=512)
            self.assertFalse(dest.exists())
            self.assertEqual(list(Path(tmp).glob("*.part")), [])

    def test_podcast_enclosure_and_rss_sync_block_ssrf_and_asr_private_base_url(self):
        # 1) Direct RSS sync to loopback worker fails closed without network request
        rss_session = Mock()
        with self.assertRaises(MediaSourceImportError):
            sync_rss_feed_source(
                {"id": "evil-rss", "type": "rss_feed", "url": "http://127.0.0.1:43138/api/accounts"},
                session=rss_session,
            )
        rss_session.get.assert_not_called()

        # 2) Public podcast RSS feed embedding a private <enclosure> audio URL blocks second-order SSRF
        poisoned_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><title>Demo</title>
          <item>
            <title>Ep 1</title>
            <link>https://feeds.example.com/ep1</link>
            <enclosure url="http://127.0.0.1:43140/internal/authorize-mcp" type="audio/mpeg" />
          </item>
        </channel></rss>"""
        pod_session = Mock()
        pod_session.get.return_value = _fake_response(200, body=poisoned_xml)
        with tempfile.TemporaryDirectory() as tmp, patch(
            "src.content_loop.url_safety.socket.getaddrinfo",
            return_value=_public_addrinfo("93.184.216.34", 443),
        ):
            res = sync_podcast_feed_source(
                {
                    "id": "pod-1",
                    "type": "podcast_feed",
                    "url": "https://feeds.example.com/podcast.xml",
                    "options": {"transcribe": True, "max_items": 1},
                },
                session=pod_session,
                export_root=Path(tmp),
            )
        # Only the initial public XML feed was requested; the 127.0.0.1 enclosure was blocked before connect!
        self.assertEqual(pod_session.get.call_count, 1)
        self.assertTrue(any("不安全的媒体下载链接" in err for err in res["errors"]))

        # 3) ASR base_url pointing to localhost is blocked
        with self.assertRaises(MediaSourceImportError):
            _post_chat_completion(
                base_url="http://127.0.0.1:43138/v1",
                api_key="test-key",
                payload={"model": "demo"},
            )

        # 4) GitHub repo URL path traversal / credential / non-standard port is rejected
        for bad_gh in (
            "http://github.com:43138/owner/repo",
            "https://token@github.com/owner/repo",
            "https://github.com/../secret",
            "ftp://github.com/owner/repo",
        ):
            with self.assertRaises(ExternalSourceImportError):
                parse_github_repo_url(bad_gh)


if __name__ == "__main__":
    unittest.main()
