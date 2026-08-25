"""Semantic-layer REST endpoints (v0.3, design §11.1).

Thin exposure over the pure functions in gpuctl_server.semantics — no business
logic here. The MCP server wraps the same functions; these endpoints serve the
Web UI and any REST-only client. All read scope.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from gpuctl_common.errors import NotFoundError, ValidationError
from gpuctl_common.models import (
    CheckpointComparison,
    CheckpointRecommendation,
    FailureExplanation,
    RunComparison,
    RunDiagnosis,
)
from gpuctl_server import semantics, store
from gpuctl_server.auth import get_ctx, require
from gpuctl_server.ctx import AppCtx

router = APIRouter(tags=["semantics"], dependencies=[Depends(require("read"))])


def _split_ids(raw: str) -> list[str]:
    ids = [s.strip() for s in raw.split(",") if s.strip()]
    if not ids:
        raise ValidationError("pass at least one id (comma-separated)")
    return ids


@router.get("/runs/{run_id}/diagnosis", response_model=RunDiagnosis)
async def diagnose_run(run_id: str, ctx: AppCtx = Depends(get_ctx)) -> RunDiagnosis:
    """Compress a run into semantic conclusions: progress, convergence of the
    primary metric, anomalies, health warnings, and next actions."""
    d = await semantics.diagnose_run(ctx.db, run_id)
    if d is None:
        raise NotFoundError(f"run {run_id} not found")
    return d


@router.get("/runs/compare", response_model=RunComparison)
async def compare_runs(ids: str = Query(..., description="comma-separated run ids"),
                       metric: str | None = Query(None),
                       suite: str | None = Query(None),
                       dataset: str | None = Query(None),
                       dataset_version: str | None = Query(None),
                       ctx: AppCtx = Depends(get_ctx)) -> RunComparison:
    """Side-by-side semantic comparison of runs; picks a best run by the primary
    metric's best value (direction-aware)."""
    return await semantics.compare_runs(
        ctx.db, _split_ids(ids), metric,
        suite=suite, dataset=dataset, dataset_version=dataset_version,
    )


@router.get("/checkpoints/compare", response_model=CheckpointComparison)
async def compare_checkpoints(ids: str = Query(..., description="comma-separated checkpoint ids"),
                              metric: str | None = Query(None),
                              suite: str | None = Query(None),
                              dataset: str | None = Query(None),
                              dataset_version: str | None = Query(None),
                              ctx: AppCtx = Depends(get_ctx)) -> CheckpointComparison:
    """Compare checkpoints by their evaluations' primary metric; picks a best
    checkpoint (direction-aware). Checkpoints without evaluations have value null."""
    return await semantics.compare_checkpoints(
        ctx.db, _split_ids(ids), metric,
        suite=suite, dataset=dataset, dataset_version=dataset_version,
    )


@router.get("/experiments/{experiment_id}/best-checkpoint", response_model=CheckpointRecommendation)
async def experiment_best_checkpoint(experiment_id: str,
                                     metric: str | None = Query(None),
                                     suite: str | None = Query(None),
                                     dataset: str | None = Query(None),
                                     dataset_version: str | None = Query(None),
                                     ctx: AppCtx = Depends(get_ctx)) -> CheckpointRecommendation:
    """Best checkpoint across all runs in an experiment by the primary metric.
    Prefers evaluation results; falls back to training-run best values."""
    if await store.get_experiment(ctx.db, experiment_id) is None:
        raise NotFoundError(f"experiment {experiment_id} not found")
    run_ids = [r.id for r in await store.list_runs(ctx.db, experiment_id=experiment_id, limit=1000)]
    rec = await semantics.get_best_checkpoint(
        ctx.db, run_ids, metric,
        suite=suite, dataset=dataset, dataset_version=dataset_version,
    )
    if rec is None:
        raise NotFoundError("no checkpoints with the primary metric found in this experiment")
    return rec


@router.get("/runs/{run_id}/failure", response_model=FailureExplanation)
async def explain_failure(run_id: str, ctx: AppCtx = Depends(get_ctx)) -> FailureExplanation:
    """Rules-based failure diagnosis: exit code, failure_reason, classified
    events (OOM/NaN/disconnect) and log-line patterns -> structured cause."""
    e = await semantics.explain_failure(ctx.db, run_id=run_id)
    if e is None:
        raise NotFoundError(f"run {run_id} not found")
    return e
