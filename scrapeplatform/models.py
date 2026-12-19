"""Domain models shared by the queue, workers and API."""
from __future__ import annotations

import enum
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, HttpUrl, field_validator


class JobStatus(str, enum.Enum):
    QUEUED = "queued"        # waiting (possibly delayed until available_at)
    RUNNING = "running"      # leased by a worker
    SUCCEEDED = "succeeded"
    FAILED = "failed"        # exhausted retries or permanent error (dead letter)
    CANCELLED = "cancelled"

    @property
    def terminal(self) -> bool:
        return self in (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED)


class ExtractRule(BaseModel):
    """CSS-selector extraction rule applied to the fetched body."""

    name: str = Field(min_length=1, max_length=64)
    selector: str = Field(min_length=1, max_length=256)
    attr: str | None = Field(default=None, description="Attribute to read; default is element text")
    many: bool = False

    @field_validator("selector")
    @classmethod
    def _selector_ok(cls, v: str) -> str:
        from .extract import SelectorError, _parse_group
        try:
            for g in v.split(","):
                _parse_group(g)
        except SelectorError as exc:
            raise ValueError(str(exc)) from exc
        return v


class JobSpec(BaseModel):
    """What the client asks the platform to scrape."""

    url: HttpUrl
    method: str = Field(default="GET")
    headers: dict[str, str] = Field(default_factory=dict)
    priority: int = Field(default=0, ge=-100, le=100, description="Higher runs first")
    max_attempts: int = Field(default=3, ge=1, le=20)
    timeout_s: float = Field(default=20.0, gt=0, le=300)
    dedup_key: str | None = Field(default=None, max_length=256)
    tags: list[str] = Field(default_factory=list, max_length=20)
    extract: list[ExtractRule] = Field(default_factory=list, max_length=50)

    @field_validator("method")
    @classmethod
    def _method(cls, v: str) -> str:
        v = v.upper()
        if v not in {"GET", "HEAD", "POST"}:
            raise ValueError("method must be GET, HEAD or POST")
        return v


class Job(BaseModel):
    id: str
    spec: JobSpec
    status: JobStatus
    attempts: int
    last_error: str | None = None
    created_at: datetime
    updated_at: datetime
    available_at: datetime
    lease_owner: str | None = None
    lease_expires_at: datetime | None = None


class Lease(BaseModel):
    """A job handed to a worker together with a fencing token."""

    job: Job
    token: str


class FetchResult(BaseModel):
    status_code: int
    url: str
    headers: dict[str, str] = Field(default_factory=dict)
    body: str = ""
    elapsed_ms: float = 0.0
    proxy: str | None = None


class Result(BaseModel):
    job_id: str
    status_code: int
    final_url: str
    headers: dict[str, str]
    body: str
    content_length: int
    elapsed_ms: float
    worker_id: str
    created_at: datetime
    meta: dict[str, Any] = Field(default_factory=dict)


class QueueStats(BaseModel):
    by_status: dict[str, int]
    total: int
    results: int
    oldest_ready_age_s: float = Field(default=0.0, description="Seconds the oldest ready job has waited")


class WorkerInfo(BaseModel):
    id: str
    started_at: datetime
    last_seen: datetime
    alive: bool
    stopped: bool
    concurrency: int
    inflight: int
    processed: int
    succeeded: int
    retried: int
    failed: int
    stale: int


class TimeBucket(BaseModel):
    t: datetime
    succeeded: int
    failed: int


class Timeseries(BaseModel):
    minutes: int
    buckets: list[TimeBucket]
    latency_p50_ms: float | None = None
    latency_p95_ms: float | None = None
