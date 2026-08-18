"""Agent <-> Server WebSocket protocol (single long-lived connection, type-multiplexed).

All frames are JSON objects with a `type` field. See docs/03-system-design.md §5.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from gpuctl_common.models import (
    DispatchJob,
    Event,
    GpuSlot,
    HardwareInfo,
    MetricBatch,
    NodeMetricBatch,
    NodeStatus,
)


class WsBase(BaseModel):
    type: str


# ---------------------------------------------------------- agent -> server


class HelloMsg(WsBase):
    type: Literal["hello"] = "hello"
    node_name: str
    agent_version: str
    hardware: HardwareInfo = Field(default_factory=HardwareInfo)
    labels: list[str] = Field(default_factory=list)


class HeartbeatMsg(WsBase):
    type: Literal["heartbeat"] = "heartbeat"
    ts: int
    slots: list[dict[str, Any]] = Field(default_factory=list)  # [{gpu_index, owner_job_id}]
    disk_free_mb: int = 0
    load_avg: float = 0.0
    status: NodeStatus = NodeStatus.ONLINE


class SysMetricsMsg(WsBase):
    type: Literal["sys_metrics"] = "sys_metrics"
    batch: NodeMetricBatch


class RunMetricsMsg(WsBase):
    type: Literal["run_metrics"] = "run_metrics"
    batch: MetricBatch


class LogBatchMsg(WsBase):
    type: Literal["log_batch"] = "log_batch"
    job_id: str
    attempt: int
    stream: str = "combined"          # stdout | stderr | combined
    seq: int = 0
    lines: list[str] = Field(default_factory=list)


class EventMsg(WsBase):
    type: Literal["event"] = "event"
    event: Event


class JobStatusMsg(WsBase):
    type: Literal["job_status"] = "job_status"
    job_id: str
    attempt: int
    status: str                       # RUNNING/SUCCEEDED/FAILED/CANCELLED
    exit_code: int | None = None
    failure_reason: str = ""
    env_snapshot: dict[str, Any] | None = None   # sent once on RUNNING
    eval_result: dict[str, Any] | None = None    # EVALUATE job result JSON (on success)


class CheckpointSeenMsg(WsBase):
    type: Literal["checkpoint_seen"] = "checkpoint_seen"
    run_id: str
    path: str
    step: int | None = None
    epoch: float | None = None
    size_bytes: int = 0
    fingerprint: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class ReconcileMsg(WsBase):
    type: Literal["reconcile"] = "reconcile"
    running: list[dict[str, Any]] = Field(default_factory=list)   # [{job_id, attempt, pid}]
    exited: list[dict[str, Any]] = Field(default_factory=list)    # [{job_id, attempt, exit_code}]


# ---------------------------------------------------------- server -> agent


class HelloOkMsg(WsBase):
    type: Literal["hello_ok"] = "hello_ok"
    node_id: str
    slots: list[GpuSlot] = Field(default_factory=list)
    cursors: dict[str, int] = Field(default_factory=dict)   # ingest stream -> last seq (server-side)


class HelloErrMsg(WsBase):
    type: Literal["hello_err"] = "hello_err"
    message: str


class DispatchMsg(WsBase):
    type: Literal["dispatch"] = "dispatch"
    payload: DispatchJob


class CancelMsg(WsBase):
    type: Literal["cancel"] = "cancel"
    job_id: str


class PingMsg(WsBase):
    type: Literal["ping"] = "ping"
    ts: int = 0


class AckMsg(WsBase):
    type: Literal["ack"] = "ack"
    ref_type: str = ""
    seq: int = 0


AgentMsg = (
    HelloMsg | HeartbeatMsg | SysMetricsMsg | RunMetricsMsg | LogBatchMsg
    | EventMsg | JobStatusMsg | CheckpointSeenMsg | ReconcileMsg
)

ServerMsg = HelloOkMsg | HelloErrMsg | DispatchMsg | CancelMsg | PingMsg | AckMsg


_AGENT_TYPES: dict[str, type[WsBase]] = {
    "hello": HelloMsg,
    "heartbeat": HeartbeatMsg,
    "sys_metrics": SysMetricsMsg,
    "run_metrics": RunMetricsMsg,
    "log_batch": LogBatchMsg,
    "event": EventMsg,
    "job_status": JobStatusMsg,
    "checkpoint_seen": CheckpointSeenMsg,
    "reconcile": ReconcileMsg,
}


def parse_agent_msg(data: dict[str, Any]) -> AgentMsg:
    t = data.get("type", "")
    cls = _AGENT_TYPES.get(t)
    if cls is None:
        raise ValueError(f"unknown agent message type: {t!r}")
    return cls.model_validate(data)  # type: ignore[return-value]
