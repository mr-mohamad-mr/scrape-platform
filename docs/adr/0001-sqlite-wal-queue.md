# ADR-0001: SQLite (WAL) as the queue and result store

## Status
Accepted

## Context
The platform must run on one laptop with `pip install` or `docker compose up`, with no paid or external services, while still supporting several worker processes, a scheduler and an API against the same queue.

## Decision Drivers
- Zero external services for local use and CI.
- Atomic leasing across processes.
- Durable results that survive restarts.

## Considered Options
1. SQLite in WAL mode behind a small `JobStore` interface.
2. Redis lists or streams.
3. PostgreSQL with `SELECT ... FOR UPDATE SKIP LOCKED`.

## Decision
Use SQLite in WAL mode. Leasing runs in a single `BEGIN IMMEDIATE` transaction. Connections set `busy_timeout=5000` and `synchronous=NORMAL`, and the schema is versioned with `PRAGMA user_version`; the store refuses a database whose schema is newer than the code.

## Rationale
WAL lets readers (API, dashboard) run while one writer leases. `busy_timeout` turns brief writer contention into a wait instead of `database is locked`. `synchronous=NORMAL` is durable across application crashes in WAL mode and only risks the last commits on power loss, an acceptable trade for re-runnable scrapes.

## Consequences
### Positive
- No services to run; the whole stack is one file plus processes.
### Negative
- One writer at a time and one host only; not suitable for workers spread across machines.
### Risks
- Heavy write load would need the store interface ported to PostgreSQL (option 3). The interface is small on purpose.
