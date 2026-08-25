"""Thin httpx REST client the MCP tools call into.

One method per REST endpoint a tool needs — no business logic here, just
forward the call and parse JSON. The MCP process stays a pure adapter (design
§11.2). An injectable httpx transport makes the tools unit-testable without a
running server."""

from __future__ import annotations

from typing import Any

import httpx


def _duration_seconds(value: str) -> int:
    """Parse the compact MCP duration contract into REST's integer seconds."""
    import re

    m = re.fullmatch(r"([1-9][0-9]*)([smhd])", value.strip().lower())
    if not m:
        raise ValueError("window must look like 30s, 15m, 6h, or 7d")
    factors = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    return int(m.group(1)) * factors[m.group(2)]

# server returns the api base under /api/v1
API = "/api/v1"


class McpClientError(Exception):
    """A non-2xx from the server. Carries the server's error message when it
    gave one (the {error:{code,message,details}} envelope)."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"[{status}] {message}")
        self.status = status
        self.message = message


class ServerClient:
    def __init__(self, server_url: str, token: str, *,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._server_url = server_url
        self._token = token
        self._transport = transport

    async def aclose(self) -> None:
        """Compatibility no-op: request clients are scoped to one call.

        FastMCP performs its startup scope probe with ``asyncio.run`` and then
        serves requests on Uvicorn's event loop.  Keeping one AsyncClient across
        those loops can retain loop-bound connections and fail later with
        ``Event loop is closed``.  Per-request clients keep the adapter safely
        stateless across transports and concurrent request loops.
        """

    # -- low-level ----------------------------------------------------------

    async def _get(self, path: str, **params: Any) -> Any:
        return await self._req("GET", path, params=_clean(params))

    async def _post(self, path: str, body: dict | None = None) -> Any:
        return await self._req("POST", path, json=body)

    async def _put(self, path: str, body: dict | None = None) -> Any:
        return await self._req("PUT", path, json=body)

    async def _req(self, method: str, path: str, **kwargs: Any) -> Any:
        async with httpx.AsyncClient(
            base_url=self._server_url,
            transport=self._transport,
            timeout=30.0,
            headers={"Authorization": f"Bearer {self._token}"},
        ) as client:
            r = await client.request(method, f"{API}{path}", **kwargs)
        if r.status_code >= 400:
            try:
                err = r.json().get("error", {})
                msg = err.get("message") or err.get("code") or r.text
            except Exception:  # noqa: BLE001 — body may be non-json
                msg = r.text or f"{r.status_code}"
            raise McpClientError(r.status_code, msg)
        # 204 / empty bodies
        if not r.content:
            return None
        return r.json()

    # -- auth/scope ---------------------------------------------------------

    async def whoami(self) -> dict:
        """Token name + scope + can_write (startup check)."""
        return await self._get("/auth/whoami")

    # -- observe (read) -----------------------------------------------------

    async def list_nodes(self) -> list[dict]:
        return await self._get("/nodes")

    async def get_node(self, node_id: str) -> dict:
        return await self._get(f"/nodes/{node_id}")

    async def get_node_status(self, node_id: str) -> dict:
        import time

        node = await self.get_node(node_id)
        snapshot = await self._get(f"/nodes/{node_id}/snapshot")
        heartbeat = node.get("last_heartbeat_at")
        return {
            **node,
            "metrics_snapshot": snapshot.get("metrics", {}),
            "heartbeat_age_ms": max(0, int(time.time() * 1000) - heartbeat) if heartbeat else None,
        }

    async def list_jobs(self, status: str | None = None, limit: int = 200) -> list[dict]:
        return await self._get("/jobs", status=status, limit=limit)

    async def get_job(self, job_id: str) -> dict:
        return await self._get(f"/jobs/{job_id}")

    async def get_run(self, run_id: str) -> dict:
        return await self._get(f"/runs/{run_id}")

    async def get_run_summary(self, run_id: str) -> dict:
        return await self._get(f"/runs/{run_id}/summary")

    async def query_metrics(self, run_id: str, names: list[str] | None = None,
                           window: str | None = None, limit: int = 5000) -> dict:
        # REST declares `names: str` and splits on comma; joining here keeps a
        # list from being serialized as repeated ?names=a&names=b (which FastAPI
        # binds to a single value, silently dropping all but one).
        names_param = ",".join(names) if names else None
        window_s = _duration_seconds(window) if window else None
        return await self._get(f"/runs/{run_id}/metrics", names=names_param,
                               window_s=window_s, limit=limit)

    async def tail_logs(self, job_id: str, stream: str = "combined",
                       tail: int = 200) -> dict:
        return await self._get(f"/jobs/{job_id}/logs", stream=stream, tail=tail)

    async def list_events(self, run_id: str | None = None,
                          job_id: str | None = None, severity: str | None = None,
                          type_: str | None = None, limit: int = 100) -> list[dict]:
        return await self._get("/events", run_id=run_id, job_id=job_id,
                               severity=severity, type=type_, limit=limit)

    async def list_checkpoints(self, run_id: str) -> list[dict]:
        return await self._get(f"/runs/{run_id}/checkpoints")

    async def list_metric_definitions(
        self, project_id: str | None = None, experiment_id: str | None = None
    ) -> list[dict]:
        """Registered metrics with the effective primary for an optional scope."""
        return await self._get(
            "/metric-definitions", project_id=project_id, experiment_id=experiment_id
        )

    async def set_primary_metric(
        self, metric: str | None, *, project_id: str | None = None,
        experiment_id: str | None = None,
    ) -> dict:
        return await self._put(
            "/primary-metric",
            {"metric": metric, "project_id": project_id, "experiment_id": experiment_id},
        )

    async def list_evaluations(self, run_id: str | None = None,
                               checkpoint_id: str | None = None) -> list[dict]:
        return await self._get("/evaluations", run_id=run_id, checkpoint_id=checkpoint_id)

    # -- control (write) — Batch 3 -----------------------------------------

    async def submit_job(self, body: dict) -> dict:
        return await self._post("/jobs", body)

    async def cancel_job(self, job_id: str) -> dict:
        return await self._post(f"/jobs/{job_id}/cancel")

    async def retry_job(self, job_id: str) -> dict:
        return await self._post(f"/jobs/{job_id}/retry")

    async def evaluate_checkpoint(self, ckpt_id: str, body: dict) -> dict:
        return await self._post(f"/checkpoints/{ckpt_id}/evaluations", body)

    # -- semantic (read) ----------------------------------------------------

    async def diagnose_run(self, run_id: str) -> dict:
        return await self._get(f"/runs/{run_id}/diagnosis")

    async def compare_runs(self, ids: list[str], metric: str | None = None, *,
                           suite: str | None = None, dataset: str | None = None,
                           dataset_version: str | None = None) -> dict:
        return await self._get("/runs/compare", ids=",".join(ids), metric=metric,
                               suite=suite, dataset=dataset, dataset_version=dataset_version)

    async def compare_checkpoints(self, ids: list[str], metric: str | None = None, *,
                                  suite: str | None = None, dataset: str | None = None,
                                  dataset_version: str | None = None) -> dict:
        return await self._get("/checkpoints/compare", ids=",".join(ids), metric=metric,
                               suite=suite, dataset=dataset, dataset_version=dataset_version)

    async def get_best_checkpoint(self, run_id: str | None = None,
                                  experiment_id: str | None = None,
                                  metric: str | None = None, *,
                                  suite: str | None = None, dataset: str | None = None,
                                  dataset_version: str | None = None) -> dict:
        return await self._get("/checkpoints:recommend",
                               run_id=run_id, experiment_id=experiment_id, metric=metric,
                               suite=suite, dataset=dataset, dataset_version=dataset_version)

    async def explain_failure(self, run_id: str) -> dict:
        return await self._get(f"/runs/{run_id}/failure")


def _clean(params: dict) -> dict:
    """Drop None values so httpx doesn't send empty query params."""
    return {k: v for k, v in params.items() if v is not None}
