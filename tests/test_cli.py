"""Tests for the `python -m scrapeplatform.cli` entry point (argument wiring only)."""
import asyncio

import pytest

from scrapeplatform import cli


def test_api_role_serves_app_with_host_and_port(tmp_path, monkeypatch):
    calls = {}

    def fake_run(app, host, port):
        calls.update(app=app, host=host, port=port)

    monkeypatch.setattr("uvicorn.run", fake_run)
    cli.main(["api", "--db", str(tmp_path / "c.db"), "--host", "127.0.0.1", "--port", "9123"])
    assert calls["host"] == "127.0.0.1"
    assert calls["port"] == 9123
    assert calls["app"].title


def test_api_role_defaults(tmp_path, monkeypatch):
    calls = {}
    monkeypatch.setattr("uvicorn.run", lambda app, host, port: calls.update(host=host, port=port))
    cli.main(["api", "--db", str(tmp_path / "c.db")])
    assert (calls["host"], calls["port"]) == ("0.0.0.0", 8000)


def test_db_defaults_to_env_var(tmp_path, monkeypatch):
    db = tmp_path / "from_env.db"
    monkeypatch.setenv("SCRAPE_DB", str(db))
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: None)
    # The default is read when main() builds its parser, so the env var must be honoured.
    cli.main(["api"])
    assert db.exists()


def test_scheduler_role_ticks_until_interrupted(tmp_path, monkeypatch):
    ticks = []

    class FakeScheduler:
        def __init__(self, store):
            self.store = store

        def tick(self):
            ticks.append(1)

    real_sleep = asyncio.sleep

    async def fake_sleep(_seconds):
        if len(ticks) >= 2:
            raise KeyboardInterrupt
        await real_sleep(0)

    monkeypatch.setattr("scrapeplatform.scheduler.Scheduler", FakeScheduler)
    monkeypatch.setattr(cli.asyncio, "sleep", fake_sleep)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["scheduler", "--db", str(tmp_path / "s.db")])
    assert len(ticks) >= 2


def _patch_worker(monkeypatch, seen):
    class FakeWorker:
        def __init__(self, store, fetcher, concurrency, limiter, robots):
            seen.update(concurrency=concurrency, limiter=limiter, robots=robots, fetcher=fetcher)
            self.stopped = False

        def stop(self):
            self.stopped = True

        async def run_forever(self):
            seen["ran"] = True

    monkeypatch.setattr(cli, "Worker", FakeWorker)


def test_worker_role_plain(tmp_path, monkeypatch):
    seen = {}
    _patch_worker(monkeypatch, seen)
    cli.main(["worker", "--db", str(tmp_path / "w.db"), "--concurrency", "3"])
    assert seen["ran"]
    assert seen["concurrency"] == 3
    assert seen["limiter"] is None
    assert seen["robots"] is None


def test_worker_role_with_rate_robots_and_proxies(tmp_path, monkeypatch):
    seen = {}
    _patch_worker(monkeypatch, seen)
    cli.main([
        "worker", "--db", str(tmp_path / "w.db"),
        "--rate", "2.5", "--burst", "4", "--respect-robots",
        "--proxy", "http://p1.local:8080", "--proxy", "http://p2.local:8080",
    ])
    assert seen["limiter"] is not None
    assert seen["robots"] is not None
    assert seen["ran"]


def test_unknown_role_is_rejected(tmp_path):
    with pytest.raises(SystemExit):
        cli.main(["bogus", "--db", str(tmp_path / "x.db")])
