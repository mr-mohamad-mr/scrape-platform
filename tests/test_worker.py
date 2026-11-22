import asyncio

import httpx
import pytest

from scrapeplatform.backoff import BackoffPolicy
from scrapeplatform.fetcher import FetchError, HttpxFetcher
from scrapeplatform.models import FetchResult, JobSpec, JobStatus
from scrapeplatform.store import JobStore
from scrapeplatform.worker import Worker

NO_WAIT = BackoffPolicy(base_s=0, cap_s=0, jitter=False)


def mock_fetcher(handler):
    return HttpxFetcher(transport=httpx.MockTransport(handler))


async def test_worker_fetches_and_stores_results(store):
    def handler(req: httpx.Request):
        return httpx.Response(200, text=f"page {req.url.path}", headers={"X-Test": "1"})

    ids = [store.enqueue(JobSpec(url=f"https://site.test/p{i}")).id for i in range(10)]
    w = Worker(store, mock_fetcher(handler), concurrency=4, backoff=NO_WAIT)
    stats = await w.run_until_idle()
    assert stats.succeeded == 10 and stats.failed == 0
    res = store.get_result(ids[3])
    assert res.body == "page /p3" and res.headers["x-test"] == "1"


async def test_custom_headers_and_user_agent_sent(store):
    seen = {}

    def handler(req):
        seen.update(req.headers)
        return httpx.Response(200, text="ok")

    store.enqueue(JobSpec(url="https://site.test/", headers={"Accept-Language": "en-GB"}))
    await Worker(store, mock_fetcher(handler), backoff=NO_WAIT).run_until_idle()
    assert seen["accept-language"] == "en-GB"
    assert seen["user-agent"].startswith("scrape-platform/")


async def test_retryable_status_then_success(store):
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(503) if calls["n"] < 3 else httpx.Response(200, text="finally")

    job = store.enqueue(JobSpec(url="https://flaky.test/", max_attempts=5))
    stats = await Worker(store, mock_fetcher(handler), backoff=NO_WAIT).run_until_idle()
    assert stats.retried == 2 and stats.succeeded == 1
    assert store.get(job.id).attempts == 3
    assert store.get_result(job.id).body == "finally"


async def test_permanent_4xx_not_retried(store):
    job = store.enqueue(JobSpec(url="https://site.test/missing", max_attempts=5))
    stats = await Worker(store, mock_fetcher(lambda r: httpx.Response(404)), backoff=NO_WAIT).run_until_idle()
    j = store.get(job.id)
    assert stats.failed == 1 and j.status is JobStatus.FAILED and j.attempts == 1 and j.last_error == "HTTP 404"


async def test_network_error_retried_until_exhausted(store):
    def handler(req):
        raise httpx.ConnectError("refused", request=req)

    job = store.enqueue(JobSpec(url="https://down.test/", max_attempts=3))
    stats = await Worker(store, mock_fetcher(handler), backoff=NO_WAIT).run_until_idle()
    j = store.get(job.id)
    assert j.status is JobStatus.FAILED and j.attempts == 3 and "ConnectError" in j.last_error
    assert stats.retried == 2 and stats.failed == 1


async def test_unexpected_exception_fails_without_retry(store):
    class Broken:
        async def fetch(self, spec):
            raise RuntimeError("bug")

    job = store.enqueue(JobSpec(url="https://x.test/", max_attempts=5))
    await Worker(store, Broken(), backoff=NO_WAIT).run_until_idle()
    j = store.get(job.id)
    assert j.status is JobStatus.FAILED and j.attempts == 1 and j.last_error.startswith("internal:")


async def test_concurrency_limit_respected(store):
    active = {"now": 0, "peak": 0}

    class Slow:
        async def fetch(self, spec):
            active["now"] += 1
            active["peak"] = max(active["peak"], active["now"])
            await asyncio.sleep(0.01)
            active["now"] -= 1
            return FetchResult(status_code=200, url=str(spec.url), body="x")

    for i in range(20):
        store.enqueue(JobSpec(url=f"https://s.test/{i}"))
    stats = await Worker(store, Slow(), concurrency=5, backoff=NO_WAIT).run_until_idle()
    assert stats.succeeded == 20
    assert active["peak"] == 5


async def test_multiple_workers_share_queue_without_duplicates(tmp_path):
    store = JobStore(str(tmp_path / "shared.db"))
    handled: list[str] = []

    class Rec:
        async def fetch(self, spec):
            handled.append(str(spec.url))
            await asyncio.sleep(0.001)
            return FetchResult(status_code=200, url=str(spec.url), body="x")

    for i in range(60):
        store.enqueue(JobSpec(url=f"https://s.test/{i}"))
    workers = [Worker(store, Rec(), concurrency=4, backoff=NO_WAIT, worker_id=f"w{i}") for i in range(3)]
    await asyncio.gather(*(w.run_until_idle() for w in workers))
    assert len(handled) == 60 and len(set(handled)) == 60
    assert store.stats().by_status["succeeded"] == 60
    assert sum(w.stats.succeeded for w in workers) == 60
    assert all(w.stats.succeeded > 0 for w in workers)
    store.close()


async def test_stale_lease_result_discarded(store, clock):
    store.enqueue(JobSpec(url="https://s.test/"))
    w = Worker(store, mock_fetcher(lambda r: httpx.Response(200, text="late")), backoff=NO_WAIT)
    [lease] = store.lease(w.worker_id, lease_s=1)
    store.cancel(lease.job.id)
    await w._sem.acquire()  # mimic run_once bookkeeping
    await w._process(lease)
    assert w.stats.stale == 1 and store.get_result(lease.job.id) is None


async def test_run_forever_stops_gracefully(store):
    for i in range(5):
        store.enqueue(JobSpec(url=f"https://s.test/{i}"))
    w = Worker(store, mock_fetcher(lambda r: httpx.Response(200, text="ok")),
               poll_interval_s=0.01, backoff=NO_WAIT)
    task = asyncio.create_task(w.run_forever())
    for _ in range(200):
        if store.stats().by_status["succeeded"] == 5:
            break
        await asyncio.sleep(0.01)
    w.stop()
    await asyncio.wait_for(task, timeout=2)
    assert store.stats().by_status["succeeded"] == 5


async def test_fetcher_wraps_timeouts():
    def handler(req):
        raise httpx.ReadTimeout("slow", request=req)

    f = mock_fetcher(handler)
    with pytest.raises(FetchError):
        await f.fetch(JobSpec(url="https://slow.test/"))
    await f.aclose()


def test_invalid_concurrency(store):
    with pytest.raises(ValueError):
        Worker(store, mock_fetcher(lambda r: httpx.Response(200)), concurrency=0)
