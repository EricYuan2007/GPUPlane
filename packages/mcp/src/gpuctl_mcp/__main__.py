"""gpuctl-mcp: the GPUPlane MCP adapter.

Two transports (design §11.2): streamable HTTP (stateless core, the recommended
remote transport) and stdio (local single-client, for Claude Code .mcp.json).
"""

from __future__ import annotations

import typer

from . import config
from .client import McpClientError, ServerClient
from .server import build_mcp

app = typer.Typer(add_completion=False, no_args_is_help=True)


def _build():
    cfg = config.load_config()
    client = ServerClient(cfg.server_url, cfg.token)
    return cfg, client


@app.command()
def serve(
    host: str = typer.Option(None, help="bind host (default 127.0.0.1)"),
    port: int = typer.Option(None, help="bind port (default 18602)"),
) -> None:
    """Streamable HTTP server (stateless core). Remote clients connect at
    http://<host>:<port>/mcp with the same Bearer token the adapter holds."""
    cfg, client = _build()
    host = host or cfg.host
    port = port or cfg.port
    _check_scope(client)
    mcp = build_mcp(client)
    typer.echo(f"gpuctl-mcp streamable-http on http://{host}:{port}{cfg.path} "
               f"-> {cfg.server_url}", err=True)
    mcp.run(transport="streamable-http", host=host, port=port,
            path=cfg.path, stateless=True)


@app.command()
def stdio() -> None:
    """stdio bridge for a single local client (Claude Code, Cursor, …)."""
    cfg, client = _build()
    _check_scope(client)
    mcp = build_mcp(client)
    typer.echo(f"gpuctl-mcp stdio -> {cfg.server_url}", err=True)
    mcp.run(transport="stdio")


def _check_scope(client: ServerClient) -> None:
    """At startup, call /auth/whoami so the operator gets a clear message if the
    token lacks write scope (write tools will refuse at call time anyway)."""
    import asyncio

    async def _who():
        try:
            who = await client.whoami()
        except McpClientError as e:
            typer.echo(f"gpuctl-mcp: cannot verify token scope ({e.message}); "
                       "write tools may fail.", err=True)
            return
        if not who.get("can_write"):
            typer.echo("gpuctl-mcp: token has read scope only — observe/semantic "
                       "tools available, control tools (submit/cancel/retry/evaluate) "
                       "will refuse.", err=True)
        else:
            typer.echo(f"gpuctl-mcp: token '{who.get('name')}' has write scope "
                       "(all tools available).", err=True)
    asyncio.run(_who())


if __name__ == "__main__":
    app()
