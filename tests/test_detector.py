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


async def test_first_event_fires_on_fresh_boot(db, monkeypatch):
    """Regression: on a freshly booted host time.monotonic() is small (< every
    dedup window). "Never emitted" must not equal "emitted at monotonic 0" —
    otherwise the first OOM/NaN/spike after a server reboot is silently dropped
    (this is why these tests only failed on fresh CI VMs, never locally)."""
    monkeypatch.setattr(detector.time, "monotonic", lambda: 42.0)
    bus = PubSub()
    await detector.detect_on_metrics(db, bus, "run_fb",
                                     _pts("train/loss", [1.0] * 25), None)
    await detector.detect_on_metrics(db, bus, "run_fb",
                                     _pts("train/loss", [5.0], start_step=25), None)
    assert EventType.LOSS_SPIKE.value in await _types(db, "run_fb")

    # ...while a genuine repeat within the 300s window is still suppressed:
    detector._metric_hist.clear()  # rebuild history; dedup state is kept
    monkeypatch.setattr(detector.time, "monotonic", lambda: 100.0)  # 58s later
    await detector.detect_on_metrics(db, bus, "run_fb",
                                     _pts("train/loss", [1.0] * 25), None)
    await detector.detect_on_metrics(db, bus, "run_fb",
                                     _pts("train/loss", [6.0], start_step=25), None)
    rows = await db.fetchall(
        "SELECT COUNT(*) AS c FROM events WHERE run_id='run_fb' AND type=?",
        (EventType.LOSS_SPIKE.value,))
    assert rows[0]["c"] == 1


async def test_loss_spike_ignores_gradual_descent(db):
    bus = PubSub()
    vals = [1.0 * (0.95 ** i) for i in range(40)]  # smooth decay, no spike
    await detector.detect_on_metrics(db, bus, "run_d", _pts("train/loss", vals), None)
    assert EventType.LOSS_SPIKE.value not in await _types(db, "run_d")


async def test_big_first_batch_no_false_spike(db):
    """Regression (v0.4 sim): the ingest route commits the batch BEFORE detect
    runs, so lazy hydration used to load the batch's own tail as "history" and
    flag its naturally-high first points as LOSS_SPIKE — one big batch of a
    decaying curve is the SDK backlog-replay / import-run shape."""
    import math

    from gpuctl_server import store
    bus = PubSub()
    pts = [MetricPoint(name="train/loss", ts=1000 + s * 2000,
                       value=0.9 * math.exp(-s / 480) + 0.13, step=s)
           for s in range(1, 1451)]  # healthy decay 1.0 -> 0.17 in ONE batch
    assert await store.insert_metrics_once(db, "run_big", 1, pts)
    await detector.detect_on_metrics(db, bus, "run_big", pts, None)
    assert EventType.LOSS_SPIKE.value not in await _types(db, "run_big")


async def test_spike_still_detected_with_hydrated_history(db):
    """The before_ts guard must not blind the restart path: history committed
    EARLIER is hydrated, and a genuine jump in the next batch still fires."""
    from gpuctl_server import store
    bus = PubSub()
    hist = [MetricPoint(name="train/loss", ts=1000 + s * 1000, value=0.2, step=s)
            for s in range(100)]
    assert await store.insert_metrics_once(db, "run_h", 1, hist)
    batch = [MetricPoint(name="train/loss", ts=101000 + i * 1000, value=0.2, step=100 + i)
             for i in range(5)]
    batch.append(MetricPoint(name="train/loss", ts=106000, value=1.5, step=105))
    assert await store.insert_metrics_once(db, "run_h", 2, batch)
    await detector.detect_on_metrics(db, bus, "run_h", batch, None)
    assert EventType.LOSS_SPIKE.value in await _types(db, "run_h")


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


async def test_overfitting_fires_on_short_4point_val_series(db):
    """Regression (round-5 M2): a run that evals infrequently (4 held-out eval
    points — e.g. eval-every=10 over 40 steps) must STILL fire
    OVERFITTING_SUSPECTED when val clearly diverges. The old
    OVERFIT_MIN_POINTS=10 meant a 4-eval run could never fire even on a clean
    1.14->3.44 degradation. The 1.5x divergence ratio guards flukes, not the
    point count."""
    bus = PubSub()
    train = [1.0 * (0.9 ** i) for i in range(40)]           # 40 train pts, falling
    val = [1.14, 1.41, 2.34, 3.44]                          # 4 eval pts, diverging
    await detector.detect_on_metrics(db, bus, "run_s4", _pts("train/loss", train), None)
    await detector.detect_on_metrics(db, bus, "run_s4", _pts("eval/loss", val), None)
    assert EventType.OVERFITTING_SUSPECTED.value in await _types(db, "run_s4")


async def test_overfitting_silent_on_short_4point_healthy_val(db):
    """Regression (round-5 M2): a 4-eval healthy run (val still falling,
    val_last==val_min) must NOT fire — no divergence."""
    bus = PubSub()
    train = [1.0 * (0.9 ** i) for i in range(40)]
    val = [0.30, 0.25, 0.22, 0.20]                          # 4 eval pts, still falling
    await detector.detect_on_metrics(db, bus, "run_h4", _pts("train/loss", train), None)
    await detector.detect_on_metrics(db, bus, "run_h4", _pts("eval/loss", val), None)
    assert EventType.OVERFITTING_SUSPECTED.value not in await _types(db, "run_h4")


async def test_gpu_underutilized_fires_on_sustained_idle_while_allocated(db):
    bus = PubSub()
    base = 1_000_000
    # 60 samples over ~10 min, all at 5% util
    pts = [(base + i * 10_000, "gpu0.utilization", 5.0) for i in range(60)]
    await detector.detect_on_sys_metrics(db, bus, "nd_1", True, pts, busy_gpu_indexes={0})
    rows = await db.fetchall("SELECT type FROM events WHERE node_id=?", ("nd_1",))
    assert EventType.GPU_UNDERUTILIZED.value in {r["type"] for r in rows}


async def test_gpu_underutilized_silent_when_busy_or_offline(db):
    bus = PubSub()
    base = 2_000_000
    busy = [(base + i * 10_000, "gpu0.utilization", 85.0) for i in range(60)]
    await detector.detect_on_sys_metrics(db, bus, "nd_busy", True, busy, busy_gpu_indexes={0})
    idle_but_offline = [(base + i * 10_000, "gpu0.utilization", 5.0) for i in range(60)]
    await detector.detect_on_sys_metrics(
        db, bus, "nd_off", False, idle_but_offline, busy_gpu_indexes={0}
    )
    rows = await db.fetchall("SELECT node_id FROM events WHERE type=?",
                             (EventType.GPU_UNDERUTILIZED.value,))
    assert rows == []


async def test_gpu_underutilized_silent_when_gpu_is_unallocated(db):
    bus = PubSub()
    base = 3_000_000
    pts = [(base + i * 10_000, "gpu0.utilization", 0.0) for i in range(60)]
    await detector.detect_on_sys_metrics(db, bus, "nd_idle", True, pts, busy_gpu_indexes=set())
    rows = await db.fetchall("SELECT type FROM events WHERE node_id=?", ("nd_idle",))
    assert EventType.GPU_UNDERUTILIZED.value not in {r["type"] for r in rows}
