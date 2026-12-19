# scrape-platform

[![CI](https://github.com/mr-mohamad-mr/scrape-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/mr-mohamad-mr/scrape-platform/actions/workflows/ci.yml)

A distributed web-scraping platform you can run on a laptop: a durable job queue, parallel async workers, interval/cron scheduling, proxy rotation, a results API and a live monitoring dashboard. Python 3.11+, FastAPI, pydantic v2, httpx, SQLite (WAL). No paid services, no JS build step.

**Why this instead of a crawler framework?** Scrapy and similar tools run one crawl in one process. scrape-platform is the layer around the fetch: a queue that survives restarts, many workers against it, retries with backoff and dead-lettering, schedules, an HTTP API to submit work and read results, and a dashboard to watch it. It is safe to expose to API clients by default: workers refuse private and internal addresses (SSRF guard), and responses carry strict security headers.

**Status:** actively maintained, single-host. The queue is SQLite, so all processes share one machine; see [ADR-0001](docs/adr/0001-sqlite-wal-queue.md) for the trade-off. Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## Features

- **Durable queue** (SQLite WAL): atomic leasing, fencing tokens, priorities, delayed jobs, retries with capped exponential backoff + full jitter, dead-letter state, lease reaping (at-least-once), dedup keys, cancellation.
- **Workers**: bounded concurrency, batch leasing, retryable vs permanent failure classification, heartbeats, graceful shutdown. Run as many processes as you like against one DB.
- **Scheduler**: interval and 5-field cron schedules, compare-and-swap claiming (safe with several schedulers), no catch-up storms, skips a run while the previous one is still active.
- **Politeness & resilience**: per-domain token-bucket rate limiting, cached robots.txt, proxy pool with round-robin and failure cool-down, `Retry-After` honoured (capped at one hour), `POST /jobs/{id}/retry` to re-drive dead-lettered jobs.
- **Security**: SSRF guard on every request hop, redirects included ([ADR-0003](docs/adr/0003-ssrf-guard.md)); CSP and other security headers; non-root Docker image; `pip-audit` in CI.
- **Extraction**: dependency-free CSS selectors (tag, #id, .class, [attr], descendant/child, groups) applied per job; results stored as JSON.
- **Observability**: queue lag (`scrape_queue_oldest_ready_age_seconds`), `X-Request-ID` correlation on every response, HTTP RED metrics per route template (`scrape_http_requests_total`, `scrape_http_request_duration_seconds` histogram), structured job events from workers, and `LOG_FORMAT=json` for one-JSON-object-per-line logs.
- **API**: `/jobs`, `/jobs/batch`, `/jobs/{id}/result`, `/schedules`, `/workers`, `/stats`, `/stats/timeseries`, Prometheus `/metrics`, `/healthz`.
- **Dashboard** at `/dashboard/`: KPIs, throughput/latency sparkline, workers, job search/filter/paging, job drawer with result + extracted data, new job/schedule forms. Dark and light themes, keyboard and screen-reader friendly (WCAG 2.2 AA contrast).

## Architecture

![scrape-platform architecture](docs/diagram/architecture.gif)

Clients and the dashboard talk to the FastAPI API, which enqueues jobs and manages schedules. Workers lease jobs from the SQLite WAL queue, pass each request through the politeness layer (per-domain rate limit, robots.txt, proxy rotation), and store results with extracted fields. Stats, worker heartbeats and Prometheus metrics feed the dashboard. Static version: [architecture.svg](docs/diagram/architecture.svg); editable source: [architecture.json](docs/diagram/architecture.json).

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the job lifecycle and guarantees, and [docs/adr/](docs/adr/README.md) for the decisions behind them.

## Quick start

```bash
pip install -e ".[dev]"
python -m pytest -q          # 224 tests, no network needed
node --test tests/js/*.test.mjs   # 13 dashboard helper tests (Node 18+)

# four terminals (or background them)
python -m scrapeplatform.cli api --db scrape.db          # http://localhost:8000
SCRAPE_ALLOW_PRIVATE=1 python -m scrapeplatform.cli worker --db scrape.db --concurrency 8 --rate 5 --respect-robots
python -m scrapeplatform.cli scheduler --db scrape.db
python demo/site.py --port 9000                           # local demo target
python demo/seed.py --api http://localhost:8000 --target http://localhost:9000
```

Then open http://localhost:8000/dashboard/ . `SCRAPE_ALLOW_PRIVATE=1` lets the worker reach the local demo site; leave it unset in production so workers refuse private addresses.

```bash
curl -X POST localhost:8000/jobs -H 'content-type: application/json' \
  -d '{"url":"http://localhost:9000/book/1","extract":[{"name":"price","selector":"span.price"}]}'
```

## Docker

```bash
docker compose up --build
```

Starts the API, scheduler, 2 workers, a demo target site and a one-shot seeder; dashboard on http://localhost:8000/dashboard/. CI builds this stack on every push and runs `scripts/compose_smoke.py`, which waits until the containerised workers have scraped the seeded demo pages and extracted their prices.

Configuration: `LOG_LEVEL` (default `INFO`), `LOG_FORMAT=text|json`, and for the worker `SCRAPE_ALLOWED_HOSTS`, `SCRAPE_ALLOWED_PORTS` and `SCRAPE_ALLOW_PRIVATE` (the compose file allowlists `demo-site`).

## Testing

`python -m pytest -q` runs 224 tests (store, worker, API, backoff, scheduler, proxy/rate-limit/robots, extraction, dashboard API, observability, SSRF guard, security headers, SQLite migrations, CLI, demo seeding, plus Hypothesis property-based tests for backoff, `Retry-After` parsing and the URL guard) using httpx.MockTransport and a fake clock, plus one end-to-end test against a real local HTTP server. The dashboard UI itself has not been rendered in a browser in CI; its helpers and the API calls it depends on are tested.

## Author

Mamad Mirza, full-stack developer. Available for freelance work at $20/hr.
GitHub [mr-mohamad-mr](https://github.com/mr-mohamad-mr) · [LaborX](https://laborx.com/freelancers/users/id476418)

## Built with skills

Agent skills from [Mamad's skills library](https://github.com/mr-mohamad-mr/agent-skills-index) were read in full and applied to this codebase. Their text was used as reference; every change was tested here.

| Skill | Source | What it changed |
|---|---|---|
| fireworks-tech-graph | [yizhiyanhua-ai/fireworks-tech-graph](https://github.com/yizhiyanhua-ai/fireworks-tech-graph) | Animated architecture diagram (SVG source, layout checks, GIF export). |
| observability-and-instrumentation | [addyosmani/agent-skills](https://github.com/addyosmani/agent-skills) | Request IDs, RED metrics with bounded labels, structured job events, queue-lag metric. |
| github-actions-templates | [wshobson/agents](https://github.com/wshobson/agents) | Docker build and compose end-to-end CI job. |
| fastapi | [fastapi/fastapi](https://github.com/fastapi/fastapi) | `Annotated` path/query parameters, a `JobFilter` query model, explicit pause/resume routes. |
| python-background-jobs | [wshobson/agents](https://github.com/wshobson/agents) | Dead-letter redrive (`POST /jobs/{id}/retry`) and queue-lag measurement. |
| python-resilience | [wshobson/agents](https://github.com/wshobson/agents) | `Retry-After` support, retryable vs permanent fetch errors. |
| security-and-hardening | [addyosmani/agent-skills](https://github.com/addyosmani/agent-skills) | SSRF guard, security headers and CSP, `pip-audit` CI job. |
| sqlite-expert | [rightnow-ai/openfang](https://github.com/rightnow-ai/openfang) | `busy_timeout`, `synchronous=NORMAL`, schema versioning via `user_version`. |
| accessibility | [addyosmani/web-quality-skills](https://github.com/addyosmani/web-quality-skills) | Dashboard skip link, table captions and headers, labelled dialog, focus styles, AA contrast. |
| property-based-testing | [trailofbits/skills](https://github.com/trailofbits/skills) | Hypothesis tests; they found a Unicode-digit bug in `Retry-After` parsing, now fixed. |
| docker-build-strategies | [docker/skills](https://github.com/docker/skills) | Multi-stage image, non-root user, healthcheck, labels, `.dockerignore`. |
| gha-security-review | [getsentry/skills](https://github.com/getsentry/skills) | CI hardening: `persist-credentials: false`, job timeouts, cancel superseded runs. |
| architecture-decision-records | [wshobson/agents](https://github.com/wshobson/agents) | ADRs 0001 to 0003 in `docs/adr/`. |
| changelog-writing | [samber/developer-relations-skills](https://github.com/samber/developer-relations-skills) | `CHANGELOG.md` in Keep a Changelog format with an explicit breaking-change entry. |
| readme-optimization | [samber/developer-relations-skills](https://github.com/samber/developer-relations-skills) | This README: positioning ("why this"), status line, verified commands and counts. |

MIT licence.
