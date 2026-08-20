"""Health & overview."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from gpuctl_server import __version__, store
from gpuctl_server.auth import _extract_token, get_ctx, require, scope_of
from gpuctl_server.ctx import AppCtx

router = APIRouter(tags=["misc"])


@router.get("/health")
async def health() -> dict:
    return {"status": "ok", "service": "gpuctl-server", "version": __version__}


@router.get("/auth/whoami", dependencies=[Depends(require("read"))])
async def whoami(request: Request, ctx: AppCtx = Depends(get_ctx)) -> dict:
    """Which token am I using, and what scope does it carry? The MCP adapter
    calls this at startup to decide whether write tools are available (design §13:
    single-user multi-token; write scope gates submit/cancel/retry/evaluate)."""
    token = _extract_token(request)
    scope = scope_of(ctx, token)
    name = next((t.name for t in ctx.config.tokens if t.token == token), None)
    return {"name": name, "scope": scope, "can_write": scope == "write"}


@router.get("/status", dependencies=[Depends(require("read"))])
async def status(ctx: AppCtx = Depends(get_ctx)) -> dict:
    db = ctx.db
    nodes = await store.list_nodes(db)
    job_rows = await db.fetchall("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status")
    running = await db.fetchall(
        "SELECT id, name, node_id, started_at FROM jobs WHERE status='RUNNING' LIMIT 10"
    )
    return {
        "nodes": {"total": len(nodes), "online": sum(1 for n in nodes if n.status.value == "ONLINE")},
        "jobs": {r["status"]: r["n"] for r in job_rows},
        "running": running,
        "agents_connected": len(ctx.agents.online_node_ids()),
    }


@router.post("/admin/backup", dependencies=[Depends(require("write"))])
async def backup(ctx: AppCtx = Depends(get_ctx)) -> dict:
    """Online SQLite backup into <data_dir>/backups/ (design §13 ops)."""
    from datetime import datetime
    from pathlib import Path

    # %f (microseconds) via datetime: time.strftime has no %f, so two backups
    # in the same second would share a name and silently overwrite (bug 8b)
    dest = (
        Path(ctx.config.data_dir).expanduser()  # noqa: ASYNC240  (path join only)
        / "backups"
        / f"gpuctl-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.db"
    )
    await ctx.db.backup(dest)
    return {"backup": str(dest), "size_bytes": dest.stat().st_size}
