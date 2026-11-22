"""Durable job queue + result store on SQLite.

Design notes
------------
* Leasing is atomic: a single ``BEGIN IMMEDIATE`` transaction selects the
  highest-priority available jobs and marks them RUNNING with a fresh lease
  token and expiry. Two workers can never hold the same job.
* Every lease carries a random *fencing token*. ``complete``/``fail`` only
  succeed when the token still matches, so a worker whose lease expired (and
  whose job was re-leased elsewhere) cannot overwrite the newer attempt.
* Expired leases are reclaimed by ``reap_expired`` (attempt is already
  counted), giving at-least-once delivery semantics.
* Dedup keys are enforced with a partial unique index over non-terminal jobs,
  so the same logical job cannot be queued twice while one is in flight.

The interface is small on purpose so a Postgres (``FOR UPDATE SKIP LOCKED``)
or Redis backend can implement the same contract later.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from .models import FetchResult, Job, JobSpec, JobStatus, Lease, QueueStats, Result

Clock = Callable[[], datetime]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat() if dt else None


def _dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


class DuplicateJobError(Exception):
    def __init__(self, existing_id: str):
        super().__init__(f"duplicate of active job {existing_id}")
        self.existing_id = existing_id


class StaleLeaseError(Exception):
    """The lease token no longer matches: the job was reclaimed or cancelled."""


_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id               TEXT PRIMARY KEY,
    spec             TEXT NOT NULL,
    status           TEXT NOT NULL,
    priority         INTEGER NOT NULL DEFAULT 0,
    attempts         INTEGER NOT NULL DEFAULT 0,
    max_attempts     INTEGER NOT NULL,
    dedup_key        TEXT,
    last_error       TEXT,
    lease_owner      TEXT,
    lease_token      TEXT,
    lease_expires_at TEXT,
    available_at     TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_jobs_ready ON jobs(status, available_at, priority DESC);
CREATE INDEX IF NOT EXISTS ix_jobs_lease ON jobs(status, lease_expires_at);
CREATE UNIQUE INDEX IF NOT EXISTS ux_jobs_dedup ON jobs(dedup_key)
    WHERE dedup_key IS NOT NULL AND status IN ('queued', 'running');
CREATE TABLE IF NOT EXISTS results (
    job_id         TEXT PRIMARY KEY REFERENCES jobs(id),
    status_code    INTEGER NOT NULL,
    final_url      TEXT NOT NULL,
    headers        TEXT NOT NULL,
    body           TEXT NOT NULL,
    content_length INTEGER NOT NULL,
    elapsed_ms     REAL NOT NULL,
    worker_id      TEXT NOT NULL,
    meta           TEXT NOT NULL,
    created_at     TEXT NOT NULL
);
"""


class JobStore:
    def __init__(self, path: str = ":memory:", clock: Clock = utcnow):
        self._clock = clock
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        if path != ":memory:":
            self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(_SCHEMA)

    # ------------------------------------------------------------------ utils
    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _tx(self):
        store = self

        class _Tx:
            def __enter__(self_inner):
                store._lock.acquire()
                store._db.execute("BEGIN IMMEDIATE")
                return store._db

            def __exit__(self_inner, exc_type, exc, tb):
                try:
                    store._db.execute("ROLLBACK" if exc_type else "COMMIT")
                finally:
                    store._lock.release()
                return False

        return _Tx()

    @staticmethod
    def _row_to_job(r: sqlite3.Row) -> Job:
        return Job(
            id=r["id"],
            spec=JobSpec.model_validate_json(r["spec"]),
            status=JobStatus(r["status"]),
            attempts=r["attempts"],
            last_error=r["last_error"],
            created_at=_dt(r["created_at"]),
            updated_at=_dt(r["updated_at"]),
            available_at=_dt(r["available_at"]),
            lease_owner=r["lease_owner"],
            lease_expires_at=_dt(r["lease_expires_at"]),
        )

    # ---------------------------------------------------------------- enqueue
    def enqueue(self, spec: JobSpec, delay_s: float = 0.0) -> Job:
        now = self._clock()
        job_id = uuid.uuid4().hex
        with self._tx() as db:
            if spec.dedup_key:
                row = db.execute(
                    "SELECT id FROM jobs WHERE dedup_key=? AND status IN ('queued','running')",
                    (spec.dedup_key,),
                ).fetchone()
                if row:
                    raise DuplicateJobError(row["id"])
            db.execute(
                """INSERT INTO jobs (id, spec, status, priority, attempts, max_attempts,
                       dedup_key, available_at, created_at, updated_at)
                   VALUES (?,?,?,?,0,?,?,?,?,?)""",
                (
                    job_id,
                    spec.model_dump_json(),
                    JobStatus.QUEUED.value,
                    spec.priority,
                    spec.max_attempts,
                    spec.dedup_key,
                    _iso(now + timedelta(seconds=delay_s)),
                    _iso(now),
                    _iso(now),
                ),
            )
        job = self.get(job_id)
        assert job is not None
        return job

    # ------------------------------------------------------------------ lease
    def lease(self, worker_id: str, limit: int = 1, lease_s: float = 60.0) -> list[Lease]:
        if limit < 1:
            return []
        now = self._clock()
        leases: list[Lease] = []
        with self._tx() as db:
            rows = db.execute(
                """SELECT id FROM jobs
                   WHERE status='queued' AND available_at <= ?
                   ORDER BY priority DESC, available_at ASC, created_at ASC
                   LIMIT ?""",
                (_iso(now), limit),
            ).fetchall()
            for r in rows:
                token = uuid.uuid4().hex
                db.execute(
                    """UPDATE jobs SET status='running', attempts=attempts+1,
                           lease_owner=?, lease_token=?, lease_expires_at=?, updated_at=?
                       WHERE id=?""",
                    (worker_id, token, _iso(now + timedelta(seconds=lease_s)), _iso(now), r["id"]),
                )
                job = self._row_to_job(db.execute("SELECT * FROM jobs WHERE id=?", (r["id"],)).fetchone())
                leases.append(Lease(job=job, token=token))
        return leases

    def extend_lease(self, job_id: str, token: str, lease_s: float) -> None:
        now = self._clock()
        with self._tx() as db:
            cur = db.execute(
                "UPDATE jobs SET lease_expires_at=?, updated_at=? WHERE id=? AND lease_token=? AND status='running'",
                (_iso(now + timedelta(seconds=lease_s)), _iso(now), job_id, token),
            )
            if cur.rowcount != 1:
                raise StaleLeaseError(job_id)

    # --------------------------------------------------------------- outcomes
    def complete(self, job_id: str, token: str, fetched: FetchResult, worker_id: str,
                 meta: dict | None = None) -> Result:
        now = self._clock()
        with self._tx() as db:
            cur = db.execute(
                """UPDATE jobs SET status='succeeded', last_error=NULL, lease_owner=NULL,
                       lease_token=NULL, lease_expires_at=NULL, updated_at=?
                   WHERE id=? AND lease_token=? AND status='running'""",
                (_iso(now), job_id, token),
            )
            if cur.rowcount != 1:
                raise StaleLeaseError(job_id)
            db.execute(
                """INSERT OR REPLACE INTO results (job_id, status_code, final_url, headers, body,
                       content_length, elapsed_ms, worker_id, meta, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    job_id, fetched.status_code, fetched.url, json.dumps(fetched.headers),
                    fetched.body, len(fetched.body.encode()), fetched.elapsed_ms, worker_id,
                    json.dumps({**(meta or {}), **({"proxy": fetched.proxy} if fetched.proxy else {})}),
                    _iso(now),
                ),
            )
        res = self.get_result(job_id)
        assert res is not None
        return res

    def fail(self, job_id: str, token: str, error: str, *, retryable: bool, retry_in_s: float = 0.0) -> Job:
        """Record a failed attempt; requeue with delay or move to FAILED (dead letter)."""
        now = self._clock()
        with self._tx() as db:
            row = db.execute(
                "SELECT attempts, max_attempts FROM jobs WHERE id=? AND lease_token=? AND status='running'",
                (job_id, token),
            ).fetchone()
            if row is None:
                raise StaleLeaseError(job_id)
            requeue = retryable and row["attempts"] < row["max_attempts"]
            db.execute(
                """UPDATE jobs SET status=?, last_error=?, lease_owner=NULL, lease_token=NULL,
                       lease_expires_at=NULL, available_at=?, updated_at=? WHERE id=?""",
                (
                    JobStatus.QUEUED.value if requeue else JobStatus.FAILED.value,
                    error[:2000],
                    _iso(now + timedelta(seconds=retry_in_s if requeue else 0)),
                    _iso(now),
                    job_id,
                ),
            )
        job = self.get(job_id)
        assert job is not None
        return job

    def cancel(self, job_id: str) -> Job | None:
        now = self._clock()
        with self._tx() as db:
            db.execute(
                """UPDATE jobs SET status='cancelled', lease_owner=NULL, lease_token=NULL,
                       lease_expires_at=NULL, updated_at=?
                   WHERE id=? AND status IN ('queued','running')""",
                (_iso(now), job_id),
            )
        return self.get(job_id)

    def reap_expired(self) -> int:
        """Return expired RUNNING jobs to the queue (or FAILED if out of attempts)."""
        now = _iso(self._clock())
        with self._tx() as db:
            dead = db.execute(
                """UPDATE jobs SET status='failed', last_error='lease expired', lease_owner=NULL,
                       lease_token=NULL, lease_expires_at=NULL, updated_at=?
                   WHERE status='running' AND lease_expires_at < ? AND attempts >= max_attempts""",
                (now, now),
            ).rowcount
            back = db.execute(
                """UPDATE jobs SET status='queued', last_error='lease expired', lease_owner=NULL,
                       lease_token=NULL, lease_expires_at=NULL, available_at=?, updated_at=?
                   WHERE status='running' AND lease_expires_at < ?""",
                (now, now, now),
            ).rowcount
        return dead + back

    # ---------------------------------------------------------------- queries
    def get(self, job_id: str) -> Job | None:
        with self._lock:
            r = self._db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return self._row_to_job(r) if r else None

    def list_jobs(self, status: JobStatus | None = None, limit: int = 50, offset: int = 0) -> list[Job]:
        q, args = "SELECT * FROM jobs", []
        if status:
            q += " WHERE status=?"
            args.append(status.value)
        q += " ORDER BY created_at DESC, id LIMIT ? OFFSET ?"
        args += [limit, offset]
        with self._lock:
            rows = self._db.execute(q, args).fetchall()
        return [self._row_to_job(r) for r in rows]

    def get_result(self, job_id: str) -> Result | None:
        with self._lock:
            r = self._db.execute("SELECT * FROM results WHERE job_id=?", (job_id,)).fetchone()
        if not r:
            return None
        return Result(
            job_id=r["job_id"], status_code=r["status_code"], final_url=r["final_url"],
            headers=json.loads(r["headers"]), body=r["body"], content_length=r["content_length"],
            elapsed_ms=r["elapsed_ms"], worker_id=r["worker_id"], meta=json.loads(r["meta"]),
            created_at=_dt(r["created_at"]),
        )

    def stats(self) -> QueueStats:
        with self._lock:
            rows = self._db.execute("SELECT status, COUNT(*) c FROM jobs GROUP BY status").fetchall()
            n_res = self._db.execute("SELECT COUNT(*) FROM results").fetchone()[0]
        by = {s.value: 0 for s in JobStatus}
        by.update({r["status"]: r["c"] for r in rows})
        return QueueStats(by_status=by, total=sum(by.values()), results=n_res)
