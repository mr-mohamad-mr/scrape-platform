import threading

import pytest

from scrapeplatform.models import FetchResult, JobSpec, JobStatus
from scrapeplatform.store import DuplicateJobError, JobStore, StaleLeaseError


def spec(**kw):
    return JobSpec(url=kw.pop("url", "https://example.com/"), **kw)


def ok(url="https://example.com/"):
    return FetchResult(status_code=200, url=url, body="<html>hi</html>", elapsed_ms=5)


def test_enqueue_and_get(store):
    job = store.enqueue(spec(priority=5, tags=["a"]))
    assert job.status is JobStatus.QUEUED and job.attempts == 0
    got = store.get(job.id)
    assert got.spec.priority == 5 and got.spec.tags == ["a"]


def test_get_missing_returns_none(store):
    assert store.get("nope") is None
    assert store.get_result("nope") is None


def test_lease_orders_by_priority_then_fifo(store, clock):
    low = store.enqueue(spec(priority=0))
    clock.advance(1)
    high = store.enqueue(spec(priority=10))
    clock.advance(1)
    low2 = store.enqueue(spec(priority=0))
    ids = [l.job.id for l in store.lease("w", limit=3)]
    assert ids == [high.id, low.id, low2.id]


def test_lease_marks_running_and_counts_attempt(store):
    store.enqueue(spec())
    [lease] = store.lease("w1", limit=5, lease_s=30)
    assert lease.job.status is JobStatus.RUNNING
    assert lease.job.attempts == 1 and lease.job.lease_owner == "w1"
    assert store.lease("w2") == []


def test_delayed_job_not_leased_until_due(store, clock):
    store.enqueue(spec(), delay_s=60)
    assert store.lease("w") == []
    clock.advance(61)
    assert len(store.lease("w")) == 1


def test_complete_stores_result(store):
    store.enqueue(spec())
    [lease] = store.lease("w")
    res = store.complete(lease.job.id, lease.token, ok(), "w")
    assert res.status_code == 200 and res.content_length == len("<html>hi</html>")
    assert store.get(lease.job.id).status is JobStatus.SUCCEEDED
    assert store.get_result(lease.job.id).body == "<html>hi</html>"


def test_wrong_token_rejected(store):
    store.enqueue(spec())
    [lease] = store.lease("w")
    with pytest.raises(StaleLeaseError):
        store.complete(lease.job.id, "bogus", ok(), "w")
    with pytest.raises(StaleLeaseError):
        store.fail(lease.job.id, "bogus", "x", retryable=True)


def test_retryable_failure_requeues_with_delay(store, clock):
    store.enqueue(spec(max_attempts=3))
    [lease] = store.lease("w")
    job = store.fail(lease.job.id, lease.token, "HTTP 503", retryable=True, retry_in_s=30)
    assert job.status is JobStatus.QUEUED and job.last_error == "HTTP 503"
    assert store.lease("w") == []
    clock.advance(31)
    [again] = store.lease("w")
    assert again.job.attempts == 2


def test_failure_after_max_attempts_is_dead_lettered(store):
    store.enqueue(spec(max_attempts=2))
    for _ in range(2):
        [lease] = store.lease("w")
        job = store.fail(lease.job.id, lease.token, "boom", retryable=True)
    assert job.status is JobStatus.FAILED and job.attempts == 2


def test_permanent_failure_skips_retries(store):
    store.enqueue(spec(max_attempts=5))
    [lease] = store.lease("w")
    job = store.fail(lease.job.id, lease.token, "HTTP 404", retryable=False)
    assert job.status is JobStatus.FAILED and job.attempts == 1


def test_expired_lease_is_reclaimed_and_old_token_fenced(store, clock):
    store.enqueue(spec(max_attempts=3))
    [first] = store.lease("w1", lease_s=10)
    clock.advance(11)
    assert store.reap_expired() == 1
    [second] = store.lease("w2", lease_s=10)
    assert second.job.id == first.job.id and second.job.attempts == 2
    with pytest.raises(StaleLeaseError):
        store.complete(first.job.id, first.token, ok(), "w1")
    store.complete(second.job.id, second.token, ok(), "w2")
    assert store.get_result(first.job.id).worker_id == "w2"


def test_expired_lease_on_last_attempt_fails(store, clock):
    store.enqueue(spec(max_attempts=1))
    store.lease("w", lease_s=5)
    clock.advance(6)
    store.reap_expired()
    [job] = store.list_jobs()
    assert job.status is JobStatus.FAILED and job.last_error == "lease expired"


def test_extend_lease(store, clock):
    store.enqueue(spec())
    [lease] = store.lease("w", lease_s=10)
    clock.advance(8)
    store.extend_lease(lease.job.id, lease.token, 30)
    clock.advance(10)
    assert store.reap_expired() == 0
    with pytest.raises(StaleLeaseError):
        store.extend_lease(lease.job.id, "bogus", 30)


def test_dedup_key_blocks_active_duplicates_only(store):
    a = store.enqueue(spec(dedup_key="k1"))
    with pytest.raises(DuplicateJobError) as e:
        store.enqueue(spec(dedup_key="k1"))
    assert e.value.existing_id == a.id
    [lease] = store.lease("w")
    store.complete(lease.job.id, lease.token, ok(), "w")
    assert store.enqueue(spec(dedup_key="k1")).id != a.id


def test_cancel_queued_and_running(store):
    q = store.enqueue(spec())
    assert store.cancel(q.id).status is JobStatus.CANCELLED
    r = store.enqueue(spec())
    [lease] = store.lease("w")
    store.cancel(r.id)
    with pytest.raises(StaleLeaseError):
        store.complete(r.id, lease.token, ok(), "w")


def test_list_and_stats(store):
    for _ in range(3):
        store.enqueue(spec())
    [lease] = store.lease("w")
    store.complete(lease.job.id, lease.token, ok(), "w")
    assert len(store.list_jobs(JobStatus.QUEUED)) == 2
    assert len(store.list_jobs(limit=1)) == 1
    st = store.stats()
    assert st.total == 3 and st.by_status["succeeded"] == 1 and st.results == 1


def test_concurrent_lease_never_double_assigns(tmp_path):
    s = JobStore(str(tmp_path / "q.db"))
    for _ in range(200):
        s.enqueue(spec())
    seen: list[str] = []
    lock = threading.Lock()

    def grab(n):
        while True:
            got = s.lease(f"w{n}", limit=3)
            if not got:
                return
            with lock:
                seen.extend(l.job.id for l in got)

    threads = [threading.Thread(target=grab, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(seen) == 200 and len(set(seen)) == 200
    s.close()


def test_persists_across_reopen(tmp_path):
    path = str(tmp_path / "p.db")
    s = JobStore(path)
    job = s.enqueue(spec())
    s.close()
    s2 = JobStore(path)
    assert s2.get(job.id).status is JobStatus.QUEUED
    s2.close()


@pytest.mark.parametrize("limit", [0, -1])
def test_lease_with_non_positive_limit_returns_nothing_and_leaves_job_queued(store, limit):
    job = store.enqueue(spec())
    assert store.lease("w1", limit=limit) == []
    assert store.get(job.id).status is JobStatus.QUEUED and store.get(job.id).attempts == 0
