"""gpuctl-mcp tool tests: a MockTransport stands in for the server, so the
tests exercise the real tool wiring (fastmcp tool → ServerClient → httpx)
without a running gpuctl-server."""

from __future__ import annotations

import asyncio
import json

import httpx

from gpuctl_mcp.client import ServerClient
from gpuctl_mcp.server import BearerTokenVerifier, build_mcp


def _client(handler) -> ServerClient:
    transport = httpx.MockTransport(handler)
    return ServerClient("http://test", "t-write", transport=transport)


def _call(mcp, tool_name: str, **args):
    """Invoke a registered tool by name with kwargs; return its dict result."""
    return asyncio.run(_call_async(mcp, tool_name, **args))


async def _call_async(mcp, tool_name: str, **args):
    # call_tool raises ToolError when the tool fn raises (e.g. server 4xx);
    # otherwise structured_content IS the returned dict for dict-returning tools.
    r = await mcp.call_tool(tool_name, dict(args))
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
    # all 21 v0.3 tools present (11 observe + 5 semantic + 5 control)
    assert names == {
        "list_nodes", "get_node_status", "list_jobs", "get_job", "get_run_summary",
        "query_metrics", "tail_logs", "list_events", "list_checkpoints",
        "list_evaluations", "list_metric_definitions",
        "diagnose_run", "compare_runs", "compare_checkpoints", "get_best_checkpoint",
        "explain_failure",
        "submit_job", "cancel_job", "retry_job", "evaluate_checkpoint",
        "set_primary_metric",
    }


def test_http_bearer_verifier_accepts_only_configured_token():
    """The streamable-HTTP adapter must not expose its upstream write token.

    Without transport auth, any process that could reach the MCP port could
    call control tools under the adapter's authority.
    """
    mcp = build_mcp(_client(lambda r: httpx.Response(200, json={})),
                    auth_token="mcp-secret")
    assert isinstance(mcp.auth, BearerTokenVerifier)

    good = asyncio.run(mcp.auth.verify_token("mcp-secret"))
    bad = asyncio.run(mcp.auth.verify_token("wrong"))
    assert good is not None and good.client_id == "gpuctl-mcp"
    assert bad is None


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


def test_query_metrics_translates_duration_to_window_seconds():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"series": {}})

    out = _call(
        build_mcp(_client(handler)), "query_metrics",
        run_id="run_1", names=["train/loss"], window="6h", limit=10,
    )
    assert out == {"series": {}}
    assert "window_s=21600" in seen["url"]
    assert "window=6h" not in seen["url"]


def test_list_jobs_status_filter():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json=[{"id": "job_1", "status": "RUNNING"}])

    mcp = build_mcp(_client(handler))
    out = _call(mcp, "list_jobs", status="RUNNING", limit=10)
    assert out == {"jobs": [{"id": "job_1", "status": "RUNNING"}]}
    assert "status=RUNNING" in seen["url"] and "limit=10" in seen["url"]


def test_get_node_status_includes_snapshot_and_heartbeat_age():
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/snapshot"):
            return httpx.Response(200, json={"metrics": {"gpu0.utilization": {"value": 50}}})
        return httpx.Response(200, json={"id": "nd_1", "last_heartbeat_at": 1})

    out = _call(build_mcp(_client(handler)), "get_node_status", node_id="nd_1")
    assert out["metrics_snapshot"]["gpu0.utilization"]["value"] == 50
    assert out["heartbeat_age_ms"] > 0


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


# ----------------------------------------------------------------- control tools


def test_submit_job_returns_task_handle_and_posts_body():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={"id": "job_9", "status": "QUEUED"})
        return httpx.Response(404)

    mcp = build_mcp(_client(handler), can_write=True)
    out = _call(mcp, "submit_job", command=["python", "train.py"],
                working_dir="/tmp/proj", name="r1", gpus=1)
    assert out["taskId"] == "job_9" and out["state"] == "working"
    assert out["pollIntervalMs"] == 15_000
    assert any(a["tool"] == "get_job" for a in out["next_actions"])
    body = seen["body"]
    assert body["command"] == ["python", "train.py"]
    assert body["working_dir"] == "/tmp/proj"
    assert body["resources"] == {"gpu": 1, "cpu_only": False}
    assert body["type"] == "TRAIN"


def test_submit_job_refuses_without_write_scope():
    mcp = build_mcp(_client(lambda r: httpx.Response(200, json={})), can_write=False)
    try:
        _call(mcp, "submit_job", command=["true"])
    except Exception as e:  # noqa: BLE001
        assert "write-scope" in str(e).lower() or "read scope" in str(e).lower()
        return
    raise AssertionError("submit_job should refuse without write scope")


def test_cancel_job_requires_confirm_and_reads_result_field():
    # REST cancel returns {"job_id", "result": "CANCELLED"|"cancel-requested"|...}
    # (NOT a "status" key) — regression: server.py must read .result, not .status.
    def handler(payload):
        return lambda r: httpx.Response(200, json=payload)

    mcp = build_mcp(_client(handler({"job_id": "job_1", "result": "CANCELLED"})),
                    can_write=True)
    # confirm=False -> refuses
    try:
        _call(mcp, "cancel_job", job_id="job_1")
    except Exception as e:  # noqa: BLE001
        assert "confirm=true" in str(e).lower()
    else:
        raise AssertionError("cancel_job should require confirm=True")
    # confirm=True on a cancelled job -> state=cancelled, status=CANCELLED
    out = _call(mcp, "cancel_job", job_id="job_1", confirm=True)
    assert out["taskId"] == "job_1" and out["state"] == "cancelled"
    assert out["status"] == "CANCELLED"

    # cancel-requested (running job) -> still working, agent polls get_job
    mcp2 = build_mcp(_client(handler({"job_id": "job_2", "result": "cancel-requested"})),
                     can_write=True)
    out2 = _call(mcp2, "cancel_job", job_id="job_2", confirm=True)
    assert out2["state"] == "working" and out2["status"] == "cancel-requested"


def test_query_metrics_joins_names_as_csv():
    # regression: passing a list of names must serialize as ?names=a,b (one CSV
    # param) — NOT repeated ?names=a&names=b, which FastAPI binds to a single
    # value and silently drops the rest.
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"run_id": "r", "series": {}})

    mcp = build_mcp(_client(handler))
    _call(mcp, "query_metrics", run_id="r", names=["train_loss", "val_loss"])
    # exactly one names param, comma-separated (URL %-encodes the comma)
    assert "names=train_loss" in seen["url"]
    assert "val_loss" in seen["url"]
    assert seen["url"].count("names=") == 1


def test_evaluate_checkpoint_handle_links_job():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"id": "eval_1", "job_id": "job_7",
                                         "checkpoint_id": "ckpt_1"})

    out = _call(build_mcp(_client(handler), can_write=True),
                "evaluate_checkpoint", checkpoint_id="ckpt_1",
                command=["python", "eval.py"], suite="heldout")
    assert out["job_id"] == "job_7"
    assert out["next_actions"][0]["tool"] == "get_job"
    assert "/api/v1/checkpoints/ckpt_1/evaluations" in seen["url"]
    assert seen["body"] == {"command": ["python", "eval.py"], "suite": "heldout", "dataset": ""}


def test_retry_job_forwards_and_returns_handle():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"id": "job_3", "status": "QUEUED"})

    out = _call(build_mcp(_client(handler), can_write=True),
                "retry_job", job_id="job_3")
    assert out["taskId"] == "job_3" and out["state"] == "working"
    assert seen["url"].endswith("/api/v1/jobs/job_3/retry")


def test_get_job_surfaces_run_id():
    # get_job must pass through run_id so an agent holding a job id (from
    # submit_job's TaskHandle) can reach the run without a separate list lookup.
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"id": "job_1", "status": "SUCCEEDED",
                                        "run_id": "run_42"})
    out = _call(build_mcp(_client(handler)), "get_job", job_id="job_1")
    assert out["run_id"] == "run_42"


def test_list_metric_definitions_forwards():
    # round-5 L3: an agent must be able to list metric definitions (name,
    # direction, is_primary) over MCP — without it, there was no way to
    # confirm the primary metric the semantic layer ranks by except via REST.
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json=[{"name": "eval/loss", "direction": "minimize",
                                          "is_primary": True}])

    out = _call(
        build_mcp(_client(handler)), "list_metric_definitions", project_id="prj_1"
    )
    assert seen["url"].endswith("/metric-definitions?project_id=prj_1")
    assert out == {"definitions": [{"name": "eval/loss", "direction": "minimize",
                                    "is_primary": True}]}


def test_set_primary_metric_forwards_scoped_selection():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "metric": "eval/acc", "scope": "experiment", "scope_id": "exp_1",
            "inherited": False,
        })

    out = _call(
        build_mcp(_client(handler)), "set_primary_metric",
        metric="eval/acc", experiment_id="exp_1",
    )
    assert seen == {
        "method": "PUT",
        "body": {"metric": "eval/acc", "project_id": None, "experiment_id": "exp_1"},
    }
    assert out["scope"] == "experiment" and out["metric"] == "eval/acc"


def test_server_client_supports_repeated_event_loops_and_concurrency(monkeypatch):
    """Regression for the live adapter's intermittent ``Event loop is closed``.

    The CLI probes whoami with asyncio.run before FastMCP starts its own loop.
    A ServerClient must therefore be safe both across sequential event loops
    and under concurrent tool calls on the serving loop.
    """
    instances = []

    class LoopBoundClient:
        """Model the loop affinity of a pooled async network connection."""

        def __init__(self, **kwargs):
            self.base_url = str(kwargs["base_url"])
            self.loop = None
            instances.append(self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def request(self, method: str, path: str, **kwargs):
            loop = asyncio.get_running_loop()
            if self.loop is not None and self.loop is not loop:
                raise RuntimeError("Event loop is closed")
            self.loop = loop
            await asyncio.sleep(0)
            request = httpx.Request(method, f"{self.base_url}{path}")
            return httpx.Response(200, json={"id": path}, request=request)

    monkeypatch.setattr("gpuctl_mcp.client.httpx.AsyncClient", LoopBoundClient)
    client = ServerClient("http://test", "t-write")
    first = asyncio.run(client.get_job("first"))
    second = asyncio.run(client.get_job("second"))

    async def concurrent_calls() -> list[dict]:
        return await asyncio.gather(*(client.get_job(f"job-{i}") for i in range(16)))

    results = asyncio.run(concurrent_calls())
    assert first["id"].endswith("/first")
    assert second["id"].endswith("/second")
    assert len(results) == 16
    # One short-lived client per call: no object crosses event-loop boundaries.
    assert len(instances) == 18
