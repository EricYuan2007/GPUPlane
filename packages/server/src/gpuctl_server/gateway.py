"""Agent gateway: WS endpoint /api/v1/agent/ws + message handlers + job finalization."""

from __future__ import annotations

import contextlib
import logging
import math
import time

from fastapi import WebSocket, WebSocketDisconnect

from gpuctl_common.enums import (
    EventSeverity,
    EventType,
    FailureReason,
    JobStatus,
    NodeStatus,
    RunStatus,
)
from gpuctl_common.models import Event
from gpuctl_common.timeutil import now_ms
from gpuctl_common.ws import (
    CancelMsg,
    CheckpointSeenMsg,
    EventMsg,
    HeartbeatMsg,
    HelloErrMsg,
    HelloMsg,
    HelloOkMsg,
    JobStatusMsg,
    LogBatchMsg,
    ReconcileMsg,
    RunMetricsMsg,
    SysMetricsMsg,
    parse_agent_msg,
)
from gpuctl_server import detector, store, summary
from gpuctl_server.ctx import AgentConn, AppCtx

log = logging.getLogger("gpuctl.gateway")

AGENT_SCOPES = {"agent", "write"}


async def agent_ws_endpoint(ctx: AppCtx, ws: WebSocket, token: str) -> None:
    scope = _token_scope(ctx, token)
    if scope not in AGENT_SCOPES:
        await ws.close(code=4401)
        return
    await ws.accept()
    node_id: str | None = None
    conn: AgentConn | None = None
    try:
        # first frame must be hello
        raw = await ws.receive_text()
        msg = parse_agent_msg(__import__("json").loads(raw))
        if not isinstance(msg, HelloMsg):
            await ws.send_text(HelloErrMsg(message="first message must be hello").model_dump_json())
            await ws.close(code=4400)
            return
        node = await store.upsert_node(
            ctx.db, msg.node_name or f"node-{int(time.time())}", msg.agent_version, msg.hardware, msg.labels
        )
        node_id = node.id
        await store.sync_slots(ctx.db, node_id, msg.hardware.gpus)
        slots = await store.list_slots(ctx.db, node_id)
        cursors = await store.cursors_for_node(ctx.db, node_id)
        await ws.send_text(HelloOkMsg(node_id=node_id, slots=slots, cursors=cursors).model_dump_json())
        conn = AgentConn(node_id=node_id, ws=ws)
        if stale := ctx.agents.register(conn):
            log.warning("node %s reconnected with a live socket; closing the stale one", node_id)
            with contextlib.suppress(Exception):
                await stale.ws.close(code=4000)
        log.info("agent connected: node=%s (%s)", node.name, node_id)

        while True:
            raw = await ws.receive_text()
            import json

            try:
                m = parse_agent_msg(json.loads(raw))
            except Exception as e:
                log.warning("bad agent message from %s: %s", node_id, e)
                continue
            await _handle(ctx, node_id, m)
    except WebSocketDisconnect as e:
        graceful = e.code == 1000  # normal close: agent shut down on purpose
    except Exception:
        graceful = False
        log.exception("agent connection error (node=%s)", node_id)
    finally:
        if node_id and conn:
            ctx.agents.unregister(node_id, conn)
            await _on_agent_disconnect(ctx, node_id, graceful)


async def _on_agent_disconnect(ctx: AppCtx, node_id: str, graceful: bool = False) -> None:
    # liveness loop also does this after timeout; disconnect path reacts immediately
    await store.mark_node_offline(ctx.db, node_id)
    await detector.emit(
        ctx.db,
        ctx.bus,
        Event(
            type=EventType.AGENT_DISCONNECTED,
            severity=EventSeverity.CRITICAL,
            node_id=node_id,
            message="Agent websocket disconnected",
        ),
    )
    if graceful:
        # clean shutdown (restart/stop): the agent cancelled its jobs and the
        # terminal statuses are in its spool, replayed on reconnect — do NOT
        # mark them LOST here or the spooled CANCELLED gets dropped as replay
        # and the job ends FAILED/LOST with a false JOB_LOST event (P11).
        return
    for job in await store.running_jobs_on_node(ctx.db, node_id):
        await store.update_job_status(ctx.db, job.id, JobStatus.LOST)
        await detector.emit(
            ctx.db,
            ctx.bus,
            Event(
                type=EventType.JOB_LOST,
                severity=EventSeverity.CRITICAL,
                job_id=job.id,
                message="Job LOST: agent disconnected",
            ),
        )
        rows = await ctx.db.fetchall(
            "SELECT id FROM runs WHERE job_id=? AND status=?", (job.id, RunStatus.RUNNING.value)
        )
        for r in rows:
            await store.update_run(ctx.db, r["id"], status=RunStatus.LOST.value)


async def _handle(ctx: AppCtx, node_id: str, m) -> None:  # noqa: C901
    db = ctx.db
    if isinstance(m, HeartbeatMsg):
        hw = await store.get_node(db, node_id)
        was_offline = hw is not None and hw.status != NodeStatus.ONLINE
        await store.touch_heartbeat(db, node_id)
        if was_offline and (ac := ctx.agents.get(node_id)):
            # partition healed without a WS reconnect: the node re-onlines on this
            # heartbeat, but LOST jobs only recover via a reconcile — ask for one
            with contextlib.suppress(Exception):
                await ac.ws.send_text('{"type": "reconcile_request"}')
        total = hw.hardware.disk_total_mb if hw else 0
        await detector.detect_on_heartbeat(db, ctx.bus, node_id, m.disk_free_mb, total)

    elif isinstance(m, SysMetricsMsg):
        b = m.batch
        pts = [(p.ts, p.name, p.value) for p in b.points]
        if await store.insert_node_metrics_once(db, f"sys_metrics:{node_id}", b.seq, pts):
            node = await store.get_node(db, node_id)
            online = node is not None and node.status.value == "ONLINE"
            busy = {
                slot.gpu_index for slot in await store.list_slots(db, node_id)
                if slot.owner_job_id is not None
            }
            await detector.detect_on_sys_metrics(
                db, ctx.bus, node_id, online, pts, busy_gpu_indexes=busy
            )

    elif isinstance(m, RunMetricsMsg):
        mb = m.batch
        if not await _run_owned_by_node(db, mb.run_id, node_id):
            log.warning("node %s attempted metrics write to foreign run %s", node_id, mb.run_id)
            return
        if await store.insert_metrics_once(db, mb.run_id, mb.seq, mb.points, bus=ctx.bus):
            await summary.update_summary_on_metrics(db, mb.run_id, mb.points)
            run = await store.get_run(db, mb.run_id)
            await detector.detect_on_metrics(db, ctx.bus, mb.run_id, mb.points, run.job_id if run else None)

    elif isinstance(m, LogBatchMsg):
        if not await _job_owned_by_node(db, m.job_id, node_id, m.attempt):
            log.warning("node %s attempted log write to foreign job %s", node_id, m.job_id)
            return
        if await store.append_logs_once(
            db, m.job_id, m.stream, m.seq, m.lines, tail_keep=ctx.config.log_tail_lines
        ):
            pass
        ctx.bus.publish(f"logs:{m.job_id}", {"stream": m.stream, "seq": m.seq, "lines": m.lines})
        run_id = await _current_run_id(db, m.job_id, m.attempt)
        await detector.detect_on_log_lines(db, ctx.bus, m.job_id, run_id, m.lines)

    elif isinstance(m, EventMsg):
        if m.event.job_id and not await _job_owned_by_node(db, m.event.job_id, node_id):
            log.warning("node %s attempted event write to foreign job %s", node_id, m.event.job_id)
            return
        if m.event.run_id and not await _run_owned_by_node(db, m.event.run_id, node_id):
            log.warning("node %s attempted event write to foreign run %s", node_id, m.event.run_id)
            return
        m.event.node_id = m.event.node_id or node_id
        await detector.emit(db, ctx.bus, m.event)
        if m.event.run_id:
            await summary.refresh_health(db, m.event.run_id)

    elif isinstance(m, JobStatusMsg):
        if not await _job_owned_by_node(db, m.job_id, node_id, m.attempt):
            log.warning("node %s attempted status write to foreign job %s", node_id, m.job_id)
            return
        await _on_job_status(ctx, node_id, m)

    elif isinstance(m, CheckpointSeenMsg):
        if not await _run_owned_by_node(db, m.run_id, node_id):
            log.warning("node %s attempted checkpoint write to foreign run %s", node_id, m.run_id)
            return
        from gpuctl_common.ids import new_id
        from gpuctl_common.models import Checkpoint

        ckpt = Checkpoint(
            id=new_id("ckpt"),
            run_id=m.run_id,
            step=m.step,
            epoch=m.epoch,
            path=m.path,
            size_bytes=m.size_bytes,
            fingerprint=m.fingerprint,
            metadata=m.metadata,
            created_at=now_ms(),
        )
        ckpt, created = await store.upsert_checkpoint(db, ckpt)
        await summary.attach_checkpoint_to_best(db, m.run_id, m.step, ckpt.id)
        if created:
            await detector.emit(
                db,
                ctx.bus,
                Event(
                    type=EventType.CHECKPOINT_CREATED,
                    severity=EventSeverity.INFO,
                    run_id=m.run_id,
                    step=m.step,
                    message=f"Checkpoint registered: {m.path}",
                    context={"checkpoint_id": ckpt.id, "size_bytes": m.size_bytes},
                ),
            )

    elif isinstance(m, ReconcileMsg):
        await _on_reconcile(ctx, node_id, m)


async def _job_owned_by_node(db, job_id: str, node_id: str, attempt: int | None = None) -> bool:
    job = await store.get_job(db, job_id)
    if job is None or job.node_id != node_id:
        return False
    return attempt is None or job.attempt == attempt


async def _run_owned_by_node(db, run_id: str, node_id: str) -> bool:
    run = await store.get_run(db, run_id)
    return run is not None and run.node_id == node_id


async def _current_run_id(db, job_id: str, attempt: int) -> str | None:
    row = await db.fetchone(
        "SELECT id FROM runs WHERE job_id=? AND attempt=? ORDER BY created_at DESC LIMIT 1", (job_id, attempt)
    )
    return row["id"] if row else None


async def _on_job_status(ctx: AppCtx, node_id: str, m: JobStatusMsg) -> None:
    db = ctx.db
    job = await store.get_job(db, m.job_id)
    if job is None:
        return
    run_id = await _current_run_id(db, m.job_id, m.attempt)

    if m.status == "RUNNING":
        if job.status in (JobStatus.DISPATCHING, JobStatus.QUEUED, JobStatus.LOST):
            await store.update_job_status(
                db, m.job_id, JobStatus.RUNNING,
                started_at=now_ms(), dispatch_sent_at=None,
            )
        if job.type.value == "EVALUATE":
            ev = await store.get_evaluation_by_job(db, m.job_id)
            if ev is not None and ev.status == "QUEUED":
                await store.update_evaluation_result(
                    db, ev.id, status="RUNNING", metrics=ev.metrics, runtime_s=ev.runtime_s
                )
        if run_id:
            fields: dict = {"status": RunStatus.RUNNING.value, "started_at": now_ms()}
            if m.env_snapshot:
                from gpuctl_server.db import dumps

                fields["env_snapshot"] = dumps(m.env_snapshot)
            await store.update_run(db, run_id, **fields)
        return

    # terminal states from agent
    final = {
        "SUCCEEDED": JobStatus.SUCCEEDED,
        "FAILED": JobStatus.FAILED,
        "CANCELLED": JobStatus.CANCELLED,
    }.get(m.status)
    if final is None:
        log.warning("unknown job_status from agent: %s", m.status)
        return
    await finalize_job(
        ctx, m.job_id, final, exit_code=m.exit_code, failure_reason=m.failure_reason, run_id=run_id
    )
    # EVALUATE jobs:挂回评估结果到 evaluations 表 + checkpoint metadata
    if final == JobStatus.SUCCEEDED and m.eval_result is not None:
        await _attach_eval_result(ctx, m.job_id, m.eval_result)
    elif final in (JobStatus.FAILED, JobStatus.CANCELLED):
        await _fail_evaluation(ctx, m.job_id, final)


async def _fail_evaluation(ctx: AppCtx, job_id: str, final: JobStatus) -> None:
    """A failed/cancelled EVALUATE job must not leave its evaluation QUEUED forever."""
    ev = await store.get_evaluation_by_job(ctx.db, job_id)
    if ev is None or ev.status not in ("QUEUED", "RUNNING"):
        return
    await store.update_evaluation_result(ctx.db, ev.id, status=final.value, metrics={},
                                         runtime_s=None)
    ckpt = await store.get_checkpoint(ctx.db, ev.checkpoint_id)
    await detector.emit(ctx.db, ctx.bus, Event(
        type=EventType.EVALUATION_FINISHED, severity=EventSeverity.WARNING, job_id=job_id,
        run_id=ckpt.run_id if ckpt else None,
        message=f"Evaluation {final.value} for checkpoint step {ckpt.step if ckpt else '?'}",
        context={"evaluation_id": ev.id, "checkpoint_id": ev.checkpoint_id}))


async def _attach_eval_result(ctx: AppCtx, job_id: str, result: dict) -> None:
    db = ctx.db
    ev = await store.get_evaluation_by_job(db, job_id)
    if ev is None:
        return
    metrics = result.get("metrics", {}) if isinstance(result, dict) else {}
    metrics = {k: float(v) for k, v in metrics.items()
               if isinstance(v, (int, float)) and math.isfinite(v)}
    await store.update_evaluation_result(
        db, ev.id, status="SUCCEEDED", metrics=metrics, runtime_s=result.get("runtime_s"))
    await store.attach_checkpoint_metadata(db, ev.checkpoint_id,
                                           {"evaluation": {"id": ev.id, "metrics": metrics,
                                                           "suite": ev.suite, "dataset": ev.dataset}})
    ckpt = await store.get_checkpoint(db, ev.checkpoint_id)
    await detector.emit(db, ctx.bus, Event(
        type=EventType.EVALUATION_FINISHED, severity=EventSeverity.INFO, job_id=job_id,
        run_id=ckpt.run_id if ckpt else None,
        message=f"Evaluation finished for checkpoint step {ckpt.step if ckpt else '?'}",
        context={"evaluation_id": ev.id, "checkpoint_id": ev.checkpoint_id, "metrics": metrics}))


async def finalize_job(
    ctx: AppCtx,
    job_id: str,
    final: JobStatus,
    *,
    exit_code: int | None,
    failure_reason: str,
    run_id: str | None,
) -> None:
    db = ctx.db
    job = await store.get_job(db, job_id)
    if job is None or job.status.is_terminal:
        return

    # retry classification (v0.2): requeue only plausibly-transient failures.
    # OOM / bad exit code / dispatch failure are deterministic — retrying them
    # just burns attempts. SIGNAL (OOM-killer, preemption) and LOST (agent
    # crash) are transient and worth another attempt.
    _NO_RETRY = {
        FailureReason.OOM.value,
        FailureReason.EXIT_CODE.value,
        FailureReason.DISPATCH_FAILED.value,
        FailureReason.EVALUATION_RESULT_INVALID.value,
    }
    retryable = final == JobStatus.FAILED and failure_reason not in _NO_RETRY
    if retryable and job.attempt < job.max_attempts and not job.cancel_requested:
        await store.update_job_status(
            db, job_id, JobStatus.QUEUED, failure_reason=failure_reason, exit_code=exit_code
        )
        await store.free_slots_for_job(db, job_id)
        if run_id:
            await store.update_run(db, run_id, status=RunStatus.FAILED.value, finished_at=now_ms())
            await store.revoke_run_ingest_tokens(db, run_id)
        await detector.emit(
            db,
            ctx.bus,
            Event(
                type=EventType.PROCESS_EXITED,
                severity=EventSeverity.WARNING,
                job_id=job_id,
                run_id=run_id,
                message=f"Attempt {job.attempt} failed ({failure_reason or exit_code});"
                f" retrying ({job.attempt + 1}/{job.max_attempts})",
                context={"exit_code": exit_code, "failure_reason": failure_reason},
            ),
        )
        return

    await store.update_job_status(
        db, job_id, final, exit_code=exit_code, failure_reason=failure_reason, finished_at=now_ms()
    )
    if run_id:
        await store.revoke_run_ingest_tokens(db, run_id)
    await store.free_slots_for_job(db, job_id)
    if run_id:
        run_status = {
            JobStatus.SUCCEEDED: RunStatus.SUCCEEDED,
            JobStatus.FAILED: RunStatus.FAILED,
            JobStatus.CANCELLED: RunStatus.CANCELLED,
        }[final]
        await store.update_run(db, run_id, status=run_status.value, finished_at=now_ms())
        sev = EventSeverity.INFO if final == JobStatus.SUCCEEDED else EventSeverity.WARNING
        await detector.emit(
            db,
            ctx.bus,
            Event(
                type=EventType.RUN_FINISHED,
                severity=sev,
                job_id=job_id,
                run_id=run_id,
                message=f"Run finished: {final.value} (exit={exit_code})",
                context={"exit_code": exit_code, "failure_reason": failure_reason},
            ),
        )
        await summary.refresh_health(db, run_id)
        run = await store.get_run(db, run_id)
        if run and run.summary:
            s = run.summary
            s.status = run_status.value
            s.updated_at = now_ms()
            await store.save_summary(db, run_id, s)


async def _on_reconcile(ctx: AppCtx, node_id: str, m: ReconcileMsg) -> None:
    """Agent reconnected and reports ground truth of local processes."""
    db = ctx.db
    agent_running = {(r.get("job_id"), r.get("attempt")) for r in m.running}
    agent_exited = {(e.get("job_id"), e.get("attempt")): e.get("exit_code") for e in m.exited}
    tracked = await db.fetchall(
        "SELECT * FROM jobs WHERE node_id=? AND status IN (?,?,?)",
        (
            node_id,
            JobStatus.LOST.value,
            JobStatus.RUNNING.value,
            JobStatus.DISPATCHING.value,
        ),
    )
    for row in tracked:
        job = store._job_from_row(row)
        key = (job.id, job.attempt)
        if key in agent_running:
            recovered = job.status != JobStatus.RUNNING
            if recovered:
                await store.update_job_status(
                    db, job.id, JobStatus.RUNNING, dispatch_sent_at=None
                )
            rows = await db.fetchall(
                "SELECT id FROM runs WHERE job_id=? AND attempt=?", (job.id, job.attempt)
            )
            for r in rows:
                await store.update_run(db, r["id"], status=RunStatus.RUNNING.value)
            if recovered:
                await detector.emit(
                    db,
                    ctx.bus,
                    Event(
                        type=EventType.AGENT_RECONNECTED,
                        severity=EventSeverity.INFO,
                        job_id=job.id,
                        node_id=node_id,
                        message=f"Job {job.name} recovered to RUNNING after reconcile",
                    ),
                )
            if job.cancel_requested and (conn := ctx.agents.get(node_id)):
                with contextlib.suppress(Exception):
                    async with conn.lock:
                        await conn.ws.send_text(CancelMsg(job_id=job.id).model_dump_json())
        elif key in agent_exited:
            code = agent_exited[key]
            final = JobStatus.SUCCEEDED if code == 0 else JobStatus.FAILED
            run_id = await _current_run_id(db, job.id, job.attempt)
            await finalize_job(
                ctx,
                job.id,
                final,
                exit_code=code,
                failure_reason=(
                    "" if code == 0 else
                    FailureReason.LOST.value if code is None else FailureReason.EXIT_CODE.value
                ),
                run_id=run_id,
            )
        else:
            # A DISPATCHING frame can still be in flight. Its persisted timeout
            # owns the decision to requeue; failing it here can race a late ACK
            # and start the same job twice.
            if job.status == JobStatus.DISPATCHING:
                continue
            # agent knows nothing about it: process is gone with the disconnect
            final = JobStatus.CANCELLED if job.cancel_requested else JobStatus.FAILED
            reason = FailureReason.CANCELLED if job.cancel_requested else FailureReason.LOST
            await store.update_job_status(
                db, job.id, final, finished_at=now_ms(), failure_reason=reason.value
            )
            await store.free_slots_for_job(db, job.id)
            rows = await db.fetchall(
                "SELECT id FROM runs WHERE job_id=? AND status=?", (job.id, RunStatus.LOST.value)
            )
            for r in rows:
                run_status = RunStatus.CANCELLED if job.cancel_requested else RunStatus.FAILED
                await store.update_run(db, r["id"], status=run_status.value, finished_at=now_ms())


def _token_scope(ctx: AppCtx, token: str) -> str | None:
    for t in ctx.config.tokens:
        if t.token == token:
            return t.scope
    return None
