"""End-to-end smoke test for `docker compose up`: waits until the seeded demo jobs
have been scraped by the containerised workers. Exits non-zero on timeout.
Usage: python scripts/compose_smoke.py [--api http://localhost:8000] [--timeout 180]"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request


def get(api: str, path: str):
    with urllib.request.urlopen(api + path, timeout=5) as r:  # noqa: S310 (local URL)
        return json.loads(r.read())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8000")
    ap.add_argument("--timeout", type=float, default=180)
    ap.add_argument("--min-succeeded", type=int, default=6)   # index + 5 books
    ap.add_argument("--min-workers", type=int, default=2)
    a = ap.parse_args()
    deadline = time.time() + a.timeout
    last = None
    while time.time() < deadline:
        try:
            stats = get(a.api, "/stats")
            workers = [w for w in get(a.api, "/workers") if w["alive"]]
            done = stats["by_status"].get("succeeded", 0)
            failed = stats["by_status"].get("failed", 0)
            last = f"succeeded={done} failed={failed} alive_workers={len(workers)}"
            if done >= a.min_succeeded and failed >= 1 and len(workers) >= a.min_workers:
                ok = [j for j in get(a.api, "/jobs?status=succeeded&q=/book/0&limit=5")]
                res = get(a.api, f"/jobs/{ok[0]['id']}/result")
                price = res["meta"]["extracted"]["price"]
                assert price, "extracted price is empty"
                print(f"compose smoke OK: {last}; /book/0 price={price!r}")
                return 0
        except Exception as exc:  # API still starting
            last = f"{type(exc).__name__}: {exc}"
        time.sleep(2)
    print(f"compose smoke FAILED after {a.timeout}s: {last}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
