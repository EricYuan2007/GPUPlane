"""FastMCP server exposing GPUPlane's control plane to AI agents.

One @mcp.tool per REST capability. Tools are thin: they forward to a
ServerClient (httpx) and return the server's JSON verbatim. The server stays a
pure adapter (design §11.2).

`build_mcp(client)` wires a ServerClient (real or MockTransport-backed) so the
same tool definitions run in production and in tests.
"""

from __future__ import annotations

import secrets
from typing import Annotated

from fastmcp import FastMCP
from fastmcp.server.auth import AccessToken, TokenVerifier

from gpuctl_common.models import NextAction, TaskHandle

from .client import ServerClient

# poll cadence suggested to agents for GPU jobs (design §11.2: 5–30s)
_GPU_POLL_MS = 15_000
_TASK_TTL_MS = 86_400_000  # 24h — state lives in the server's SQLite, not here


class WriteScopeError(PermissionError):
    """Raised when a write tool is called with a read-only token."""


class BearerTokenVerifier(TokenVerifier):
    """Constant-time verifier for GPUPlane's single-user HTTP bearer token.

    The adapter deliberately shares the server token: it is a local, low-infra
    control plane, not an OAuth authorization server.  Stdio transport does not
    need transport authentication, so callers only install this verifier for
    streamable HTTP.
    """

    def __init__(self, token: str) -> None:
        super().__init__()
        self._token = token

    async def verify_token(self, token: str) -> AccessToken | None:
        if not secrets.compare_digest(token, self._token):
            return None
        return AccessToken(token=token, client_id="gpuctl-mcp", scopes=[])


def build_mcp(
    client: ServerClient,
    *,
    can_write: bool = True,
    auth_token: str | None = None,
) -> FastMCP:
    auth = BearerTokenVerifier(auth_token) if auth_token else None
    mcp = FastMCP("gpuctl", version="0.3.0", auth=auth)

    def require_write() -> None:
        if not can_write:
            raise WriteScopeError(
                "this control tool requires a write-scope token; the adapter's "
                "GPUCTL_MCP_TOKEN has read scope only (observe/semantic tools work).")

    # ============================================================ observe (read)

    @mcp.tool
    async def list_nodes() -> dict:
        """List all GPU nodes in the fleet with their status, hardware, and slots.
        Use this first to see what hardware is online and which GPUs are busy."""
        return {"nodes": await client.list_nodes()}

    @mcp.tool
    async def get_node_status(node_id: Annotated[str, "node id (nd_…)"]) -> dict:
        """Full status of one node: hardware, GPU slots (owner job), latest system
        metrics snapshot, heartbeat age. Use after list_nodes to drill in."""
        return await client.get_node_status(node_id)

    @mcp.tool
    async def list_jobs(
        status: Annotated[str | None, "filter by status (QUEUED/RUNNING/SUCCEEDED/FAILED/CANCELLED/LOST)"] = None,
        limit: Annotated[int, "max jobs to return"] = 200,
    ) -> dict:
        """List jobs in the scheduling queue. Pass status=RUNNING for in-flight
        training, or status=FAILED to find things to diagnose."""
        return {"jobs": await client.list_jobs(status=status, limit=limit)}

    @mcp.tool
    async def get_job(job_id: Annotated[str, "job id (job_…)"]) -> dict:
        """One job: command, resources, status, exit code, failure reason, node,
        attempt. The handle returned by submit_job contains the job_id to poll here."""
        return await client.get_job(job_id)

    @mcp.tool
    async def get_run_summary(run_id: Annotated[str, "run id (run_…)"]) -> dict:
        """The compressed semantic view of a run: status, progress (step/max/epoch),
        latest/best/trend per metric, health warnings. Read this instead of raw
        metrics for a first-pass on how a run is going."""
        return await client.get_run_summary(run_id)

    @mcp.tool
    async def query_metrics(
        run_id: Annotated[str, "run id"],
        names: Annotated[list[str] | None, "metric names to fetch (None = all)"] = None,
        window: Annotated[str | None, "time window like '6h'"] = None,
        limit: Annotated[int, "max points"] = 5000,
    ) -> dict:
        """Raw metric time series for a run (for plotting or custom analysis).
        For a quick status check, prefer get_run_summary."""
        return await client.query_metrics(run_id, names=names, window=window, limit=limit)

    @mcp.tool
    async def tail_logs(
        job_id: Annotated[str, "job id"],
        stream: Annotated[str, "stdout | stderr | combined"] = "combined",
        tail: Annotated[int, "number of trailing lines"] = 200,
    ) -> dict:
        """The last N log lines of a job (server keeps the tail; full logs live on
        the agent host). Use to read a traceback after a failure."""
        return await client.tail_logs(job_id, stream=stream, tail=tail)

    @mcp.tool
    async def list_events(
        run_id: Annotated[str | None, "filter to a run"] = None,
        job_id: Annotated[str | None, "filter to a job"] = None,
        severity: Annotated[str | None, "info | warning | critical"] = None,
        type: Annotated[str | None, "event type (LOSS_NAN, OOM, RUN_FINISHED, …)"] = None,
        limit: Annotated[int, "max events"] = 100,
    ) -> dict:
        """Lifecycle + detector events (OOM, loss spike, overfitting, disconnect, …).
        Pass severity=critical to surface only things that need attention."""
        return {"events": await client.list_events(run_id=run_id, job_id=job_id,
                                                   severity=severity, type_=type, limit=limit)}

    @mcp.tool
    async def list_checkpoints(run_id: Annotated[str, "run id"]) -> dict:
        """Checkpoints produced by a run (step, path, size, fingerprint)."""
        return {"checkpoints": await client.list_checkpoints(run_id)}

    @mcp.tool
    async def list_evaluations(
        run_id: Annotated[str | None, "evaluations for a run's checkpoints"] = None,
        checkpoint_id: Annotated[str | None, "evaluations of one checkpoint"] = None,
    ) -> dict:
        """Evaluation results (metrics per checkpoint). Compare these to pick the
        best checkpoint, or use compare_checkpoints for a structured view."""
        return {"evaluations": await client.list_evaluations(run_id=run_id,
                                                             checkpoint_id=checkpoint_id)}

    @mcp.tool
    async def list_metric_definitions(
        project_id: Annotated[str | None, "resolve the effective primary for this project"] = None,
        experiment_id: Annotated[
            str | None, "resolve the effective primary for this experiment"
        ] = None,
    ) -> dict:
        """Registered metrics: name, direction (minimize/maximize), and which is
        is_primary (the one compare_runs / get_best_checkpoint / diagnose_run
        rank by). Call this first to confirm the primary metric before relying on
        best/winner verdicts. Read scope."""
        return {"definitions": await client.list_metric_definitions(
            project_id=project_id, experiment_id=experiment_id
        )}

    # ============================================================ semantic (read)

    @mcp.tool
    async def diagnose_run(run_id: Annotated[str, "run id"]) -> dict:
        """Compress a run into semantic conclusions: progress, convergence of the
        primary metric (trend/best/stalled), anomalies (OOM/NaN/overfit/…), health
        warnings, and next_actions. The starting point for understanding a run."""
        return await client.diagnose_run(run_id)

    @mcp.tool
    async def compare_runs(
        ids: Annotated[list[str], "run ids to compare"],
        metric: Annotated[str | None, "metric to rank by (default: the primary metric)"] = None,
        suite: Annotated[str | None, "evaluation suite filter"] = None,
        dataset: Annotated[str | None, "evaluation dataset filter"] = None,
        dataset_version: Annotated[str | None, "evaluation dataset version filter"] = None,
    ) -> dict:
        """Side-by-side comparison of runs; picks the best run by the primary
        metric's best value (direction-aware). Use after a batch of runs to pick a
        winner to keep."""
        return await client.compare_runs(
            ids, metric=metric, suite=suite, dataset=dataset, dataset_version=dataset_version
        )

    @mcp.tool
    async def compare_checkpoints(
        ids: Annotated[list[str], "checkpoint ids to compare"],
        metric: Annotated[str | None, "metric to rank by (default: primary)"] = None,
        suite: Annotated[str | None, "evaluation suite filter"] = None,
        dataset: Annotated[str | None, "evaluation dataset filter"] = None,
        dataset_version: Annotated[str | None, "evaluation dataset version filter"] = None,
    ) -> dict:
        """Compare checkpoints by their evaluations' primary metric; picks the best
        checkpoint (direction-aware). Use to choose which checkpoint to deploy."""
        return await client.compare_checkpoints(
            ids, metric=metric, suite=suite, dataset=dataset, dataset_version=dataset_version
        )

    @mcp.tool
    async def get_best_checkpoint(
        run_id: Annotated[str | None, "best within one run"] = None,
        experiment_id: Annotated[str | None, "best across an experiment's runs"] = None,
        metric: Annotated[str | None, "metric to rank by (default: primary)"] = None,
        suite: Annotated[str | None, "evaluation suite filter"] = None,
        dataset: Annotated[str | None, "evaluation dataset filter"] = None,
        dataset_version: Annotated[str | None, "evaluation dataset version filter"] = None,
    ) -> dict:
        """The single best checkpoint by the primary metric (prefers evaluation
        results, falls back to training-run best values). The recommended pick to
        deploy or evaluate further. Pass run_id OR experiment_id."""
        return await client.get_best_checkpoint(run_id=run_id, experiment_id=experiment_id,
                                               metric=metric, suite=suite, dataset=dataset,
                                               dataset_version=dataset_version)

    @mcp.tool
    async def explain_failure(run_id: Annotated[str, "run id"]) -> dict:
        """Rules-based failure diagnosis: exit code, failure reason, classified
        events (OOM/NaN/disconnect) and log-line patterns -> a structured
        likely_cause + suggested_fixes + next_actions. Use when a run FAILED."""
        return await client.explain_failure(run_id)

    # ============================================================ control (write)
    # Long-running ops return an application-layer TaskHandle (design §11.2):
    # submit/evaluate/cancel never block tools/call; the agent polls get_job /
    # get_run_summary. taskId == job_id — state lives in the server's SQLite.

    @mcp.tool
    async def set_primary_metric(
        metric: Annotated[str | None, "metric name; None clears this scope's override"],
        project_id: Annotated[str | None, "project scope (omit for global)"] = None,
        experiment_id: Annotated[str | None, "experiment scope (omit for global)"] = None,
    ) -> dict:
        """Set the global, project, or experiment primary metric. Experiment
        overrides project, which overrides global. Pass metric=None to clear a
        scoped override and restore inheritance. Requires a write-scope token."""
        require_write()
        return await client.set_primary_metric(
            metric, project_id=project_id, experiment_id=experiment_id
        )

    @mcp.tool
    async def submit_job(
        command: Annotated[list[str], "argv, e.g. ['python','train.py','--epochs','10']"],
        working_dir: Annotated[str, "absolute path on the agent host"] = "",
        name: Annotated[str, "human-readable job name"] = "",
        gpus: Annotated[int, "number of GPUs to reserve (0 = cpu-only)"] = 1,
        cpu_only: Annotated[bool, "run without a GPU"] = False,
        priority: Annotated[int, "scheduling priority (higher = sooner)"] = 100,
        project: Annotated[str, "project name to group under"] = "",
        experiment: Annotated[str, "experiment name to group under"] = "",
        env: Annotated[dict[str, str] | None, "environment variables"] = None,
        watch_dirs: Annotated[list[str] | None, "dirs to watch for checkpoints"] = None,
    ) -> TaskHandle:
        """Submit a TRAIN job to the scheduler. Returns immediately with a task
        handle — poll get_job(job_id) for status and get_run_summary(run_id) once a
        run exists. Requires a write-scope token."""
        require_write()
        body: dict = {
            "name": name, "command": command, "working_dir": working_dir,
            "type": "TRAIN", "runner": "process",
            "resources": {"gpu": 0 if cpu_only else gpus, "cpu_only": cpu_only},
            "priority": priority, "env": env or {}, "tags": {},
        }
        if project:
            body["project"] = project
        if experiment:
            body["experiment"] = experiment
        if watch_dirs:
            body["watch_dirs"] = watch_dirs
        job = await client.submit_job(body)
        return TaskHandle(
            taskId=job["id"], job_id=job["id"], state="working", status=job.get("status"),
            pollIntervalMs=_GPU_POLL_MS, ttlMs=_TASK_TTL_MS,
            next_actions=[
                NextAction(tool="get_job", args={"job_id": job["id"]},
                           reason="poll the job until a run is created"),
                NextAction(tool="get_run_summary", args={"run_id": "<run_id>"},
                           reason="once the run exists, get its semantic summary"),
                NextAction(tool="diagnose_run", args={"run_id": "<run_id>"},
                           reason="deep-dive if the run looks unhealthy"),
            ])

    @mcp.tool
    async def evaluate_checkpoint(
        checkpoint_id: Annotated[str, "checkpoint id (ckpt_…)"],
        command: Annotated[list[str], "eval argv, e.g. ['python','eval.py']"],
        suite: Annotated[str, "evaluation suite name"] = "",
        dataset: Annotated[str, "dataset name"] = "",
    ) -> TaskHandle:
        """Queue an EVALUATE job for a checkpoint. The job inherits the training
        job's working_dir/resources; the checkpoint path is passed as
        GPUCTL_EVAL_CHECKPOINT env. Returns a task handle — poll get_job. The
        evaluation result lands on the checkpoint (see compare_checkpoints /
        get_best_checkpoint). Requires a write-scope token."""
        require_write()
        body = {"command": command, "suite": suite, "dataset": dataset}
        ev = await client.evaluate_checkpoint(checkpoint_id, body)
        job_id = ev.get("job_id")
        next_actions = [NextAction(tool="get_job", args={"job_id": job_id},
                                   reason="poll the eval job")]
        if job_id:
            next_actions.append(NextAction(
                tool="compare_checkpoints", args={"ids": [checkpoint_id]},
                reason="see this checkpoint's evaluations once the job finishes"))
        return TaskHandle(taskId=job_id or checkpoint_id, job_id=job_id,
                          state="working", status="QUEUED",
                          pollIntervalMs=_GPU_POLL_MS,
                          ttlMs=_TASK_TTL_MS, next_actions=next_actions)

    @mcp.tool
    async def cancel_job(
        job_id: Annotated[str, "job id to cancel"],
        confirm: Annotated[bool, "must be True — cancellation is a dangerous op"] = False,
    ) -> TaskHandle:
        """Cancel a running/queued job. Set confirm=True to proceed (application-
        layer analog of the MCP input_required confirmation flow — design §11.2).
        Returns a task handle; poll get_job until status is CANCELLED. Write scope."""
        require_write()
        if not confirm:
            raise WriteScopeError(
                "cancel_job requires confirm=True (dangerous op — re-issue with "
                "confirm=True after the user has agreed to cancel the run).")
        resp = await client.cancel_job(job_id)  # {"job_id":.., "result": <str>}
        result = resp.get("result")  # CANCELLED | cancel-requested | SUCCEEDED | FAILED
        state = "cancelled" if result == "CANCELLED" else "working"
        return TaskHandle(taskId=job_id, job_id=job_id, state=state,
                          status=result, pollIntervalMs=_GPU_POLL_MS,
                          ttlMs=_TASK_TTL_MS,
                          next_actions=[NextAction(
                              tool="get_job", args={"job_id": job_id},
                              reason="confirm the job reached CANCELLED")])

    @mcp.tool
    async def retry_job(job_id: Annotated[str, "job id to retry (must be terminal)"]) -> TaskHandle:
        """Re-queue a terminal job (FAILED/CANCELLED/SUCCEEDED/LOST) as QUEUED.
        The job id is reused (same id, new attempt). Returns a task handle; poll
        get_job. Requires a write-scope token."""
        require_write()
        job = await client.retry_job(job_id)
        return TaskHandle(taskId=job_id, job_id=job_id, state="working",
                          status=job.get("status"), pollIntervalMs=_GPU_POLL_MS,
                          ttlMs=_TASK_TTL_MS,
                          next_actions=[NextAction(
                              tool="get_job", args={"job_id": job_id},
                              reason="poll the requeued job's new attempt")])

    return mcp
