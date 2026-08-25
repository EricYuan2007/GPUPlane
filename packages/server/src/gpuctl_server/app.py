"""FastAPI application factory."""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from gpuctl_common.errors import ErrorBody, ErrorEnvelope, GpuCtlError
from gpuctl_common.models import ServerConfig
from gpuctl_server import notify
from gpuctl_server.ctx import AppCtx
from gpuctl_server.db import Database
from gpuctl_server.gateway import agent_ws_endpoint
from gpuctl_server.pubsub import PubSub
from gpuctl_server.rollup import RollupWorker
from gpuctl_server.routes import checkpoints, events, jobs, misc, nodes, projects, runs, semantics
from gpuctl_server.scheduler import Scheduler

log = logging.getLogger("gpuctl.server")


def _web_dist() -> Path:
    if env := os.environ.get("GPUCTL_WEB_DIST"):
        return Path(env)
    # repo layout: <root>/packages/server/src/gpuctl_server/app.py -> <root>/web/dist
    return Path(__file__).resolve().parents[4] / "web" / "dist"


def create_app(cfg: ServerConfig) -> FastAPI:
    data_dir = Path(cfg.data_dir).expanduser()
    data_dir.mkdir(parents=True, exist_ok=True)
    db = Database(data_dir / "gpuctl.db")
    ctx = AppCtx(config=cfg, db=db, bus=PubSub())
    scheduler = Scheduler(ctx)
    rollup = RollupWorker(ctx)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await db.connect()
        notify.configure(cfg.webhooks)
        await scheduler.start()
        await rollup.start()
        log.info("gpuctl-server ready (db=%s)", db.path)
        yield
        await notify.drain()
        await scheduler.stop()
        await rollup.stop()
        await db.close()

    app = FastAPI(title="GPUPlane Control Server", version="0.3.0", lifespan=lifespan)
    app.state.ctx = ctx

    app.add_middleware(
        CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

    @app.exception_handler(GpuCtlError)
    async def gpuctl_error_handler(request, exc: GpuCtlError):
        return JSONResponse(status_code=exc.http_status,
                            content=exc.to_envelope().model_dump(mode="json"))

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request, exc: RequestValidationError):
        # 422s from pydantic use the same envelope as application errors
        return JSONResponse(status_code=422, content=ErrorEnvelope(error=ErrorBody(
            code="validation_error",
            message="request validation failed",
            details={"errors": exc.errors()[:10]})).model_dump(mode="json"))

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request, exc: StarletteHTTPException):
        codes = {404: "not_found", 405: "method_not_allowed", 401: "unauthorized",
                 403: "forbidden", 409: "conflict", 413: "payload_too_large"}
        return JSONResponse(status_code=exc.status_code, content=ErrorEnvelope(error=ErrorBody(
            code=codes.get(exc.status_code, "http_error"),
            message=str(exc.detail) if exc.detail else "http error")).model_dump(mode="json"))

    app.include_router(misc.router, prefix="/api/v1")
    # semantics must be included before runs/checkpoints so its literal routes
    # (/runs/compare, /checkpoints/compare) win over /runs/{id} / /checkpoints/{id}
    app.include_router(semantics.router, prefix="/api/v1")
    app.include_router(nodes.router, prefix="/api/v1")
    app.include_router(jobs.router, prefix="/api/v1")
    app.include_router(runs.router, prefix="/api/v1")
    app.include_router(projects.router, prefix="/api/v1")
    app.include_router(events.router, prefix="/api/v1")
    app.include_router(checkpoints.router, prefix="/api/v1")

    @app.websocket("/api/v1/agent/ws")
    async def agent_ws(websocket: WebSocket) -> None:
        auth = websocket.headers.get("authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        await agent_ws_endpoint(ctx, websocket, token)

    web_dist = _web_dist()
    if web_dist.exists():
        app.mount("/", StaticFiles(directory=str(web_dist), html=True), name="web")

    return app
