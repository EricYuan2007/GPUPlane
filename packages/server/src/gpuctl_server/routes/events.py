"""Event endpoints + SSE event stream."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse

from gpuctl_common.enums import EventType
from gpuctl_common.errors import NotFoundError
from gpuctl_common.models import Event, EventCreateRequest
from gpuctl_server import detector, store
from gpuctl_server.auth import get_ctx, require, require_run_ingest
from gpuctl_server.ctx import AppCtx

router = APIRouter(tags=["events"], dependencies=[Depends(require("read"))])


@router.post("/runs/{run_id}/events", response_model=Event,
             dependencies=[Depends(require_run_ingest)])
async def create_event(run_id: str, body: EventCreateRequest,
                       ctx: AppCtx = Depends(get_ctx)) -> Event:
    run = await store.get_run(ctx.db, run_id)
    if run is None:
        raise NotFoundError(f"run {run_id} not found")
    if run.status.is_terminal:
        from gpuctl_common.errors import ValidationError
        raise ValidationError(f"run {run_id} is terminal ({run.status.value})")
    return await detector.emit(ctx.db, ctx.bus, Event(
        type=EventType.CUSTOM, severity=body.severity, run_id=run_id, job_id=run.job_id,
        step=body.step, message=body.message, context=body.context))


@router.get("/events", response_model=list[Event])
async def list_events(run_id: str | None = Query(None), job_id: str | None = Query(None),
                      node_id: str | None = Query(None), type_: str | None = Query(None, alias="type"),
                      severity: str | None = Query(None), limit: int = Query(200, ge=1, le=1000),
                      ctx: AppCtx = Depends(get_ctx)) -> list[Event]:
    return await store.list_events(ctx.db, run_id=run_id, job_id=job_id, node_id=node_id,
                                   type_=type_, severity=severity, limit=limit)


@router.get("/events/stream")
async def stream_events(request: Request, severity: str | None = Query(None),
                        ctx: AppCtx = Depends(get_ctx)):
    async def gen():
        q = ctx.bus.subscribe("events")
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    item = await asyncio.wait_for(q.get(), timeout=15.0)
                    if severity and item.get("severity") != severity:
                        continue
                    yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
                except TimeoutError:
                    yield ": heartbeat\n\n"
        finally:
            ctx.bus.unsubscribe("events", q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
