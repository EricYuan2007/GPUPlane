"""Checkpoint & evaluation endpoints (registration + listing; eval jobs land in v0.2)."""

from __future__ import annotations

import posixpath

from fastapi import APIRouter, Depends

from gpuctl_common.enums import EventSeverity, EventType
from gpuctl_common.errors import NotFoundError
from gpuctl_common.ids import new_id
from gpuctl_common.models import Checkpoint, CheckpointRegisterRequest, Event
from gpuctl_common.timeutil import now_ms
from gpuctl_server import detector, store, summary
from gpuctl_server.auth import get_ctx, require
from gpuctl_server.ctx import AppCtx

router = APIRouter(tags=["checkpoints"], dependencies=[Depends(require("read"))])


def absolutize(path: str, working_dir: str | None) -> str:
    """SDK inside a job may send relative checkpoint paths; absolutize against the
    job's working_dir so the agent's watcher (absolute paths) upserts the same row."""
    if path and working_dir and not posixpath.isabs(path):
        return posixpath.normpath(posixpath.join(working_dir, path))
    return path


@router.post("/runs/{run_id}/checkpoints", response_model=Checkpoint,
             dependencies=[Depends(require("sdk"))])
async def register_checkpoint(run_id: str, body: CheckpointRegisterRequest,
                              ctx: AppCtx = Depends(get_ctx)) -> Checkpoint:
    """SDK/agent registration path; unique on (run_id, path) so replays dedup."""
    run = await store.get_run(ctx.db, run_id)
    if run is None:
        raise NotFoundError(f"run {run_id} not found")
    # SDK inside a job may send relative paths (see absolutize)
    path = body.path
    if run.job_id:
        job = await store.get_job(ctx.db, run.job_id)
        path = absolutize(path, job.working_dir if job else None)
    ckpt = Checkpoint(id=new_id("ckpt"), run_id=run_id, step=body.step, epoch=body.epoch,
                      path=path, size_bytes=body.size_bytes, fingerprint=body.fingerprint,
                      metadata=body.metadata, created_at=now_ms())
    ckpt = await store.upsert_checkpoint(ctx.db, ckpt)
    await summary.attach_checkpoint_to_best(ctx.db, run_id, body.step, ckpt.id)
    await detector.emit(ctx.db, ctx.bus, Event(
        type=EventType.CHECKPOINT_CREATED, severity=EventSeverity.INFO, run_id=run_id,
        step=body.step, message=f"Checkpoint registered: {path}",
        context={"checkpoint_id": ckpt.id, "size_bytes": body.size_bytes}))
    return ckpt


@router.get("/runs/{run_id}/checkpoints", response_model=list[Checkpoint])
async def list_run_checkpoints(run_id: str, ctx: AppCtx = Depends(get_ctx)) -> list[Checkpoint]:
    run = await store.get_run(ctx.db, run_id)
    if run is None:
        raise NotFoundError(f"run {run_id} not found")
    return await store.list_checkpoints(ctx.db, run_id)


@router.get("/checkpoints/{ckpt_id}", response_model=Checkpoint)
async def get_checkpoint(ckpt_id: str, ctx: AppCtx = Depends(get_ctx)) -> Checkpoint:
    ckpt = await store.get_checkpoint(ctx.db, ckpt_id)
    if ckpt is None:
        raise NotFoundError(f"checkpoint {ckpt_id} not found")
    return ckpt
