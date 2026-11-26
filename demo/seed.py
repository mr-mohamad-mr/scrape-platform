"""Seed demo data through the public API. Usage: python demo/seed.py --api http://localhost:8000 --target http://demo-site:9000"""
from __future__ import annotations

import argparse
import time

import httpx


def build_payloads(target: str) -> tuple[list[dict], list[dict]]:
    target = target.rstrip("/")
    jobs = [{"url": f"{target}/", "tags": ["demo", "index"], "priority": 10,
             "extract": [{"name": "title", "selector": "title"},
                         {"name": "books", "selector": "a.book", "many": True},
                         {"name": "links", "selector": "a.book", "attr": "href", "many": True}]}]
    jobs += [{"url": f"{target}/book/{i}", "tags": ["demo", "book"], "dedup_key": f"demo-book-{i}",
              "extract": [{"name": "title", "selector": "h1.title"}, {"name": "price", "selector": "span.price"}]}
             for i in range(5)]
    jobs.append({"url": f"{target}/missing", "tags": ["demo", "expected-failure"], "max_attempts": 2})
    schedules = [{"name": "demo-catalogue-every-30s", "interval_s": 30,
                  "spec": {"url": f"{target}/", "tags": ["demo", "scheduled"],
                           "extract": [{"name": "title", "selector": "title"}]}},
                 {"name": "demo-prices-every-5-min", "cron": "*/5 * * * *",
                  "spec": {"url": f"{target}/book/0", "tags": ["demo", "scheduled"],
                           "extract": [{"name": "price", "selector": "span.price"}]}}]
    return jobs, schedules


def seed(client: httpx.Client, target: str) -> dict:
    jobs, schedules = build_payloads(target)
    r = client.post("/jobs/batch", json={"jobs": jobs})
    r.raise_for_status()
    created_sched = 0
    for s in schedules:
        resp = client.post("/schedules", json=s)
        if resp.status_code == 201:
            created_sched += 1
        elif resp.status_code != 409:  # 409 = already seeded
            resp.raise_for_status()
    return {"jobs_submitted": len(jobs), "schedules_created": created_sched}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8000")
    ap.add_argument("--target", default="http://localhost:9000")
    ap.add_argument("--wait", type=float, default=30, help="seconds to wait for the API")
    a = ap.parse_args()
    with httpx.Client(base_url=a.api, timeout=10, trust_env=False) as c:
        deadline = time.time() + a.wait
        while True:
            try:
                if c.get("/healthz").status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if time.time() > deadline:
                raise SystemExit("API not reachable")
            time.sleep(0.5)
        print(seed(c, a.target))


if __name__ == "__main__":
    main()
