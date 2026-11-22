# Architecture

```
            ┌────────────┐   POST /jobs     ┌──────────────────────┐
 clients ──▶│ Results /  │ ───────────────▶ │  JobStore (durable)  │
            │ Control API│ ◀─────────────── │  jobs + results      │
            └────────────┘  GET /jobs/{id}  └──────────┬───────────┘
                  ▲                           lease / complete / fail
                  │ /stats                              │
            ┌─────┴──────┐                 ┌────────────▼───────────┐
            │ Dashboard  │ (stage 3)       │ Worker × N processes   │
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
| `cli.py` | `api` and `worker` entry points. |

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
2. Key features: cron/interval scheduler, proxy rotation with health and cool-down, per-domain rate limiting, robots.txt respect, CSS-selector extraction, Prometheus-style metrics.
3. Frontend: monitoring dashboard.
4. Final pass: full tests, demo data, Docker Compose, README, publication.
