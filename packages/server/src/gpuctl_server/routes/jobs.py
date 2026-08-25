"""Job endpoints + log tail & SSE streaming."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse

from gpuctl_common.enums import EventSeverity, EventType, JobStatus
from gpuctl_common.errors import ConflictError, NotFoundError
from gpuctl_common.models import MAX_I64_SAFE, Event, Job, JobSubmit
from gpuctl_server import detector, store
from gpuctl_server.auth import get_ctx, request_token, require, scope_of
from gpuctl_server.ctx import AppCtx
from gpuctl_server.scheduler import request_cancel

router = APIRouter(tags=["jobs"])


def _read_view(ctx: AppCtx, request: Request, job: Job) -> Job:
    if scope_of(ctx, request_token(request)) == "write":
        return job
    return job.model_copy(update={"env": {key: "***" for key in job.env}})


@router.post("/jobs", response_model=Job, dependencies=[Depends(require("write"))])
async def submit_job(spec: JobSubmit, ctx: AppCtx = Depends(get_ctx)) -> Job:
    if not spec.command:
        from gpuctl_common.errors import ValidationError
        raise ValidationError("command must not be empty")
    if spec.runner.value == "docker" and not spec.image:
        from gpuctl_common.errors import ValidationError
        raise ValidationError("runner=docker requires an image")
    job = await store.create_job(ctx.db, spec)
    await detector.emit(ctx.db, ctx.bus, Event(
        type=EventType.JOB_QUEUED, severity=EventSeverity.INFO, job_id=job.id,
        message=f"Job queued: {job.name} (priority={job.priority})"))
    return job


@router.get("/jobs", response_model=list[Job], dependencies=[Depends(require("read"))])
async def list_jobs(request: Request, status: str | None = Query(None), limit: int = Query(100, ge=1, le=500),
                    before: int | None = Query(None, ge=0, le=MAX_I64_SAFE),
                    ctx: AppCtx = Depends(get_ctx)) -> list[Job]:
    jobs = await store.list_jobs(ctx.db, status=status, limit=limit, before=before)
    return [_read_view(ctx, request, job) for job in jobs]


@router.get("/jobs/{job_id}", response_model=Job, dependencies=[Depends(require("read"))])
async def get_job(job_id: str, request: Request, ctx: AppCtx = Depends(get_ctx)) -> Job:
    job = await store.get_job(ctx.db, job_id)
    if job is None:
        raise NotFoundError(f"job {job_id} not found")
    return _read_view(ctx, request, job)


@router.post("/jobs/{job_id}/cancel", dependencies=[Depends(require("write"))])
async def cancel_job(job_id: str, ctx: AppCtx = Depends(get_ctx)) -> dict:
    result = await request_cancel(ctx, job_id)
    return {"job_id": job_id, "result": result}


@router.post("/jobs/{job_id}/retry", response_model=Job, dependencies=[Depends(require("write"))])
async def retry_job(job_id: str, ctx: AppCtx = Depends(get_ctx)) -> Job:
    job = await store.get_job(ctx.db, job_id)
    if job is None:
        raise NotFoundError(f"job {job_id} not found")
    if not job.status.is_terminal and job.status != JobStatus.LOST:
        raise ConflictError(f"job is {job.status}, cannot retry")
    await store.update_job_status(ctx.db, job_id, JobStatus.QUEUED,
                                  cancel_requested=0, finished_at=None, exit_code=None,
                                  failure_reason="")
    job = await store.get_job(ctx.db, job_id)
    assert job is not None
    await detector.emit(ctx.db, ctx.bus, Event(
        type=EventType.JOB_QUEUED, severity=EventSeverity.INFO, job_id=job.id,
        message=f"Job requeued manually: {job.name}"))
    return job


@router.get("/jobs/{job_id}/logs", dependencies=[Depends(require("read"))])
async def get_logs(job_id: str, stream: str = Query("combined"), tail: int = Query(200, ge=1, le=2000),
                   ctx: AppCtx = Depends(get_ctx)) -> dict:
    job = await store.get_job(ctx.db, job_id)
    if job is None:
        raise NotFoundError(f"job {job_id} not found")
    rows = await store.tail_logs(ctx.db, job_id, stream, tail)
    rows.reverse()
    return {"job_id": job_id, "stream": stream, "lines": rows,
            "note": "server keeps only the tail; full logs live on the agent host"}


@router.get("/jobs/{job_id}/logs/stream", dependencies=[Depends(require("read"))])
async def stream_logs(job_id: str, request: Request, stream: str = Query("combined"),
                      include_tail: int = Query(50, ge=0, le=500),
                      ctx: AppCtx = Depends(get_ctx)):
    """SSE stream of live log lines (starts with recent tail for context)."""
    job = await store.get_job(ctx.db, job_id)
    if job is None:
        raise NotFoundError(f"job {job_id} not found")

    async def gen():
        q = ctx.bus.subscribe(f"logs:{job_id}")
        try:
            tail_rows = await store.tail_logs(ctx.db, job_id, stream, include_tail)
            for r in reversed(tail_rows):
                yield f"data: {r['line']}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    item = await asyncio.wait_for(q.get(), timeout=15.0)
                    for line in item["lines"]:
                        yield f"data: {line}\n\n"
                except TimeoutError:
                    yield ": heartbeat\n\n"
        finally:
            ctx.bus.unsubscribe(f"logs:{job_id}", q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/jobs/{job_id}/runs", dependencies=[Depends(require("read"))])
async def job_runs(job_id: str, ctx: AppCtx = Depends(get_ctx)) -> list[dict]:
    rows = await ctx.db.fetchall(
        "SELECT id, attempt, status, created_at, started_at, finished_at FROM runs"
        " WHERE job_id=? ORDER BY attempt ASC", (job_id,))
    return rows
