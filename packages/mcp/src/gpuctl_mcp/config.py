"""Environment-driven config for the gpuctl-mcp adapter.

The MCP process is stateless: it knows only where the server is and which token
to forward. Everything else is fetched per-request from the server (design
§11.2: "状态全落 SQLite")."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class McpConfig:
    server_url: str        # e.g. http://127.0.0.1:8600
    token: str             # the gpuctl-server bearer token
    host: str = "127.0.0.1"
    port: int = 18602
    path: str = "/mcp"

    @property
    def can_write_hint(self) -> bool:
        """Best-effort; the authoritative check is the whoami call at startup."""
        return bool(self.token)


def load_config() -> McpConfig:
    token = os.environ.get("GPUCTL_MCP_TOKEN", "")
    if not token:
        raise RuntimeError(
            "GPUCTL_MCP_TOKEN is not set — point it at a gpuctl-server token "
            "(write scope for control tools, read scope for observe/semantic only).")
    return McpConfig(
        server_url=os.environ.get("GPUCTL_SERVER_URL", "http://127.0.0.1:8600").rstrip("/"),
        token=token,
        host=os.environ.get("GPUCTL_MCP_HOST", "127.0.0.1"),
        port=int(os.environ.get("GPUCTL_MCP_PORT", "18602")),
        path=os.environ.get("GPUCTL_MCP_PATH", "/mcp"),
    )
