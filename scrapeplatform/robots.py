"""robots.txt cache. Policy: 4xx -> allow all; 5xx / network error -> disallow (retry later)."""
from __future__ import annotations

import time
from collections.abc import Callable
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

from .fetcher import Fetcher, FetchError
from .models import JobSpec


class RobotsCache:
    def __init__(self, fetcher: Fetcher, user_agent: str = "scrape-platform", ttl_s: float = 3600.0,
                 error_ttl_s: float = 60.0, clock: Callable[[], float] = time.monotonic):
        self._fetcher, self._ua, self._ttl, self._err_ttl, self._clock = fetcher, user_agent, ttl_s, error_ttl_s, clock
        self._cache: dict[str, tuple[float, RobotFileParser | None]] = {}  # None = disallow all

    async def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        now = self._clock()
        hit = self._cache.get(origin)
        if not hit or hit[0] <= now:
            hit = await self._load(origin, now)
        parser = hit[1]
        return False if parser is None else parser.can_fetch(self._ua, url)

    async def _load(self, origin: str, now: float):
        parser: RobotFileParser | None
        try:
            res = await self._fetcher.fetch(JobSpec(url=f"{origin}/robots.txt", timeout_s=10))
        except FetchError:
            parser, ttl = None, self._err_ttl
        else:
            ttl = self._ttl
            if res.status_code >= 500:
                parser, ttl = None, self._err_ttl
            else:
                parser = RobotFileParser()
                parser.parse(res.body.splitlines() if res.status_code < 400 else [])
        self._cache[origin] = (now + ttl, parser)
        return self._cache[origin]
