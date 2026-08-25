"""Run endpoints: query, summary, metrics, SDK run lifecycle."""

from __future__ import annotations

import asyncio
import json
import math
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse

from gpuctl_common.enums import EventSeverity, EventType, RunSource, RunStatus
from gpuctl_common.errors import NotFoundError, ValidationError
from gpuctl_common.models import (
    Event,
    MetricBatch,
    MetricDefinition,
    MetricDefinitionUpdate,
    MetricQueryRequest,
    PrimaryMetricRequest,
    PrimaryMetricSelection,
    Run,
    RunCreateRequest,
    RunFinishRequest,
    RunSummary,
)
from gpuctl_common.timeutil import now_ms
from gpuctl_server import detector, store, summary
from gpuctl_server.auth import get_ctx, request_token, require, require_run_ingest
from gpuctl_server.ctx import AppCtx

router = APIRouter(tags=["runs"])


@router.post("/runs", response_model=Run, dependencies=[Depends(require("sdk"))])
async def create_sdk_run(
    body: RunCreateRequest, request: Request, ctx: AppCtx = Depends(get_ctx)
) -> Run:
    """SDK self-registration (bare `python train.py` outside the platform)."""
    project_id = await store.ensure_project(ctx.db, body.project)
    experiment_id = (
        await store.ensure_experiment(ctx.db, project_id, body.experiment) if body.experiment else None
    )
    source = RunSource.IMPORT if body.source == "import" else RunSource.SDK
    run = await store.create_run(
        ctx.db,
        job_id=None,
        attempt=None,
        node_id=None,
        source=source,
        name=body.name,
        config=body.config,
        project_id=project_id,
        experiment_id=experiment_id,
    )
    await store.update_run(ctx.db, run.id, started_at=now_ms())
    token = request_token(request)
    assert token is not None  # require("sdk") already authenticated it
    await store.grant_run_ingest_token(ctx.db, run.id, token)
    await detector.emit(
        ctx.db,
        ctx.bus,
        Event(
            type=EventType.RUN_STARTED,
            severity=EventSeverity.INFO,
            run_id=run.id,
            message=f"SDK run registered: {body.name or run.id}",
            context={"project": body.project, "experiment": body.experiment},
        ),
    )
    created = await store.get_run(ctx.db, run.id)
    assert created is not None
    return created


@router.post("/runs/{run_id}/finish", dependencies=[Depends(require_run_ingest)])
async def finish_run(run_id: str, body: RunFinishRequest, ctx: AppCtx = Depends(get_ctx)) -> dict:
    run = await store.get_run(ctx.db, run_id)
    if run is None:
        raise NotFoundError(f"run {run_id} not found")
    if run.status.is_terminal:  # idempotent
        return {"run_id": run_id, "status": run.status.value}
    final = body.status.upper()
    allowed = (
        RunStatus.SUCCEEDED.value,
        RunStatus.FAILED.value,
        RunStatus.CANCELLED.value,
        RunStatus.IMPORTED.value,
    )
    if final not in allowed:
        raise ValidationError(f"invalid final status: {body.status}")
    if final == RunStatus.IMPORTED.value and run.source != RunSource.IMPORT:
        raise ValidationError("IMPORTED is only valid for source=import runs")
    if run.job_id:
        raise ValidationError("job-owned runs are finalized by the agent, not the SDK")
    await store.update_run(ctx.db, run_id, status=final, finished_at=now_ms())
    s = run.summary or RunSummary(updated_at=now_ms())
    s.status = final
    s.updated_at = now_ms()
    await store.save_summary(ctx.db, run_id, s)
    await detector.emit(
        ctx.db,
        ctx.bus,
        Event(
            type=EventType.RUN_FINISHED,
            severity=(EventSeverity.INFO if final in ("SUCCEEDED", "IMPORTED") else EventSeverity.WARNING),
            run_id=run_id,
            message=f"Run finished: {final}",
        ),
    )
    return {"run_id": run_id, "status": final}


@router.get("/runs", response_model=list[Run], dependencies=[Depends(require("read"))])
async def list_runs(
    experiment_id: str | None = Query(None),
    project_id: str | None = Query(None),
    job_id: str | None = Query(None),
    status: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    ctx: AppCtx = Depends(get_ctx),
) -> list[Run]:
    return await store.list_runs(ctx.db, experiment_id=experiment_id,
                                 project_id=project_id, job_id=job_id,
                                 status=status, limit=limit)


@router.get("/runs/{run_id}", response_model=Run, dependencies=[Depends(require("read"))])
async def get_run(run_id: str, ctx: AppCtx = Depends(get_ctx)) -> Run:
    run = await store.get_run(ctx.db, run_id)
    if run is None:
        raise NotFoundError(f"run {run_id} not found")
    return run


@router.get("/runs/{run_id}/summary", response_model=RunSummary, dependencies=[Depends(require("read"))])
async def get_run_summary(run_id: str, ctx: AppCtx = Depends(get_ctx)) -> RunSummary:
    run = await store.get_run(ctx.db, run_id)
    if run is None:
        raise NotFoundError(f"run {run_id} not found")
    if run.summary is None:
        return RunSummary(status=run.status.value, updated_at=now_ms())
    return run.summary


def _series_from_rows(run_id: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    series: dict[str, list[list]] = {}
    for r in rows:
        v = r["value"]
        # JSON has no NaN/Inf literal; null keeps the response parseable (uPlot gap)
        series.setdefault(r["name"], []).append([r["ts"], r["step"], v if math.isfinite(v) else None])
    return {"run_id": run_id, "series": series}


@router.get("/runs/{run_id}/metrics", dependencies=[Depends(require("read"))])
async def query_metrics(
    run_id: str,
    names: str | None = Query(None),
    window_s: int | None = Query(None),
    step_from: int | None = Query(None),
    step_to: int | None = Query(None),
    limit: int = Query(20000, ge=1, le=100000),
    ctx: AppCtx = Depends(get_ctx),
) -> dict:
    run = await store.get_run(ctx.db, run_id)
    if run is None:
        raise NotFoundError(f"run {run_id} not found")
    name_list = [n.strip() for n in names.split(",")] if names else None
    since = now_ms() - window_s * 1000 if window_s else None
    rows = await store.query_metrics(
        ctx.db, run_id, name_list, since_ms=since, step_from=step_from, step_to=step_to, limit=limit
    )
    return _series_from_rows(run_id, rows)


@router.post("/runs/metrics:query", dependencies=[Depends(require("read"))])
async def query_metrics_batch(body: MetricQueryRequest, ctx: AppCtx = Depends(get_ctx)) -> dict:
    """Batch metric fetch for overlay charts: one POST instead of N single-run GETs.

    Returns {run_id: {"run_id", "series"}} keyed by run id, same per-run shape as
    GET /runs/{run_id}/metrics.
    """
    out: dict[str, Any] = {}
    for run_id in body.run_ids:
        run = await store.get_run(ctx.db, run_id)
        if run is None:
            raise NotFoundError(f"run {run_id} not found")
        rows = await store.query_metrics(
            ctx.db, run_id, body.names, step_from=body.step_from, step_to=body.step_to,
            limit=body.limit,
        )
        out[run_id] = _series_from_rows(run_id, rows)
    return out


@router.get("/runs/{run_id}/metrics/stream", dependencies=[Depends(require("read"))])
async def stream_metrics(
    request: Request,
    run_id: str,
    names: str | None = Query(None),
    ctx: AppCtx = Depends(get_ctx),
) -> StreamingResponse:
    """Live metric points (SSE). Subscribes to the `metrics:{run_id}` pubsub topic
    fed by insert_metrics_once; the console pairs this with a step-watermark poll
    (step_from) so points dropped under pubsub pressure are repaired."""
    run = await store.get_run(ctx.db, run_id)
    if run is None:
        raise NotFoundError(f"run {run_id} not found")
    wanted = {n.strip() for n in names.split(",")} if names else None

    async def gen():  # type: ignore[no-untyped-def]
        q = ctx.bus.subscribe(f"metrics:{run_id}")
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    item = await asyncio.wait_for(q.get(), timeout=15.0)
                    if wanted and item.get("name") not in wanted:
                        continue
                    yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
                except TimeoutError:
                    yield ": heartbeat\n\n"
        finally:
            ctx.bus.unsubscribe(f"metrics:{run_id}", q)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/runs/{run_id}/metrics:batch", dependencies=[Depends(require_run_ingest)])
async def ingest_metrics(run_id: str, batch: MetricBatch, ctx: AppCtx = Depends(get_ctx)) -> dict:
    """SDK ingest path (GPUCTL_TOKEN with sdk/write scope). Idempotent by (run_id, seq)."""
    if batch.run_id != run_id:
        raise ValidationError("run_id mismatch between path and body")
    run = await store.get_run(ctx.db, run_id)
    if run is None:
        raise NotFoundError(f"run {run_id} not found")
    if run.status.is_terminal:
        raise ValidationError(f"run {run_id} is terminal ({run.status.value})")
    if not batch.points:
        return {"accepted": 0, "dedup": True}
    # cursor + insert in one tx: a failed insert must NOT burn the seq, or the
    # SDK's retry of the same seq would be deduped and the batch lost forever
    accepted = await store.insert_metrics_once(ctx.db, run_id, batch.seq, batch.points, bus=ctx.bus)
    if accepted:
        await summary.update_summary_on_metrics(ctx.db, run_id, batch.points)
        await detector.detect_on_metrics(ctx.db, ctx.bus, run_id, batch.points, run.job_id)
    return {"accepted": len(batch.points) if accepted else 0, "dedup": not accepted}


@router.get(
    "/metric-definitions", response_model=list[MetricDefinition], dependencies=[Depends(require("read"))]
)
async def list_metric_defs(
    project_id: str | None = Query(None),
    experiment_id: str | None = Query(None),
    ctx: AppCtx = Depends(get_ctx),
) -> list[MetricDefinition]:
    await _validate_primary_scope(ctx, project_id, experiment_id)
    return await store.list_metric_defs(
        ctx.db, project_id=project_id, experiment_id=experiment_id
    )


@router.put(
    # :path so hierarchical metric names ("train/loss") survive routing —
    # a plain {name} never matches a slash, encoded or not
    "/metric-definitions/{name:path}", response_model=MetricDefinition,
    dependencies=[Depends(require("write"))],
)
async def put_metric_def(
    name: str, body: MetricDefinition, ctx: AppCtx = Depends(get_ctx)
) -> MetricDefinition:
    body.name = name
    await store.upsert_metric_def(ctx.db, body)
    return body


@router.patch(
    "/metric-definitions/{name:path}", response_model=MetricDefinition,
    dependencies=[Depends(require("write"))],
)
async def patch_metric_def(
    name: str, body: MetricDefinitionUpdate, ctx: AppCtx = Depends(get_ctx)
) -> MetricDefinition:
    updated = await store.update_metric_def_metadata(ctx.db, name, body)
    if updated is None:
        raise NotFoundError(f"metric definition {name} not found")
    return updated


async def _validate_primary_scope(
    ctx: AppCtx, project_id: str | None, experiment_id: str | None
) -> None:
    if project_id and experiment_id:
        raise ValidationError("pass project_id or experiment_id, not both")
    if project_id and await store.get_project(ctx.db, project_id) is None:
        raise NotFoundError(f"project {project_id} not found")
    if experiment_id and await store.get_experiment(ctx.db, experiment_id) is None:
        raise NotFoundError(f"experiment {experiment_id} not found")


@router.put(
    "/primary-metric", response_model=PrimaryMetricSelection,
    dependencies=[Depends(require("write"))],
)
async def set_primary_metric(
    body: PrimaryMetricRequest, ctx: AppCtx = Depends(get_ctx)
) -> PrimaryMetricSelection:
    """Set or clear global/project/experiment primary selection.

    Clearing a scoped override restores inheritance from its parent scope.
    """
    await _validate_primary_scope(ctx, body.project_id, body.experiment_id)
    if body.metric and await store.get_metric_def(ctx.db, body.metric) is None:
        raise NotFoundError(f"metric definition {body.metric} not found")
    return await store.set_primary_metric(
        ctx.db, body.metric, project_id=body.project_id,
        experiment_id=body.experiment_id,
    )
