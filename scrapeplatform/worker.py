"""Worker runtime: leases jobs and processes them concurrently.

Many worker processes can share one store; each runs ``concurrency`` jobs at a
time. Store calls are blocking (SQLite) and are pushed to a thread so the event
loop stays free for network I/O.
"""
from __future__ import annotations

import asyncio
import logging
import socket
import uuid
from dataclasses import dataclass, field

from .backoff import BackoffPolicy, is_retryable_status, parse_retry_after
from .fetcher import Fetcher, FetchError
from urllib.parse import urlsplit

from .extract import extract
from .models import Lease
from .ratelimit import DomainRateLimiter
from .robots import RobotsCache
from .store import JobStore, StaleLeaseError

log = logging.getLogger("scrapeplatform.worker")


@dataclass
class WorkerStats:
    processed: int = 0
    succeeded: int = 0
    retried: int = 0
    failed: int = 0
    stale: int = 0


@dataclass
class Worker:
    store: JobStore
    fetcher: Fetcher
    concurrency: int = 8
    lease_s: float = 60.0
    poll_interval_s: float = 0.5
    heartbeat_s: float = 5.0
    backoff: BackoffPolicy = field(default_factory=BackoffPolicy)
    limiter: DomainRateLimiter | None = None
    robots: RobotsCache | None = None
    max_retry_after_s: float = 3600.0  # ceiling on a server-requested Retry-After wait
    worker_id: str = field(default_factory=lambda: f"{socket.gethostname()}-{uuid.uuid4().hex[:6]}")
    stats: WorkerStats = field(default_factory=WorkerStats)

    def __post_init__(self) -> None:
        if self.concurrency < 1:
            raise ValueError("concurrency must be >= 1")
        self._sem = asyncio.Semaphore(self.concurrency)
        self._inflight: set[asyncio.Task] = set()
        self._stop = asyncio.Event()

    # ------------------------------------------------------------ processing
    async def _process(self, lease: Lease) -> None:
        job, token = lease.job, lease.token
        self.stats.processed += 1
        try:
            url = str(job.spec.url)
            if self.robots is not None and not await self.robots.allowed(url):
                await self._fail(lease, "blocked by robots.txt", retryable=False)
                return
            if self.limiter is not None:
                await self.limiter.acquire(urlsplit(url).netloc)
            try:
                fetched = await self.fetcher.fetch(job.spec)
            except FetchError as exc:
                await self._fail(lease, str(exc), retryable=exc.retryable)
                return
            except Exception as exc:  # bug in a fetcher/extractor: don't retry forever
                log.exception("unexpected error on job %s", job.id)
                await self._fail(lease, f"internal: {type(exc).__name__}: {exc}", retryable=False)
                return

            if fetched.status_code >= 400:
                # Honour the server's Retry-After (429/503) instead of retrying sooner.
                wait = parse_retry_after(fetched.headers.get("retry-after"))
                await self._fail(lease, f"HTTP {fetched.status_code}",
                                 retryable=is_retryable_status(fetched.status_code),
                                 min_delay_s=min(wait, self.max_retry_after_s) if wait else 0.0)
                return
            meta: dict = {}
            if job.spec.extract:
                meta["extracted"] = extract(fetched.body, job.spec.extract)
            await asyncio.to_thread(self.store.complete, job.id, token, fetched, self.worker_id, meta)
            self.stats.succeeded += 1
            log.info("job_succeeded", extra={"event": "job_succeeded", "job_id": job.id,
                                             "worker_id": self.worker_id, "attempt": job.attempts,
                                             "status": fetched.status_code})
        except StaleLeaseError:
            # Lease expired and job was reclaimed or cancelled: drop our result.
            self.stats.stale += 1
            log.warning("stale lease for job %s, result discarded", job.id,
                        extra={"event": "job_stale_lease", "job_id": job.id, "worker_id": self.worker_id})
        finally:
            self._sem.release()

    async def _fail(self, lease: Lease, error: str, *, retryable: bool, min_delay_s: float = 0.0) -> None:
        delay = max(self.backoff.delay(lease.job.attempts), min_delay_s)
        job = await asyncio.to_thread(self.store.fail, lease.job.id, lease.token, error,
                                      retryable=retryable, retry_in_s=delay)
        if job.status.value == "queued":
            self.stats.retried += 1
            outcome = "job_retry_scheduled"
        else:
            self.stats.failed += 1
            outcome = "job_failed"
        # Error text goes in the log message/fields, never in a metric label.
        log.warning("%s: %s", outcome, error, extra={
            "event": outcome, "job_id": lease.job.id, "worker_id": self.worker_id,
            "attempt": lease.job.attempts, "retryable": retryable,
            "retry_in_s": round(delay, 3) if outcome == "job_retry_scheduled" else None})

    # ------------------------------------------------------------- heartbeat
    def _beat(self, stopped: bool = False) -> None:
        st = self.stats
        self.store.heartbeat(self.worker_id, concurrency=self.concurrency, inflight=len(self._inflight),
                             processed=st.processed, succeeded=st.succeeded, retried=st.retried,
                             failed=st.failed, stale=st.stale, stopped=stopped)

    async def heartbeat(self, stopped: bool = False) -> None:
        """Publish liveness + counters for the dashboard. Never fails the worker."""
        try:
            await asyncio.to_thread(self._beat, stopped)
        except Exception:  # monitoring must not take the worker down
            log.exception("heartbeat failed for %s", self.worker_id)

    # ------------------------------------------------------------------ loop
    async def run_once(self) -> int:
        """Lease as many jobs as there are free slots and start them. Returns count."""
        free = 0
        while not self._sem.locked():
            await self._sem.acquire()
            free += 1
        leases = await asyncio.to_thread(self.store.lease, self.worker_id, free, self.lease_s) if free else []
        for _ in range(free - len(leases)):
            self._sem.release()
        for lease in leases:
            t = asyncio.create_task(self._process(lease))
            self._inflight.add(t)
            t.add_done_callback(self._inflight.discard)
        return len(leases)

    async def drain(self) -> None:
        """Wait for in-flight jobs to finish."""
        while self._inflight:
            await asyncio.gather(*list(self._inflight), return_exceptions=True)

    async def run_until_idle(self, max_rounds: int = 10_000) -> WorkerStats:
        """Process until the queue has nothing ready (used by tests and one-shot CLI)."""
        for _ in range(max_rounds):
            started = await self.run_once()
            if started == 0 and not self._inflight:
                break
            if self._inflight:
                await asyncio.wait(list(self._inflight), return_when=asyncio.FIRST_COMPLETED)
        await self.drain()
        await self.heartbeat()
        return self.stats

    async def run_forever(self) -> None:
        log.info("worker %s started (concurrency=%d)", self.worker_id, self.concurrency)
        loop = asyncio.get_running_loop()
        next_beat = 0.0
        while not self._stop.is_set():
            if loop.time() >= next_beat:
                await self.heartbeat()
                next_beat = loop.time() + self.heartbeat_s
            await asyncio.to_thread(self.store.reap_expired)
            started = await self.run_once()
            if started == 0:
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=self.poll_interval_s)
                except asyncio.TimeoutError:
                    pass
        await self.drain()
        await self.heartbeat(stopped=True)
        log.info("worker %s stopped", self.worker_id)

    def stop(self) -> None:
        self._stop.set()
