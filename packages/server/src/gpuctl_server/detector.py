"""Event detection rules (v0.1 minimal set: LOSS_NAN, OOM, DISK_LOW + lifecycle).

Rules are deliberately conservative — critical events must be worth waking up for.
All thresholds configurable later; dedup windows prevent alert fatigue.
"""

from __future__ import annotations

import math
import re
import time

from gpuctl_common.enums import EventSeverity, EventType
from gpuctl_common.models import Event, MetricPoint
from gpuctl_server import store
from gpuctl_server.db import Database
from gpuctl_server.pubsub import PubSub

# (rule, run_id) -> last emit ts (process-local dedup; server restart just resets)
_last_emit: dict[tuple[str, str], float] = {}

OOM_PATTERN = re.compile(
    r"(CUDA out of memory|CUDNN_STATUS_ALLOC_FAILED|cudaErrorMemoryAllocation|"
    r"torch\.OutOfMemoryError|OOM when allocating|out of memory)", re.IGNORECASE)


def _dedup(key: tuple[str, str], window_s: float) -> bool:
    """True if we should emit (enough time passed since last emit for this key)."""
    now = time.monotonic()
    last = _last_emit.get(key, 0.0)
    if now - last < window_s:
        return False
    _last_emit[key] = now
    return True


async def emit(db: Database, bus: PubSub, event: Event) -> Event:
    event = await store.insert_event(db, event)
    bus.publish("events", event.model_dump(mode="json"))
    return event


async def detect_on_metrics(db: Database, bus: PubSub, run_id: str,
                            points: list[MetricPoint], job_id: str | None) -> None:
    for p in points:
        if ("loss" in p.name.lower() and (math.isnan(p.value) or math.isinf(p.value))
                and _dedup((EventType.LOSS_NAN.value, run_id), 300)):
            await emit(db, bus, Event(
                type=EventType.LOSS_NAN, severity=EventSeverity.CRITICAL,
                run_id=run_id, job_id=job_id, step=p.step,
                message=f"{p.name} became {'NaN' if math.isnan(p.value) else 'Inf'} at step {p.step}",
                context={"metric": p.name, "value": str(p.value)}))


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
