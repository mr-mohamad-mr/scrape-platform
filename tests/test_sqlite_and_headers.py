"""SQLite connection settings / schema versioning, and HTTP security headers."""
import pytest
from fastapi.testclient import TestClient

from scrapeplatform.api import create_app
from scrapeplatform.store import SCHEMA_VERSION, JobStore


def test_file_db_pragmas_and_schema_version(tmp_path):
    s = JobStore(str(tmp_path / "q.db"), busy_timeout_ms=2500)
    db = s._db
    assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert db.execute("PRAGMA synchronous").fetchone()[0] == 1          # NORMAL
    assert db.execute("PRAGMA busy_timeout").fetchone()[0] == 2500
    assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    s.close()
    JobStore(str(tmp_path / "q.db")).close()                             # reopen is idempotent


def test_refuses_database_from_a_newer_build(tmp_path):
    path = str(tmp_path / "q.db")
    s = JobStore(path)
    s._db.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
    s.close()
    with pytest.raises(RuntimeError, match="newer"):
        JobStore(path)


def test_lease_query_uses_ready_index(store):
    plan = " ".join(r[3] for r in store._db.execute(
        """EXPLAIN QUERY PLAN SELECT id FROM jobs WHERE status='queued' AND available_at <= ?
           ORDER BY priority DESC, available_at ASC, created_at ASC LIMIT 5""", ("2026",)))
    assert "ix_jobs_ready" in plan and "SCAN jobs" not in plan


def test_security_headers_on_api_and_dashboard(store):
    c = TestClient(create_app(store))
    for path in ("/healthz", "/dashboard/", "/jobs/missing"):
        h = c.get(path).headers
        assert h["x-content-type-options"] == "nosniff"
        assert h["x-frame-options"] == "DENY"
        assert h["referrer-policy"] == "no-referrer"
        assert "default-src 'self'" in h["content-security-policy"]
        assert "frame-ancestors 'none'" in h["content-security-policy"]
        assert h["x-request-id"]                                         # observability kept


def test_docs_page_keeps_working_without_strict_csp(store):
    r = TestClient(create_app(store)).get("/docs")
    assert r.status_code == 200 and "content-security-policy" not in r.headers


def test_job_filter_query_model(store):
    c = TestClient(create_app(store))
    for i in range(3):
        c.post("/jobs", json={"url": f"https://x.test/{i}"})
    assert len(c.get("/jobs", params={"limit": 2}).json()) == 2
    assert c.get("/jobs", params={"limit": 0}).status_code == 422
    assert c.get("/jobs", params={"status": "bogus"}).status_code == 422
    assert len(c.get("/jobs", params={"status": "queued", "q": "x.test/1"}).json()) == 1


def test_schedule_pause_resume_are_separate_operations(store):
    c = TestClient(create_app(store))
    sid = c.post("/schedules", json={"name": "s", "interval_s": 60, "spec": {"url": "https://x.test/"}}).json()["id"]
    assert c.post(f"/schedules/{sid}/pause").json()["enabled"] is False
    assert c.post(f"/schedules/{sid}/resume").json()["enabled"] is True
    assert c.post(f"/schedules/{sid}/explode").status_code in (404, 405)
