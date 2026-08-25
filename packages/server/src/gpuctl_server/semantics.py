"""Semantic layer: rules+statistics functions that compress a run's raw data into
conclusions an agent (or human) can act on directly.

Design §10.3: ALL of diagnose_run / compare_runs / compare_checkpoints /
get_best_checkpoint / explain_failure are plain Python functions here. REST and
MCP are thin exposure layers. No LLM — results are reproducible, free, offline.

Every function returns structured JSON with a `next_actions` field guiding the
caller to the right next tool call (design §11.2 line 563), so an agent can
walk the experiment loop without blind polling.
"""

from __future__ import annotations

import math
from typing import Any

from gpuctl_common.enums import EventType, MetricDirection
from gpuctl_common.errors import NotFoundError, ValidationError
from gpuctl_common.models import (
    CheckpointComparison,
    CheckpointComparisonEntry,
    CheckpointRecommendation,
    Evaluation,
    FailureExplanation,
    Job,
    NextAction,
    Run,
    RunComparison,
    RunComparisonEntry,
    RunDiagnosis,
)
from gpuctl_server import store
from gpuctl_server.db import Database

# Anomaly event types surfaced in diagnoses (EventDetector §10.1 already classified these)
ANOMALY_TYPES = {
    EventType.LOSS_NAN, EventType.LOSS_SPIKE, EventType.OVERFITTING_SUSPECTED,
    EventType.OOM, EventType.GPU_UNDERUTILIZED, EventType.DISK_LOW,
    EventType.AGENT_DISCONNECTED, EventType.JOB_LOST,
}

# How many recent metric points to inspect for convergence/stall checks
CONV_WINDOW = 30
# A run is "stalled" if the primary metric hasn't improved (moved at least this
# fraction of its scale) over the last CONV_WINDOW points — heuristic, not a claim
STALL_REL_EPS = 0.01

# Known log-line patterns -> likely cause for explain_failure
_LOG_PATTERNS: list[tuple[str, str, str]] = [
    ("CUDA out of memory", "OOM",
     "Reduce batch size, enable gradient checkpointing/accumulation, or free GPU memory"),
    ("RuntimeError: NCCL", "NCCL collective error",
     "Check multi-GPU connectivity (nvidia-smi/nvtop), set NCCL_DEBUG=INFO, verify ib/transport"),
    ("Address already in use", "port conflict",
     "Free the port (e.g. torchrun --master_port) or pick another"),
    ("No such file or directory", "missing file/path",
     "Verify working_dir and that input files exist on the agent host"),
    ("ModuleNotFoundError", "missing dependency",
     "Install the missing package in the agent's environment"),
    ("KeyError", "config/key error",
     "Check the config key referenced in the traceback"),
    ("AssertionError", "assertion failed",
     "Inspect the assertion in the traceback — usually a config/data shape mismatch"),
    ("KeyboardInterrupt", "cancelled by user", "No fix needed — the run was interrupted"),
]


def _finite(v: float | None) -> bool:
    return v is not None and math.isfinite(v)


def _better(direction: MetricDirection, a: float | None, b: float | None) -> bool:
    """Is `a` better than `b` under the given optimization direction? None is
    never better than anything; anything (finite) is better than None."""
    if a is None:
        return False
    if b is None:
        return True
    return a < b if direction == MetricDirection.MINIMIZE else a > b


def _common_primary_scope(runs: list[Run]) -> tuple[str | None, str | None]:
    """Most-specific ownership scope shared by every run.

    Cross-experiment comparisons deliberately ignore experiment overrides;
    cross-project comparisons deliberately ignore project overrides.
    """
    if not runs:
        return None, None
    first_project = runs[0].project_id
    project_id = (
        first_project
        if first_project is not None and all(r.project_id == first_project for r in runs)
        else None
    )
    first_experiment = runs[0].experiment_id
    experiment_id = (
        first_experiment
        if project_id and first_experiment is not None
        and all(r.experiment_id == first_experiment for r in runs)
        else None
    )
    return project_id, experiment_id


async def _primary(
    db: Database, metric: str | None, *, runs: list[Run] | None = None
) -> tuple[Any | None, str | None]:
    """Resolve the effective primary metric definition: explicit override, else the
    registered is_primary metric. Returns (def, name) or (None, None)."""
    if metric:
        if d := await store.get_metric_def(db, metric):
            return d, d.name
        return None, metric  # name known but no def registered yet
    project_id, experiment_id = _common_primary_scope(runs or [])
    p = await store.primary_metric_def(
        db, project_id=project_id, experiment_id=experiment_id
    )
    return p, (p.name if p else None)


async def diagnose_run(db: Database, run_id: str) -> RunDiagnosis | None:
    """Compress a run into semantic conclusions: progress, convergence of the
    primary metric, anomalies, health warnings, and next actions."""
    run = await store.get_run(db, run_id)
    if run is None:
        return None
    s = run.summary
    primary_def, primary_name = await _primary(db, None, runs=[run])
    direction = primary_def.direction if primary_def else MetricDirection.MINIMIZE

    convergence: dict[str, Any] = {}
    if primary_name and s:
        convergence["trend"] = s.trend.get(primary_name)
        convergence["latest"] = s.latest.get(primary_name)
        best = s.best.get(primary_name)
        convergence["best"] = best.get("value") if best else None
        convergence["best_step"] = best.get("step") if best else None
        convergence["improving"] = _is_improving(db_run=run, metric=primary_name,
                                                 direction=direction)
        convergence["stalled"] = _is_stalled(run, primary_name)
        # heldout-eval lens (checkpoint evaluations), separate from the
        # in-training stream above. Surfaced as DATA for the agent to reason
        # about overfit / early-stop. We deliberately do NOT auto-emit an
        # OVERFITTING warning here: a correct overfit signal needs a
        # train-trajectory-vs-eval-trajectory comparison (short-series-safe),
        # which belongs in the EventDetector — not a brittle
        # eval_best_step < best_step heuristic, which false-positives on healthy
        # runs whose eval merely peaked early and false-negatives when the
        # in-training eval stream itself degrades (round-5 sim5 finding H1).
        ev = await _best_eval(db, run_id, primary_name, direction)
        if ev is not None:
            convergence["eval_best"] = ev["value"]
            convergence["eval_best_step"] = ev["step"]

    anomalies = [
        {"type": e.type.value, "severity": e.severity.value, "message": e.message,
         "step": e.step, "ts": e.ts}
        for e in await store.list_events(db, run_id=run_id, limit=100)
        if e.type in ANOMALY_TYPES
    ]

    next_actions: list[NextAction] = []
    if primary_name:
        next_actions.append(NextAction(
            tool="get_best_checkpoint", args={"run_id": run_id, "metric": primary_name},
            reason="retrieve the recommended checkpoint for this run"))
    next_actions.append(NextAction(
        tool="compare_runs", args={"ids": [run_id]},
        reason="see how this run ranks against siblings"))
    if s and s.status == "RUNNING" and convergence.get("stalled"):
        next_actions.append(NextAction(
            tool="compare_checkpoints",
            args={"ids": [c.id for c in await store.list_checkpoints(db, run_id)]},
            reason="primary metric has stalled — compare existing checkpoints"))
    if any(a["type"] == EventType.OOM.value for a in anomalies):
        next_actions.append(NextAction(
            tool="explain_failure", args={"run_id": run_id},
            reason="OOM detected — get a structured failure explanation"))

    health_warnings: list[dict[str, Any]] = list(s.health.get("warnings", []) if s else [])

    return RunDiagnosis(
        run_id=run_id, name=run.name, status=s.status if s else run.status,
        progress=s.progress if s else {}, primary_metric=primary_name,
        convergence=convergence, anomalies=anomalies,
        health_warnings=health_warnings,
        next_actions=next_actions,
    )


def _is_improving(db_run: Run, metric: str, direction: MetricDirection) -> bool | None:
    """Has the primary metric moved in the desired direction lately? Uses the
    summary trend (computed by summary.py from a rolling window)."""
    s = db_run.summary
    if not s or metric not in s.trend:
        return None
    trend = s.trend[metric]
    if trend == "unknown":
        return None  # too few points to judge — must NOT report False (misleads early-stop)
    if trend == "stable":
        return False
    if direction == MetricDirection.MINIMIZE:
        return trend == "decreasing"
    return trend == "increasing"


def _is_stalled(run: Run, metric: str) -> bool:
    """Heuristic: True only if the primary metric has plateaued — the rolling-
    window trend is flat ("stable"). A run whose latest equals its best is still
    hitting new bests (improving), NOT stalled; short sequences (trend
    "unknown") lack data to judge, so return False rather than cry wolf."""
    s = run.summary
    if not s or metric not in s.best or metric not in s.trend:
        return False
    trend = s.trend.get(metric)
    if trend in (None, "unknown"):
        return False
    return trend == "stable"


def _protocol(ev: Evaluation) -> tuple[str, str, str]:
    return ev.suite, ev.dataset, ev.dataset_version


def _protocol_dict(protocol: tuple[str, str, str] | None) -> dict[str, str] | None:
    if protocol is None:
        return None
    return {"suite": protocol[0], "dataset": protocol[1], "dataset_version": protocol[2]}


def _resolve_protocol(
    evaluations: list[Evaluation], metric: str,
    suite: str | None, dataset: str | None, dataset_version: str | None,
) -> tuple[str, str, str] | None:
    eligible = [
        ev for ev in evaluations
        if ev.status == "SUCCEEDED" and metric in ev.metrics
        and (suite is None or ev.suite == suite)
        and (dataset is None or ev.dataset == dataset)
        and (dataset_version is None or ev.dataset_version == dataset_version)
    ]
    protocols = sorted({_protocol(ev) for ev in eligible})
    if len(protocols) > 1:
        rendered = [
            {"suite": p[0], "dataset": p[1], "dataset_version": p[2]} for p in protocols
        ]
        raise ValidationError(
            f"evaluations use incompatible protocols: {rendered}; "
            "filter by suite, dataset, and dataset_version"
        )
    if not protocols and any(v is not None for v in (suite, dataset, dataset_version)):
        raise ValidationError("no succeeded evaluations match the requested evaluation protocol")
    return protocols[0] if protocols else None


async def _best_eval(db: Database, run_id: str, metric: str,
                    direction: MetricDirection,
                    protocol: tuple[str, str, str] | None = None) -> dict[str, Any] | None:
    """Best SUCCEEDED checkpoint evaluation of a run for `metric`. Returns
    {value, step, checkpoint_id} or None. Used by compare_runs (value) and
    diagnose_run (step) so run-level semantics reflect heldout eval results,
    not just training-time metrics."""
    best: dict[str, Any] | None = None
    for ev in await store.list_evaluations(db, run_id=run_id):
        if ev.status != "SUCCEEDED" or metric not in ev.metrics:
            continue
        if protocol is not None and _protocol(ev) != protocol:
            continue
        v = ev.metrics[metric]
        if _finite(v) and (best is None or _better(direction, v, best["value"])):
            best = {"value": v, "checkpoint_id": ev.checkpoint_id, "run_id": ev.run_id}
    if best is not None:
        ckpt = await store.get_checkpoint(db, best["checkpoint_id"])
        best["step"] = ckpt.step if ckpt else None
    return best


async def _best_eval_value(db: Database, run_id: str, metric: str,
                           direction: MetricDirection,
                           protocol: tuple[str, str, str] | None = None) -> float | None:
    """Best primary-metric value from SUCCEEDED checkpoint evaluations of a run
    (None if none). Thin wrapper over _best_eval for callers that need only the
    value (compare_runs ranks runs by it)."""
    ev = await _best_eval(db, run_id, metric, direction, protocol)
    return ev["value"] if ev else None


async def compare_runs(
    db: Database, ids: list[str], metric: str | None = None, *,
    suite: str | None = None, dataset: str | None = None,
    dataset_version: str | None = None,
) -> RunComparison:
    """Side-by-side semantic comparison of runs. Picks a best run by the primary
    metric — preferring SUCCEEDED checkpoint evaluations (heldout) and falling
    back to the training-run summary best, mirroring get_best_checkpoint so the
    two agree. Returns next_actions."""
    runs = [r for r in [await store.get_run(db, rid) for rid in ids] if r is not None]
    found_run_ids = {run.id for run in runs}
    missing = [rid for rid in ids if rid not in found_run_ids]
    if missing:
        raise NotFoundError(f"runs not found: {missing}")
    primary_def, primary_name = await _primary(db, metric, runs=runs)
    direction = primary_def.direction if primary_def else MetricDirection.MINIMIZE
    evaluations = [
        ev for run in runs for ev in await store.list_evaluations(db, run_id=run.id)
    ]
    protocol = _resolve_protocol(
        evaluations, primary_name, suite, dataset, dataset_version
    ) if primary_name else None
    entries: list[RunComparisonEntry] = []
    best_run: str | None = None
    best_val: float | None = None
    for r in runs:
        s = r.summary
        latest: float | None = None
        trend: str | None = None
        if s and primary_name:
            latest = s.latest.get(primary_name)
            trend = s.trend.get(primary_name)
        # best value: eval results first, training summary best as fallback
        val = await _best_eval_value(db, r.id, primary_name, direction, protocol) \
            if primary_name else None
        if val is None and s and primary_name:
            b = s.best.get(primary_name)
            if b and _finite(b.get("value")):
                val = b["value"]
        if _finite(val) and (best_val is None or _better(direction, val, best_val)):
            best_val, best_run = val, r.id
        entries.append(RunComparisonEntry(
            run_id=r.id, name=r.name, status=s.status if s else r.status,
            progress=s.progress if s else {}, primary_metric=primary_name,
            best=val, latest=latest, trend=trend,
        ))

    for ent in entries:
        ent.is_best = (ent.run_id == best_run)

    next_actions: list[NextAction] = [NextAction(
        tool="get_best_checkpoint", args={"metric": primary_name} if primary_name else {},
        reason="retrieve the best checkpoint across these runs")]
    if best_run:
        next_actions.append(NextAction(
            tool="diagnose_run", args={"run_id": best_run},
            reason="drill into the best-performing run"))

    return RunComparison(metric=primary_name, direction=direction.value,
                         runs=entries, best_run_id=best_run, next_actions=next_actions,
                         evaluation_protocol=_protocol_dict(protocol))


async def compare_checkpoints(db: Database, ids: list[str],
                              metric: str | None = None, *,
                              suite: str | None = None, dataset: str | None = None,
                              dataset_version: str | None = None) -> CheckpointComparison:
    """Compare checkpoints by their evaluations' primary metric. Picks a best
    checkpoint (direction-aware). Checkpoints without evaluations have value None."""
    ckpts = [c for c in [await store.get_checkpoint(db, cid) for cid in ids] if c is not None]
    found_checkpoint_ids = {ckpt.id for ckpt in ckpts}
    missing = [cid for cid in ids if cid not in found_checkpoint_ids]
    if missing:
        raise NotFoundError(f"checkpoints not found: {missing}")
    owner_runs = [
        run for run in [await store.get_run(db, ckpt.run_id) for ckpt in ckpts]
        if run is not None
    ]
    primary_def, primary_name = await _primary(db, metric, runs=owner_runs)
    direction = primary_def.direction if primary_def else MetricDirection.MINIMIZE
    all_evals = [
        ev for ckpt in ckpts for ev in await store.list_evaluations(db, checkpoint_id=ckpt.id)
    ]
    protocol = _resolve_protocol(
        all_evals, primary_name, suite, dataset, dataset_version
    ) if primary_name else None
    entries: list[CheckpointComparisonEntry] = []
    best_ckpt: str | None = None
    best_val: float | None = None
    for c in ckpts:
        evals = await store.list_evaluations(db, checkpoint_id=c.id)
        eval_rows: list[dict[str, Any]] = []
        val: float | None = None
        for e in evals:
            if protocol is not None and _protocol(e) != protocol:
                continue
            ev_val = e.metrics.get(primary_name) if primary_name else None
            if primary_name and _finite(ev_val) and e.status == "SUCCEEDED" \
                    and (val is None or _better(direction, ev_val, val)):
                val = ev_val
            eval_rows.append({"eval_id": e.id, "suite": e.suite, "status": e.status,
                              "value": ev_val})
        if _finite(val) and (best_val is None or _better(direction, val, best_val)):
            best_val, best_ckpt = val, c.id
        entries.append(CheckpointComparisonEntry(
            checkpoint_id=c.id, run_id=c.run_id, step=c.step, path=c.path,
            primary_value=val, evaluations=eval_rows, is_best=False))

    for ent in entries:
        ent.is_best = (ent.checkpoint_id == best_ckpt)

    next_actions: list[NextAction] = []
    if best_ckpt:
        next_actions.append(NextAction(
            tool="evaluate_checkpoint", args={"checkpoint_id": best_ckpt},
            reason="the best checkpoint is confirmed; (re)evaluate if you need a stronger suite"))
    # suggest evaluating the worst-evaluated checkpoint for contrast
    unevaluated = [e.checkpoint_id for e in entries if not e.evaluations]
    if unevaluated:
        next_actions.append(NextAction(
            tool="evaluate_checkpoint", args={"checkpoint_id": unevaluated[0]},
            reason="a checkpoint has no evaluations — evaluate it for a fair comparison"))

    return CheckpointComparison(metric=primary_name, direction=direction.value,
                                checkpoints=entries, best_checkpoint_id=best_ckpt,
                                next_actions=next_actions,
                                evaluation_protocol=_protocol_dict(protocol))


async def _run_has_overfit(db: Database, run_id: str) -> bool:
    """True if the run has an OVERFITTING_SUSPECTED event (from the
    EventDetector). Used for tie-breaking in get_best_checkpoint."""
    evs = await store.list_events(db, run_id=run_id, limit=200)
    return any(e.type == EventType.OVERFITTING_SUSPECTED for e in evs)


async def _run_healthier(db: Database, run_a: str | None, run_b: str | None) -> bool:
    """True if run_a is healthier than run_b for tie-breaking: a has no
    OVERFITTING_SUSPECTED event while b does. Targets the round-5 case where an
    overfit run ties a healthy one on the primary value — the healthy run's
    checkpoint is the one to keep."""
    if not run_a or not run_b:
        return False
    return (not await _run_has_overfit(db, run_a)) and await _run_has_overfit(db, run_b)


async def get_best_checkpoint(
    db: Database, run_ids: list[str], metric: str | None = None, *,
    suite: str | None = None, dataset: str | None = None,
    dataset_version: str | None = None,
) -> CheckpointRecommendation | None:
    """Best checkpoint by the primary metric. Prefers SUCCEEDED evaluations; falls
    back to training-run best metrics (the checkpoint registered at that best step).
    Pure function — callers (REST /checkpoints:recommend, MCP get_best_checkpoint)
    wrap it with HTTP/error concerns."""
    owner_runs = [
        run for run in [await store.get_run(db, run_id) for run_id in run_ids]
        if run is not None
    ]
    primary_def, primary_name = await _primary(db, metric, runs=owner_runs)
    if primary_def is None or primary_name is None:
        return None
    direction = primary_def.direction
    all_evals = [
        ev for rid in run_ids for ev in await store.list_evaluations(db, run_id=rid)
    ]
    protocol = _resolve_protocol(
        all_evals, primary_name, suite, dataset, dataset_version
    )

    # 1. evaluation results — pick the best by the primary metric; on an exact
    # tie, prefer the checkpoint from a healthier run (no OVERFITTING_SUSPECTED
    # event) and surface all tied ids so the agent isn't silently steered toward
    # a degraded/overfit run (round-5 M1: a tied overfit run was being returned).
    best_ev: Evaluation | None = None
    best_val: float | None = None
    tied: list[str] = []
    for rid in run_ids:
        for ev in await store.list_evaluations(db, run_id=rid):
            if ev.status != "SUCCEEDED" or primary_name not in ev.metrics:
                continue
            if protocol is not None and _protocol(ev) != protocol:
                continue
            v = ev.metrics[primary_name]
            if best_ev is None:
                best_ev, best_val = ev, v
            elif best_val is not None and math.isclose(
                v, best_val, rel_tol=1e-9, abs_tol=1e-12
            ):
                if await _run_healthier(db, ev.run_id, best_ev.run_id):
                    tied.append(best_ev.checkpoint_id)
                    best_ev, best_val = ev, v
                else:
                    tied.append(ev.checkpoint_id)
            elif _better(direction, v, best_val):
                best_ev, best_val = ev, v
                tied = []  # a new strict best resets the tie set
    if best_ev is not None:
        ckpt = await store.get_checkpoint(db, best_ev.checkpoint_id)
        return CheckpointRecommendation(metric=primary_name, direction=direction,
                                        checkpoint_id=best_ev.checkpoint_id,
                                        run_id=best_ev.run_id or "",
                                        step=ckpt.step if ckpt else None,
                                        value=best_ev.metrics[primary_name],
                                        tied_checkpoint_ids=tied,
                                        source="evaluation",
                                        evaluation_protocol=_protocol_dict(protocol))

    # 2. fallback: training-run best metric value (must have a checkpoint at that step)
    best_fb: tuple[float, str, str, int | None] | None = None
    for rid in run_ids:
        run = await store.get_run(db, rid)
        if not run or not run.summary:
            continue
        b = run.summary.best.get(primary_name)
        if not b or b.get("checkpoint_id") is None or not _finite(b.get("value")):
            continue
        v = b["value"]
        if best_fb is None or _better(direction, v, best_fb[0]):
            best_fb = (v, b["checkpoint_id"], rid, b.get("step"))
    if best_fb is None:
        return None
    v, ckpt_id, rid, step = best_fb
    return CheckpointRecommendation(metric=primary_name, direction=direction,
                                    checkpoint_id=ckpt_id, run_id=rid, step=step, value=v,
                                    source="training_fallback")


async def explain_failure(db: Database, *, run_id: str | None = None,
                          job_id: str | None = None) -> FailureExplanation | None:
    """Rules-based failure diagnosis: synthesize exit code, failure_reason,
    classified events (OOM/NaN/disconnect) and log-line patterns into a
    structured `likely_cause` + `suggested_fixes`. The EventDetector already
    did the hard classification; this function assembles a coherent story."""
    run: Run | None = None
    job: Job | None = None
    if run_id:
        run = await store.get_run(db, run_id)
    if job_id:
        job = await store.get_job(db, job_id)
    if run is None and job is None:
        return None
    # resolve the run id: prefer the explicit run_id, else the run we loaded,
    # else look up the run produced by this job (Job has no run_id field)
    rid: str | None = run_id or (run.id if run else None)
    if rid is None and job is not None:
        jr = await store.get_run_by_job(db, job.id)
        rid = jr.id if jr else None
    if rid is not None and run is None:
        run = await store.get_run(db, rid)
    if job is None and run and run.job_id:
        job = await store.get_job(db, run.job_id)

    evidence: list[str] = []
    fixes: list[str] = []
    cause = "unknown"
    events = await store.list_events(db, run_id=rid, limit=200) if rid else []
    anomalies = [e for e in events if e.type in ANOMALY_TYPES]

    # 1. event-classified causes (highest confidence — EventDetector already saw the curve)
    oom = next((e for e in anomalies if e.type == EventType.OOM), None)
    nan = next((e for e in anomalies if e.type == EventType.LOSS_NAN), None)
    lost = next((e for e in anomalies if e.type == EventType.JOB_LOST
                 or e.type == EventType.AGENT_DISCONNECTED), None)
    if oom:
        cause, _ = "OOM (out of memory)", None
        evidence.append(f"event {oom.type.value}: {oom.message}")
        fixes.append("reduce batch size / enable gradient checkpointing or accumulation "
                     "/ free GPU memory before retry")
    elif nan:
        cause = "non-finite loss (NaN/Inf)"
        evidence.append(f"event {nan.type.value}: {nan.message}")
        fixes.append("lower learning rate, check for numerical instability (amp, loss scaling), "
                     "validate input data for inf/nan")
    elif lost:
        cause = "agent or job lost (disconnected from control plane)"
        evidence.append(f"event {lost.type.value}: {lost.message}")
        fixes.append("check the agent host is up and the agent service is running, then retry")

    # 2. log-line pattern match (next confidence)
    if job and not fixes:
        lines = await store.tail_logs(db, job.id, stream="combined", tail=400)
        text = "\n".join(r["line"] for r in lines)
        for pat, label, fix in _LOG_PATTERNS:
            if pat.lower() in text.lower():
                cause = label
                evidence.append(f"log matched: {pat!r}")
                fixes.append(fix)
                break

    # 3. exit code / failure_reason (fallback signals)
    if job and job.exit_code is not None:
        evidence.append(f"exit_code={job.exit_code}")
        if cause == "unknown":
            cause = f"process exited with code {job.exit_code}"
    if job and job.failure_reason:
        evidence.append(f"failure_reason: {job.failure_reason}")
        if cause == "unknown":
            cause = job.failure_reason

    if job and job.status.value in ("FAILED", "CANCELLED") and not fixes:
        fixes.append(
            "inspect the stderr log and correct the command, working directory, "
            "dependencies, or inputs before starting another run"
        )

    next_actions: list[NextAction] = []
    if job and job.status.value in ("FAILED", "CANCELLED", "LOST"):
        if cause.startswith("OOM") or cause.startswith("non-finite"):
            # retry_job reuses the job's stored command and will fail the same
            # way — a config fix (smaller batch / lower lr) needs a fresh run.
            # Hand the agent the old command as a base to edit.
            next_actions.append(NextAction(
                tool="submit_job",
                args={"command": job.command, "working_dir": job.working_dir},
                reason="start a new run with the fix applied (e.g. halve batch) — "
                       "retry_job reuses this command and re-fails identically"))
        elif lost:
            next_actions.append(NextAction(
                tool="retry_job", args={"job_id": job.id},
                reason="retry after the agent host and control-plane connection are healthy"))
        else:
            next_actions.append(NextAction(
                tool="tail_logs", args={"job_id": job.id, "stream": "stderr", "tail": 200},
                reason="inspect the concrete failure before changing the command; an unchanged "
                       "retry is likely to fail identically"))
    if rid:
        next_actions.append(NextAction(
            tool="diagnose_run", args={"run_id": rid},
            reason="full run diagnosis (convergence + anomaly timeline)"))
        next_actions.append(NextAction(
            tool="compare_runs", args={"ids": [rid]},
            reason="compare against sibling runs to confirm the cause is specific"))

    return FailureExplanation(
        run_id=rid, job_id=job.id if job else None,
        status=job.status.value if job else (run.status if run else None),
        exit_code=job.exit_code if job else None,
        likely_cause=cause, evidence=evidence, suggested_fixes=fixes,
        next_actions=next_actions,
    )
