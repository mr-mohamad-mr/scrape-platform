import asyncio

import httpx
import pytest

from scrapeplatform.fetcher import HttpxFetcher
from scrapeplatform.models import JobSpec
from scrapeplatform.proxy import NoProxyAvailable, ProxyPool
from scrapeplatform.ratelimit import DomainRateLimiter
from scrapeplatform.robots import RobotsCache


class Clock:
    def __init__(self): self.t = 0.0
    def __call__(self): return self.t


def test_proxy_round_robin():
    p = ProxyPool(["http://a", "http://b", "http://c"])
    assert [p.acquire() for _ in range(6)] == ["http://a", "http://b", "http://c"] * 2


def test_proxy_cooldown_and_recovery():
    c = Clock()
    p = ProxyPool(["http://a", "http://b"], max_failures=2, cooldown_s=10, clock=c)
    for _ in range(2):
        p.report_failure("http://a")
    assert [p.acquire() for _ in range(4)] == ["http://b"] * 4
    c.t = 10.0
    assert {p.acquire() for _ in range(2)} == {"http://a", "http://b"}


def test_proxy_success_resets_failure_streak_and_all_down():
    c = Clock()
    p = ProxyPool(["http://a"], max_failures=2, cooldown_s=5, clock=c)
    p.report_failure("http://a"); p.report_success("http://a"); p.report_failure("http://a")
    assert p.acquire() == "http://a"            # streak was reset, not cooling
    p.report_failure("http://a")
    with pytest.raises(NoProxyAvailable):
        p.acquire()
    assert p.health()[0]["healthy"] is False and p.health()[0]["failed"] == 3


def test_proxy_validation():
    with pytest.raises(ValueError):
        ProxyPool([])
    with pytest.raises(ValueError):
        ProxyPool(["http://a", "http://a"])


async def test_fetcher_uses_pool_and_reports():
    pool = ProxyPool(["http://p1", "http://p2"], max_failures=1, cooldown_s=60)

    def handler(req):
        if req.url.path == "/407":
            return httpx.Response(407)
        if req.url.path == "/boom":
            raise httpx.ConnectError("x")
        return httpx.Response(200, text="ok")

    f = HttpxFetcher(transport=httpx.MockTransport(handler), proxies=pool)
    r = await f.fetch(JobSpec(url="https://s.test/ok"))
    assert r.proxy == "http://p1"
    r = await f.fetch(JobSpec(url="https://s.test/407"))
    assert r.proxy == "http://p2"
    h = {x["proxy"]: x for x in pool.health()}
    assert h["http://p1"]["ok"] == 1 and h["http://p2"]["healthy"] is False


async def test_fetcher_no_proxy_available_is_fetch_error():
    from scrapeplatform.fetcher import FetchError
    pool = ProxyPool(["http://p1"], max_failures=1, cooldown_s=60)
    pool.report_failure("http://p1")
    f = HttpxFetcher(transport=httpx.MockTransport(lambda r: httpx.Response(200)), proxies=pool)
    with pytest.raises(FetchError):
        await f.fetch(JobSpec(url="https://s.test/"))


async def test_rate_limiter_spaces_requests_per_domain():
    c, slept = Clock(), []

    async def sleep(s):
        slept.append(round(s, 6)); c.t += s

    rl = DomainRateLimiter(rate_per_s=2, burst=1, clock=c, sleep=sleep)
    for _ in range(3):
        await rl.acquire("a.test")
    assert slept == [0.5, 0.5]                  # first free, then 2 rps
    await rl.acquire("b.test")                  # other domain unaffected
    assert slept == [0.5, 0.5]


async def test_rate_limiter_burst_and_refill():
    c, slept = Clock(), []

    async def sleep(s):
        slept.append(s); c.t += s

    rl = DomainRateLimiter(rate_per_s=1, burst=3, clock=c, sleep=sleep)
    for _ in range(3):
        await rl.acquire("d")
    assert slept == []
    c.t += 10                                   # refill is capped at burst
    for _ in range(3):
        await rl.acquire("d")
    assert slept == []
    await rl.acquire("d")
    assert slept == [1.0]


async def test_rate_limiter_concurrent_callers_are_queued():
    c, slept = Clock(), []

    async def sleep(s):
        slept.append(round(s, 6))

    rl = DomainRateLimiter(rate_per_s=1, burst=1, clock=c, sleep=sleep)
    await asyncio.gather(*(rl.acquire("d") for _ in range(4)))
    assert sorted(slept) == [1.0, 2.0, 3.0]


def test_rate_limiter_validation():
    with pytest.raises(ValueError):
        DomainRateLimiter(0)


def _robots_fetcher(status, body="", counter=None, exc=None):
    def handler(req):
        if counter is not None:
            counter.append(str(req.url))
        if exc:
            raise exc
        return httpx.Response(status, text=body)
    return HttpxFetcher(transport=httpx.MockTransport(handler))


async def test_robots_rules_and_caching():
    calls, c = [], Clock()
    rc = RobotsCache(_robots_fetcher(200, "User-agent: *\nDisallow: /private\n", calls), clock=c, ttl_s=100)
    assert await rc.allowed("https://s.test/public")
    assert not await rc.allowed("https://s.test/private/x")
    assert len(calls) == 1                      # cached
    c.t = 101
    await rc.allowed("https://s.test/public")
    assert len(calls) == 2                      # TTL expiry refetches


async def test_robots_404_allows_5xx_and_errors_block():
    assert await RobotsCache(_robots_fetcher(404)).allowed("https://s.test/x")
    assert not await RobotsCache(_robots_fetcher(503)).allowed("https://s.test/x")
    assert not await RobotsCache(_robots_fetcher(200, exc=httpx.ConnectError("x"))).allowed("https://s.test/x")


async def test_fetcher_routes_through_real_http_proxy_and_closes_clients():
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen = []

    class FakeProxy(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen.append(self.path)  # a forward proxy receives the absolute URI
            data = b"via-proxy"
            self.send_response(200)
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeProxy)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        proxy_url = f"http://127.0.0.1:{srv.server_port}"
        pool = ProxyPool([proxy_url])
        f = HttpxFetcher(proxies=pool)
        r = await f.fetch(JobSpec(url="http://origin.invalid/page"))
        assert r.status_code == 200 and r.body == "via-proxy" and r.proxy == proxy_url
        assert seen == ["http://origin.invalid/page"]
        assert list(f._proxy_clients) == [proxy_url]
        # a second fetch reuses the per-proxy client
        await f.fetch(JobSpec(url="http://origin.invalid/page"))
        assert len(f._proxy_clients) == 1
        await f.aclose()
        assert all(c.is_closed for c in f._proxy_clients.values())
        assert pool.health()[0]["ok"] == 2
    finally:
        srv.shutdown()


def test_proxy_reports_for_unknown_proxy_raise_keyerror():
    p = ProxyPool(["http://a"])
    with pytest.raises(KeyError):
        p.report_failure("http://nope")
    with pytest.raises(KeyError):
        p.report_success("http://nope")


async def test_transport_error_counts_against_the_proxy_and_raises_fetch_error():
    from scrapeplatform.fetcher import FetchError

    def handler(req):
        raise httpx.ConnectError("refused")

    pool = ProxyPool(["http://p1"], max_failures=1, cooldown_s=60)
    f = HttpxFetcher(transport=httpx.MockTransport(handler), proxies=pool)
    with pytest.raises(FetchError, match="ConnectError"):
        await f.fetch(JobSpec(url="https://s.test/boom"))
    assert pool.health()[0]["failed"] == 1 and pool.health()[0]["healthy"] is False
