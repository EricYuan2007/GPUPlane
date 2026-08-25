# gpuctl-mcp

MCP adapter that exposes the GPUPlane control plane to AI agents (Claude Code,
Codex, Cursor, …). It is a **thin adapter**: every tool calls the gpuctl-server
REST API over HTTP — the MCP process holds no state of its own (design §11.2,
§15: independent package so a fastmcp/mcp version break can't take down the
server).

## Tools (v0.3, design §11.2)

| category | tools |
|----------|-------|
| observe (read) | `list_nodes` `get_node_status` `list_jobs` `get_job` `get_run_summary` `query_metrics` `tail_logs` `list_events` `list_checkpoints` `list_evaluations` `list_metric_definitions` |
| control (write) | `submit_job` `cancel_job` `retry_job` `evaluate_checkpoint` `set_primary_metric` |
| semantic (read) | `diagnose_run` `compare_runs` `compare_checkpoints` `get_best_checkpoint` `explain_failure` |

The streamable-HTTP endpoint requires the same Bearer token that the adapter
forwards to the server. Read tools accept a read-scope token; write tools require
a write-scope token (checked at startup via `GET /auth/whoami`).

Long-running ops (`submit_job`, `evaluate_checkpoint`, `cancel_job`) return an
**application-layer task handle** `{taskId, job_id, state, ttlMs,
pollIntervalMs, next_actions}` — fastmcp 3.4 has no native Tasks extension, so
the handle is protocol-level JSON the agent polls with `get_job` /
`get_run_summary` (design §11.2: app-layer alignment first; SDK v2 / fastmcp 4
GA later).

## Run

```bash
# streamable HTTP (stateless core) — the recommended remote transport
GPUCTL_SERVER_URL=http://127.0.0.1:8600 GPUCTL_MCP_TOKEN=<write-token> \
  gpuctl-mcp serve --port 18602

# stdio bridge for local single-client use (Claude Code .mcp.json)
GPUCTL_SERVER_URL=http://127.0.0.1:8600 GPUCTL_MCP_TOKEN=<token> \
  gpuctl-mcp stdio
```
