"""Token auth: single-user multi-token with scopes (design §13).

scope order: read < write ; 'agent' gates the agent WS ; 'sdk' gates metrics ingest.
"""

from __future__ import annotations

from fastapi import Depends, Request

from gpuctl_common.errors import ForbiddenError, UnauthorizedError
from gpuctl_server.ctx import AppCtx

_RANK = {"read": 1, "sdk": 1, "agent": 1, "write": 2}


def get_ctx(request: Request) -> AppCtx:
    return request.app.state.ctx


def _extract_token(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.query_params.get("token")


def scope_of(ctx: AppCtx, token: str | None) -> str | None:
    if token is None:
        return None
    for t in ctx.config.tokens:
        if t.token == token:
            return t.scope
    return None


def require(min_scope: str):
    async def dep(request: Request, ctx: AppCtx = Depends(get_ctx)) -> str:
        scope = scope_of(ctx, _extract_token(request))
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
