"""Fetcher abstraction. Workers depend on the protocol, not on httpx."""
from __future__ import annotations

import time
from typing import Protocol

import httpx

from .models import FetchResult, JobSpec


class FetchError(Exception):
    """Network-level failure (DNS, connect, timeout). Always retryable."""


class Fetcher(Protocol):
    async def fetch(self, spec: JobSpec) -> FetchResult: ...


class HttpxFetcher:
    """Async HTTP fetcher. ``transport`` is injectable so tests never hit the network."""

    USER_AGENT = "scrape-platform/0.1 (+https://github.com/mr-mohamad-mr/scrape-platform)"

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, max_body_bytes: int = 2_000_000):
        self._client = httpx.AsyncClient(transport=transport, follow_redirects=True)
        self._max_body = max_body_bytes

    async def fetch(self, spec: JobSpec) -> FetchResult:
        headers = {"User-Agent": self.USER_AGENT, **spec.headers}
        start = time.perf_counter()
        try:
            resp = await self._client.request(spec.method, str(spec.url), headers=headers, timeout=spec.timeout_s)
        except httpx.HTTPError as exc:  # TransportError, TimeoutException, ...
            raise FetchError(f"{type(exc).__name__}: {exc}") from exc
        body = resp.content[: self._max_body].decode(resp.encoding or "utf-8", errors="replace")
        return FetchResult(
            status_code=resp.status_code,
            url=str(resp.url),
            headers={k.lower(): v for k, v in resp.headers.items()},
            body=body,
            elapsed_ms=(time.perf_counter() - start) * 1000,
        )

    async def aclose(self) -> None:
        await self._client.aclose()
