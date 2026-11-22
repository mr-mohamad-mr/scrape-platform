"""Results / control API (FastAPI)."""
from __future__ import annotations

from fastapi import FastAPI, HTTPException, Query, status
from pydantic import BaseModel, Field

from . import __version__
from .models import Job, JobSpec, JobStatus, QueueStats, Result
from .store import DuplicateJobError, JobStore


class EnqueueRequest(JobSpec):
    delay_s: float = Field(default=0.0, ge=0, le=86_400 * 30)


class BatchRequest(BaseModel):
    jobs: list[EnqueueRequest] = Field(min_length=1, max_length=1000)


class BatchResponse(BaseModel):
    created: list[Job]
    duplicates: list[str]


def create_app(store: JobStore) -> FastAPI:
    app = FastAPI(title="scrape-platform", version=__version__)
    app.state.store = store

    def _spec(req: EnqueueRequest) -> JobSpec:
        return JobSpec.model_validate(req.model_dump(exclude={"delay_s"}))

    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok", "version": __version__}

    @app.post("/jobs", status_code=status.HTTP_201_CREATED, response_model=Job)
    def enqueue(req: EnqueueRequest) -> Job:
        try:
            return store.enqueue(_spec(req), delay_s=req.delay_s)
        except DuplicateJobError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT,
                                detail={"error": "duplicate", "existing_id": exc.existing_id})

    @app.post("/jobs/batch", status_code=status.HTTP_201_CREATED, response_model=BatchResponse)
    def enqueue_batch(req: BatchRequest) -> BatchResponse:
        created, dups = [], []
        for item in req.jobs:
            try:
                created.append(store.enqueue(_spec(item), delay_s=item.delay_s))
            except DuplicateJobError as exc:
                dups.append(exc.existing_id)
        return BatchResponse(created=created, duplicates=dups)

    @app.get("/jobs", response_model=list[Job])
    def list_jobs(status_: JobStatus | None = Query(default=None, alias="status"),
                  limit: int = Query(default=50, ge=1, le=500),
                  offset: int = Query(default=0, ge=0)) -> list[Job]:
        return store.list_jobs(status_, limit, offset)

    @app.get("/jobs/{job_id}", response_model=Job)
    def get_job(job_id: str) -> Job:
        job = store.get(job_id)
        if not job:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="job not found")
        return job

    @app.get("/jobs/{job_id}/result", response_model=Result)
    def get_result(job_id: str) -> Result:
        if not store.get(job_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="job not found")
        res = store.get_result(job_id)
        if not res:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="result not ready")
        return res

    @app.post("/jobs/{job_id}/cancel", response_model=Job)
    def cancel(job_id: str) -> Job:
        job = store.get(job_id)
        if not job:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="job not found")
        if job.status.terminal:
            raise HTTPException(status.HTTP_409_CONFLICT, detail=f"job already {job.status.value}")
        cancelled = store.cancel(job_id)
        assert cancelled is not None
        return cancelled

    @app.get("/stats", response_model=QueueStats)
    def stats() -> QueueStats:
        return store.stats()

    return app
