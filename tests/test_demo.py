import threading
from http.server import ThreadingHTTPServer

import httpx
from fastapi.testclient import TestClient

from demo import seed, site
from scrapeplatform.api import create_app
from scrapeplatform.fetcher import HttpxFetcher
from scrapeplatform.store import JobStore
from scrapeplatform.worker import Worker


def test_site_pages():
    assert site.page("/")[0] == 200
    assert "Polite Crawling" in site.page("/book/3")[1]
    assert site.page("/book/99")[0] == 404
    assert site.page("/book/x")[0] == 404
    assert "Disallow" in site.page("/robots.txt")[1]
    assert site.page("/nope")[0] == 404


def test_payloads_valid_and_idempotent(tmp_path):
    client = TestClient(create_app(JobStore(str(tmp_path / "d.db"))))
    first = seed.seed(client, "http://t.local:9000/")
    assert first == {"jobs_submitted": 7, "schedules_created": 2}
    assert len(client.get("/jobs?limit=50").json()) == 7
    second = seed.seed(client, "http://t.local:9000")
    assert second["schedules_created"] == 0
    assert len(client.get("/schedules").json()) == 2


async def test_seed_end_to_end_against_real_local_site(tmp_path):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), site.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        store = JobStore(str(tmp_path / "e.db"))
        client = TestClient(create_app(store))
        seed.seed(client, f"http://127.0.0.1:{srv.server_port}")
        fetcher = HttpxFetcher()
        worker = Worker(store, fetcher, concurrency=4)
        await worker.run_until_idle()
        await fetcher.aclose()
        stats = client.get("/stats").json()
        jobs = client.get("/jobs?limit=50").json()
        assert len(jobs) >= 7
        ok = [j for j in jobs if j["status"] == "succeeded"]
        assert len(ok) == 6
        res = client.get(f"/jobs/{[j for j in ok if 'book' in j['spec']['tags']][0]['id']}/result").json()
        assert res["meta"]["extracted"]["price"].startswith("£")
    finally:
        srv.shutdown()
