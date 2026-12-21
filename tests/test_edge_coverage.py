"""Edge-case coverage for the SSRF guard, security middleware and Retry-After parsing."""
import asyncio
from datetime import datetime, timezone

import pytest

from scrapeplatform.backoff import parse_retry_after
from scrapeplatform.netguard import BlockedUrlError, UrlGuard, system_resolver
from scrapeplatform.security import SecurityHeadersMiddleware


def test_system_resolver_resolves_ip_literal_without_dns():
    addrs = asyncio.run(system_resolver("127.0.0.1", 80))
    assert addrs == ["127.0.0.1"]


def test_guard_blocks_when_resolver_returns_no_addresses():
    async def empty(host, port):
        return []

    guard = UrlGuard(resolver=empty)
    with pytest.raises(BlockedUrlError, match="cannot resolve"):
        asyncio.run(guard.check("https://example.invalid/"))


def test_guard_blocks_url_without_host():
    with pytest.raises(BlockedUrlError, match="no host"):
        asyncio.run(UrlGuard().check("http:///path"))


def test_guard_rejects_out_of_range_port():
    with pytest.raises(BlockedUrlError, match="invalid port"):
        asyncio.run(UrlGuard().check("http://example.com:99999/"))


def test_middleware_does_not_touch_non_http_scopes():
    seen = []

    async def app(scope, receive, send):
        seen.append(scope["type"])

    asyncio.run(SecurityHeadersMiddleware(app)({"type": "lifespan"}, None, None))
    assert seen == ["lifespan"]


def test_middleware_keeps_existing_csp_header():
    sent = []

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-security-policy", b"default-src 'none'")]})

    async def send(message):
        sent.append(message)

    asyncio.run(SecurityHeadersMiddleware(app)({"type": "http", "path": "/x"}, None, send))
    csp = [v for k, v in sent[0]["headers"] if k == b"content-security-policy"]
    assert csp == [b"default-src 'none'"]


def test_retry_after_garbage_date_is_none():
    assert parse_retry_after("not a date at all") is None


def test_retry_after_naive_http_date_treated_as_utc():
    now = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    naive = "Thu, 01 Jan 2026 00:01:00 -0000"
    assert parse_retry_after(naive, now=now) == 60.0
    assert parse_retry_after("Wed, 31 Dec 2025 23:00:00 GMT", now=now) == 0.0
