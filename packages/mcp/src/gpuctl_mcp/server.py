"""FastMCP server exposing GPUPlane's control plane to AI agents.

One @mcp.tool per REST capability. Tools are thin: they forward to a
ServerClient (httpx) and return the server's JSON verbatim. The server stays a
pure adapter (design §11.2).

`build_mcp(client)` wires a ServerClient (real or MockTransport-backed) so the
same tool definitions run in production and in tests.
"""

from __future__ import annotations

from typing import Annotated

from fastmcp import FastMCP

from .client import ServerClient


def build_mcp(client: ServerClient) -> FastMCP:
    mcp = FastMCP("gpuctl", version="0.1.0")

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
        return await client.get_node(node_id)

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
    ) -> dict:
        """Side-by-side comparison of runs; picks the best run by the primary
        metric's best value (direction-aware). Use after a batch of runs to pick a
        winner to keep."""
        return await client.compare_runs(ids, metric=metric)

    @mcp.tool
    async def compare_checkpoints(
        ids: Annotated[list[str], "checkpoint ids to compare"],
        metric: Annotated[str | None, "metric to rank by (default: primary)"] = None,
    ) -> dict:
        """Compare checkpoints by their evaluations' primary metric; picks the best
        checkpoint (direction-aware). Use to choose which checkpoint to deploy."""
        return await client.compare_checkpoints(ids, metric=metric)

    @mcp.tool
    async def get_best_checkpoint(
        run_id: Annotated[str | None, "best within one run"] = None,
        experiment_id: Annotated[str | None, "best across an experiment's runs"] = None,
        metric: Annotated[str | None, "metric to rank by (default: primary)"] = None,
    ) -> dict:
        """The single best checkpoint by the primary metric (prefers evaluation
        results, falls back to training-run best values). The recommended pick to
        deploy or evaluate further. Pass run_id OR experiment_id."""
        return await client.get_best_checkpoint(run_id=run_id, experiment_id=experiment_id,
                                               metric=metric)

    @mcp.tool
    async def explain_failure(run_id: Annotated[str, "run id"]) -> dict:
        """Rules-based failure diagnosis: exit code, failure reason, classified
        events (OOM/NaN/disconnect) and log-line patterns -> a structured
        likely_cause + suggested_fixes + next_actions. Use when a run FAILED."""
        return await client.explain_failure(run_id)

    # write tools land in Batch 3
    return mcp
