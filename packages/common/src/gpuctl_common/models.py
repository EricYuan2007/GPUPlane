"""Core domain models (pydantic). Field names are part of the frozen wire/storage contract.

Conventions:
- timestamps are int milliseconds (epoch), named *_at or ts;
- JSON blob columns in SQLite map to dict/list fields here (serialized at the storage layer);
- `extra = "ignore"` on inbound models so older agents keep working against newer servers.
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BaseModel, Field

from gpuctl_common.enums import (
    EventSeverity,
    EventType,
    JobStatus,
    JobType,
    MetricDirection,
    MetricScope,
    NodeStatus,
    RunnerType,
    RunSource,
    RunStatus,
)

# upper bound for int fields stored in SQLite: int64 max is 2**63-1; 2**62 keeps
# us safely inside it (10**30 etc. would raise sqlite3.OperationalError -> 500)
MAX_I64_SAFE = 2**62

# ---------------------------------------------------------------- nodes


class GpuInfo(BaseModel):
    index: int
    model: str = ""
    vram_mb: int = 0
    uuid: str = ""


class HardwareInfo(BaseModel):
    gpus: list[GpuInfo] = Field(default_factory=list)
    cpu_model: str = ""
    cpu_cores: int = 0
    mem_mb: int = 0
    disk_total_mb: int = 0
    cuda_version: str = ""
    driver_version: str = ""
    os: str = ""


class Node(BaseModel):
    id: str
    name: str
    status: NodeStatus = NodeStatus.OFFLINE
    agent_version: str = ""
    labels: list[str] = Field(default_factory=list)
    hardware: HardwareInfo = Field(default_factory=HardwareInfo)
    last_heartbeat_at: int | None = None
    created_at: int


class GpuSlot(BaseModel):
    id: str
    node_id: str
    gpu_index: int
    model: str = ""
    vram_mb: int = 0
    owner_job_id: str | None = None


class NodeStatusView(Node):
    """Node enriched for API consumers: slots + derived busy/idle."""

    slots: list[GpuSlot] = Field(default_factory=list)
    busy: bool = False


# ---------------------------------------------------------------- jobs


class JobResources(BaseModel):
    gpu: Annotated[int, Field(ge=0, le=64)] = 1
    cpu_only: bool = False


class NodeSelector(BaseModel):
    node: str | None = None          # node name or id
    labels: list[str] = Field(default_factory=list)


class JobSubmit(BaseModel):
    """Payload for POST /jobs and `gpuctl submit`."""

    name: str = Field(min_length=1)
    command: list[str]
    working_dir: str = ""
    env: dict[str, str] = Field(default_factory=dict)
    type: JobType = JobType.TRAIN
    runner: RunnerType = RunnerType.PROCESS
    image: str = ""              # docker image (required when runner=docker)
    resources: JobResources = Field(default_factory=lambda: JobResources())
    priority: int = Field(0, ge=-1000, le=1000)
    node_selector: NodeSelector | None = None
    max_attempts: int = Field(1, ge=1, le=10)
    project: str | None = None       # names, resolved to ids server-side
    experiment: str | None = None
    watch_dirs: list[str] = Field(default_factory=list)   # checkpoint watch dirs (relative to working_dir ok)
    tb_dir: str | None = None                               # explicit tensorboard dir override
    tags: dict[str, str] = Field(default_factory=dict)


class Job(BaseModel):
    id: str
    name: str
    type: JobType = JobType.TRAIN
    status: JobStatus = JobStatus.CREATED
    priority: int = 0
    runner: RunnerType = RunnerType.PROCESS
    working_dir: str = ""
    command: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    resources: JobResources = Field(default_factory=lambda: JobResources())
    node_selector: NodeSelector | None = None
    attempt: int = 0
    max_attempts: int = 1
    image: str = ""              # docker image (runner=docker)
    project_id: str | None = None
    experiment_id: str | None = None
    node_id: str | None = None
    # id of the Run produced by this job's current attempt (resolved by the
    # store via a runs.job_id join; None for jobs that haven't run yet or when
    # the caller didn't ask for it). Lets an agent go job -> run without a
    # separate list_runs lookup.
    run_id: str | None = None
    watch_dirs: list[str] = Field(default_factory=list)
    tb_dir: str | None = None
    tags: dict[str, str] = Field(default_factory=dict)
    created_at: int
    started_at: int | None = None
    finished_at: int | None = None
    exit_code: int | None = None
    failure_reason: str = ""
    cancel_requested: bool = False
    log_tail: str = ""               # last N lines of combined output (convenience)


class DispatchJob(BaseModel):
    """What the agent receives in a `dispatch` message."""

    job: Job
    run_id: str
    attempt: int
    allocated_gpu_indexes: list[int] = Field(default_factory=list)
    token_sdk: str | None = None     # per-run SDK ingest token (GPUCTL_TOKEN)


# ---------------------------------------------------------------- runs


class EnvSnapshot(BaseModel):
    git_commit: str = ""
    git_dirty: bool | None = None
    git_repo: str = ""
    python: str = ""
    argv: list[str] = Field(default_factory=list)
    cuda: str = ""
    key_pkgs: dict[str, str] = Field(default_factory=dict)   # torch/transformers/...
    hostname: str = ""


class Run(BaseModel):
    id: str
    job_id: str | None = None
    attempt: int | None = None
    node_id: str | None = None
    project_id: str | None = None
    experiment_id: str | None = None
    name: str = ""
    source: RunSource = RunSource.JOB
    status: RunStatus = RunStatus.RUNNING
    config: dict[str, Any] = Field(default_factory=dict)
    env_snapshot: EnvSnapshot | None = None
    created_at: int
    started_at: int | None = None
    finished_at: int | None = None
    summary: RunSummary | None = None          # populated lazily by server


class RunSummary(BaseModel):
    status: str = "RUNNING"
    progress: dict[str, Any] = Field(default_factory=dict)   # step/max_steps/epoch/percent
    latest: dict[str, float | None] = Field(default_factory=dict)  # metric name -> last value (None = NaN/Inf, JSON-safe)
    trend: dict[str, str] = Field(default_factory=dict)      # name -> increasing/decreasing/stable
    best: dict[str, dict[str, Any]] = Field(default_factory=dict)  # metric -> {value, step, checkpoint_id}
    health: dict[str, Any] = Field(default_factory=dict)     # warnings: [event types]
    updated_at: int = 0


Run.model_rebuild()


# ---------------------------------------------------------------- metrics / events


class MetricPoint(BaseModel):
    name: str
    ts: int = Field(ge=0, le=MAX_I64_SAFE)
    value: float
    step: int | None = Field(None, ge=0, le=MAX_I64_SAFE)
    epoch: float | None = None


class MetricBatch(BaseModel):
    run_id: str
    seq: int = Field(0, ge=0, le=MAX_I64_SAFE)
    points: list[MetricPoint] = Field(default_factory=list)


class MetricQueryRequest(BaseModel):
    """Batch metric query: one POST instead of N single-run GETs (overlay charts)."""

    run_ids: list[str] = Field(min_length=1, max_length=100)
    names: list[str] | None = None
    step_from: int | None = Field(None, ge=0, le=MAX_I64_SAFE)
    step_to: int | None = Field(None, ge=0, le=MAX_I64_SAFE)
    limit: int = Field(20000, ge=1, le=100000)


class NodeMetricPoint(BaseModel):
    name: str
    ts: int = Field(ge=0, le=MAX_I64_SAFE)
    value: float


class NodeMetricBatch(BaseModel):
    seq: int = Field(0, ge=0, le=MAX_I64_SAFE)
    points: list[NodeMetricPoint] = Field(default_factory=list)


class MetricDefinition(BaseModel):
    name: str
    display_name: str = ""
    direction: MetricDirection = MetricDirection.MINIMIZE
    scope: MetricScope = MetricScope.TRAIN
    is_primary: bool = False
    unit: str = ""
    created_at: int = 0
    # Effective primary-selection provenance for scoped list responses. Metric
    # metadata remains global; only the primary choice is scoped.
    primary_scope: str | None = None       # global | project | experiment
    primary_scope_id: str | None = None
    primary_inherited: bool = False


class MetricDefinitionUpdate(BaseModel):
    """Metadata-only patch; primary selection has its own scoped endpoint."""

    display_name: str | None = None
    direction: MetricDirection | None = None
    scope: MetricScope | None = None
    unit: str | None = None


class PrimaryMetricRequest(BaseModel):
    """Set/clear a primary choice. No ids means the global default."""

    metric: str | None = None
    project_id: str | None = None
    experiment_id: str | None = None


class PrimaryMetricSelection(BaseModel):
    """Resolved effective primary metric and the scope that supplied it."""

    metric: str | None = None
    scope: str | None = None
    scope_id: str | None = None
    inherited: bool = False


class Event(BaseModel):
    id: str = ""
    ts: int = 0
    type: EventType = EventType.CUSTOM
    severity: EventSeverity = EventSeverity.INFO
    run_id: str | None = None
    job_id: str | None = None
    node_id: str | None = None
    step: int | None = None
    message: str = ""
    context: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------- checkpoints / evaluations


class Checkpoint(BaseModel):
    id: str
    run_id: str
    step: int | None = None
    epoch: float | None = None
    path: str
    size_bytes: int = 0
    fingerprint: str = ""
    parent_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: int


class Evaluation(BaseModel):
    id: str
    checkpoint_id: str
    job_id: str | None = None
    run_id: str | None = None
    suite: str = ""
    dataset: str = ""
    dataset_version: str = ""
    metrics: dict[str, float] = Field(default_factory=dict)
    status: str = "SUCCEEDED"
    runtime_s: float | None = None
    created_at: int


# ---------------------------------------------------------------- projects


class Project(BaseModel):
    id: str
    name: str
    description: str = ""
    created_at: int
    run_count: int = 0          # server-computed, for list/UI display


class Experiment(BaseModel):
    id: str
    project_id: str
    name: str
    description: str = ""
    created_at: int
    run_count: int = 0          # server-computed, for list/UI display


# ---------------------------------------------------------------- REST request shapes (SDK/CLI)


class RunCreateRequest(BaseModel):
    """POST /runs — create a source=sdk run (self-registered telemetry run)."""
    name: str = ""
    project: str = "default"
    experiment: str = ""
    config: dict[str, Any] = Field(default_factory=dict)
    source: str = Field("sdk", pattern=r"^(sdk|import)$")   # sdk | import (job runs are created by the scheduler)


class RunFinishRequest(BaseModel):
    """POST /runs/{id}/finish — terminal state for a source=sdk run."""
    status: str = "SUCCEEDED"        # SUCCEEDED | FAILED | CANCELLED


class CheckpointRegisterRequest(BaseModel):
    """POST /runs/{id}/checkpoints — register (never uploads) an existing artifact."""
    path: str
    step: int | None = Field(None, ge=0, le=MAX_I64_SAFE)
    epoch: float | None = None
    size_bytes: int = Field(0, ge=0)
    fingerprint: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class EventCreateRequest(BaseModel):
    """POST /runs/{id}/events — SDK custom event."""
    message: str = ""
    step: int | None = None
    severity: EventSeverity = EventSeverity.INFO
    context: dict[str, Any] = Field(default_factory=dict)


class ProjectCreateRequest(BaseModel):
    name: str = Field(min_length=1)
    description: str = ""


class ProjectUpdateRequest(BaseModel):
    name: str | None = Field(None, min_length=1)
    description: str | None = None


class ExperimentCreateRequest(BaseModel):
    project_id: str
    name: str = Field(min_length=1)
    description: str = ""


class ExperimentUpdateRequest(BaseModel):
    name: str | None = Field(None, min_length=1)
    description: str | None = None


class EvaluationCreateRequest(BaseModel):
    """POST /checkpoints/{id}/evaluations — queue an eval job for a checkpoint.

    The eval command reads GPUCTL_EVAL_CHECKPOINT (path) and must write a JSON
    result to GPUCTL_EVAL_OUTPUT ({"metrics": {...}, "suite"/"dataset" optional}).
    """
    command: list[str] = Field(min_length=1)
    suite: str = ""
    dataset: str = ""
    dataset_version: str = ""
    working_dir: str = ""
    env: dict[str, str] = Field(default_factory=dict)
    resources: JobResources | None = None    # default: reuse the training job's shape
    priority: int = Field(0, ge=-1000, le=1000)
    node_selector: NodeSelector | None = None
    max_attempts: int = Field(1, ge=1, le=10)


class CheckpointRecommendation(BaseModel):
    """Best checkpoint across one or more runs by the primary metric."""
    metric: str
    direction: MetricDirection
    checkpoint_id: str
    run_id: str
    step: int | None = None
    value: float
    # other checkpoint_ids that tied on the primary value (empty unless there
    # was an exact tie). round-5 M1: under ties, the winner is the one from a
    # healthier run (no OVERFITTING_SUSPECTED); ties are surfaced so the agent
    # isn't silently steered toward a degraded run.
    tied_checkpoint_ids: list[str] = Field(default_factory=list)
    # whether `value` came from a SUCCEEDED checkpoint evaluation ("evaluation")
    # or the training-run summary best ("training_fallback" — weaker; push to
    # evaluate before trusting it). round-7 B3: previously indistinguishable.
    source: str = "evaluation"
    evaluation_protocol: dict[str, str] | None = None


# ---------------------------------------------------------------- v0.3 semantic layer
# Design §10.3: pure rules/statistics (no LLM). REST (/runs/compare etc.) and
# MCP (diagnose_run etc.) are both thin exposure layers over these functions.
# Every result carries `next_actions` to steer the calling agent without polling.


class NextAction(BaseModel):
    """A suggested follow-up tool call. Tool name matches the MCP tool (or REST
    endpoint minus the slash); args are the suggested parameters."""
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""


class RunDiagnosis(BaseModel):
    run_id: str
    name: str
    status: str
    progress: dict[str, Any] = Field(default_factory=dict)   # step/max_steps/epoch/percent
    primary_metric: str | None = None
    convergence: dict[str, Any] = Field(default_factory=dict)  # trend/latest/best/best_step/improving/stalled
    anomalies: list[dict[str, Any]] = Field(default_factory=list)  # [{type,severity,message,step,ts}]
    health_warnings: list[dict[str, Any]] = Field(default_factory=list)
    next_actions: list[NextAction] = Field(default_factory=list)


class RunComparisonEntry(BaseModel):
    run_id: str
    name: str
    status: str
    progress: dict[str, Any] = Field(default_factory=dict)
    primary_metric: str | None = None
    best: float | None = None
    latest: float | None = None
    trend: str | None = None
    is_best: bool = False


class RunComparison(BaseModel):
    metric: str | None = None
    direction: str = "minimize"
    runs: list[RunComparisonEntry] = Field(default_factory=list)
    best_run_id: str | None = None
    next_actions: list[NextAction] = Field(default_factory=list)
    evaluation_protocol: dict[str, str] | None = None


class CheckpointComparisonEntry(BaseModel):
    checkpoint_id: str
    run_id: str
    step: int | None = None
    path: str
    primary_value: float | None = None
    evaluations: list[dict[str, Any]] = Field(default_factory=list)
    is_best: bool = False


class CheckpointComparison(BaseModel):
    metric: str | None = None
    direction: str = "minimize"
    checkpoints: list[CheckpointComparisonEntry] = Field(default_factory=list)
    best_checkpoint_id: str | None = None
    next_actions: list[NextAction] = Field(default_factory=list)
    evaluation_protocol: dict[str, str] | None = None


class FailureExplanation(BaseModel):
    run_id: str | None = None
    job_id: str | None = None
    status: str | None = None
    exit_code: int | None = None
    likely_cause: str
    evidence: list[str] = Field(default_factory=list)
    suggested_fixes: list[str] = Field(default_factory=list)
    next_actions: list[NextAction] = Field(default_factory=list)


class TaskHandle(BaseModel):
    """Application-layer MCP task handle for long-running ops (design §11.2).

    fastmcp 3.4 has no native Tasks extension, so submit_job/evaluate_checkpoint/
    cancel_job return this JSON immediately — the agent polls get_job /
    get_run_summary for progress. State aligns with the MCP Tasks state machine
    (working / completed / failed / cancelled). taskId == job_id (state lives in
    the server's SQLite, not the MCP process)."""
    taskId: str
    job_id: str | None = None
    state: str = "working"            # working | completed | failed | cancelled
    status: str | None = None          # current JobStatus snapshot
    ttlMs: int = 86_400_000            # 24h
    pollIntervalMs: int = 15_000       # GPU jobs: poll 5–30s (spec §11.2)
    next_actions: list[NextAction] = Field(default_factory=list)


# ---------------------------------------------------------------- config file shapes


class TokenEntry(BaseModel):
    name: str
    token: str
    scope: str = "write"             # read | write | agent | sdk


class WebhookConfig(BaseModel):
    """Outbound push target for events (roadmap §2 webhooks).

    kind: "ntfy" (POST body + Title/Priority headers) or "bark" (POST JSON
    {title, body} to the device URL). types empty = every event type.
    """

    url: str
    kind: str = "ntfy"             # ntfy | bark
    min_severity: EventSeverity = EventSeverity.WARNING
    types: list[str] = Field(default_factory=list)
    enabled: bool = True


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8600
    data_dir: str = "~/.gpuctl/server"
    log_tail_lines: int = 2000
    tokens: list[TokenEntry] = Field(default_factory=list)
    webhooks: list[WebhookConfig] = Field(default_factory=list)


class AgentConfig(BaseModel):
    server_url: str = "ws://127.0.0.1:8600"
    token: str = ""
    node_name: str = ""
    labels: list[str] = Field(default_factory=list)
    data_dir: str = "~/.gpuctl/agent"
    jobs_dir: str = "~/.gpuctl/jobs"
    watch_dirs: list[str] = Field(default_factory=lambda: ["checkpoints", "outputs", "runs"])
    collect_interval_s: float = 2.0
    report_interval_s: float = 5.0
    heartbeat_interval_s: float = 25.0
    max_cpu_jobs: int = 2
