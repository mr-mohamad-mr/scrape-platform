# PROJECT_LOG — scrape-platform (flagship 4)

Stages: (1) architecture + backend core · (2) key feature layer · (3) frontend · (4) final pass: full tests, demo data, Docker, final README, publication.
Up to two stages per day (Mamad, 2026-11-25; daily task runs 09:00 and 17:00 Tehran). Each stage ends with tests actually run and green.

## Status
- [x] Stage 1 — architecture + backend core (2026-11-23) — 54 tests passed
- [x] Stage 2 — key feature layer (2026-11-25) — 100 tests passed (54 + 46 new)
- [x] Stage 3 — frontend (monitoring dashboard) (2026-11-25) — 125 pytest + 13 node tests passed
- [x] Stage 4 — final pass (2026-11-26) — 128 pytest + 13 node passed; publication steps below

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

## Stage 3 — 2026-11-25 (evening, started on Mamad's request)
Built:
- Worker heartbeats: `workers` table, `JobStore.heartbeat/list_workers` (alive / lost / stopped), `Worker.heartbeat()` every 5 s in `run_forever`, final `stopped` beat on shutdown; failures never crash the worker.
- `JobStore.timeseries(minutes)`: per-minute succeeded/failed + p50/p95 latency. `list_jobs(search=)` URL/tag substring with LIKE wildcards escaped.
- API: `GET /workers`, `GET /stats/timeseries`, `GET /jobs?q=`, `scrape_workers_alive` metric, `/` → `/dashboard/`, static mount.
- `scrapeplatform/dashboard/`: index.html, style.css (dark/light), lib.js (pure helpers), app.js (polling UI; KPIs, sparkline, workers, jobs search/filter/paging/cancel, job drawer with result + extracted data, new job / schedule form with extract-rule parser, schedule pause/resume/delete). No build step, no JS deps, textContent only.
- pyproject: setuptools build-system + package-data for dashboard assets.
Tests: `python -m pytest -q` → **125 passed** (100 + 25 new in tests/test_dashboard_api.py), 6 consecutive green runs. `node --test tests/js/*.test.mjs` → **13 passed**. Bug found by tests: extract-rule parser accepted "a = @href" as a selector.
Live smoke (real processes): API + 1 worker + local http.server, 6 jobs → 5 succeeded, 1 expected 404 failure; /workers alive with counters; timeseries bucket 5; extracted title correct; `/` 307 → /dashboard/ 200.
No headless browser available in the sandbox, so the UI was not rendered in a browser; element IDs and API calls are covered by tests.

Notes for stage 4:
- Dockerfile + docker-compose (api, scheduler, 2 workers, demo target site), demo data seeding script, final README with screenshots (render dashboard in a browser then), full test pass incl. node tests, then publish per rules.
- Note sandbox HTTPS_PROXY: set NO_PROXY for local targets in smoke tests.

## Stage 4 — 2026-11-26
Added Dockerfile, docker-compose.yml (api, scheduler, 2 workers, demo-site, seed), demo/site.py (stdlib target), demo/seed.py (idempotent), final README, .gitignore/.dockerignore, tests/test_demo.py (3 tests incl. end-to-end vs real local server).
Tests: 128 pytest passed (3 runs green), 13 node passed. Live native smoke: 7 succeeded, 1 expected 404 failure, schedules fired.
Docker not available in sandbox: images NOT built (stated in README).

Publication: DONE 2026-11-28 (see below).

## Publication — 2026-11-28
Mamad created the empty public repo; pushed main (5d85605). Read back OK (README.md present). Re-ran tests: 128 pytest passed x3 (with NO_PROXY=127.0.0.1 in the sandbox, whose HTTP proxy env breaks one loopback demo test) + 13 node passed. Added to profile README featured projects. CV entry: no CV file exists to edit (same as ai-code-review-bot). Repo: https://github.com/mr-mohamad-mr/scrape-platform. ALL STAGES DONE.
