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


def _resolve_can_write(client: ServerClient) -> bool:
    """Ask the server what scope our token has (design §13). Defaults to True on
    verification failure so the write tools themselves surface the real error
    rather than the adapter silently disabling them."""
    import asyncio

    async def _who():
        try:
            who = await client.whoami()
        except McpClientError as e:
            typer.echo(f"gpuctl-mcp: cannot verify token scope ({e.message}); "
                       "control tools may fail at call time.", err=True)
            return True
        if not who.get("can_write"):
            typer.echo("gpuctl-mcp: token has read scope only — observe/semantic "
                       "tools available, control tools (submit/cancel/retry/evaluate) "
                       "are disabled.", err=True)
            return False
        typer.echo(f"gpuctl-mcp: token '{who.get('name')}' has write scope "
                   "(all tools available).", err=True)
        return True
    return asyncio.run(_who())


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
    can_write = _resolve_can_write(client)
    # The HTTP adapter is itself a write-capable boundary.  Require the same
    # bearer token it forwards upstream so a local process cannot inherit the
    # adapter's authority merely by reaching its port.
    mcp = build_mcp(client, can_write=can_write, auth_token=cfg.token)
    typer.echo(f"gpuctl-mcp streamable-http on http://{host}:{port}{cfg.path} "
               f"-> {cfg.server_url}", err=True)
    mcp.run(transport="streamable-http", host=host, port=port,
            path=cfg.path, stateless=True)


@app.command()
def stdio() -> None:
    """stdio bridge for a single local client (Claude Code, Cursor, …)."""
    cfg, client = _build()
    can_write = _resolve_can_write(client)
    mcp = build_mcp(client, can_write=can_write)
    typer.echo(f"gpuctl-mcp stdio -> {cfg.server_url}", err=True)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    app()
