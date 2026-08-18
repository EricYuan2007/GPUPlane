"""v0.2 EventDetector rules: LOSS_SPIKE / OVERFITTING / GPU_UNDERUTILIZED.

These rules are stateful (rolling per-entity windows), so each test resets the
detector's history to stay hermetic.
"""

from __future__ import annotations

import pytest

from gpuctl_common.enums import EventType
from gpuctl_common.models import MetricPoint
from gpuctl_server import detector
from gpuctl_server.db import Database
from gpuctl_server.pubsub import PubSub


@pytest.fixture(autouse=True)
def _reset_detector():
    detector._metric_hist.clear()
    detector._gpu_util_hist.clear()
    detector._last_emit.clear()
    yield


@pytest.fixture()
async def db(tmp_path):
    d = Database(tmp_path / "t.db")
    await d.connect()
    yield d
    await d.close()


async def _types(db, run_id):
    rows = await db.fetchall("SELECT type FROM events WHERE run_id=?", (run_id,))
    return {r["type"] for r in rows}


def _pts(name, values, start_step=0):
    return [MetricPoint(name=name, ts=1000 + i * 1000, value=v, step=start_step + i)
            for i, v in enumerate(values)]


async def test_loss_spike_fires_on_sudden_jump(db):
    bus = PubSub()
    # stable ~1.0 loss for 25 steps, then a 5x jump
    await detector.detect_on_metrics(db, bus, "run_s", _pts("train/loss", [1.0] * 25), None)
    assert EventType.LOSS_SPIKE.value not in await _types(db, "run_s")
    await detector.detect_on_metrics(db, bus, "run_s",
                                     _pts("train/loss", [5.0], start_step=25), None)
    assert EventType.LOSS_SPIKE.value in await _types(db, "run_s")


async def test_loss_spike_ignores_gradual_descent(db):
    bus = PubSub()
    vals = [1.0 * (0.95 ** i) for i in range(40)]  # smooth decay, no spike
    await detector.detect_on_metrics(db, bus, "run_d", _pts("train/loss", vals), None)
    assert EventType.LOSS_SPIKE.value not in await _types(db, "run_d")


async def test_overfitting_fires_when_val_diverges(db):
    bus = PubSub()
    n = 20
    train = [1.0 * (0.9 ** i) for i in range(n)]            # steadily falling
    val = [0.5 * (0.9 ** i) for i in range(n // 2)]          # val falls first half
    val += [val[-1] * 2.0 for _ in range(n - len(val))]      # then climbs past 1.5× its best
    await detector.detect_on_metrics(db, bus, "run_o", _pts("train/loss", train), None)
    await detector.detect_on_metrics(db, bus, "run_o", _pts("eval/loss", val), None)
    assert EventType.OVERFITTING_SUSPECTED.value in await _types(db, "run_o")


async def test_overfitting_silent_when_val_tracks_train(db):
    bus = PubSub()
    n = 20
    train = [1.0 * (0.9 ** i) for i in range(n)]
    val = [0.6 * (0.9 ** i) for i in range(n)]               # val falls alongside
    await detector.detect_on_metrics(db, bus, "run_ok", _pts("train/loss", train), None)
    await detector.detect_on_metrics(db, bus, "run_ok", _pts("eval/loss", val), None)
    assert EventType.OVERFITTING_SUSPECTED.value not in await _types(db, "run_ok")


async def test_gpu_underutilized_fires_on_sustained_idle(db):
    bus = PubSub()
    base = 1_000_000
    # 60 samples over ~10 min, all at 5% util
    pts = [(base + i * 10_000, "gpu0.utilization", 5.0) for i in range(60)]
    await detector.detect_on_sys_metrics(db, bus, "nd_1", True, pts)
    rows = await db.fetchall("SELECT type FROM events WHERE node_id=?", ("nd_1",))
    assert EventType.GPU_UNDERUTILIZED.value in {r["type"] for r in rows}


async def test_gpu_underutilized_silent_when_busy_or_offline(db):
    bus = PubSub()
    base = 2_000_000
    busy = [(base + i * 10_000, "gpu0.utilization", 85.0) for i in range(60)]
    await detector.detect_on_sys_metrics(db, bus, "nd_busy", True, busy)
    idle_but_offline = [(base + i * 10_000, "gpu0.utilization", 5.0) for i in range(60)]
    await detector.detect_on_sys_metrics(db, bus, "nd_off", False, idle_but_offline)
    rows = await db.fetchall("SELECT node_id FROM events WHERE type=?",
                             (EventType.GPU_UNDERUTILIZED.value,))
    assert rows == []
