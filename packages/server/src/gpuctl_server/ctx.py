"""Shared application context (app.state.ctx)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from gpuctl_common.models import ServerConfig
from gpuctl_server.db import Database
from gpuctl_server.pubsub import PubSub


@dataclass
class AgentConn:
    node_id: str
    ws: Any                         # fastapi.WebSocket (Any to keep the import cheap)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class AgentRegistry:
    """node_id -> live websocket connection."""

    def __init__(self) -> None:
        self._conns: dict[str, AgentConn] = {}

    def register(self, conn: AgentConn) -> AgentConn | None:
        """Register conn for its node; returns the replaced connection, if any.
        Callers should close the returned (stale) connection — a node must have
        exactly one live agent socket, or zombie agents keep heartbeating and
        the node never goes OFFLINE."""
        old = self._conns.get(conn.node_id)
        self._conns[conn.node_id] = conn
        return old if old is not conn else None

    def unregister(self, node_id: str, conn: AgentConn) -> None:
        if self._conns.get(node_id) is conn:
            self._conns.pop(node_id, None)

    def get(self, node_id: str) -> AgentConn | None:
        return self._conns.get(node_id)

    def online_node_ids(self) -> set[str]:
        return set(self._conns)


@dataclass
class AppCtx:
    config: ServerConfig
    db: Database
    bus: PubSub
    agents: AgentRegistry = field(default_factory=AgentRegistry)
    dispatch_sent_at: dict[str, float] = field(default_factory=dict)  # job_id -> monotonic ts
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)
