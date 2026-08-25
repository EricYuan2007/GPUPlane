"""Agent main loop: WS client supervisor (design §7.1).

Connection discipline:
- exponential backoff reconnect (1s..30s), first frame must be hello;
- hello_ok carries the server's ingest cursors -> SeqRegistry.seed(), so an agent
  restart never restarts per-stream seqs at 0 (server dedups by cursor);
- offline outbound messages go to a local jsonl spool; on reconnect the spool is
  replayed with rename-then-read semantics, and while replaying ALL outbound
  traffic keeps going to the spool — the final "no pending" check and the
  replaying-flag flip happen with no await between them, so live sends can never
  overtake a spooled message of the same stream;
- heartbeat frames are liveness-only: dropped while offline, never spooled;
  job_status / logs / metrics / checkpoints / events are always spooled offline.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import signal
import sys
from pathlib import Path
from typing import Any

import websockets

from gpuctl_agent import __version__
from gpuctl_agent.ckpt import CkptWatcher
from gpuctl_agent.config import http_base, load_config
from gpuctl_agent.monitor import NodeMonitor
from gpuctl_agent.runner import RunnerManager
from gpuctl_agent.seqreg import SeqRegistry
from gpuctl_agent.spool import Spool
from gpuctl_agent.tb import TbManager
from gpuctl_common.models import NodeMetricBatch, NodeMetricPoint
from gpuctl_common.timeutil import now_ms
from gpuctl_common.ws import (
    CancelMsg,
    DispatchMsg,
    HelloErrMsg,
    HelloMsg,
    HelloOkMsg,
)

log = logging.getLogger("gpuctl.agent")

BACKOFF_MIN_S = 1.0
BACKOFF_MAX_S = 30.0
REPLAY_DELAY_S = 0.005  # per-frame pacing during spool replay
METRICS_BUFFER_MAX = 10_000  # drop-oldest cap for sampled points while offline


def _spool_stream(msg: dict[str, Any]) -> str | None:
    """Map an outbound frame to its ordering stream; None = never spool."""
    t = msg.get("type")
    if t == "log_batch":
        return f"logs:{msg['job_id']}:{msg.get('stream', 'combined')}"
    if t == "run_metrics":
        return f"run_metrics:{msg['batch']['run_id']}"
    if t == "sys_metrics":
        return "sys_metrics"
    if t == "job_status":
        return "job_status"
    if t == "checkpoint_seen":
        return "checkpoints"
    if t == "event":
        return "events"
    return None  # hello/heartbeat/reconcile: live-only


class Agent:
    def __init__(self, cfg) -> None:
        self.cfg = cfg
        self.monitor = NodeMonitor()
        self.hardware = self.monitor.hardware_info()
        self.seqreg = SeqRegistry()
        self.spool = Spool(Path(cfg.data_dir) / "spool")
        self.node_id: str | None = None
        self.ws: Any = None
        self.replaying = False
        self._send_lock = asyncio.Lock()
        self._stop = asyncio.Event()
        self._metrics_buf: list[NodeMetricPoint] = []

        self.runner = RunnerManager(Path(cfg.jobs_dir), self.send_out, self.seqreg)
        self.tb = TbManager(self.send_out, self.seqreg)
        self.ckpt = CkptWatcher(self.send_out)
        self.runner.on_terminal = self._on_job_terminal

    # ------------------------------------------------------------ outbound

    async def send_out(self, msg: dict[str, Any]) -> None:
        """Single funnel for every agent->server frame (runner/tb/ckpt/loops)."""
        stream = _spool_stream(msg)
        if self.ws is not None and not self.replaying:
            try:
                async with self._send_lock:
                    await self.ws.send(json.dumps(msg, ensure_ascii=False))
                return
            except Exception as e:
                log.debug("live send failed (%s); spooling", e)
        if stream is not None:
            self.spool.append(stream, msg)

    async def _send_live(self, msg: dict[str, Any]) -> None:
        """Send on the current connection regardless of replay state (handshake)."""
        assert self.ws is not None
        async with self._send_lock:
            await self.ws.send(json.dumps(msg, ensure_ascii=False))

    # ------------------------------------------------------------ connect

    async def run(self) -> None:
        backoff = BACKOFF_MIN_S
        await self.tb.start()
        await self.ckpt.start()
        try:
            while not self._stop.is_set():
                try:
                    await self._connect_once()
                    backoff = BACKOFF_MIN_S
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    log.warning("connection cycle failed: %s", e)
                self.ws = None
                self.node_id = None
                self._metrics_buf.clear()
                if not self._stop.is_set():
                    log.info("reconnecting in %.0fs", backoff)
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._stop.wait(), timeout=backoff)
                    backoff = min(backoff * 2, BACKOFF_MAX_S)
        finally:
            await self._shutdown()

    async def _connect_once(self) -> None:
        url = f"{self.cfg.server_url.rstrip('/')}/api/v1/agent/ws"
        async with websockets.connect(
            url,
            additional_headers={"Authorization": f"Bearer {self.cfg.token}"},
            ping_interval=20,
            ping_timeout=20,
            max_size=16 * 1024 * 1024,
        ) as ws:
            hello = HelloMsg(
                node_name=self.cfg.node_name,
                agent_version=__version__,
                hardware=self.hardware,
                labels=self.cfg.labels,
            )
            await ws.send(hello.model_dump_json())
            raw = await asyncio.wait_for(ws.recv(), timeout=15)
            data = json.loads(raw)
            if data.get("type") == "hello_err":
                err = HelloErrMsg.model_validate(data)
                raise RuntimeError(f"server rejected hello: {err.message}")
            ok = HelloOkMsg.model_validate(data)
            self.ws = ws
            self.node_id = ok.node_id
            self.seqreg.seed(ok.cursors)
            self.replaying = True
            await self.runner.recover_jobs()
            log.info(
                "connected: node=%s (%s), %d ingest cursor(s) seeded, spool=%d stream(s)",
                self.cfg.node_name,
                ok.node_id,
                len(ok.cursors),
                len(self.spool.pending_streams()),
            )

            # spool FIRST: offline-terminal frames (clean-shutdown cancel, offline
            # exit) are the ground truth — reconcile's pessimistic LOST finalize
            # would run before them and drop them (finalize skips terminal jobs),
            # mislabeling a graceful shutdown as FAILED/LOST. Jobs still running
            # have no terminal frame; reconcile restores them afterwards.
            await self._replay_spool()
            await self._send_reconcile()

            work = asyncio.gather(
                self._recv_loop(ws),
                self._heartbeat_loop(),
                self._metrics_loop(),
            )
            # race the connection against a stop request: SIGTERM during a
            # healthy connection must still shut us down promptly
            stop_wait = asyncio.create_task(self._stop.wait())
            waiters: set[asyncio.Future] = {work, stop_wait}
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
            stop_wait.cancel()
            if work.done():
                work.result()  # propagate connection errors -> reconnect
            else:
                work.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await work

    async def _send_reconcile(self) -> None:
        state = self.runner.local_state()
        await self._send_live({"type": "reconcile", "running": state["running"], "exited": state["exited"]})

    async def _replay_spool(self) -> None:
        """Drain the spool; per-stream order preserved vs. concurrently produced frames."""
        total = 0
        while True:
            streams = self.spool.pending_streams()
            if not streams:
                break
            for s in streams:
                batch = self.spool.take(s)
                for msg in batch:
                    await self._send_live(msg)
                    total += 1
                    if total % 200 == 0:
                        await asyncio.sleep(REPLAY_DELAY_S)
                # take() is deliberately non-destructive. Only commit the batch
                # after all of it reached the websocket without an exception.
                if batch:
                    self.spool.ack(s)
        # atomic in asyncio: no awaits between the check and the flag flip
        if not self.spool.pending_streams():
            self.replaying = False
        if total:
            log.info("spool replay done: %d frame(s)", total)

    # ------------------------------------------------------------ loops

    async def _recv_loop(self, ws) -> None:
        async for raw in ws:
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue
            t = data.get("type")
            try:
                if t == "dispatch":
                    await self._on_dispatch(DispatchMsg.model_validate(data))
                elif t == "cancel":
                    await self.runner.cancel(CancelMsg.model_validate(data).job_id)
                elif t == "reconcile_request":
                    # server saw this node come back from OFFLINE on a heartbeat that
                    # survived the partition — LOST jobs need ground truth again
                    await self._send_reconcile()
                elif t == "ping":
                    await self._send_heartbeat()  # treat ping as heartbeat solicitation
                elif t == "ack":
                    pass
                else:
                    log.debug("unknown server frame: %s", t)
            except Exception:
                log.exception("failed handling server frame type=%s", t)

    async def _heartbeat_loop(self) -> None:
        while True:
            await self._send_heartbeat()
            await asyncio.sleep(self.cfg.heartbeat_interval_s)

    async def _send_heartbeat(self) -> None:
        if self.ws is None:
            return
        slots = self._slot_owners()
        await self.send_out(
            {
                "type": "heartbeat",
                "ts": now_ms(),
                "slots": slots,
                "disk_free_mb": self.monitor.disk_free_mb(),
                "load_avg": self.monitor.load_avg(),
                "status": "ONLINE",
            }
        )

    def _slot_owners(self) -> list[dict[str, Any]]:
        owners: dict[int, str] = {}
        for job_id, rj in self.runner.running.items():
            for gi in rj.payload.allocated_gpu_indexes:
                owners[gi] = job_id
        return [{"gpu_index": i, "owner_job_id": owners.get(i)} for i in range(self.monitor.gpu_count)]

    async def _metrics_loop(self) -> None:
        """Collect every collect_interval_s; report every report_interval_s.

        Sys metrics are best-effort: while disconnected they buffer in memory
        (capped), not in the spool.
        """
        collect = max(self.cfg.collect_interval_s, 0.5)
        report = max(self.cfg.report_interval_s, collect)
        next_report = asyncio.get_event_loop().time() + report
        while True:
            for ts, name, value in self.monitor.sample():
                self._metrics_buf.append(NodeMetricPoint(name=name, ts=ts, value=value))
            if len(self._metrics_buf) > METRICS_BUFFER_MAX:
                del self._metrics_buf[: len(self._metrics_buf) - METRICS_BUFFER_MAX]
            now = asyncio.get_event_loop().time()
            if now >= next_report and self._metrics_buf and self.ws is not None:
                points, self._metrics_buf = self._metrics_buf, []
                key = f"sys_metrics:{self.node_id}"
                seq = self.seqreg.add(key, len(points))
                await self.send_out(
                    {
                        "type": "sys_metrics",
                        "batch": NodeMetricBatch(seq=seq, points=points).model_dump(),
                    }
                )
                next_report = now + report
            await asyncio.sleep(collect)

    # ------------------------------------------------------------ dispatch

    async def _on_dispatch(self, m: DispatchMsg) -> None:
        p = m.payload
        job = p.job
        log.info(
            "dispatch: job=%s (%s) attempt=%d run=%s gpus=%s",
            job.id,
            job.name,
            p.attempt,
            p.run_id,
            p.allocated_gpu_indexes,
        )
        self.tb.attach(p.run_id, job.working_dir or ".", job.tb_dir)
        watch = job.watch_dirs or self.cfg.watch_dirs
        self.ckpt.attach(p.run_id, job.working_dir or ".", watch)
        await self.runner.start_job(
            p,
            server_http=http_base(self.cfg.server_url),
            sdk_token=p.token_sdk,
            cuda_version=self.hardware.cuda_version,
            driver=self.hardware.driver_version,
        )

    def _on_job_terminal(self, job_id: str, run_id: str) -> None:
        self.tb.mark_terminal(run_id)
        self.ckpt.mark_terminal(run_id)

    # ------------------------------------------------------------ shutdown

    async def _shutdown(self) -> None:
        log.info("agent shutting down")
        await self.runner.shutdown()  # cancel running jobs (reports via send_out)
        if self.ws is not None:
            await asyncio.sleep(0.5)  # let final job_status frames flush
        await self.tb.stop()
        await self.ckpt.stop()
        self.monitor.shutdown()

    def request_stop(self) -> None:
        self._stop.set()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("tensorboard").setLevel(logging.WARNING)  # noisy DirectoryWatcher INFOs
    cfg = load_config(sys.argv[1] if len(sys.argv) > 1 else None)
    if not cfg.token:
        log.error("no token configured (agent.yaml `token` or GPUCTL_TOKEN)")
        sys.exit(2)
    agent = Agent(cfg)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    import contextlib

    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):  # pragma: no cover (non-unix)
            loop.add_signal_handler(sig, agent.request_stop)
    try:
        loop.run_until_complete(agent.run())
    except KeyboardInterrupt:
        pass
    finally:
        loop.close()


if __name__ == "__main__":
    main()
