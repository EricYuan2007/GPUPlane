"""gpuctl-mcp tool tests: a MockTransport stands in for the server, so the
tests exercise the real tool wiring (fastmcp tool → ServerClient → httpx)
without a running gpuctl-server."""

from __future__ import annotations

import asyncio
import json

import httpx

from gpuctl_mcp.client import ServerClient
from gpuctl_mcp.server import build_mcp


def _client(handler) -> ServerClient:
    transport = httpx.MockTransport(handler)
    return ServerClient("http://test", "t-write", transport=transport)


def _call(mcp, name: str, **args):
    """Invoke a registered tool by name with kwargs; return its dict result."""
    return asyncio.run(_call_async(mcp, name, **args))


async def _call_async(mcp, name: str, **args):
    # call_tool raises ToolError when the tool fn raises (e.g. server 4xx);
    # otherwise structured_content IS the returned dict for dict-returning tools.
    r = await mcp.call_tool(name, dict(args))
    if getattr(r, "structured_content", None) is not None:
        return r.structured_content
    for c in getattr(r, "content", []):
        if getattr(c, "type", "") == "text":
            return c.text
    return r


def _tool_names(mcp):
    return {t.name for t in asyncio.run(mcp.list_tools())}


def test_get_tools_registered():
    mcp = build_mcp(_client(lambda r: httpx.Response(200, json={})))
    names = _tool_names(mcp)
    # all 15 v0.3 tools present
    assert names == {
        "list_nodes", "get_node_status", "list_jobs", "get_job", "get_run_summary",
        "query_metrics", "tail_logs", "list_events", "list_checkpoints", "list_evaluations",
        "diagnose_run", "compare_runs", "compare_checkpoints", "get_best_checkpoint",
        "explain_failure",
    }


def test_get_run_summary_forwards_bearer_and_path():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"status": "RUNNING", "progress": {"step": 5}})

    mcp = build_mcp(_client(handler))
    out = _call(mcp, "get_run_summary", run_id="run_123")
    assert out == {"status": "RUNNING", "progress": {"step": 5}}
    assert seen["url"].endswith("/api/v1/runs/run_123/summary")
    assert seen["auth"] == "Bearer t-write"


def test_list_jobs_status_filter():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json=[{"id": "job_1", "status": "RUNNING"}])

    mcp = build_mcp(_client(handler))
    out = _call(mcp, "list_jobs", status="RUNNING", limit=10)
    assert out == {"jobs": [{"id": "job_1", "status": "RUNNING"}]}
    assert "status=RUNNING" in seen["url"] and "limit=10" in seen["url"]


def test_diagnose_run_returns_semantic_json():
    body = {"run_id": "r", "primary_metric": "acc", "convergence": {"best": 0.9},
            "next_actions": [{"tool": "get_best_checkpoint", "args": {}}]}

    def handler(request: httpx.Request) -> httpx.Response:
        assert "/api/v1/runs/r/diagnosis" in str(request.url)
        return httpx.Response(200, json=body)

    mcp = build_mcp(_client(handler))
    out = _call(mcp, "diagnose_run", run_id="r")
    assert out["primary_metric"] == "acc" and out["convergence"]["best"] == 0.9


def test_compare_runs_joins_ids():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"metric": "acc", "best_run_id": "r2"})

    out = _call(build_mcp(_client(handler)), "compare_runs", ids=["r1", "r2"])
    assert out["best_run_id"] == "r2"
    assert "ids=r1" in seen["url"] and "r2" in seen["url"]  # comma is %-encoded


def test_get_best_checkpoint_passes_run_id_or_experiment():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"checkpoint_id": "c1", "value": 0.9})

    _call(build_mcp(_client(handler)), "get_best_checkpoint", experiment_id="exp_1")
    assert "experiment_id=exp_1" in seen["url"]


def test_tool_surfaces_server_error_message():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": {"code": "not_found",
                                                   "message": "run X not found"}})

    mcp = build_mcp(_client(handler))
    # fastmcp may raise or return a ToolResult with is_error=True; accept either
    try:
        out = _call(mcp, "get_run_summary", run_id="X")
    except Exception as e:  # noqa: BLE001
        assert "not found" in str(e).lower()
        return
    assert "not found" in json.dumps(out).lower()


def test_whoami_and_list_events_query_params():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        if "/auth/whoami" in str(request.url):
            return httpx.Response(200, json={"name": "admin", "scope": "write", "can_write": True})
        return httpx.Response(200, json=[{"id": "e1", "type": "OOM", "severity": "critical"}])

    client = _client(handler)
    who = asyncio.run(client.whoami())
    assert who["can_write"] is True
    mcp = build_mcp(client)
    out = _call(mcp, "list_events", severity="critical", limit=5)
    assert out["events"][0]["type"] == "OOM"
    assert "severity=critical" in seen["url"]
