import json
import logging

import pytest
from fastapi.testclient import TestClient

from scrapeplatform.api import create_app
from scrapeplatform.observability import (HttpMetrics, JsonFormatter, RequestIdFilter,
                                          clean_request_id, configure_logging, request_id_var,
                                          status_class)


@pytest.fixture
def client(store):
    return TestClient(create_app(store))


def test_request_id_is_generated_and_echoed(client):
    r = client.get("/healthz")
    rid = r.headers["x-request-id"]
    assert len(rid) == 32 and rid.isalnum()
    assert client.get("/healthz").headers["x-request-id"] != rid


def test_safe_caller_request_id_is_kept(client):
    r = client.get("/healthz", headers={"X-Request-ID": "trace-abc.123_x"})
    assert r.headers["x-request-id"] == "trace-abc.123_x"


@pytest.mark.parametrize("raw", ["", "has space", "x" * 65, "evil\"quote", "new\\nline", "ünï"])
def test_unsafe_request_ids_are_replaced(raw):
    out = clean_request_id(raw)
    assert out != raw and len(out) == 32


def test_metrics_use_route_templates_not_raw_urls(client):
    job = client.post("/jobs", json={"url": "https://example.com/a"}).json()
    client.get(f"/jobs/{job['id']}")
    client.get("/jobs/does-not-exist")
    client.post("/jobs", json={"url": "not-a-url"})
    m = client.app.state.http_metrics
    assert m.count("GET", "/jobs/{job_id}", "2xx") == 1
    assert m.count("GET", "/jobs/{job_id}", "4xx") == 1
    assert m.count("POST", "/jobs", "2xx") == 1
    assert m.count("POST", "/jobs", "4xx") == 1
    text = client.get("/metrics").text
    assert job["id"] not in text and "does-not-exist" not in text
    assert 'scrape_http_requests_total{method="GET",route="/jobs/{job_id}",status_class="4xx"} 1' in text
    assert 'scrape_http_request_duration_seconds_count{method="POST",route="/jobs"} 2' in text


def test_unmatched_paths_share_one_series(client):
    client.get("/nope/1")
    client.get("/nope/2")
    assert client.app.state.http_metrics.count("GET", "<unmatched>", "4xx") == 2


def test_histogram_buckets_are_cumulative():
    m = HttpMetrics(buckets=(0.1, 1.0))
    for s in (0.05, 0.5, 2.0):
        m.observe("GET", "/x", 200, s)
    lines = m.render()
    assert 'scrape_http_request_duration_seconds_bucket{method="GET",route="/x",le="0.1"} 1' in lines
    assert 'scrape_http_request_duration_seconds_bucket{method="GET",route="/x",le="1"} 2' in lines
    assert 'scrape_http_request_duration_seconds_bucket{method="GET",route="/x",le="+Inf"} 3' in lines
    assert 'scrape_http_request_duration_seconds_sum{method="GET",route="/x"} 2.550000' in lines


def test_status_class():
    assert [status_class(c) for c in (101, 204, 302, 404, 503, 42)] == ["1xx", "2xx", "3xx", "4xx", "5xx", "other"]


def test_server_errors_are_counted_and_logged(store, caplog):
    app = create_app(store)

    @app.get("/boom")
    def boom():
        raise RuntimeError("kaboom")

    c = TestClient(app, raise_server_exceptions=False)
    with caplog.at_level(logging.WARNING, logger="scrapeplatform.http"):
        r = c.get("/boom", headers={"X-Request-ID": "req-500"})
    assert r.status_code == 500
    assert app.state.http_metrics.count("GET", "/boom", "5xx") == 1
    rec = [r for r in caplog.records if getattr(r, "event", None) == "http_request"][-1]
    assert rec.status == 500 and rec.route == "/boom"


def _record(msg="hello", **extra):
    rec = logging.LogRecord("scrapeplatform.test", logging.INFO, __file__, 1, msg, None, None)
    for k, v in extra.items():
        setattr(rec, k, v)
    return rec


def test_json_formatter_emits_one_object_with_extras_and_request_id():
    token = request_id_var.set("rid-1")
    try:
        rec = _record(event="job_succeeded", job_id="j1")
        RequestIdFilter().filter(rec)
    finally:
        request_id_var.reset(token)
    out = json.loads(JsonFormatter().format(rec))
    assert out["msg"] == "hello" and out["level"] == "info"
    assert out["request_id"] == "rid-1" and out["event"] == "job_succeeded" and out["job_id"] == "j1"
    assert out["ts"].endswith("+00:00")


def test_json_formatter_includes_exception():
    try:
        raise ValueError("bad")
    except ValueError:
        import sys
        rec = logging.LogRecord("x", logging.ERROR, __file__, 1, "oops", None, sys.exc_info())
    out = json.loads(JsonFormatter().format(rec))
    assert "ValueError: bad" in out["exc"] and "request_id" not in out


def test_configure_logging_json(capsys):
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    try:
        configure_logging("debug", "json")
        logging.getLogger("scrapeplatform.t").info("ready", extra={"event": "boot"})
        line = capsys.readouterr().err.strip().splitlines()[-1]
        assert json.loads(line)["event"] == "boot"
    finally:
        root.handlers[:] = saved_handlers
        root.setLevel(saved_level)


async def test_worker_logs_structured_job_events(store, caplog):
    import httpx

    from scrapeplatform.fetcher import HttpxFetcher
    from scrapeplatform.models import JobSpec
    from scrapeplatform.worker import Worker

    def handler(req):
        return httpx.Response(200 if req.url.path == "/ok" else 503, text="x")

    fetcher = HttpxFetcher(transport=httpx.MockTransport(handler))
    store.enqueue(JobSpec(url="https://example.com/ok"))
    store.enqueue(JobSpec(url="https://example.com/down", max_attempts=1))
    w = Worker(store, fetcher, concurrency=2)
    with caplog.at_level(logging.INFO, logger="scrapeplatform.worker"):
        await w.run_until_idle()
    await fetcher.aclose()
    events = sorted(getattr(r, "event", "") for r in caplog.records if getattr(r, "event", None))
    assert events == ["job_failed", "job_succeeded"]
