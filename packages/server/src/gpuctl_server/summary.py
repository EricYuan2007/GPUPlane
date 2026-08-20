"""RunSummary maintenance: compressed semantic view of a run for UI/Agent first-read.

Updated incrementally on every metrics batch and on relevant events.
All computation is deterministic rules/statistics — no LLM here (see design §10.3).
"""

from __future__ import annotations

import math

from gpuctl_common.enums import MetricDirection
from gpuctl_common.models import MetricPoint, RunSummary
from gpuctl_common.timeutil import now_ms
from gpuctl_server import store
from gpuctl_server.db import Database

TREND_WINDOW = 20           # last N points used for trend
TREND_FLAT_RATIO = 0.05     # |delta| < 5% of |scale| => stable


async def update_summary_on_metrics(db: Database, run_id: str, points: list[MetricPoint]) -> None:
    if not points:
        return
    run = await store.get_run(db, run_id)
    if run is None:
        return
    s = run.summary or RunSummary(status=run.status.value)
    s.status = run.status.value

    defs = {d.name: d for d in await store.list_metric_defs(db)}

    for p in points:
        s.latest[p.name] = p.value
        # progress tracking
        if p.step is not None:
            prev_step = s.progress.get("step") or 0
            if p.step > prev_step:
                s.progress["step"] = p.step
        if p.epoch is not None:
            prev_epoch = s.progress.get("epoch") or 0.0
            if p.epoch > prev_epoch:
                s.progress["epoch"] = round(p.epoch, 4)
        # best tracking (direction-aware); non-finite can never be "best"
        d = defs.get(p.name)
        if d is not None and math.isfinite(p.value):
            cur = s.best.get(p.name)
            better = (cur is None or
                      (d.direction == MetricDirection.MINIMIZE and p.value < cur["value"]) or
                      (d.direction == MetricDirection.MAXIMIZE and p.value > cur["value"]))
            if better:
                s.best[p.name] = {"value": p.value, "step": p.step, "checkpoint_id": None}

    # attach checkpoint ids to best entries when step matches
    ckpts = await store.list_checkpoints(db, run_id)
    by_step = {c.step: c.id for c in ckpts if c.step is not None}
    for entry in s.best.values():
        if entry.get("checkpoint_id") is None and entry.get("step") in by_step:
            entry["checkpoint_id"] = by_step[entry["step"]]

    # trends for metrics seen in this batch
    for name in {p.name for p in points}:
        s.trend[name] = await _trend(db, run_id, name)

    # max_steps / percent from run config if provided
    max_steps = run.config.get("max_steps") or run.config.get("total_steps")
    if max_steps and s.progress.get("step"):
        s.progress["max_steps"] = max_steps
        s.progress["percent"] = round(min(100.0, 100.0 * s.progress["step"] / max_steps), 1)

    s.updated_at = now_ms()
    await store.save_summary(db, run_id, s)


async def attach_checkpoint_to_best(db: Database, run_id: str, step: int | None,
                                    checkpoint_id: str) -> None:
    """A checkpoint registered after the last metrics batch can still close the
    best.checkpoint_id gap when its step matches (design §10.2)."""
    if step is None:
        return
    run = await store.get_run(db, run_id)
    if run is None or run.summary is None:
        return
    s = run.summary
    changed = False
    for entry in s.best.values():
        if entry.get("step") == step and entry.get("checkpoint_id") is None:
            entry["checkpoint_id"] = checkpoint_id
            changed = True
    if changed:
        s.updated_at = now_ms()
        await store.save_summary(db, run_id, s)


async def refresh_health(db: Database, run_id: str) -> None:
    run = await store.get_run(db, run_id)
    if run is None:
        return
    s = run.summary or RunSummary(status=run.status.value)
    s.status = run.status.value
    recent = await store.list_events(db, run_id=run_id, limit=50)
    s.health["warnings"] = [
        {"type": e.type.value, "severity": e.severity.value, "ts": e.ts, "message": e.message}
        for e in recent if e.severity.value in ("warning", "critical")
    ][:10]
    s.updated_at = now_ms()
    await store.save_summary(db, run_id, s)


async def _trend(db: Database, run_id: str, name: str) -> str:
    rows = await store.query_metrics(db, run_id, names=[name], limit=TREND_WINDOW)
    # 4 points (not 5) so an infrequently-evaluated metric (e.g. eval/loss
    # logged every epoch over a 40-step / 4-eval run) still gets a trend —
    # otherwise a strictly monotonic 4-point series reports "unknown" and
    # starves convergence.improving exactly when a researcher wants it (round-5
    # L1 / round-7 B2). half=2 first-vs-last mean is noise-robust enough at 4.
    if len(rows) < 4:
        return "unknown"
    vals = [r["value"] for r in rows[-TREND_WINDOW:]]
    vals = [v for v in vals if math.isfinite(v)]   # NaN/Inf 点不参与趋势（事件已报警）
    if len(vals) < 4:
        return "unknown"
    half = len(vals) // 2
    first, last = vals[:half], vals[-half:]
    delta = (sum(last) / len(last)) - (sum(first) / len(first))
    scale = max(abs(sum(first) / len(first)), 1e-12)
    if abs(delta) < TREND_FLAT_RATIO * scale:
        return "stable"
    return "increasing" if delta > 0 else "decreasing"
