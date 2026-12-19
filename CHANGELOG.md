# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [2.0.0] - 2026-12-19

### Breaking

- **Workers refuse private and internal targets by default.** Jobs whose URL (or any redirect) resolves to loopback, private, link-local (cloud metadata), CGNAT or reserved addresses, or uses a port outside 80, 443, 8000, 8080 and 8443, now fail once with a `blocked:` error. Affects anyone scraping `localhost` or a LAN host: set `SCRAPE_ALLOW_PRIVATE=1`, or list hosts in `SCRAPE_ALLOWED_HOSTS` and ports in `SCRAPE_ALLOWED_PORTS`. See [ADR-0003](docs/adr/0003-ssrf-guard.md).

### Added

- `POST /jobs/{id}/retry` re-queues a failed or cancelled job with fresh attempts; the dashboard shows a Retry button for those jobs.
- Queue lag: `oldest_ready_age_s` in `/stats`, the `scrape_queue_oldest_ready_age_seconds` metric, and a Queue lag tile on the dashboard.
- Security headers on every response (Content-Security-Policy outside `/docs`, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Cross-Origin-Opener-Policy`, `Permissions-Policy`).
- Request IDs (`X-Request-ID`), HTTP RED metrics per route and `LOG_FORMAT=json` structured logs.
- Architecture decision records in `docs/adr/`.

### Changed

- Workers honour a server's `Retry-After` header (seconds or HTTP date) as the minimum wait before a retry, capped at one hour.
- The database schema is versioned; opening a database created by a newer version is refused instead of silently misread. SQLite connections wait up to 5 s on a busy writer instead of failing with `database is locked`.
- The Docker image is multi-stage, runs as a non-root user (uid 1001) and has a healthcheck for the API role.
- The dashboard is usable by keyboard and screen reader (skip link, labelled tables and dialogs, visible focus), and light-mode status colours meet WCAG AA contrast.
- Requires FastAPI 0.115 or newer.

### Fixed

- A very large retry attempt count no longer raises `OverflowError` in the backoff calculation.

## [1.0.0] - 2026-11-28

First public release: durable SQLite queue, async workers, interval and cron scheduler, proxy rotation, per-domain rate limiting and robots.txt, CSS extraction, results API, monitoring dashboard and Docker Compose stack.

[2.0.0]: https://github.com/mr-mohamad-mr/scrape-platform/compare/v1.0.0...v2.0.0
[1.0.0]: https://github.com/mr-mohamad-mr/scrape-platform/releases/tag/v1.0.0
