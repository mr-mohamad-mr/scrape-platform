import pytest
from fastapi.testclient import TestClient

from scrapeplatform.api import create_app
from scrapeplatform.models import FetchResult


@pytest.fixture
def client(store):
    return TestClient(create_app(store))


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_create_and_get_job(client):
    r = client.post("/jobs", json={"url": "https://example.com/a", "priority": 3})
    assert r.status_code == 201
    job = r.json()
    assert job["status"] == "queued" and job["spec"]["priority"] == 3
    assert client.get(f"/jobs/{job['id']}").json()["id"] == job["id"]


@pytest.mark.parametrize("body", [
    {"url": "not-a-url"},
    {"url": "https://x.com", "method": "DELETE"},
    {"url": "https://x.com", "priority": 1000},
    {"url": "https://x.com", "max_attempts": 0},
])
def test_validation_errors(client, body):
    assert client.post("/jobs", json=body).status_code == 422


def test_duplicate_returns_409_with_existing_id(client):
    first = client.post("/jobs", json={"url": "https://x.com", "dedup_key": "d1"}).json()
    r = client.post("/jobs", json={"url": "https://x.com", "dedup_key": "d1"})
    assert r.status_code == 409 and r.json()["detail"]["existing_id"] == first["id"]


def test_batch_enqueue_reports_duplicates(client):
    r = client.post("/jobs/batch", json={"jobs": [
        {"url": "https://x.com/1", "dedup_key": "a"},
        {"url": "https://x.com/2", "dedup_key": "a"},
        {"url": "https://x.com/3"},
    ]})
    body = r.json()
    assert r.status_code == 201 and len(body["created"]) == 2 and len(body["duplicates"]) == 1


def test_list_filter_and_pagination(client):
    for i in range(5):
        client.post("/jobs", json={"url": f"https://x.com/{i}"})
    assert len(client.get("/jobs", params={"status": "queued"}).json()) == 5
    assert len(client.get("/jobs", params={"limit": 2}).json()) == 2
    assert client.get("/jobs", params={"status": "bogus"}).status_code == 422


def test_404s(client):
    assert client.get("/jobs/missing").status_code == 404
    assert client.get("/jobs/missing/result").status_code == 404
    assert client.post("/jobs/missing/cancel").status_code == 404


def test_result_flow(client, store):
    job = client.post("/jobs", json={"url": "https://x.com"}).json()
    assert client.get(f"/jobs/{job['id']}/result").json()["detail"] == "result not ready"
    [lease] = store.lease("w")
    store.complete(lease.job.id, lease.token, FetchResult(status_code=200, url="https://x.com/", body="ok"), "w")
    res = client.get(f"/jobs/{job['id']}/result").json()
    assert res["body"] == "ok" and res["worker_id"] == "w"


def test_cancel_then_conflict(client):
    job = client.post("/jobs", json={"url": "https://x.com"}).json()
    assert client.post(f"/jobs/{job['id']}/cancel").json()["status"] == "cancelled"
    assert client.post(f"/jobs/{job['id']}/cancel").status_code == 409


def test_delayed_job(client, store):
    client.post("/jobs", json={"url": "https://x.com", "delay_s": 120})
    assert store.lease("w") == []


def test_stats(client):
    client.post("/jobs", json={"url": "https://x.com"})
    s = client.get("/stats").json()
    assert s["total"] == 1 and s["by_status"]["queued"] == 1 and s["results"] == 0
