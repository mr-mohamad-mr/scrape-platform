"""Entry points: `python -m scrapeplatform.cli api|worker`."""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal

from .fetcher import HttpxFetcher
from .store import JobStore
from .worker import Worker


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="scrapeplatform")
    p.add_argument("role", choices=["api", "worker"])
    p.add_argument("--db", default=os.environ.get("SCRAPE_DB", "scrape.db"))
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--concurrency", type=int, default=int(os.environ.get("SCRAPE_CONCURRENCY", "8")))
    a = p.parse_args(argv)
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    store = JobStore(a.db)

    if a.role == "api":
        import uvicorn

        from .api import create_app

        uvicorn.run(create_app(store), host=a.host, port=a.port)
        return

    async def run() -> None:
        fetcher = HttpxFetcher()
        worker = Worker(store, fetcher, concurrency=a.concurrency)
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
