"""Entry points: `python -m scrapeplatform.cli api|worker`."""
from __future__ import annotations

import argparse
import asyncio
import os
import signal

from .observability import configure_logging
from .fetcher import HttpxFetcher
from .netguard import UrlGuard
from .proxy import ProxyPool
from .ratelimit import DomainRateLimiter
from .robots import RobotsCache
from .store import JobStore
from .worker import Worker


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="scrapeplatform")
    p.add_argument("role", choices=["api", "worker", "scheduler"])
    p.add_argument("--db", default=os.environ.get("SCRAPE_DB", "scrape.db"))
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--concurrency", type=int, default=int(os.environ.get("SCRAPE_CONCURRENCY", "8")))
    p.add_argument("--proxy", action="append", default=[], help="proxy URL, repeatable")
    p.add_argument("--rate", type=float, default=None, help="max requests/second per domain")
    p.add_argument("--burst", type=int, default=1)
    p.add_argument("--respect-robots", action="store_true")
    a = p.parse_args(argv)
    log_format = os.environ.get("LOG_FORMAT", "text")
    configure_logging(os.environ.get("LOG_LEVEL", "INFO"), log_format)
    store = JobStore(a.db)

    if a.role == "api":
        import uvicorn

        from .api import create_app

        # In JSON mode keep uvicorn on our handler so every line is one JSON object.
        extra = {"log_config": None} if log_format.lower() == "json" else {}
        uvicorn.run(create_app(store), host=a.host, port=a.port, **extra)
        return

    if a.role == "scheduler":
        from .scheduler import Scheduler

        sched = Scheduler(store)

        async def tick_loop() -> None:
            while True:
                await asyncio.to_thread(sched.tick)
                await asyncio.sleep(1.0)

        asyncio.run(tick_loop())
        return

    async def run() -> None:
        pool = ProxyPool(a.proxy) if a.proxy else None
        # SSRF guard is on by default; SCRAPE_ALLOWED_HOSTS / SCRAPE_ALLOW_PRIVATE relax it.
        fetcher = HttpxFetcher(proxies=pool, guard=UrlGuard.from_env(dict(os.environ)))
        worker = Worker(store, fetcher, concurrency=a.concurrency,
                        limiter=DomainRateLimiter(a.rate, a.burst) if a.rate else None,
                        robots=RobotsCache(fetcher) if a.respect_robots else None)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, worker.stop)
        try:
            await worker.run_forever()
        finally:
            await fetcher.aclose()

    asyncio.run(run())


if __name__ == "__main__":
    main()
