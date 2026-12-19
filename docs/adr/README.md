# Architecture Decision Records

MADR-style records of decisions that shape the platform. New decisions get the next number; a reversed decision is marked `Superseded by NNNN`, never deleted.

| ADR | Title | Status |
|---|---|---|
| [0001](0001-sqlite-wal-queue.md) | SQLite (WAL) as the queue and result store | Accepted |
| [0002](0002-at-least-once-leases.md) | At-least-once delivery with leases and fencing tokens | Accepted |
| [0003](0003-ssrf-guard.md) | Guard every outbound fetch against SSRF | Accepted |
