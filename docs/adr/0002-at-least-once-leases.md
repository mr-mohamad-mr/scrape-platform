# ADR-0002: At-least-once delivery with leases and fencing tokens

## Status
Accepted

## Context
Workers can crash, hang or be killed mid-job. A job must not be lost, and a slow worker that returns after its lease expired must not overwrite the result of the worker that took over.

## Considered Options
1. Exactly-once with two-phase commit to the target site (not possible: the target is an arbitrary HTTP server).
2. At-most-once: mark a job done when it is leased.
3. At-least-once: time-limited leases, reaping of expired leases, and a random fencing token per lease.

## Decision
Option 3. `complete`, `fail` and `extend_lease` require the current fencing token. Expired leases are reaped back to `queued`, or to `failed` when attempts are used up. Retryable failures back off with capped exponential backoff and full jitter, and a server's `Retry-After` header is honoured as a floor (capped at one hour). Failed or cancelled jobs can be re-driven with `POST /jobs/{id}/retry`.

## Rationale
Scrapes are idempotent reads, so running a job twice is cheap while losing it is not.

## Consequences
- A crashed job runs again after its lease expires (default lease length).
- Consumers must tolerate a result being produced twice for the same URL.
