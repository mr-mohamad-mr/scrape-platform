from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from scrapeplatform.store import JobStore


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def store(clock: FakeClock):
    s = JobStore(":memory:", clock=clock)
    yield s
    s.close()


@pytest.fixture(autouse=True)
def _loopback_bypasses_env_proxy(monkeypatch):
    """Keep local-server tests hermetic: httpx honours HTTP(S)_PROXY, which would
    otherwise route 127.0.0.1 test servers through a corporate/CI proxy."""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
