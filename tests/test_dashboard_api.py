"""Stage 3: monitoring endpoints, worker heartbeats and the served dashboard."""
import re

import pytest
from fastapi.testclient import TestClient

from scrapeplatform.api import DASHBOARD_DIR, create_app
from scrapeplatform.models import FetchResult, JobSpec
from scrapeplatform.worker import Worker


@pytest.fixture
def client(store):
    return TestClient(create_app(store))


def _beat(store, wid="w1", **kw):
    base = dict(concurrency=4, inflight=1, processed=10, succeeded=8, retried=1, failed=1, stale=0)
    base.update(kw)
    store.heartbeat(wid, **base)


# ------------------------------------------------------------- heartbeats
def test_heartbeat_upsert_keeps_started_at(store, clock):
    _beat(store)
    first = store.list_workers()[0]
    clock.advance(10)
    _beat(store, processed=20)
    w = store.list_workers()[0]
    assert len(store.list_workers()) == 1
    assert w.started_at == first.started_at and w.last_seen > first.last_seen
    assert w.processed == 20 and w.alive


def test_worker_goes_lost_after_silence(store, clock):
    _beat(store)
    clock.advance(31)
    w = store.list_workers(alive_within_s=30)[0]
    assert not w.alive and not w.stopped


def test_stopped_worker_is_not_alive(store):
    _beat(store, stopped=True)
    w = store.list_workers()[0]
    assert w.stopped and not w.alive


def test_long_gone_workers_are_hidden(store, clock):
    _beat(store, "old")
    clock.advance(4000)
    _beat(store, "new")
    assert [w.id for w in store.list_workers()] == ["new"]


class OkFetcher:
    async def fetch(self, spec: JobSpec) -> FetchResult:
        return FetchResult(status_code=200, url=str(spec.url), body="<h1>x</h1>", elapsed_ms=12.0)


async def test_worker_publishes_heartbeat_after_run(store):
    for i in range(3):
        store.enqueue(JobSpec(url=f"https://example.com/{i}"))
    w = Worker(store, OkFetcher(), concurrency=2, worker_id="wk-1")
    await w.run_until_idle()
    info = {x.id: x for x in store.list_workers()}["wk-1"]
    assert info.succeeded == 3 and info.processed == 3 and info.inflight == 0 and info.concurrency == 2


async def test_heartbeat_failure_never_crashes_worker(store):
    w = Worker(store, OkFetcher(), worker_id="wk-2")

    def boom(*a, **k):
        raise RuntimeError("db gone")

    store.heartbeat = boom  # type: ignore[method-assign]
    await w.heartbeat()  # must swallow


async def test_run_forever_beats_and_marks_stopped(store):
    import asyncio
    w = Worker(store, OkFetcher(), worker_id="wk-3", poll_interval_s=0.01)
    task = asyncio.create_task(w.run_forever())
    for _ in range(100):
        await asyncio.sleep(0.01)
        if store.list_workers():
            break
    assert store.list_workers()[0].alive
    w.stop()
    await task
    assert store.list_workers()[0].stopped


# ------------------------------------------------------------- timeseries
def _finish(store, n_ok, n_bad, elapsed=(100.0,)):
    for i in range(n_ok + n_bad):
        store.enqueue(JobSpec(url=f"https://e.com/{i}-{id(store)}", max_attempts=1))
    leases = store.lease("w", n_ok + n_bad)
    for i, l in enumerate(leases):
        if i < n_ok:
            store.complete(l.job.id, l.token, FetchResult(status_code=200, url="u", body="",
                                                          elapsed_ms=elapsed[i % len(elapsed)]), "w")
        else:
            store.fail(l.job.id, l.token, "boom", retryable=False)


def test_timeseries_buckets_and_percentiles(store, clock):
    _finish(store, 4, 1, elapsed=(10.0, 20.0, 30.0, 400.0))
    clock.advance(120)
    _finish(store, 1, 2)
    ts = store.timeseries(5)
    assert len(ts.buckets) == 5 and ts.minutes == 5
    assert [b.succeeded for b in ts.buckets][-3:] == [4, 0, 1]
    assert [b.failed for b in ts.buckets][-3:] == [1, 0, 2]
    assert ts.latency_p50_ms == 30.0 and ts.latency_p95_ms == 400.0


def test_timeseries_window_excludes_old(store, clock):
    _finish(store, 3, 0)
    clock.advance(3600)
    ts = store.timeseries(10)
    assert sum(b.succeeded for b in ts.buckets) == 0 and ts.latency_p50_ms is None


def test_timeseries_rejects_bad_window(store):
    with pytest.raises(ValueError):
        store.timeseries(0)


# ------------------------------------------------------------------ search
def test_search_by_url_and_tag(store):
    store.enqueue(JobSpec(url="https://shop.example.com/a"))
    store.enqueue(JobSpec(url="https://news.example.org/b", tags=["daily-news"]))
    assert len(store.list_jobs(search="shop.")) == 1
    assert len(store.list_jobs(search="daily-news")) == 1
    assert len(store.list_jobs(search="example")) == 2


def test_search_escapes_like_wildcards(store):
    store.enqueue(JobSpec(url="https://a.com/x_y"))
    store.enqueue(JobSpec(url="https://a.com/xzy"))
    store.enqueue(JobSpec(url="https://a.com/100%25"))
    assert len(store.list_jobs(search="x_y")) == 1
    assert len(store.list_jobs(search="%")) == 1


# --------------------------------------------------------------------- API
def test_workers_endpoint(client, store):
    _beat(store, "api-w")
    r = client.get("/workers")
    assert r.status_code == 200 and r.json()[0]["id"] == "api-w" and r.json()[0]["alive"] is True


def test_timeseries_endpoint_and_validation(client):
    r = client.get("/stats/timeseries?minutes=15")
    assert r.status_code == 200 and len(r.json()["buckets"]) == 15
    assert client.get("/stats/timeseries?minutes=0").status_code == 422
    assert client.get("/stats/timeseries?minutes=5000").status_code == 422


def test_jobs_q_param(client):
    client.post("/jobs", json={"url": "https://alpha.com/"})
    client.post("/jobs", json={"url": "https://beta.com/"})
    r = client.get("/jobs", params={"q": "beta"})
    assert [j["spec"]["url"] for j in r.json()] == ["https://beta.com/"]
    assert client.get("/jobs", params={"q": "x" * 201}).status_code == 422


def test_metrics_include_workers(client, store):
    _beat(store, "m1")
    assert "scrape_workers_alive 1" in client.get("/metrics").text


def test_root_redirects_to_dashboard(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/dashboard/"


@pytest.mark.parametrize("path,ctype", [
    ("/dashboard/", "text/html"),
    ("/dashboard/app.js", "javascript"),
    ("/dashboard/lib.js", "javascript"),
    ("/dashboard/style.css", "text/css"),
])
def test_dashboard_assets_served(client, path, ctype):
    r = client.get(path)
    assert r.status_code == 200 and ctype in r.headers["content-type"]


def test_dashboard_missing_asset_404(client):
    assert client.get("/dashboard/nope.js").status_code == 404


def test_dashboard_html_wires_every_element_app_uses():
    """Every $("id") the app looks up must exist in index.html (catches renames)."""
    html = (DASHBOARD_DIR / "index.html").read_text()
    app = (DASHBOARD_DIR / "app.js").read_text()
    ids = set(re.findall(r'\$\("([\w-]+)"\)', app))
    assert ids, "no element lookups found"
    missing = [i for i in sorted(ids) if f'id="{i}"' not in html]
    assert not missing, missing
    for name in ["url", "priority", "max_attempts", "kind", "cadence", "sched_name", "rules"]:
        assert f'name="{name}"' in html


def test_dashboard_never_uses_innerhtml():
    """Scraped data is untrusted: the UI must render it as text only."""
    for f in ("app.js", "lib.js"):
        src = (DASHBOARD_DIR / f).read_text()
        assert "innerHTML" not in src.replace("never innerHTML", "")
        assert "outerHTML" not in src and "insertAdjacentHTML" not in src and "eval(" not in src


def test_dashboard_endpoints_used_by_app_exist(client):
    """The calls app.js makes on every refresh all answer 200."""
    for path in ["/healthz", "/stats", "/stats/timeseries?minutes=60", "/workers",
                 "/jobs?limit=25&offset=0", "/schedules"]:
        assert client.get(path).status_code == 200, path
