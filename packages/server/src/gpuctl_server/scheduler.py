"""Scheduler: 2s tick — node liveness, dispatch timeouts, exclusive GPU slot dispatch.

Design §6. Deliberately SQL-simple: priority DESC, created_at ASC; a GPU job holds
its slot(s) exclusively until terminal status; cpu_only jobs run on a separate
per-node concurrency lane.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from gpuctl_common.enums import EventSeverity, EventType, FailureReason, JobStatus, RunSource, RunStatus
from gpuctl_common.models import DispatchJob, Event, Job, Node
from gpuctl_common.timeutil import now_ms
from gpuctl_common.ws import CancelMsg, DispatchMsg
from gpuctl_server import store
from gpuctl_server.ctx import AppCtx
from gpuctl_server.detector import emit

log = logging.getLogger("gpuctl.scheduler")

HEARTBEAT_TIMEOUT_MS = 90_000
DISPATCH_ACK_TIMEOUT_S = 30.0
MAX_DISPATCH_FAILS = 3
CPU_ONLY_LANE_LIMIT = 2  # concurrent cpu-only jobs per node
TICK_S = 2.0


class Scheduler:
    def __init__(self, ctx: AppCtx):
        self.ctx = ctx
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="scheduler")

    async def stop(self) -> None:
        self.ctx.stop_event.set()
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _loop(self) -> None:
        while not self.ctx.stop_event.is_set():
            try:
                await self.tick()
            except Exception as e:  # never let the scheduler die silently
                log.exception("scheduler tick failed: %s", e)
            await asyncio.sleep(TICK_S)

    async def tick(self) -> None:
        await self._check_node_liveness()
        await self._check_dispatch_timeouts()
        await self._dispatch_next()

    # ---------------------------------------------------------- liveness

    async def _check_node_liveness(self) -> None:
        db = self.ctx.db
        nodes = await store.list_nodes(db)
        cutoff = now_ms() - HEARTBEAT_TIMEOUT_MS
        for node in nodes:
            if node.status.value != "ONLINE":
                continue
            if node.id in self.ctx.agents.online_node_ids():
                continue
            if node.last_heartbeat_at and node.last_heartbeat_at < cutoff:
                await store.mark_node_offline(db, node.id)
                await emit(
                    db,
                    self.ctx.bus,
                    Event(
                        type=EventType.AGENT_DISCONNECTED,
                        severity=EventSeverity.CRITICAL,
                        node_id=node.id,
                        message=f"Agent on {node.name} lost contact",
                    ),
                )
                for job in await store.running_jobs_on_node(db, node.id):
                    await self._mark_job_lost(job.id)

    async def _mark_job_lost(self, job_id: str) -> None:
        db = self.ctx.db
        await store.update_job_status(db, job_id, JobStatus.LOST)
        await emit(
            db,
            self.ctx.bus,
            Event(
                type=EventType.JOB_LOST,
                severity=EventSeverity.CRITICAL,
                job_id=job_id,
                message="Job marked LOST: agent disconnected",
            ),
        )
        rows = await db.fetchall(
            "SELECT id FROM runs WHERE job_id=? AND status=?", (job_id, RunStatus.RUNNING.value)
        )
        for r in rows:
            await store.update_run(db, r["id"], status=RunStatus.LOST.value)

    # ---------------------------------------------------------- dispatch timeouts

    async def _check_dispatch_timeouts(self) -> None:
        db = self.ctx.db
        rows = await db.fetchall(
            "SELECT id, dispatch_sent_at FROM jobs WHERE status=?", (JobStatus.DISPATCHING.value,)
        )
        for r in rows:
            sent = r["dispatch_sent_at"]
            # NULL means a pre-migration/incomplete dispatch. Requeueing is
            # safer than letting it own resources forever after a restart.
            if sent is None or now_ms() - sent > int(DISPATCH_ACK_TIMEOUT_S * 1000):
                job = await store.get_job(db, r["id"])
                if job is None or job.status != JobStatus.DISPATCHING:
                    continue
                row = await db.fetchone("SELECT dispatch_fails FROM jobs WHERE id=?", (r["id"],))
                fails = (row["dispatch_fails"] if row else 0) + 1
                await store.free_slots_for_job(db, job.id)
                if job.cancel_requested:
                    await store.update_job_status(
                        db, job.id, JobStatus.CANCELLED,
                        dispatch_fails=fails, dispatch_sent_at=None,
                        finished_at=now_ms(), failure_reason=FailureReason.CANCELLED.value,
                    )
                    ev = await store.get_evaluation_by_job(db, job.id)
                    if ev is not None and ev.status in ("QUEUED", "RUNNING"):
                        await store.update_evaluation_result(
                            db, ev.id, status=JobStatus.CANCELLED.value,
                            metrics={}, runtime_s=None,
                        )
                    continue
                if fails >= MAX_DISPATCH_FAILS:
                    await store.update_job_status(
                        db,
                        job.id,
                        JobStatus.FAILED,
                        dispatch_fails=fails,
                        dispatch_sent_at=None,
                        finished_at=now_ms(),
                        failure_reason=FailureReason.DISPATCH_FAILED.value,
                    )
                    await emit(
                        db,
                        self.ctx.bus,
                        Event(
                            type=EventType.JOB_DISPATCH_FAILED,
                            severity=EventSeverity.CRITICAL,
                            job_id=job.id,
                            message=f"Job failed to dispatch after {fails} attempts: {job.name}",
                            context={"dispatch_fails": fails},
                        ),
                    )
                else:
                    await store.update_job_status(
                        db, job.id, JobStatus.QUEUED,
                        dispatch_fails=fails, dispatch_sent_at=None,
                    )
                    await emit(
                        db,
                        self.ctx.bus,
                        Event(
                            type=EventType.JOB_REQUEUED,
                            severity=EventSeverity.WARNING,
                            job_id=job.id,
                            message=f"Dispatch ack timed out ({DISPATCH_ACK_TIMEOUT_S}s), requeued: {job.name}",
                            context={"dispatch_fails": fails},
                        ),
                    )

    # ---------------------------------------------------------- dispatch

    async def _dispatch_next(self) -> None:
        """Dispatch the highest-priority DISPATCHABLE queued job (one per tick).

        Un-schedulable jobs at the top of the queue (GPU job while no GPU node
        is online, unsatisfiable node_selector) are skipped, not fatal: a single
        bad job must not stall the whole cluster queue (head-of-line blocking).
        They stay QUEUED and dispatch as soon as a matching node appears.
        """
        db = self.ctx.db
        for job in await store.queued_jobs(db):
            target = await self._pick_node(job)
            if target is None:
                continue
            node, slot_ids, gpu_indexes = target
            await self._dispatch(job, node.id, slot_ids, gpu_indexes)
            return

    async def _pick_node(self, job: Job) -> tuple[Node, list[str], list[int]] | None:
        db = self.ctx.db
        nodes = [
            n
            for n in await store.list_nodes(db)
            if n.status.value == "ONLINE" and n.id in self.ctx.agents.online_node_ids()
        ]
        sel = job.node_selector
        for node in nodes:
            if sel:
                if sel.node and sel.node not in (node.id, node.name):
                    continue
                if sel.labels and not set(sel.labels).issubset(set(node.labels)):
                    continue
            if job.resources.cpu_only or job.resources.gpu == 0:
                # cpu lane: bounded concurrent cpu-only jobs per node
                running = [
                    j
                    for j in await store.running_jobs_on_node(db, node.id)
                    if j.resources.cpu_only or j.resources.gpu == 0
                ]
                if len(running) < CPU_ONLY_LANE_LIMIT:
                    return node, [], []
                continue
            valid_gpu_indexes = {gpu.index for gpu in node.hardware.gpus}
            slots = [
                s for s in await store.list_slots(db, node.id)
                if s.owner_job_id is None and s.gpu_index in valid_gpu_indexes
            ]
            if len(slots) >= job.resources.gpu:
                picked = slots[: job.resources.gpu]
                return node, [s.id for s in picked], [s.gpu_index for s in picked]
        return None

    async def _dispatch(self, job: Job, node_id: str, slot_ids: list[str], gpu_indexes: list[int]) -> None:
        db = self.ctx.db
        attempt = job.attempt + 1
        async with db.tx() as conn:
            cur = await conn.execute(
                "UPDATE jobs SET status=?, attempt=?, node_id=?, dispatch_sent_at=? "
                "WHERE id=? AND status=?",
                (JobStatus.DISPATCHING.value, attempt, node_id, now_ms(),
                 job.id, JobStatus.QUEUED.value),
            )
            if cur.rowcount == 0:
                return  # someone else grabbed it (cancel etc.)
            for sid in slot_ids:
                await conn.execute("UPDATE gpu_slots SET owner_job_id=? WHERE id=?", (job.id, sid))
        run = await store.create_run(
            db,
            job_id=job.id,
            attempt=attempt,
            node_id=node_id,
            source=RunSource.JOB,
            name=f"{job.name}#{attempt}",
            project_id=job.project_id,
            experiment_id=job.experiment_id,
        )
        agent_conn = self.ctx.agents.get(node_id)
        # A job gets an opaque credential bound to this run only. A compromised
        # training process can no longer forge another experiment's metrics.
        token_sdk = await store.issue_run_ingest_token(db, run.id)
        payload = DispatchJob(
            job=job.model_copy(update={"attempt": attempt}),
            run_id=run.id,
            attempt=attempt,
            allocated_gpu_indexes=gpu_indexes,
            token_sdk=token_sdk,
        )

        async def _revert() -> None:
            # dispatch never happened: requeue job, free slots, close the orphan run
            await store.update_job_status(db, job.id, JobStatus.QUEUED, dispatch_sent_at=None)
            await store.free_slots_for_job(db, job.id)
            await store.update_run(db, run.id, status=RunStatus.FAILED.value, finished_at=now_ms())
            await store.revoke_run_ingest_tokens(db, run.id)

        if agent_conn is None:  # agent vanished between pick and send — requeue
            await _revert()
            return
        try:
            async with agent_conn.lock:
                await agent_conn.ws.send_text(DispatchMsg(payload=payload).model_dump_json())
        except Exception:
            await _revert()
            return
        await emit(
            db,
            self.ctx.bus,
            Event(
                type=EventType.JOB_DISPATCHED,
                severity=EventSeverity.INFO,
                job_id=job.id,
                run_id=run.id,
                node_id=node_id,
                message=f"Dispatched attempt {attempt} to node (gpus={gpu_indexes or 'cpu'})",
            ),
        )

    # ---------------------------------------------------------- cancel


async def request_cancel(ctx: AppCtx, job_id: str) -> str:
    """Returns resulting status hint: 'CANCELLED' | 'cancel-requested'."""
    db = ctx.db
    job = await store.get_job(db, job_id)
    if job is None:
        from gpuctl_common.errors import NotFoundError

        raise NotFoundError(f"job {job_id} not found")
    if job.status in (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED):
        return job.status.value
    if job.status in (JobStatus.CREATED, JobStatus.QUEUED):
        await store.update_job_status(
            db,
            job_id,
            JobStatus.CANCELLED,
            cancel_requested=1,
            finished_at=now_ms(),
            failure_reason=FailureReason.CANCELLED.value,
        )
        await store.free_slots_for_job(db, job_id)
        await emit(
            db,
            ctx.bus,
            Event(
                type=EventType.JOB_CANCELLED,
                severity=EventSeverity.WARNING,
                job_id=job_id,
                message=f"Job cancelled while queued: {job.name}",
            ),
        )
        return JobStatus.CANCELLED.value
    # DISPATCHING / RUNNING / LOST. A dispatch frame may already be in flight,
    # so keep its slot until the agent confirms a terminal state (or the
    # persisted dispatch timeout resolves it). WebSocket ordering guarantees a
    # cancel sent after dispatch is observed after start_job on the agent.
    await store.update_job_status(db, job_id, job.status, cancel_requested=1)
    await emit(
        db,
        ctx.bus,
        Event(
            type=EventType.JOB_CANCELLED,
            severity=EventSeverity.WARNING,
            job_id=job_id,
            message=f"Cancel requested for running job: {job.name}",
            context={"status": job.status.value},
        ),
    )
    if job.node_id and (conn := ctx.agents.get(job.node_id)):
        try:
            async with conn.lock:
                await conn.ws.send_text(CancelMsg(job_id=job_id).model_dump_json())
        except Exception:
            pass
    return "cancel-requested"
