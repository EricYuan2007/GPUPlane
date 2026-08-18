"""SDK unit tests: best-effort semantics, queue discipline, flush/atexit safety."""

from __future__ import annotations

import json
import sys
import threading
import time

from gpuctl import run as sdk_run


def test_sdk_singleton_shared():
    # the module-level `run` facade is a singleton across imports
    from gpuctl._run import run as sdk_run_impl

    assert sdk_run is sdk_run_impl


def test_log_never_raises():
    r = sdk_run
    r.log({"m": float("nan")})  # non-finite values must not throw
    r.log({"ok": 1.0}, step=1)
    r.log({})  # empty dict is a no-op
    r.log_event("hello", {"a": 1})
    s = r.summary()
    assert s["state"] in ("new", "local", "registered", "attached")


def test_flush_waits_for_inflight_post(tmp_path, monkeypatch):
    """finish()/flush() must not return while the daemon sender is mid-POST or
    still holding undelivered points — interpreter exit kills daemon threads,
    so an early return silently loses the last batch (observed: 19/20 points)."""
    from gpuctl._run import _Run

    r = _Run()
    r.run_id = "run_x"
    r._state = "registered"
    r._server = "http://127.0.0.1:9"
    r._spool_path = tmp_path / "spool.jsonl"

    started = threading.Event()
    release = threading.Event()

    def slow_post(self, path, body):
        started.set()
        release.wait(3)
        return True

    monkeypatch.setattr(_Run, "_post", slow_post)
    r._start()
    try:
        r.log({"m": 1.0}, step=1)
        time.sleep(0.5)  # sender has popped the point into its buffer
        t0 = time.monotonic()
        r.finish("SUCCEEDED")  # demand-flush: must block on the in-flight POST
        elapsed = time.monotonic() - t0
        assert elapsed >= 1.0, f"flush returned early ({elapsed:.2f}s) — batch in flight"
        assert elapsed < 3.0
    finally:
        release.set()


def test_spool_replayed_before_newer_traffic(tmp_path, monkeypatch):
    """Spooled batches carry seqs OLDER than the server's ingest cursor; posting
    fresh traffic first advances the cursor and the server dedups the spooled
    seqs as replay — the spool must drain BEFORE new deliveries (缺陷 12)."""
    from gpuctl._run import _Run

    r = _Run()
    r.run_id = "run_x"
    r._state = "registered"
    r._server = "http://127.0.0.1:9"
    r._spool_path = tmp_path / "spool.jsonl"

    # offline: first batch fails and lands in the spool (seq 1)
    monkeypatch.setattr(_Run, "_post", lambda self, path, body: False)
    r._deliver_metrics([{"name": "m", "ts": 1, "value": 1.0, "step": 1}])
    assert r._spool_path.exists()

    # back online: the spooled (older seq) batch must be POSTed before the
    # fresh one, or the server dedups it as replay and the points are lost
    order: list[int] = []
    monkeypatch.setattr(_Run, "_post", lambda self, path, body: (order.append(body["seq"]), True)[1])
    r._deliver_metrics([{"name": "m", "ts": 2, "value": 2.0, "step": 2}])  # fresh seq 2
    assert order == [1, 2], f"older spooled seq must be delivered first: {order}"


def test_spool_keeps_order_when_post_fails(tmp_path, monkeypatch):
    """Delivery down: replayed leftovers AND the fresh batch must be re-spooled
    in order — nothing dropped, nothing reordered."""
    from gpuctl._run import _Run

    r = _Run()
    r.run_id = "run_x"
    r._state = "registered"
    r._server = "http://127.0.0.1:9"
    r._spool_path = tmp_path / "spool.jsonl"

    monkeypatch.setattr(_Run, "_post", lambda self, path, body: False)  # everything fails
    r._deliver_metrics([{"name": "m", "ts": 1, "value": 1.0, "step": 1}])  # seq 1 -> spool
    r._deliver_metrics([{"name": "m", "ts": 2, "value": 2.0, "step": 2}])  # seq 2: replay fails too
    seqs = [json.loads(line)["payload"]["seq"] for line in r._spool_path.read_text().splitlines()]
    assert seqs == [1, 2], f"spool must preserve order after failed replay: {seqs}"


def test_flush_sentinel_does_not_kill_sender(tmp_path, monkeypatch):
    """The demand-flush sentinel has no 'kind' key — the sender must recognise
    it anyway. A flush() that crashed the sender thread (KeyError) would make
    every later batch in the same process undeliverable (缺陷 14)."""
    from gpuctl._run import _Run

    r = _Run()
    r.run_id = "run_x"
    r._state = "registered"
    r._server = "http://127.0.0.1:9"
    r._spool_path = tmp_path / "spool.jsonl"
    r._start()
    posted: list[int] = []
    monkeypatch.setattr(_Run, "_post", lambda self, path, body: (posted.append(body["seq"]), True)[1])
    try:
        r.log({"m": 1.0}, step=1)
        r.flush(timeout_s=2.0)  # sentinel through the live sender
        assert posted == [1], f"first flush lost the batch: {posted}"
        r.log({"m": 2.0}, step=2)
        r.flush(timeout_s=2.0)  # second flush: thread must still be alive
        assert posted == [1, 2], f"second flush lost the batch: {posted}"
    finally:
        r._stop.set()
        r.flush(timeout_s=2.0)


def test_httpx_missing_falls_back_to_local(tmp_path, monkeypatch):
    """SDK hard rule: `python train.py` behaves identically without httpx — run
    registration must degrade to local spool mode instead of raising (缺陷 13)."""
    from gpuctl._run import _Run

    r = _Run()
    monkeypatch.setitem(sys.modules, "httpx", None)  # `import httpx` -> ImportError
    # server + token configured, but the dependency is missing:
    r._init_inner("p", "", "n", {}, "http://127.0.0.1:9", "t")
    assert r._state == "local"
    assert r.run_id.startswith("local-")
