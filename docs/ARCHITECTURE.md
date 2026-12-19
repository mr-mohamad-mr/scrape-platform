# Architecture

```
            ┌────────────┐   POST /jobs     ┌──────────────────────┐
 clients ──▶│ Results /  │ ───────────────▶ │  JobStore (durable)  │
            │ Control API│ ◀─────────────── │  jobs + results      │
            └────────────┘  GET /jobs/{id}  └──────────┬───────────┘
                  ▲                           lease / complete / fail
                  │ /stats                              │
            ┌─────┴──────┐                 ┌────────────▼───────────┐
            │ Dashboard  │ /dashboard/     │ Worker × N processes   │
            └────────────┘                 │  async, C jobs each     │
                                           │  Fetcher ─▶ ProxyPool   │ (stage 2)
            ┌────────────┐  enqueue due    └────────────────────────┘
            │ Scheduler  │ ───────────────▶ (stage 2)
            └────────────┘
```

## Components

| Module | Responsibility |
|---|---|
| `models.py` | Pydantic domain models: `JobSpec`, `Job`, `Lease`, `FetchResult`, `Result`, `QueueStats`. |
| `store.py` | Durable queue and result store (SQLite, WAL). Atomic leasing, fencing tokens, retries, dead-lettering, dedup, lease reaping. |
| `worker.py` | Async worker runtime: bounded concurrency, lease batching, retry classification, graceful shutdown. |
| `fetcher.py` | `Fetcher` protocol and `HttpxFetcher` (injectable transport, body cap, network errors → `FetchError`). |
| `backoff.py` | Capped exponential backoff with full jitter; retryable status set (408/425/429/5xx). |
| `api.py` | FastAPI app: enqueue (single/batch), get/list/cancel jobs, fetch results, stats, health. |
| `cli.py` | `api`, `worker` and `scheduler` entry points. |
| `dashboard/` | Monitoring UI (static HTML + ES modules, no build step), served by the API at `/dashboard/`. `lib.js` holds pure helpers tested with `node --test`; `app.js` renders with `textContent` only. |

## Monitoring (stage 3)

* **Worker heartbeats.** Each worker upserts a row in `workers` every `heartbeat_s` (5 s) with its concurrency, in-flight count and counters, and a final row marked `stopped` on graceful shutdown. A worker is *alive* if seen within 30 s; silent ones show as *lost*, so a crashed process is visible without any extra infrastructure. Heartbeat errors are logged and never stop the worker.
* **`GET /workers`**, **`GET /stats/timeseries?minutes=N`** (per-minute succeeded/failed buckets plus p50/p95 fetch latency), **`GET /jobs?q=`** (URL/tag substring search with LIKE wildcards escaped), and `scrape_workers_alive` in `/metrics`.
* **Dashboard.** KPI tiles (queue by status, success rate, live workers, used/total capacity), a 60-minute throughput sparkline, workers table, searchable/filterable/paged jobs table with cancel, a job drawer (spec, error, result, extracted fields, body preview), a new-job form that can also create interval/cron schedules with extraction rules, and schedule pause/resume/delete. Polls every 5 s (configurable, paused when the tab is hidden). The API base is resolved relative to the page, so it also works behind a path prefix.
* **Untrusted data.** Scraped URLs, errors and bodies are rendered as text only; a test fails the build if `innerHTML`/`insertAdjacentHTML`/`eval` appear in the UI code.

## Job lifecycle

```
queued ──lease──▶ running ──complete──▶ succeeded
   ▲                 │ fail(retryable, attempts < max) → queued (available_at = now + backoff)
   │                 │ fail(permanent or attempts == max) → failed  (dead letter)
   └──reap_expired───┘ lease expired → queued (or failed if out of attempts)
queued|running ──cancel──▶ cancelled
```

## Guarantees and trade-offs

* **At-least-once delivery.** A worker that crashes mid-job loses its lease; the job is reclaimed after the lease expires. Scrapes are idempotent reads, so at-least-once is the right default.
* **No double ownership.** Leasing runs in a single `BEGIN IMMEDIATE` transaction. Each lease gets a random fencing token; `complete`/`fail`/`extend_lease` require it, so a late worker cannot overwrite a newer attempt or a cancelled job.
* **Priority then FIFO.** `ORDER BY priority DESC, available_at, created_at`.
* **Dedup.** A partial unique index on `dedup_key` over active jobs stops the same logical job being queued twice while one is in flight; it can be re-run once finished.
* **Backoff with jitter** avoids retry storms against a struggling site.
* **Storage backend.** SQLite in WAL mode keeps the project dependency-free and is safe for several worker processes on one host. The store's small interface (`enqueue/lease/complete/fail/cancel/reap_expired`) maps directly onto Postgres `SELECT … FOR UPDATE SKIP LOCKED` for multi-host scale-out.

## Roadmap

1. Architecture + backend core (queue, workers, API) — done.
2. Key features (done): cron/interval scheduler, proxy rotation with health and cool-down, per-domain rate limiting, robots.txt respect, CSS-selector extraction, Prometheus-style metrics.
3. Frontend: monitoring dashboard — done.
4. Final pass: full tests, demo data, Docker Compose, README, publication.

## Observability

- **Correlation**: `RequestContextMiddleware` (pure ASGI, `scrapeplatform/observability.py`) accepts a log-safe `X-Request-ID` (`[A-Za-z0-9._-]{1,64}`) or mints one, echoes it on the response and exposes it to every log record via a context variable.
- **Metrics**: RED per endpoint on `/metrics`: `scrape_http_requests_total{method,route,status_class}` and the `scrape_http_request_duration_seconds` histogram. Labels are route templates (`/jobs/{job_id}`) and status classes (`4xx`), never raw URLs, ids or error text, so cardinality stays bounded; unknown paths share one `<unmatched>` series.
- **Logs**: `LOG_FORMAT=json` writes one JSON object per line (`ts`, `level`, `logger`, `msg`, `request_id`, plus event fields). Workers emit `job_succeeded`, `job_retry_scheduled`, `job_failed` and `job_stale_lease` events with `job_id`, `worker_id` and `attempt`.

## Security and decisions

Workers check every outbound request hop against an SSRF guard (`netguard.py`), and the API sends strict security headers (`security.py`). The reasoning behind the main design choices is recorded in [docs/adr/](adr/README.md).
