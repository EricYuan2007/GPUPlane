"""Node endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from gpuctl_common.errors import NotFoundError
from gpuctl_common.models import NodeStatusView
from gpuctl_common.timeutil import now_ms
from gpuctl_server import store
from gpuctl_server.auth import get_ctx, require
from gpuctl_server.ctx import AppCtx

router = APIRouter(tags=["nodes"], dependencies=[Depends(require("read"))])


@router.get("/nodes", response_model=list[NodeStatusView])
async def list_nodes(ctx: AppCtx = Depends(get_ctx)) -> list[NodeStatusView]:
    return [await _view(ctx, n.id) for n in await store.list_nodes(ctx.db)]


@router.get("/nodes/{node_id}", response_model=NodeStatusView)
async def get_node(node_id: str, ctx: AppCtx = Depends(get_ctx)) -> NodeStatusView:
    node = await store.get_node(ctx.db, node_id)
    if node is None:
        raise NotFoundError(f"node {node_id} not found")
    return await _view(ctx, node.id)


@router.get("/nodes/{node_id}/metrics")
async def node_metrics(node_id: str, names: str | None = Query(None),
                       window_s: int = Query(3600, le=30 * 24 * 3600),
                       ctx: AppCtx = Depends(get_ctx)) -> dict:
    node = await store.get_node(ctx.db, node_id)
    if node is None:
        raise NotFoundError(f"node {node_id} not found")
    name_list = [n.strip() for n in names.split(",")] if names else None
    rows = await store.query_node_metrics(ctx.db, node.id, name_list, now_ms() - window_s * 1000)
    series: dict[str, list[list[float]]] = {}
    for r in rows:
        series.setdefault(r["name"], []).append([r["ts"], r["value"]])
    return {"node_id": node.id, "series": series}


@router.get("/nodes/{node_id}/snapshot")
async def node_snapshot(node_id: str, ctx: AppCtx = Depends(get_ctx)) -> dict:
    """Latest value per metric in the last 60s — for dashboard cards."""
    node = await store.get_node(ctx.db, node_id)
    if node is None:
        raise NotFoundError(f"node {node_id} not found")
    rows = await ctx.db.fetchall(
        """
        SELECT m.name, m.value, m.ts FROM node_metrics_raw m
        JOIN (SELECT name, MAX(ts) AS mx FROM node_metrics_raw
              WHERE node_id=? AND ts>? GROUP BY name) t
          ON m.name=t.name AND m.ts=t.mx
        WHERE m.node_id=?
        """, (node.id, now_ms() - 60_000, node.id))
    return {"node_id": node.id,
            "metrics": {r["name"]: {"value": r["value"], "ts": r["ts"]} for r in rows}}


async def _view(ctx: AppCtx, node_id: str) -> NodeStatusView:
    node = await store.get_node(ctx.db, node_id)
    assert node is not None
    slots = await store.list_slots(ctx.db, node.id)
    busy = any(s.owner_job_id for s in slots)
    return NodeStatusView(**node.model_dump(), slots=slots, busy=busy)
