"""Best-effort telemetry core (design §7.6 / §8).

Hard rules:
- NEVER raises into the training process — every public method swallows everything;
- `python train.py` behaves identically with or without a reachable server;
- log() is non-blocking: bounded in-memory queue (drop-oldest + counter), a daemon
  sender thread batches POSTs; on failure batches fall into a local jsonl spool and
  are retried before newer traffic; atexit flushes once with a 2s budget;
- httpx is the only dependency (no pydantic) to avoid version collisions.

Item kinds on the wire queue / in the spool:
  {"kind": "metrics",    "payload": {"run_id", "seq", "points": [...]}}
  {"kind": "event",      "payload": {message, step, severity, context}}
  {"kind": "checkpoint", "payload": {path, step, epoch, size_bytes, fingerprint}}
  {"kind": "finish",     "payload": {"status"}}
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import queue
import threading
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("gpuctl.sdk")

_QUEUE_MAX = 10_000
_BATCH_MAX = 500
_FLUSH_INTERVAL_S = 2.0
_HTTP_TIMEOUT_S = 5.0
_FINAL_TIMEOUT_S = 1.0  # per-request budget during atexit flush
_SPOOL_DIR = "~/.gpuctl/spool"


def _now_ms() -> int:
    return int(time.time() * 1000)


def _http_base(url: str) -> str:
    if url.startswith("wss://"):
        return "https://" + url[6:]
    if url.startswith("ws://"):
        return "http://" + url[5:]
    return url.rstrip("/")


class _Run:
    """Singleton facade. State machine: new -> attached | registered | local."""

    def __init__(self) -> None:
        self._state = "new"
        self.run_id: str | None = None
        self.config: dict[str, Any] = {}
        self._server = ""
        self._token = ""
        self._q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=_QUEUE_MAX)
        self._dropped = 0
        self._errors = 0
        self._seq = 0
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._in_flight = 0  # deliveries not yet completed (POST in progress)
        self._pending_n = 0  # points sitting in the sender's pending buffer
        self._stop = threading.Event()
        self._started = False
        self._finished = False
        self._client: Any = None
        self._spool_path: Path | None = None
        self._latest: dict[str, float] = {}

    # ------------------------------------------------------------ public API

    def init(
        self,
        project: str = "default",
        experiment: str = "",
        name: str = "",
        config: dict[str, Any] | None = None,
        server: str | None = None,
        token: str | None = None,
    ) -> str | None:
        """Optional. Without it, the first log() lazily picks a mode from env."""
        try:
            return self._init_inner(project, experiment, name, config or {}, server, token)
        except Exception:
            self._errors += 1
            return None

    def log(
        self,
        metrics: dict[str, float],
        step: int | None = None,
        epoch: float | None = None,
        ts: int | None = None,
    ) -> None:
        try:
            if not metrics:
                return
            self._ensure()
            ts = ts or _now_ms()
            pts = []
            for k, v in metrics.items():
                try:
                    fv = float(v)
                except (TypeError, ValueError):
                    continue
                pts.append({"name": k, "ts": ts, "value": fv, "step": step, "epoch": epoch})
                with self._lock:
                    self._latest[k] = fv
            if pts:
                self._enqueue({"kind": "points", "points": pts})
        except Exception:
            self._errors += 1

    def log_event(self, name: str, data: dict[str, Any] | None = None, step: int | None = None) -> None:
        try:
            self._ensure()
            self._enqueue(
                {
                    "kind": "event",
                    "payload": {"message": name, "step": step, "severity": "INFO", "context": data or {}},
                }
            )
        except Exception:
            self._errors += 1

    def log_checkpoint(
        self, path: str | os.PathLike, step: int | None = None, epoch: float | None = None
    ) -> None:
        """Register an already-saved artifact. The SDK never writes/saves it."""
        try:
            self._ensure()
            p = Path(path)
            size = 0
            try:
                if p.is_file():
                    size = p.stat().st_size
                elif p.is_dir():
                    size = sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
            except OSError:
                pass
            self._enqueue(
                {
                    "kind": "checkpoint",
                    "payload": {
                        "path": str(p),
                        "step": step,
                        "epoch": epoch,
                        "size_bytes": size,
                        "fingerprint": "",
                        "metadata": {},
                    },
                }
            )
        except Exception:
            self._errors += 1

    def finish(self, status: str = "SUCCEEDED") -> None:
        """Terminal state for self-registered (source=sdk) runs; no-op in job context."""
        try:
            self._ensure()
            if self._finished:
                return
            self._finished = True
            if self._state == "registered":
                self._enqueue({"kind": "finish", "payload": {"status": status.upper()}})
            self.flush(timeout_s=2.0)
        except Exception:
            self._errors += 1

    def summary(self) -> dict[str, Any]:
        """Local read-only view (never hits the network)."""
        try:
            return {
                "run_id": self.run_id,
                "state": self._state,
                "latest": dict(self._latest),
                "dropped": self._dropped,
                "errors": self._errors,
                "queued": self._q.qsize(),
                "spool": str(self._spool_path) if self._spool_path else None,
            }
        except Exception:
            return {}

    def flush(self, timeout_s: float = 2.0) -> None:
        """Demand-flush: wake the sender and block until the queue, the sender's
        pending buffer AND in-flight POSTs are all empty. A time-based flush can
        return while the daemon sender still holds undelivered points; process
        exit then kills the thread and the last batch silently dies."""
        try:
            deadline = time.monotonic() + timeout_s
            self._enqueue({"_flush": True})  # sentinel: deliver pending NOW
            with self._cond:
                while (
                    not self._q.empty() or self._pending_n or self._in_flight
                ) and time.monotonic() < deadline:
                    self._cond.wait(0.02)
        except Exception:
            pass

    # ------------------------------------------------------------ mode setup

    def _init_inner(
        self,
        project: str,
        experiment: str,
        name: str,
        config: dict[str, Any],
        server: str | None,
        token: str | None,
    ) -> str | None:
        with self._lock:
            if self._state != "new":
                return self.run_id
            self.config = config
        env_server = os.environ.get("GPUCTL_SERVER", "")
        env_token = os.environ.get("GPUCTL_TOKEN", "")
        env_run = os.environ.get("GPUCTL_RUN_ID", "")
        self._server = _http_base(server or env_server) if (server or env_server) else ""
        self._token = token or env_token

        if env_run:
            self.run_id = env_run
            self._state = "attached"
            self._spool_path = self._spool_file()
            self._start()
            log.debug("gpuctl sdk attached to job run %s", self.run_id)
            return self.run_id

        if self._server and self._token:
            run_id = self._register(project, experiment, name, config)
            if run_id:
                self.run_id = run_id
                self._state = "registered"
                self._spool_path = self._spool_file()
                self._start()
                return run_id
            log.info("gpuctl sdk: server unreachable, falling back to local spool")

        self.run_id = f"local-{os.getpid()}-{int(time.time())}"
        self._state = "local"
        self._spool_path = self._spool_file()
        self._start()
        log.info("gpuctl sdk: local mode, spooling to %s", self._spool_path)
        return None

    def _ensure(self) -> None:
        if self._state == "new":
            self._init_inner(project="default", experiment="", name="", config={}, server=None, token=None)

    def _register(self, project: str, experiment: str, name: str, config: dict[str, Any]) -> str | None:
        try:
            import httpx

            with httpx.Client(base_url=self._server, timeout=_HTTP_TIMEOUT_S, headers=self._headers()) as c:
                r = c.post(
                    "/api/v1/runs",
                    json={"name": name, "project": project, "experiment": experiment, "config": config},
                )
                if r.status_code < 300:
                    return r.json().get("id")
                log.debug("gpuctl sdk: run registration rejected (%s)", r.status_code)
        except Exception as e:
            # missing httpx or unreachable server: caller falls back to local mode
            log.debug("gpuctl sdk: run registration failed: %s", e)
        return None

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"} if self._token else {}

    def _spool_file(self) -> Path:
        d = Path(_SPOOL_DIR).expanduser()
        d.mkdir(parents=True, exist_ok=True)
        return d / f"sdk-{self.run_id}.jsonl"

    # ------------------------------------------------------------ queue / sender

    def _enqueue(self, item: dict[str, Any]) -> None:
        try:
            self._q.put_nowait(item)
        except queue.Full:
            try:
                self._q.get_nowait()  # drop-oldest
                self._q.put_nowait(item)
            except (queue.Empty, queue.Full):
                pass
            self._dropped += 1

    def _start(self) -> None:
        if self._started:
            return
        self._started = True
        t = threading.Thread(target=self._sender_loop, name="gpuctl-sdk-sender", daemon=True)
        t.start()
        atexit.register(self._atexit_flush)

    def _sender_loop(self) -> None:
        pending_pts: list[dict[str, Any]] = []
        last_flush = time.monotonic()
        while not (self._stop.is_set() and self._q.empty()):
            try:
                item = self._q.get(timeout=_FLUSH_INTERVAL_S)
            except queue.Empty:
                item = None
            if item is not None and item.get("kind") == "points":
                with self._lock:
                    self._pending_n += len(item["points"])
                pending_pts.extend(item["points"])
            elif item is not None and item.get("_flush"):
                # demand-flush sentinel ({'_flush': True} — it has no "kind")
                self._flush_pending(pending_pts)  # demand flush (finish/atexit)
                last_flush = time.monotonic()
            elif item is not None:
                self._flush_pending(pending_pts)  # preserve order: metrics first
                self._deliver(item)
            now = time.monotonic()
            if pending_pts and (
                len(pending_pts) >= _BATCH_MAX
                or now - last_flush >= _FLUSH_INTERVAL_S
                or (self._stop.is_set() and self._q.empty())
            ):
                self._flush_pending(pending_pts, _BATCH_MAX)
                last_flush = now
        self._flush_pending(pending_pts)

    def _flush_pending(self, pending_pts: list[dict[str, Any]], n: int | None = None) -> None:
        if not pending_pts:
            return
        batch = pending_pts if n is None else pending_pts[:n]
        with self._lock:
            self._pending_n -= len(batch)
        self._deliver_metrics(batch)
        del pending_pts[: len(batch)]

    # ------------------------------------------------------------ delivery

    def _client_http(self):
        if self._client is None:
            import httpx

            timeout = _FINAL_TIMEOUT_S if self._stop.is_set() else _HTTP_TIMEOUT_S
            self._client = httpx.Client(base_url=self._server, timeout=timeout, headers=self._headers())
        return self._client

    @property
    def _online(self) -> bool:
        return self._state in ("attached", "registered") and bool(self._server)

    def _deliver_metrics(self, points: list[dict[str, Any]]) -> None:
        if not points:
            return
        with self._lock:
            self._seq += 1
            seq = self._seq
        batch = {"run_id": self.run_id, "seq": seq, "points": points}
        if self._online:
            # replay the spool FIRST: its seqs are older than the cursor and
            # would be deduped once the fresh batch advances it (spooled points
            # must never be silently lost to newer traffic)
            self._drain_spool()
            if self._post(f"/api/v1/runs/{self.run_id}/metrics:batch", batch):
                return
        self._spool({"kind": "metrics", "payload": batch})

    def _deliver(self, item: dict[str, Any]) -> None:
        kind = item["kind"]
        if kind == "finish" and self._state != "registered":
            return
        paths = {
            "event": f"/api/v1/runs/{self.run_id}/events",
            "checkpoint": f"/api/v1/runs/{self.run_id}/checkpoints",
            "finish": f"/api/v1/runs/{self.run_id}/finish",
        }
        path = paths.get(kind)
        if path is None:
            return
        if self._online:
            self._drain_spool()  # spooled items first (see _deliver_metrics)
            if self._post(path, item["payload"]):
                return
        self._spool({"kind": kind, "payload": item["payload"]})

    def _post(self, path: str, body: dict[str, Any]) -> bool:
        with self._cond:
            self._in_flight += 1
        try:
            # httpx's json= rejects NaN; stdlib dumps emits it and the server
            # (stdlib json.loads + pydantic) round-trips it — NaN loss matters
            body_bytes = json.dumps(body).encode()
            r = self._client_http().post(
                path, content=body_bytes, headers={"Content-Type": "application/json"}
            )
            return r.status_code < 300
        except Exception as e:
            log.debug("gpuctl sdk: POST %s failed: %s", path, e)
            return False
        finally:
            with self._cond:
                self._in_flight -= 1
                self._cond.notify_all()

    # ------------------------------------------------------------ spool

    def _spool(self, line: dict[str, Any]) -> None:
        try:
            assert self._spool_path is not None
            with open(self._spool_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False, separators=(",", ":")) + "\n")
        except OSError as e:
            log.debug("gpuctl sdk: spool write failed: %s", e)

    def _drain_spool(self) -> None:
        """Replay spooled items before newer traffic (per-run ordering)."""
        if self._spool_path is None or not self._spool_path.exists() or self._stop.is_set():
            return
        bak = self._spool_path.with_suffix(".replaying")
        try:
            os.replace(self._spool_path, bak)
        except OSError:
            return
        leftover: list[str] = []
        failed = False
        with open(bak, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                if failed:
                    leftover.append(line)
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                kind, payload = item.get("kind"), item.get("payload", {})
                paths = {
                    "metrics": f"/api/v1/runs/{self.run_id}/metrics:batch",
                    "event": f"/api/v1/runs/{self.run_id}/events",
                    "checkpoint": f"/api/v1/runs/{self.run_id}/checkpoints",
                    "finish": f"/api/v1/runs/{self.run_id}/finish",
                }
                p = paths.get(kind)
                if p is None or kind == "finish" and self._state != "registered":
                    continue
                if not self._post(p, payload):
                    failed = True
                    leftover.append(line)
        try:
            if leftover:
                with open(self._spool_path, "a", encoding="utf-8") as f:
                    for line in leftover:
                        f.write(line + "\n")
            bak.unlink(missing_ok=True)
        except OSError:
            pass

    def _atexit_flush(self) -> None:
        try:
            self._stop.set()
            deadline = time.monotonic() + 2.0
            while not self._q.empty() and time.monotonic() < deadline:
                time.sleep(0.02)
        except Exception:
            pass


run = _Run()
