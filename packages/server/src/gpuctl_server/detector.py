"""Event detection rules (v0.2 full set).

Rules are deliberately conservative — critical events must be worth waking up for.
Thresholds are module constants (configurable later); dedup windows prevent alert
fatigue. Detectors that need history (spike / overfitting / underutilization) keep a
small process-local per-entity window — server restart simply resets the window.
"""

from __future__ import annotations

import math
import re
import time
from collections import defaultdict, deque

from gpuctl_common.enums import EventSeverity, EventType
from gpuctl_common.models import Event, MetricPoint
from gpuctl_server import notify, store
from gpuctl_server.db import Database
from gpuctl_server.pubsub import PubSub

# (rule, entity_id) -> last emit ts (process-local dedup; server restart just resets)
_last_emit: dict[tuple[str, str], float] = {}

# rolling metric windows for stateful rules: run_id -> metric name -> deque[(step, value)]
_metric_hist: dict[str, dict[str, deque[tuple[int, float]]]] = defaultdict(
    lambda: defaultdict(lambda: deque(maxlen=50)))
# node_id -> gpu index -> deque[(ts, util)] for sustained-underutilization detection
_gpu_util_hist: dict[str, dict[int, deque[tuple[int, float]]]] = defaultdict(
    lambda: defaultdict(lambda: deque(maxlen=120)))

# ---- thresholds (conservative) -------------------------------------------------
LOSS_SPIKE_FACTOR = 3.0          # value > factor * median(recent) -> spike
LOSS_SPIKE_WINDOW = 20           # median computed over the trailing window
# paired train/val points needed to judge overfitting. Kept low (4) so runs
# that eval infrequently (e.g. every epoch, 4 evals in a short run) still get
# checked — the 1.5x divergence ratio (OVERFIT_DIVERGE_RATIO) is what guards
# against flukes, not the point count. round-5: the old threshold of 10 meant
# a 4-eval run could never fire OVERFITTING_SUSPECTED even on a clean
# 1.14->3.44 val degradation.
OVERFIT_MIN_POINTS = 4
OVERFIT_DIVERGE_RATIO = 1.5      # val/train loss above this while train still falling
GPU_UNDERUTIL_PCT = 15.0         # util below this counts as "idle"
GPU_UNDERUTIL_WINDOW_S = 600     # sustained for this long -> warn
GPU_UNDERUTIL_MIN_SAMPLES = 30   # ... with at least this many samples (no sparse flukes)

OOM_PATTERN = re.compile(
    r"(CUDA out of memory|CUDNN_STATUS_ALLOC_FAILED|cudaErrorMemoryAllocation|"
    r"torch\.OutOfMemoryError|OOM when allocating|out of memory)", re.IGNORECASE)


def _dedup(key: tuple[str, str], window_s: float) -> bool:
    """True if we should emit (enough time passed since last emit for this key).

    Note: "never emitted" must not be conflated with "emitted at monotonic 0" —
    on a freshly booted host (uptime < window_s) the latter would swallow the
    first occurrence of every event. None means never."""
    now = time.monotonic()
    last = _last_emit.get(key)
    if last is not None and now - last < window_s:
        return False
    _last_emit[key] = now
    return True


def _is_loss(name: str) -> bool:
    return "loss" in name.lower()


def _is_train_loss(name: str) -> bool:
    n = name.lower()
    return "loss" in n and any(k in n for k in ("train", "tr/"))


def _is_val_loss(name: str) -> bool:
    n = name.lower()
    return "loss" in n and any(k in n for k in ("val", "eval", "valid", "dev"))


async def emit(db: Database, bus: PubSub, event: Event) -> Event:
    event = await store.insert_event(db, event)
    bus.publish("events", event.model_dump(mode="json"))
    notify.notify_event(event)  # fire-and-forget webhook push (v0.2)
    return event


async def detect_on_metrics(db: Database, bus: PubSub, run_id: str,
                            points: list[MetricPoint], job_id: str | None) -> None:
    if run_id not in _metric_hist:
        # Hydrate only what predates THIS batch: detect runs after the batch is
        # already committed, so an unbounded hydration would load the batch's own
        # tail as "history" and flag its naturally-high first points as LOSS_SPIKE
        # (big single batches: SDK backlog replay, import-run, first ingest).
        batch_ts = [p.ts for p in points if p.ts is not None]
        await _hydrate_metric_history(db, run_id, before_ts=min(batch_ts) if batch_ts else None)
    for p in points:
        name_l = p.name.lower()
        if (_is_loss(p.name) and (math.isnan(p.value) or math.isinf(p.value))
                and _dedup((EventType.LOSS_NAN.value, run_id), 300)):
            await emit(db, bus, Event(
                type=EventType.LOSS_NAN, severity=EventSeverity.CRITICAL,
                run_id=run_id, job_id=job_id, step=p.step,
                message=f"{p.name} became {'NaN' if math.isnan(p.value) else 'Inf'} at step {p.step}",
                context={"metric": p.name, "value": str(p.value)}))
            continue  # non-finite points don't feed the stateful windows
        if p.step is None or not math.isfinite(p.value):
            continue
        hist = _metric_hist[run_id][name_l]
        if not hist or hist[-1] != (p.step, p.value):
            hist.append((p.step, p.value))
        if _is_loss(p.name):
            await _check_loss_spike(db, bus, run_id, job_id, p)
    await _check_overfitting(db, bus, run_id, job_id)


async def _hydrate_metric_history(db: Database, run_id: str,
                                  before_ts: int | None = None) -> None:
    """Rebuild bounded detector state after a server restart from durable metrics.
    `before_ts` excludes the batch currently being processed (already committed —
    see detect_on_metrics), so a large first batch never becomes its own "history"."""
    rows = await db.fetchall(
        "SELECT step,name,value FROM metrics_raw WHERE run_id=? AND step IS NOT NULL "
        "AND lower(name) LIKE '%loss%' AND (? IS NULL OR ts < ?) ORDER BY ts DESC LIMIT 500",
        (run_id, before_ts, before_ts),
    )
    for row in reversed(rows):
        try:
            value = float(row["value"])
        except (TypeError, ValueError):
            continue
        if math.isfinite(value):
            _metric_hist[run_id][row["name"].lower()].append((int(row["step"]), value))


async def _check_loss_spike(db: Database, bus: PubSub, run_id: str, job_id: str | None,
                            p: MetricPoint) -> None:
    hist = _metric_hist[run_id][p.name.lower()]
    if len(hist) < LOSS_SPIKE_WINDOW:
        return
    window = [v for _, v in list(hist)[-LOSS_SPIKE_WINDOW - 1:-1]]  # exclude current point
    window = [v for v in window if math.isfinite(v)]
    if not window:
        return
    med = sorted(window)[len(window) // 2]
    if med <= 0:
        return
    if (p.value > LOSS_SPIKE_FACTOR * med
            and _dedup((EventType.LOSS_SPIKE.value, run_id), 300)):
        await emit(db, bus, Event(
            type=EventType.LOSS_SPIKE, severity=EventSeverity.WARNING,
            run_id=run_id, job_id=job_id, step=p.step,
            message=f"{p.name} spiked to {p.value:.4g} ({p.value / med:.1f}× recent median)",
            context={"metric": p.name, "value": p.value, "median": med}))


async def _check_overfitting(db: Database, bus: PubSub, run_id: str,
                             job_id: str | None) -> None:
    hist = _metric_hist[run_id]
    train_names = sorted(
        (n for n in hist if _is_train_loss(n)),
        key=lambda n: (n not in ("train/loss", "train_loss"), n),
    )
    val_names = sorted(
        (n for n in hist if _is_val_loss(n)),
        key=lambda n: (n not in ("eval/loss", "val/loss", "validation/loss"), n),
    )
    train_name = train_names[0] if train_names else None
    val_name = val_names[0] if val_names else None
    if not train_name or not val_name:
        return
    train = list(hist[train_name])
    val = list(hist[val_name])
    if len(train) < OVERFIT_MIN_POINTS or len(val) < OVERFIT_MIN_POINTS:
        return
    def train_at(step: int) -> float:
        before = [value for train_step, value in train if train_step <= step]
        return before[-1] if before else train[0][1]

    t_first, t_last = train_at(val[0][0]), train_at(val[-1][0])
    v_vals = [v for _, v in val if math.isfinite(v)]
    if not v_vals:
        return
    v_last, v_min = val[-1][1], min(v_vals)
    # train still improving while val has turned up away from its best -> overfitting
    train_falling = t_last < t_first
    val_diverging = v_min > 0 and v_last > OVERFIT_DIVERGE_RATIO * v_min
    if (train_falling and val_diverging
            and _dedup((EventType.OVERFITTING_SUSPECTED.value, run_id), 1800)):
        await emit(db, bus, Event(
            type=EventType.OVERFITTING_SUSPECTED, severity=EventSeverity.WARNING,
            run_id=run_id, job_id=job_id,
            message=f"train loss falling but {val_name} rose to {v_last:.4g}"
                    f" ({v_last / v_min:.1f}× its best {v_min:.4g})",
            context={"train_metric": train_name, "val_metric": val_name,
                     "val_last": v_last, "val_best": v_min}))


async def detect_on_log_lines(db: Database, bus: PubSub, job_id: str, run_id: str | None,
                              lines: list[str]) -> None:
    for line in lines:
        if OOM_PATTERN.search(line):
            if _dedup((EventType.OOM.value, job_id), 120):
                await emit(db, bus, Event(
                    type=EventType.OOM, severity=EventSeverity.CRITICAL,
                    run_id=run_id, job_id=job_id,
                    message="Out-of-memory pattern detected in logs",
                    context={"line": line[:500]}))
            return


async def detect_on_heartbeat(db: Database, bus: PubSub, node_id: str,
                              disk_free_mb: int, disk_total_mb: int) -> None:
    if (disk_total_mb > 0 and disk_free_mb / disk_total_mb < 0.05
            and _dedup((EventType.DISK_LOW.value, node_id), 1800)):
        await emit(db, bus, Event(
            type=EventType.DISK_LOW, severity=EventSeverity.CRITICAL, node_id=node_id,
            message=f"Disk almost full: {disk_free_mb}MB free of {disk_total_mb}MB",
            context={"disk_free_mb": disk_free_mb, "disk_total_mb": disk_total_mb}))


async def detect_on_sys_metrics(db: Database, bus: PubSub, node_id: str, node_online: bool,
                                points: list[tuple[int, str, float]],
                                busy_gpu_indexes: set[int] | None = None) -> None:
    """GPU underutilization: a GPU that sits below the util threshold for a
    sustained window while its node is online is probably stalled (data-loading
    bound, hung dataloader, misconfigured device)."""
    busy_gpu_indexes = busy_gpu_indexes or set()
    for ts, name, value in points:
        m = re.fullmatch(r"gpu(\d+)\.utilization", name)
        if not m:
            continue
        gpu_idx = int(m.group(1))
        if gpu_idx not in busy_gpu_indexes:
            _gpu_util_hist[node_id].pop(gpu_idx, None)
            continue
        _gpu_util_hist[node_id][gpu_idx].append((ts, value))
    for gpu_idx, hist in _gpu_util_hist[node_id].items():
        if len(hist) < GPU_UNDERUTIL_MIN_SAMPLES:
            continue
        window_ms = GPU_UNDERUTIL_WINDOW_S * 1000
        recent = [(t, v) for t, v in hist if hist[-1][0] - t <= window_ms]
        if len(recent) < GPU_UNDERUTIL_MIN_SAMPLES:
            continue
        if (node_online and all(v < GPU_UNDERUTIL_PCT for _, v in recent)
                and _dedup((EventType.GPU_UNDERUTILIZED.value, f"{node_id}:{gpu_idx}"), 1800)):
            span_s = (recent[-1][0] - recent[0][0]) / 1000
            await emit(db, bus, Event(
                type=EventType.GPU_UNDERUTILIZED, severity=EventSeverity.WARNING, node_id=node_id,
                message=f"GPU {gpu_idx} under {GPU_UNDERUTIL_PCT:.0f}% util for {span_s:.0f}s",
                context={"gpu_index": gpu_idx, "window_s": int(span_s),
                         "max_util": max(v for _, v in recent)}))
