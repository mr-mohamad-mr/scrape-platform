"""Recurring jobs: interval and cron schedules stored next to the queue.

Each ``tick`` claims due schedules with a compare-and-swap on ``next_run_at`` so several
scheduler processes never enqueue the same run twice (at-most-once per due time). A schedule
that fell behind runs once and skips ahead (no catch-up storm). A run is skipped, not stacked,
while the previous run of the same schedule is still queued/running (dedup_key per schedule).
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from pydantic import BaseModel, Field, model_validator

from .models import JobSpec
from .store import DuplicateJobError, JobStore, _dt, _iso

_SCHEMA = """
CREATE TABLE IF NOT EXISTS schedules (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    spec        TEXT NOT NULL,
    interval_s  REAL,
    cron        TEXT,
    enabled     INTEGER NOT NULL DEFAULT 1,
    next_run_at TEXT NOT NULL,
    last_run_at TEXT,
    run_count   INTEGER NOT NULL DEFAULT 0,
    skipped     INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);
"""


class CronError(ValueError):
    pass


def _field(text: str, lo: int, hi: int) -> frozenset[int]:
    vals: set[int] = set()
    for part in text.split(","):
        rng, _, step_s = part.partition("/")
        step = int(step_s) if step_s else 1
        if step < 1:
            raise CronError(f"bad step in {text!r}")
        if rng == "*":
            a, b = lo, hi
        elif "-" in rng:
            a, b = (int(x) for x in rng.split("-", 1))
        else:
            a = int(rng)
            b = hi if step_s else a
        if not (lo <= a <= b <= hi):
            raise CronError(f"{text!r} out of range {lo}-{hi}")
        vals.update(range(a, b + 1, step))
    return frozenset(vals)


@dataclass(frozen=True)
class CronExpr:
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]  # 0=Sunday
    dom_star: bool
    dow_star: bool

    @classmethod
    def parse(cls, expr: str) -> "CronExpr":
        parts = expr.split()
        if len(parts) != 5:
            raise CronError("cron needs 5 fields: minute hour day-of-month month day-of-week")
        try:
            wd = _field(parts[4].replace("7", "0") if parts[4] == "7" else parts[4], 0, 7)
            return cls(_field(parts[0], 0, 59), _field(parts[1], 0, 23), _field(parts[2], 1, 31),
                       _field(parts[3], 1, 12), frozenset(d % 7 for d in wd),
                       parts[2].startswith("*"), parts[4].startswith("*"))
        except ValueError as exc:
            raise CronError(str(exc)) from exc

    def _day_ok(self, d: datetime) -> bool:
        dom, dow = d.day in self.days, (d.isoweekday() % 7) in self.weekdays
        if self.dom_star or self.dow_star:  # standard cron: if both restricted, either matches
            return dom and dow
        return dom or dow

    def next_after(self, after: datetime) -> datetime:
        t = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
        limit = t + timedelta(days=366 * 5)
        while t < limit:
            if t.month not in self.months or not self._day_ok(t):
                t = (t + timedelta(days=1)).replace(hour=0, minute=0)
            elif t.hour not in self.hours:
                t = (t + timedelta(hours=1)).replace(minute=0)
            elif t.minute not in self.minutes:
                t += timedelta(minutes=1)
            else:
                return t
        raise CronError("cron expression never fires")


class ScheduleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    spec: JobSpec
    interval_s: float | None = Field(default=None, ge=1)
    cron: str | None = None

    @model_validator(mode="after")
    def _one_kind(self):
        if (self.interval_s is None) == (self.cron is None):
            raise ValueError("set exactly one of interval_s or cron")
        if self.cron is not None:
            CronExpr.parse(self.cron)  # raises CronError (a ValueError)
        return self


class Schedule(BaseModel):
    id: str
    name: str
    spec: JobSpec
    interval_s: float | None
    cron: str | None
    enabled: bool
    next_run_at: datetime
    last_run_at: datetime | None
    run_count: int
    skipped: int


class ScheduleExistsError(Exception):
    pass


class Scheduler:
    def __init__(self, store: JobStore):
        self.store = store
        with store._lock:
            store._db.executescript(_SCHEMA)

    @staticmethod
    def _row(r) -> Schedule:
        return Schedule(id=r["id"], name=r["name"], spec=JobSpec.model_validate_json(r["spec"]),
                        interval_s=r["interval_s"], cron=r["cron"], enabled=bool(r["enabled"]),
                        next_run_at=_dt(r["next_run_at"]), last_run_at=_dt(r["last_run_at"]),
                        run_count=r["run_count"], skipped=r["skipped"])

    @staticmethod
    def _next(interval_s: float | None, cron: str | None, after: datetime) -> datetime:
        return after + timedelta(seconds=interval_s) if interval_s else CronExpr.parse(cron).next_after(after)

    def create(self, req: ScheduleCreate) -> Schedule:
        now = self.store._clock()
        sid = uuid.uuid4().hex
        first = now if req.interval_s else self._next(None, req.cron, now)  # interval runs immediately
        try:
            with self.store._tx() as db:
                db.execute("INSERT INTO schedules (id,name,spec,interval_s,cron,next_run_at,created_at)"
                           " VALUES (?,?,?,?,?,?,?)",
                           (sid, req.name, req.spec.model_dump_json(), req.interval_s, req.cron,
                            _iso(first), _iso(now)))
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise ScheduleExistsError(req.name) from exc
            raise
        return self.get(sid)  # type: ignore[return-value]

    def get(self, sid: str) -> Schedule | None:
        with self.store._lock:
            r = self.store._db.execute("SELECT * FROM schedules WHERE id=?", (sid,)).fetchone()
        return self._row(r) if r else None

    def list(self) -> list[Schedule]:
        with self.store._lock:
            rows = self.store._db.execute("SELECT * FROM schedules ORDER BY name").fetchall()
        return [self._row(r) for r in rows]

    def set_enabled(self, sid: str, enabled: bool) -> Schedule | None:
        now = self.store._clock()
        with self.store._tx() as db:
            # resuming recomputes next_run so a long pause does not fire instantly
            row = db.execute("SELECT * FROM schedules WHERE id=?", (sid,)).fetchone()
            if not row:
                return None
            nxt = self._next(row["interval_s"], row["cron"], now) if enabled else _dt(row["next_run_at"])
            db.execute("UPDATE schedules SET enabled=?, next_run_at=? WHERE id=?",
                       (int(enabled), _iso(nxt), sid))
        return self.get(sid)

    def delete(self, sid: str) -> bool:
        with self.store._tx() as db:
            return db.execute("DELETE FROM schedules WHERE id=?", (sid,)).rowcount == 1

    def tick(self) -> int:
        """Enqueue every due schedule once. Returns the number of jobs enqueued."""
        now = self.store._clock()
        with self.store._lock:
            due = self.store._db.execute(
                "SELECT * FROM schedules WHERE enabled=1 AND next_run_at<=?", (_iso(now),)).fetchall()
        enqueued = 0
        for r in due:
            nxt = self._next(r["interval_s"], r["cron"], now)
            with self.store._tx() as db:  # compare-and-swap claim
                won = db.execute("UPDATE schedules SET next_run_at=?, last_run_at=? "
                                 "WHERE id=? AND next_run_at=? AND enabled=1",
                                 (_iso(nxt), _iso(now), r["id"], r["next_run_at"])).rowcount == 1
            if not won:
                continue
            spec = JobSpec.model_validate_json(r["spec"]).model_copy(
                update={"dedup_key": f"schedule:{r['id']}", "tags": [f"schedule:{r['name']}"]})
            try:
                self.store.enqueue(spec)
                col = "run_count"
                enqueued += 1
            except DuplicateJobError:
                col = "skipped"
            with self.store._tx() as db:
                db.execute(f"UPDATE schedules SET {col}={col}+1 WHERE id=?", (r["id"],))
        return enqueued
