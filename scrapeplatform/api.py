"""Results / control API (FastAPI)."""
from __future__ import annotations

from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path as PathParam, Query, Response, status
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .observability import HttpMetrics, RequestContextMiddleware
from .security import SecurityHeadersMiddleware
from .models import Job, JobSpec, JobStatus, QueueStats, Result, Timeseries, WorkerInfo
from .scheduler import Schedule, ScheduleCreate, ScheduleExistsError, Scheduler
from .store import DuplicateJobError, JobStore


class EnqueueRequest(JobSpec):
    delay_s: float = Field(default=0.0, ge=0, le=86_400 * 30)


class BatchRequest(BaseModel):
    jobs: list[EnqueueRequest] = Field(min_length=1, max_length=1000)


class BatchResponse(BaseModel):
    created: list[Job]
    duplicates: list[str]


class JobFilter(BaseModel):
    """Query parameters for ``GET /jobs`` (``?status=&limit=&offset=&q=``)."""

    status: JobStatus | None = None
    limit: int = Field(default=50, ge=1, le=500)
    offset: int = Field(default=0, ge=0)
    q: str | None = Field(default=None, max_length=200)


JobId = Annotated[str, PathParam(min_length=1, max_length=64)]
ScheduleId = Annotated[str, PathParam(min_length=1, max_length=64)]


def create_app(store: JobStore) -> FastAPI:
    app = FastAPI(title="scrape-platform", version=__version__)
    app.state.store = store
    http_metrics = HttpMetrics()
    app.state.http_metrics = http_metrics
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(RequestContextMiddleware, metrics=http_metrics)
    scheduler = Scheduler(store)
    app.state.scheduler = scheduler

    def _spec(req: EnqueueRequest) -> JobSpec:
        return JobSpec.model_validate(req.model_dump(exclude={"delay_s"}))

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/dashboard/")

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
    def list_jobs(f: Annotated[JobFilter, Query()]) -> list[Job]:
        return store.list_jobs(f.status, f.limit, f.offset, search=f.q or None)

    @app.get("/jobs/{job_id}", response_model=Job)
    def get_job(job_id: JobId) -> Job:
        job = store.get(job_id)
        if not job:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="job not found")
        return job

    @app.get("/jobs/{job_id}/result", response_model=Result)
    def get_result(job_id: JobId) -> Result:
        if not store.get(job_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="job not found")
        res = store.get_result(job_id)
        if not res:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="result not ready")
        return res

    @app.post("/jobs/{job_id}/cancel", response_model=Job)
    def cancel(job_id: JobId) -> Job:
        job = store.get(job_id)
        if not job:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="job not found")
        if job.status.terminal:
            raise HTTPException(status.HTTP_409_CONFLICT, detail=f"job already {job.status.value}")
        cancelled = store.cancel(job_id)
        assert cancelled is not None
        return cancelled

    @app.post("/jobs/{job_id}/retry", response_model=Job)
    def retry(job_id: JobId) -> Job:
        """Redrive a dead-lettered (failed) or cancelled job with a fresh attempt budget."""
        job = store.get(job_id)
        if not job:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="job not found")
        try:
            requeued = store.requeue(job_id)
        except DuplicateJobError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT,
                                detail={"error": "duplicate", "existing_id": exc.existing_id})
        if requeued is None:
            raise HTTPException(status.HTTP_409_CONFLICT,
                                detail=f"only failed or cancelled jobs can be retried (job is {job.status.value})")
        return requeued

    @app.get("/stats", response_model=QueueStats)
    def stats() -> QueueStats:
        return store.stats()

    @app.get("/stats/timeseries", response_model=Timeseries)
    def timeseries(minutes: Annotated[int, Query(ge=1, le=1440)] = 60) -> Timeseries:
        return store.timeseries(minutes)

    @app.get("/workers", response_model=list[WorkerInfo])
    def workers(alive_within_s: Annotated[float, Query(gt=0, le=3600)] = 30.0) -> list[WorkerInfo]:
        return store.list_workers(alive_within_s=alive_within_s)

    @app.get("/metrics")
    def metrics() -> Response:
        """Prometheus text exposition format."""
        st = store.stats()
        lines = ["# HELP scrape_jobs Jobs by status", "# TYPE scrape_jobs gauge"]
        lines += [f'scrape_jobs{{status="{k}"}} {v}' for k, v in sorted(st.by_status.items())]
        lines += ["# HELP scrape_results_total Stored results", "# TYPE scrape_results_total gauge",
                  f"scrape_results_total {st.results}",
                  "# HELP scrape_queue_oldest_ready_age_seconds Age of the oldest job waiting for a worker",
                  "# TYPE scrape_queue_oldest_ready_age_seconds gauge",
                  f"scrape_queue_oldest_ready_age_seconds {st.oldest_ready_age_s:.3f}",
                  "# HELP scrape_schedules Schedules by state", "# TYPE scrape_schedules gauge"]
        scheds = scheduler.list()
        lines += [f'scrape_schedules{{state="enabled"}} {sum(s.enabled for s in scheds)}',
                  f'scrape_schedules{{state="paused"}} {sum(not s.enabled for s in scheds)}']
        ws = store.list_workers()
        lines += ["# HELP scrape_workers_alive Workers with a recent heartbeat",
                  "# TYPE scrape_workers_alive gauge",
                  f"scrape_workers_alive {sum(w.alive for w in ws)}"]
        lines += http_metrics.render()
        return Response("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")

    @app.post("/schedules", status_code=status.HTTP_201_CREATED, response_model=Schedule)
    def create_schedule(req: ScheduleCreate) -> Schedule:
        try:
            return scheduler.create(req)
        except ScheduleExistsError:
            raise HTTPException(status.HTTP_409_CONFLICT, detail="schedule name already exists")

    @app.get("/schedules", response_model=list[Schedule])
    def list_schedules() -> list[Schedule]:
        return scheduler.list()

    @app.get("/schedules/{sid}", response_model=Schedule)
    def get_schedule(sid: ScheduleId) -> Schedule:
        sch = scheduler.get(sid)
        if not sch:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="schedule not found")
        return sch

    def _set_enabled(sid: str, enabled: bool) -> Schedule:
        sch = scheduler.set_enabled(sid, enabled)
        if not sch:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="schedule not found")
        return sch

    @app.post("/schedules/{sid}/pause", response_model=Schedule)
    def pause_schedule(sid: ScheduleId) -> Schedule:
        return _set_enabled(sid, False)

    @app.post("/schedules/{sid}/resume", response_model=Schedule)
    def resume_schedule(sid: ScheduleId) -> Schedule:
        return _set_enabled(sid, True)

    @app.delete("/schedules/{sid}", status_code=status.HTTP_204_NO_CONTENT)
    def delete_schedule(sid: ScheduleId) -> None:
        if not scheduler.delete(sid):
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="schedule not found")

    app.mount("/dashboard", StaticFiles(directory=DASHBOARD_DIR, html=True), name="dashboard")
    return app


DASHBOARD_DIR = Path(__file__).parent / "dashboard"
