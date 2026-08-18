"""Checkpoint & evaluation endpoints (registration, eval jobs, recommendation)."""

from __future__ import annotations

import posixpath

from fastapi import APIRouter, Depends, Query

from gpuctl_common.enums import EventSeverity, EventType, JobType, MetricDirection
from gpuctl_common.errors import NotFoundError, ValidationError
from gpuctl_common.ids import new_id
from gpuctl_common.models import (
    Checkpoint,
    CheckpointRecommendation,
    CheckpointRegisterRequest,
    Evaluation,
    EvaluationCreateRequest,
    Event,
    JobResources,
    JobSubmit,
)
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


async def recommend_from_evaluations(db, run_ids: list[str]) -> CheckpointRecommendation | None:
    """Best checkpoint by the primary metric across SUCCEEDED evaluations."""
    primary = await store.primary_metric_def(db)
    if primary is None:
        return None
    best: tuple[float, Evaluation] | None = None
    for rid in run_ids:
        for ev in await store.list_evaluations(db, run_id=rid):
            if ev.status != "SUCCEEDED" or primary.name not in ev.metrics:
                continue
            v = ev.metrics[primary.name]
            if best is None or (v < best[0] if primary.direction == MetricDirection.MINIMIZE
                                else v > best[0]):
                best = (v, ev)
    if best is None:
        return None
    v, ev = best
    ckpt = await store.get_checkpoint(db, ev.checkpoint_id)
    return CheckpointRecommendation(metric=primary.name, direction=primary.direction,
                                    checkpoint_id=ev.checkpoint_id, run_id=ev.run_id or "",
                                    step=ckpt.step if ckpt else None, value=v)


async def recommend_from_run_metrics(db, run_ids: list[str]) -> CheckpointRecommendation | None:
    """Fallback when no evaluations exist: best checkpoint by the primary metric's
    training-run best value (the value the checkpoint was attached at)."""
    primary = await store.primary_metric_def(db)
    if primary is None:
        return None
    best: tuple[float, str, str, int | None] | None = None  # value, ckpt_id, run_id, step
    for rid in run_ids:
        run = await store.get_run(db, rid)
        if not run or not run.summary:
            continue
        b = run.summary.best.get(primary.name)
        if not b or b.get("checkpoint_id") is None or b.get("value") is None:
            continue
        v = b["value"]
        if best is None or (v < best[0] if primary.direction == MetricDirection.MINIMIZE
                            else v > best[0]):
            best = (v, b["checkpoint_id"], rid, b.get("step"))
    if best is None:
        return None
    v, ckpt_id, rid, step = best
    return CheckpointRecommendation(metric=primary.name, direction=primary.direction,
                                    checkpoint_id=ckpt_id, run_id=rid, step=step, value=v)


@router.get("/checkpoints:recommend", response_model=CheckpointRecommendation)
async def recommend_checkpoint(run_id: str | None = Query(None),
                               experiment_id: str | None = Query(None),
                               ctx: AppCtx = Depends(get_ctx)) -> CheckpointRecommendation:
    """Best checkpoint by the primary metric. Prefers evaluation results; falls back
    to training-run best metrics. Pass a single run_id or a whole experiment_id."""
    if not run_id and not experiment_id:
        raise ValidationError("pass run_id or experiment_id")
    run_ids: list[str]
    if experiment_id:
        if await store.get_experiment(ctx.db, experiment_id) is None:
            raise NotFoundError(f"experiment {experiment_id} not found")
        run_ids = [r.id for r in await store.list_runs(ctx.db, experiment_id=experiment_id, limit=500)]
    else:
        assert run_id is not None
        run = await store.get_run(ctx.db, run_id)
        if run is None:
            raise NotFoundError(f"run {run_id} not found")
        run_ids = [run_id]
    rec = await recommend_from_evaluations(ctx.db, run_ids)
    if rec is None:
        rec = await recommend_from_run_metrics(ctx.db, run_ids)
    if rec is None:
        raise NotFoundError("no checkpoints with the primary metric found "
                            "(set a metric_definitions.is_primary and evaluate or train)")
    return rec


@router.get("/checkpoints/{ckpt_id}", response_model=Checkpoint)
async def get_checkpoint(ckpt_id: str, ctx: AppCtx = Depends(get_ctx)) -> Checkpoint:
    ckpt = await store.get_checkpoint(ctx.db, ckpt_id)
    if ckpt is None:
        raise NotFoundError(f"checkpoint {ckpt_id} not found")
    return ckpt


# ------------------------------------------------------------------ evaluations (v0.2)


@router.post("/checkpoints/{ckpt_id}/evaluations", response_model=Evaluation,
             dependencies=[Depends(require("write"))])
async def create_evaluation(ckpt_id: str, body: EvaluationCreateRequest,
                            ctx: AppCtx = Depends(get_ctx)) -> Evaluation:
    """Queue an EVALUATE job for a checkpoint. The job's env carries the checkpoint
    path (GPUCTL_EVAL_CHECKPOINT) and a result path (GPUCTL_EVAL_OUTPUT); the command
    must write {"metrics": {...}} there, which the runner reports back on success."""
    ckpt = await store.get_checkpoint(ctx.db, ckpt_id)
    if ckpt is None:
        raise NotFoundError(f"checkpoint {ckpt_id} not found")
    train_run = await store.get_run(ctx.db, ckpt.run_id)
    # default to the training job's context: eval usually wants the same GPU
    # shape and the same working tree (the eval script lives next to train.py)
    tj = None
    if train_run and train_run.job_id:
        tj = await store.get_job(ctx.db, train_run.job_id)
    resources = body.resources or (tj.resources if tj else None) \
        or JobResources(gpu=0, cpu_only=True)
    working_dir = body.working_dir or (tj.working_dir if tj else "")

    eval_id = new_id("eval")
    spec = JobSubmit(
        name=f"eval-{ckpt.step if ckpt.step is not None else ckpt.id[:12]}",
        command=body.command,
        working_dir=working_dir,
        env={**body.env,
             "GPUCTL_EVAL_CHECKPOINT": ckpt.path,
             "GPUCTL_EVAL_ID": eval_id},
        type=JobType.EVALUATE,
        resources=resources,
        priority=body.priority,
        node_selector=body.node_selector,
        max_attempts=body.max_attempts,
        project=None,
        experiment=None,
    )
    job = await store.create_job(ctx.db, spec)
    # carry the training run's grouping so evals land in the same project/experiment
    if train_run and (train_run.project_id or train_run.experiment_id):
        await ctx.db.execute(
            "UPDATE jobs SET project_id=?, experiment_id=? WHERE id=?",
            (train_run.project_id, train_run.experiment_id, job.id))
    # run_id links back to the TRAINING run (so :recommend finds evaluations by the
    # run that produced the checkpoint); the eval job itself has its own run once run
    ev = Evaluation(id=eval_id, checkpoint_id=ckpt_id, job_id=job.id, run_id=ckpt.run_id,
                    suite=body.suite, dataset=body.dataset,
                    dataset_version=body.dataset_version, metrics={}, status="QUEUED",
                    created_at=now_ms())
    await store.insert_evaluation(ctx.db, ev)
    await detector.emit(ctx.db, ctx.bus, Event(
        type=EventType.CUSTOM, severity=EventSeverity.INFO, run_id=ckpt.run_id,
        job_id=job.id, message=f"Evaluation queued for checkpoint step {ckpt.step}",
        context={"evaluation_id": eval_id, "checkpoint_id": ckpt_id}))
    return ev


@router.get("/checkpoints/{ckpt_id}/evaluations", response_model=list[Evaluation])
async def list_checkpoint_evaluations(ckpt_id: str, ctx: AppCtx = Depends(get_ctx)) -> list[Evaluation]:
    if await store.get_checkpoint(ctx.db, ckpt_id) is None:
        raise NotFoundError(f"checkpoint {ckpt_id} not found")
    return await store.list_evaluations(ctx.db, checkpoint_id=ckpt_id)


@router.get("/evaluations/{eval_id}", response_model=Evaluation)
async def get_evaluation(eval_id: str, ctx: AppCtx = Depends(get_ctx)) -> Evaluation:
    ev = await store.get_evaluation(ctx.db, eval_id)
    if ev is None:
        raise NotFoundError(f"evaluation {eval_id} not found")
    return ev


@router.get("/evaluations", response_model=list[Evaluation])
async def list_evaluations(run_id: str | None = Query(None),
                           checkpoint_id: str | None = Query(None),
                           ctx: AppCtx = Depends(get_ctx)) -> list[Evaluation]:
    return await store.list_evaluations(ctx.db, checkpoint_id=checkpoint_id, run_id=run_id)
