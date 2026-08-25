"""Enumerations shared across the whole system (string-valued for wire/storage)."""

from __future__ import annotations

import enum


class StrEnum(enum.StrEnum):
    def __str__(self) -> str:  # pragma: no cover - convenience
        return self.value


class NodeStatus(StrEnum):
    ONLINE = "ONLINE"
    OFFLINE = "OFFLINE"
    UNHEALTHY = "UNHEALTHY"
    # BUSY / IDLE are derived from gpu_slots ownership, not stored on the node.


class JobType(StrEnum):
    TRAIN = "TRAIN"
    EVALUATE = "EVALUATE"
    INFERENCE = "INFERENCE"
    EXPORT = "EXPORT"
    CUSTOM = "CUSTOM"


class JobStatus(StrEnum):
    CREATED = "CREATED"
    QUEUED = "QUEUED"
    DISPATCHING = "DISPATCHING"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    LOST = "LOST"

    @property
    def is_terminal(self) -> bool:
        return self in (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED)


class RunStatus(StrEnum):
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    LOST = "LOST"
    IMPORTED = "IMPORTED"

    @property
    def is_terminal(self) -> bool:
        return self in (RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED, RunStatus.IMPORTED)


class RunSource(StrEnum):
    JOB = "job"
    SDK = "sdk"
    IMPORT = "import"


class RunnerType(StrEnum):
    PROCESS = "process"
    DOCKER = "docker"


class EventSeverity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class EventType(StrEnum):
    # lifecycle
    RUN_STARTED = "RUN_STARTED"
    RUN_FINISHED = "RUN_FINISHED"
    JOB_QUEUED = "JOB_QUEUED"
    JOB_DISPATCHED = "JOB_DISPATCHED"
    JOB_LOST = "JOB_LOST"
    JOB_CANCELLED = "JOB_CANCELLED"
    JOB_REQUEUED = "JOB_REQUEUED"
    JOB_DISPATCH_FAILED = "JOB_DISPATCH_FAILED"
    PROCESS_EXITED = "PROCESS_EXITED"
    CHECKPOINT_CREATED = "CHECKPOINT_CREATED"
    EVALUATION_FINISHED = "EVALUATION_FINISHED"
    # health / anomaly
    LOSS_NAN = "LOSS_NAN"
    LOSS_SPIKE = "LOSS_SPIKE"
    OVERFITTING_SUSPECTED = "OVERFITTING_SUSPECTED"
    OOM = "OOM"
    GPU_UNDERUTILIZED = "GPU_UNDERUTILIZED"
    DISK_LOW = "DISK_LOW"
    AGENT_DISCONNECTED = "AGENT_DISCONNECTED"
    AGENT_RECONNECTED = "AGENT_RECONNECTED"
    CUSTOM = "CUSTOM"


class MetricDirection(StrEnum):
    MINIMIZE = "minimize"
    MAXIMIZE = "maximize"


class MetricScope(StrEnum):
    TRAIN = "train"
    EVAL = "eval"
    SYSTEM = "system"
    CUSTOM = "custom"


class TokenScope(StrEnum):
    READ = "read"
    WRITE = "write"  # implies read
    AGENT = "agent"  # agent gateway only
    SDK = "sdk"  # metrics ingest only


class FailureReason(StrEnum):
    NONE = ""
    EXIT_CODE = "EXIT_CODE"
    SIGNAL = "SIGNAL"
    OOM = "OOM"
    TIMEOUT = "TIMEOUT"
    LOST = "LOST"
    DISPATCH_FAILED = "DISPATCH_FAILED"
    EVALUATION_RESULT_INVALID = "EVALUATION_RESULT_INVALID"
    CANCELLED = "CANCELLED"


def guess_metric_direction(name: str) -> MetricDirection:
    """Heuristic for auto-created metric definitions (overridable by user)."""
    n = name.lower()
    maximize_hints = (
        "acc",
        "f1",
        "ndcg",
        "mrr",
        "recall",
        "precision",
        "auc",
        "map@",
        "throughput",
        "tokens_per_second",
        "score",
        "bleu",
        "rouge",
        "hit",
    )
    minimize_hints = ("loss", "error", "perplexity", "ppl", "mae", "mse", "rmse", "wer")
    for h in maximize_hints:
        if h in n:
            return MetricDirection.MAXIMIZE
    for h in minimize_hints:
        if h in n:
            return MetricDirection.MINIMIZE
    return MetricDirection.MINIMIZE
