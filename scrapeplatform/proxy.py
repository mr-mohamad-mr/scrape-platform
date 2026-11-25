"""Proxy pool: round-robin rotation with failure counting and cool-down."""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass
class ProxyState:
    url: str
    failures: int = 0           # consecutive failures
    cooldown_until: float = 0.0
    total_ok: int = 0
    total_failed: int = 0


class NoProxyAvailable(Exception):
    pass


class ProxyPool:
    def __init__(self, proxies: list[str], max_failures: int = 3, cooldown_s: float = 30.0,
                 clock: Callable[[], float] = time.monotonic):
        if not proxies:
            raise ValueError("at least one proxy is required")
        if len(set(proxies)) != len(proxies):
            raise ValueError("duplicate proxies")
        self._states = [ProxyState(p) for p in proxies]
        self._max_failures, self._cooldown, self._clock = max_failures, cooldown_s, clock
        self._i = 0
        self._lock = threading.Lock()

    def acquire(self) -> str:
        """Next healthy proxy, round-robin. Raises NoProxyAvailable if all are cooling down."""
        now = self._clock()
        with self._lock:
            for _ in range(len(self._states)):
                st = self._states[self._i % len(self._states)]
                self._i += 1
                if st.cooldown_until <= now:
                    return st.url
        raise NoProxyAvailable("all proxies are cooling down")

    def _get(self, url: str) -> ProxyState:
        for s in self._states:
            if s.url == url:
                return s
        raise KeyError(url)

    def report_success(self, url: str) -> None:
        with self._lock:
            s = self._get(url)
            s.failures, s.total_ok = 0, s.total_ok + 1

    def report_failure(self, url: str) -> None:
        with self._lock:
            s = self._get(url)
            s.failures += 1
            s.total_failed += 1
            if s.failures >= self._max_failures:
                s.cooldown_until = self._clock() + self._cooldown
                s.failures = 0

    def health(self) -> list[dict]:
        now = self._clock()
        with self._lock:
            return [{"proxy": s.url, "healthy": s.cooldown_until <= now, "ok": s.total_ok,
                     "failed": s.total_failed} for s in self._states]
