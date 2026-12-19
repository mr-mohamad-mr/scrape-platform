"""Fetcher abstraction. Workers depend on the protocol, not on httpx."""
from __future__ import annotations

import time
from typing import Protocol

import httpx

from .models import FetchResult, JobSpec
from .netguard import BlockedUrlError, UrlGuard
from .proxy import NoProxyAvailable, ProxyPool


class FetchError(Exception):
    """Fetch failed before a response arrived.

    Network failures (DNS, connect, timeout) are transient and ``retryable``;
    a URL refused by the SSRF guard is permanent.
    """

    def __init__(self, message: str, *, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


class Fetcher(Protocol):
    async def fetch(self, spec: JobSpec) -> FetchResult: ...


class HttpxFetcher:
    """Async HTTP fetcher. ``transport`` is injectable so tests never hit the network."""

    USER_AGENT = "scrape-platform/0.1 (+https://github.com/mr-mohamad-mr/scrape-platform)"

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, max_body_bytes: int = 2_000_000,
                 proxies: ProxyPool | None = None, guard: UrlGuard | None = None,
                 max_redirects: int = 10):
        self._transport = transport
        self._guard = guard
        # The guard runs as a request hook, so every redirect hop is re-checked.
        self._hooks = {"request": [self._check_request]} if guard is not None else {}
        self._max_redirects = max_redirects
        self._client = httpx.AsyncClient(transport=transport, follow_redirects=True,
                                         max_redirects=max_redirects, event_hooks=self._hooks)
        self._proxy_clients: dict[str, httpx.AsyncClient] = {}
        self._pool = proxies
        self._max_body = max_body_bytes

    def _client_for(self, proxy: str | None) -> httpx.AsyncClient:
        # An injected transport (tests) is shared; real proxies need one client each.
        if proxy is None or self._transport is not None:
            return self._client
        if proxy not in self._proxy_clients:
            self._proxy_clients[proxy] = httpx.AsyncClient(proxy=proxy, follow_redirects=True,
                                                           max_redirects=self._max_redirects,
                                                           event_hooks=self._hooks)
        return self._proxy_clients[proxy]

    async def _check_request(self, request: httpx.Request) -> None:
        assert self._guard is not None
        await self._guard.check(str(request.url))

    async def fetch(self, spec: JobSpec) -> FetchResult:
        headers = {"User-Agent": self.USER_AGENT, **spec.headers}
        proxy = None
        if self._pool is not None:
            try:
                proxy = self._pool.acquire()
            except NoProxyAvailable as exc:
                raise FetchError(str(exc)) from exc
        start = time.perf_counter()
        try:
            resp = await self._client_for(proxy).request(spec.method, str(spec.url), headers=headers,
                                                         timeout=spec.timeout_s)
        except BlockedUrlError as exc:
            raise FetchError(f"blocked: {exc}", retryable=False) from exc
        except httpx.HTTPError as exc:  # TransportError, TimeoutException, ...
            if proxy:
                self._pool.report_failure(proxy)
            raise FetchError(f"{type(exc).__name__}: {exc}") from exc
        if proxy:
            # 407 = proxy auth failure; anything else means the proxy itself worked.
            (self._pool.report_failure if resp.status_code == 407 else self._pool.report_success)(proxy)
        body = resp.content[: self._max_body].decode(resp.encoding or "utf-8", errors="replace")
        return FetchResult(
            status_code=resp.status_code,
            url=str(resp.url),
            headers={k.lower(): v for k, v in resp.headers.items()},
            body=body,
            elapsed_ms=(time.perf_counter() - start) * 1000,
            proxy=proxy,
        )

    async def aclose(self) -> None:
        await self._client.aclose()
        for c in self._proxy_clients.values():
            await c.aclose()
