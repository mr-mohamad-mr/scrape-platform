# scrape-platform

[![CI](https://github.com/mr-mohamad-mr/scrape-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/mr-mohamad-mr/scrape-platform/actions/workflows/ci.yml)

A distributed web-scraping platform you can run on a laptop: a durable job queue, parallel async workers, interval/cron scheduling, proxy rotation, a results API and a live monitoring dashboard. Python 3.11+, FastAPI, pydantic v2, httpx, SQLite (WAL). No paid services, no JS build step.

## Features

- **Durable queue** (SQLite WAL): atomic leasing, fencing tokens, priorities, delayed jobs, retries with capped exponential backoff + full jitter, dead-letter state, lease reaping (at-least-once), dedup keys, cancellation.
- **Workers**: bounded concurrency, batch leasing, retryable vs permanent failure classification, heartbeats, graceful shutdown. Run as many processes as you like against one DB.
- **Scheduler**: interval and 5-field cron schedules, compare-and-swap claiming (safe with several schedulers), no catch-up storms, skips a run while the previous one is still active.
- **Politeness & resilience**: per-domain token-bucket rate limiting, cached robots.txt, proxy pool with round-robin and failure cool-down.
- **Extraction**: dependency-free CSS selectors (tag, #id, .class, [attr], descendant/child, groups) applied per job; results stored as JSON.
- **API**: `/jobs`, `/jobs/batch`, `/jobs/{id}/result`, `/schedules`, `/workers`, `/stats`, `/stats/timeseries`, Prometheus `/metrics`, `/healthz`.
- **Dashboard** at `/dashboard/`: KPIs, throughput/latency sparkline, workers, job search/filter/paging, job drawer with result + extracted data, new job/schedule forms. Dark and light themes.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the job lifecycle and guarantees.

## Quick start

```bash
pip install -e ".[dev]"
python -m pytest -q          # 128 tests, no network needed
node --test tests/js/*.test.mjs   # 13 dashboard helper tests (Node 18+)

# four terminals (or background them)
python -m scrapeplatform.cli api --db scrape.db          # http://localhost:8000
python -m scrapeplatform.cli worker --db scrape.db --concurrency 8 --rate 5 --respect-robots
python -m scrapeplatform.cli scheduler --db scrape.db
python demo/site.py --port 9000                           # local demo target
python demo/seed.py --api http://localhost:8000 --target http://localhost:9000
```

Then open http://localhost:8000/dashboard/ .

```bash
curl -X POST localhost:8000/jobs -H 'content-type: application/json' \
  -d '{"url":"http://localhost:9000/book/1","extract":[{"name":"price","selector":"span.price"}]}'
```

## Docker

```bash
docker compose up --build
```

Starts the API, scheduler, 2 workers, a demo target site and a one-shot seeder; dashboard on http://localhost:8000/dashboard/. Note: the Dockerfile and compose file were written to follow the CLI exactly, but they were not built in the author's sandbox (no Docker available there); the same processes were smoke-tested natively.

## Testing

`python -m pytest -q` runs 128 tests (store, worker, API, backoff, scheduler, proxy/rate-limit/robots, extraction, dashboard API, demo seeding) using httpx.MockTransport and a fake clock, plus one end-to-end test against a real local HTTP server. The dashboard UI itself has not been rendered in a browser in CI; its helpers and the API calls it depends on are tested.

## Author

Mamad Mirza, full-stack developer based in London, UK (2-3 years of experience). Available for freelance work at $20/hr.
GitHub [mr-mohamad-mr](https://github.com/mr-mohamad-mr) · [LaborX](https://laborx.com/freelancers/users/id476418)

MIT licence.
