"""Token auth: single-user multi-token with scopes (design §13).

scope order: read < write ; 'agent' gates the agent WS ; 'sdk' gates metrics ingest.
"""

from __future__ import annotations

import secrets

from fastapi import Depends, Request

from gpuctl_common.errors import ForbiddenError, UnauthorizedError
from gpuctl_server import store
from gpuctl_server.ctx import AppCtx

_RANK = {"read": 1, "sdk": 1, "agent": 1, "write": 2}


def get_ctx(request: Request) -> AppCtx:
    return request.app.state.ctx


def request_token(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.query_params.get("token")


def scope_of(ctx: AppCtx, token: str | None) -> str | None:
    if token is None:
        return None
    for t in ctx.config.tokens:
        if secrets.compare_digest(t.token, token):
            return t.scope
    return None


def require(min_scope: str):
    async def dep(request: Request, ctx: AppCtx = Depends(get_ctx)) -> str:
        scope = scope_of(ctx, request_token(request))
        if scope is None:
            raise UnauthorizedError("missing or invalid token")
        if scope == min_scope:
            return scope
        # write implies read; write also implies sdk/agent-gated endpoints
        if min_scope == "read" and _RANK.get(scope, 0) >= 1:
            return scope
        if min_scope in ("sdk", "agent") and scope == "write":
            return scope
        if min_scope == "write" and scope == "write":
            return scope
        raise ForbiddenError(f"scope {scope} insufficient, need {min_scope}")
    return dep


async def require_run_ingest(
    run_id: str, request: Request, ctx: AppCtx = Depends(get_ctx)
) -> str:
    """Authorize a write to one run.

    Admin write tokens remain break-glass credentials. SDK credentials, including
    configured ones, must have been explicitly bound when the run was created;
    scheduled jobs receive a fresh one-run credential at dispatch.
    """
    token = request_token(request)
    if token is None:
        raise UnauthorizedError("missing or invalid token")
    if scope_of(ctx, token) == "write":
        return "write"
    if await store.validate_run_ingest_token(ctx.db, run_id, token):
        return "sdk"
    raise ForbiddenError(f"token is not authorized for run {run_id}")
