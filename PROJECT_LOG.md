# PROJECT_LOG — scrape-platform (flagship 4)

Stages: (1) architecture + backend core · (2) key feature layer · (3) frontend · (4) final pass: full tests, demo data, Docker, final README, publication.
One stage per day. Each stage ends with tests actually run and green.

## Status
- [x] Stage 1 — architecture + backend core (2026-11-23) — 54 tests passed
- [x] Stage 2 — key feature layer (2026-11-25) — 100 tests passed (54 + 46 new)
- [ ] Stage 3 — frontend (monitoring dashboard)  ← NEXT
- [ ] Stage 4 — final pass + publication (public repo mr-mohamad-mr/scrape-platform, CV entry, profile README featured)

## Stage 1 — 2026-11-23
Built (Python 3.12, FastAPI, pydantic v2, httpx, SQLite WAL):
- `scrapeplatform/store.py`: durable job queue + result store. Atomic leasing (BEGIN IMMEDIATE), fencing tokens on every lease, priority-then-FIFO, delayed jobs, retry with backoff, dead-letter (FAILED), lease reaping (at-least-once), lease extension, dedup via partial unique index on active jobs, cancel, list/stats.
- `scrapeplatform/worker.py`: async worker with bounded concurrency, batch leasing for free slots, retry classification (network + 408/425/429/5xx retryable, other 4xx permanent, internal errors not retried), stale-lease handling, run_until_idle / run_forever with graceful stop.
- `scrapeplatform/fetcher.py`: Fetcher protocol + HttpxFetcher (injectable transport, UA, body cap, errors → FetchError).
- `scrapeplatform/backoff.py`: capped exponential backoff, full jitter.
- `scrapeplatform/api.py`: POST /jobs, POST /jobs/batch, GET /jobs, GET /jobs/{id}, GET /jobs/{id}/result, POST /jobs/{id}/cancel, GET /stats, GET /healthz.
- `scrapeplatform/cli.py`: `python -m scrapeplatform.cli api|worker`.
- `docs/ARCHITECTURE.md`: components, lifecycle, guarantees, roadmap.

Tests: `python -m pytest -q` → **54 passed** (store 18, worker 12, api 14, backoff 10). Ran 6 times in a row, all green (checks for flakiness in the multi-worker / thread-race tests). No network used: httpx.MockTransport + fake clock.

Notes for stage 2:
- Add `scheduler.py` (interval + cron schedules table, enqueue when due, dedup_key per schedule run).
- Add `proxy.py` (ProxyPool: round-robin, failure count → cool-down, health), plug into HttpxFetcher per request.
- Per-domain rate limiter (token bucket) in worker; robots.txt cache; CSS-selector extraction rules on JobSpec (selectolax or stdlib html.parser — free libs only); /metrics endpoint.
- Remove fastapi TestClient deprecation warning only if harmless (it's from starlette, not our code).

## Stage 2 — 2026-11-25
Escrow repo was public by then, so the stage ran.
Built:
- `scheduler.py`: interval + 5-field cron (lists/ranges/steps, dom-or-dow rule), `schedules` table in the same SQLite DB, CAS claim on next_run_at (multi-scheduler safe), no catch-up storm, skip (not stack) while previous run active, pause/resume/delete.
- `proxy.py`: ProxyPool round-robin, consecutive-failure cool-down, health(). `fetcher.py` plugs it in per request (one httpx client per proxy; 407 or network error = failure); result meta records proxy.
- `ratelimit.py`: per-domain token bucket (injectable clock/sleep), queues concurrent callers.
- `robots.py`: cached robots.txt (4xx allow, 5xx/error block); worker fails blocked jobs permanently.
- `extract.py`: dependency-free CSS selectors (tag/#id/.class/[attr(=v)]/descendant/child/groups) on html.parser; `JobSpec.extract` rules → `result.meta.extracted`; selectors validated at enqueue (422).
- API: /schedules CRUD + pause/resume, /metrics (Prometheus text). CLI: `scheduler` role, `--proxy`, `--rate/--burst`, `--respect-robots`.
Tests: `python -m pytest -q` → **100 passed** (6 consecutive green runs). Bug found by tests: `#` in re.X selector tokenizer was a comment.

Notes for stage 3:
- Dashboard: static HTML/JS (no build step) served by the API at /dashboard; polls /stats, /jobs, /schedules, /metrics. Need a `GET /proxies`-style health endpoint only if workers share state (currently pool is per-worker process; skip or show in worker heartbeat).
- Consider worker heartbeat table for the dashboard's worker panel.
