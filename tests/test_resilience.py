"""Retry-After handling (RFC 9110) and redrive of dead-lettered jobs."""
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from scrapeplatform.api import create_app
from scrapeplatform.backoff import BackoffPolicy, parse_retry_after
from scrapeplatform.fetcher import HttpxFetcher
from scrapeplatform.models import JobSpec, JobStatus
from scrapeplatform.store import DuplicateJobError
from scrapeplatform.worker import Worker

NO_WAIT = BackoffPolicy(base_s=0, cap_s=0, jitter=False)
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.mark.parametrize("value,expected", [
    ("120", 120.0), (" 7 ", 7.0), ("0", 0.0),
    ("Thu, 01 Jan 2026 00:01:30 GMT", 90.0),
    ("Wed, 31 Dec 2025 23:00:00 GMT", 0.0),  # in the past: no extra wait
    (None, None), ("", None), ("soon", None), ("-5", None), ("1.5", None), ("¹", None),
])
def test_parse_retry_after(value, expected):
    assert parse_retry_after(value, now=NOW) == expected


async def test_worker_waits_at_least_retry_after(store, clock):
    job = store.enqueue(JobSpec(url="https://busy.test/", max_attempts=3))
    f = HttpxFetcher(transport=httpx.MockTransport(lambda r: httpx.Response(429, headers={"Retry-After": "120"})))
    w = Worker(store, f, backoff=NO_WAIT)   # backoff alone would retry immediately
    await w.run_once()
    await w.drain()
    j = store.get(job.id)
    assert j.status is JobStatus.QUEUED
    assert j.available_at - clock.now == timedelta(seconds=120)


async def test_retry_after_is_capped(store, clock):
    job = store.enqueue(JobSpec(url="https://busy.test/", max_attempts=3))
    f = HttpxFetcher(transport=httpx.MockTransport(lambda r: httpx.Response(503, headers={"Retry-After": "999999"})))
    w = Worker(store, f, backoff=NO_WAIT, max_retry_after_s=600)
    await w.run_once()
    await w.drain()
    assert store.get(job.id).available_at - clock.now == timedelta(seconds=600)


def test_store_requeue_failed_and_cancelled(store):
    a = store.enqueue(JobSpec(url="https://x.test/a", max_attempts=1))
    [lease] = store.lease("w1")
    store.fail(a.id, lease.token, "HTTP 500", retryable=True)
    assert store.get(a.id).status is JobStatus.FAILED
    again = store.requeue(a.id)
    assert again.status is JobStatus.QUEUED and again.attempts == 0 and again.last_error is None
    b = store.enqueue(JobSpec(url="https://x.test/b"))
    store.cancel(b.id)
    assert store.requeue(b.id).status is JobStatus.QUEUED
    assert store.requeue(b.id) is None          # already queued
    assert store.requeue("missing") is None


def test_requeue_respects_dedup(store):
    a = store.enqueue(JobSpec(url="https://x.test/", dedup_key="k"))
    store.cancel(a.id)
    b = store.enqueue(JobSpec(url="https://x.test/", dedup_key="k"))
    with pytest.raises(DuplicateJobError) as ei:
        store.requeue(a.id)
    assert ei.value.existing_id == b.id


def test_retry_endpoint(store):
    c = TestClient(create_app(store))
    jid = c.post("/jobs", json={"url": "https://x.test/"}).json()["id"]
    assert c.post(f"/jobs/{jid}/retry").status_code == 409          # still queued
    c.post(f"/jobs/{jid}/cancel")
    r = c.post(f"/jobs/{jid}/retry")
    assert r.status_code == 200 and r.json()["status"] == "queued"
    assert c.post("/jobs/nope/retry").status_code == 404


def test_queue_lag_in_stats_and_metrics(store, clock):
    store.enqueue(JobSpec(url="https://x.test/1"))
    store.enqueue(JobSpec(url="https://x.test/2"), delay_s=3600)   # not ready: ignored
    clock.advance(42)
    assert store.stats().oldest_ready_age_s == pytest.approx(42)
    body = TestClient(create_app(store)).get("/metrics").text
    assert "scrape_queue_oldest_ready_age_seconds 42.000" in body
