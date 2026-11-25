"""Per-domain token-bucket rate limiter (async, injectable clock/sleep)."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable


class DomainRateLimiter:
    def __init__(self, rate_per_s: float, burst: int = 1,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        if rate_per_s <= 0 or burst < 1:
            raise ValueError("rate_per_s must be > 0 and burst >= 1")
        self.rate, self.burst, self._clock, self._sleep = rate_per_s, burst, clock, sleep
        self._buckets: dict[str, tuple[float, float]] = {}  # domain -> (tokens, last_ts)

    def _reserve(self, domain: str) -> float:
        """Take a token (may go negative = queued); returns seconds the caller must wait."""
        now = self._clock()
        tokens, last = self._buckets.get(domain, (float(self.burst), now))
        tokens = min(float(self.burst), tokens + (now - last) * self.rate) - 1.0
        self._buckets[domain] = (tokens, now)
        return max(0.0, -tokens / self.rate)

    async def acquire(self, domain: str) -> float:
        wait = self._reserve(domain)  # no await between read and write: atomic on the event loop
        if wait > 0:
            await self._sleep(wait)
        return wait
