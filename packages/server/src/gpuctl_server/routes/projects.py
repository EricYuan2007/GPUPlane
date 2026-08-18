"""Project / Experiment CRUD + run 归组（v0.2）."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from gpuctl_common.errors import ConflictError, NotFoundError
from gpuctl_common.models import (
    Experiment,
    ExperimentCreateRequest,
    ExperimentUpdateRequest,
    Project,
    ProjectCreateRequest,
    ProjectUpdateRequest,
    Run,
)
from gpuctl_server import store
from gpuctl_server.auth import get_ctx, require
from gpuctl_server.ctx import AppCtx

router = APIRouter(tags=["projects"])


# ------------------------------------------------------------------ projects


@router.get("/projects", response_model=list[Project], dependencies=[Depends(require("read"))])
async def list_projects(ctx: AppCtx = Depends(get_ctx)) -> list[Project]:
    return await store.list_projects(ctx.db)


@router.post("/projects", response_model=Project, dependencies=[Depends(require("write"))])
async def create_project(body: ProjectCreateRequest, ctx: AppCtx = Depends(get_ctx)) -> Project:
    return await store.create_project(ctx.db, body.name, body.description)


@router.get("/projects/{project_id}", response_model=Project, dependencies=[Depends(require("read"))])
async def get_project(project_id: str, ctx: AppCtx = Depends(get_ctx)) -> Project:
    p = await store.get_project(ctx.db, project_id)
    if p is None:
        raise NotFoundError(f"project {project_id} not found")
    return p


@router.patch("/projects/{project_id}", response_model=Project,
              dependencies=[Depends(require("write"))])
async def update_project(project_id: str, body: ProjectUpdateRequest,
                         ctx: AppCtx = Depends(get_ctx)) -> Project:
    p = await store.update_project(ctx.db, project_id, name=body.name, description=body.description)
    if p is None:
        raise NotFoundError(f"project {project_id} not found")
    return p


@router.delete("/projects/{project_id}", dependencies=[Depends(require("write"))])
async def delete_project(project_id: str, ctx: AppCtx = Depends(get_ctx)) -> dict:
    res = await store.delete_project(ctx.db, project_id)
    if res == "not-found":
        raise NotFoundError(f"project {project_id} not found")
    if res != "deleted":
        raise ConflictError(f"project is not empty ({res})")
    return {"deleted": project_id}


# ------------------------------------------------------------------ experiments


@router.get("/experiments", response_model=list[Experiment],
            dependencies=[Depends(require("read"))])
async def list_experiments(project_id: str | None = Query(None),
                           ctx: AppCtx = Depends(get_ctx)) -> list[Experiment]:
    return await store.list_experiments(ctx.db, project_id=project_id)


@router.post("/experiments", response_model=Experiment, dependencies=[Depends(require("write"))])
async def create_experiment(body: ExperimentCreateRequest,
                            ctx: AppCtx = Depends(get_ctx)) -> Experiment:
    if await store.get_project(ctx.db, body.project_id) is None:
        raise NotFoundError(f"project {body.project_id} not found")
    return await store.create_experiment(ctx.db, body.project_id, body.name, body.description)


@router.get("/experiments/{experiment_id}", response_model=Experiment,
            dependencies=[Depends(require("read"))])
async def get_experiment(experiment_id: str, ctx: AppCtx = Depends(get_ctx)) -> Experiment:
    e = await store.get_experiment(ctx.db, experiment_id)
    if e is None:
        raise NotFoundError(f"experiment {experiment_id} not found")
    return e


@router.patch("/experiments/{experiment_id}", response_model=Experiment,
              dependencies=[Depends(require("write"))])
async def update_experiment(experiment_id: str, body: ExperimentUpdateRequest,
                            ctx: AppCtx = Depends(get_ctx)) -> Experiment:
    e = await store.update_experiment(ctx.db, experiment_id,
                                      name=body.name, description=body.description)
    if e is None:
        raise NotFoundError(f"experiment {experiment_id} not found")
    return e


@router.delete("/experiments/{experiment_id}", dependencies=[Depends(require("write"))])
async def delete_experiment(experiment_id: str, ctx: AppCtx = Depends(get_ctx)) -> dict:
    res = await store.delete_experiment(ctx.db, experiment_id)
    if res == "not-found":
        raise NotFoundError(f"experiment {experiment_id} not found")
    if res != "deleted":
        raise ConflictError(f"experiment is not empty ({res})")
    return {"deleted": experiment_id}


@router.get("/experiments/{experiment_id}/runs", response_model=list[Run],
            dependencies=[Depends(require("read"))])
async def experiment_runs(experiment_id: str, limit: int = Query(200, ge=1, le=500),
                          ctx: AppCtx = Depends(get_ctx)) -> list[Run]:
    if await store.get_experiment(ctx.db, experiment_id) is None:
        raise NotFoundError(f"experiment {experiment_id} not found")
    return await store.list_runs(ctx.db, experiment_id=experiment_id, limit=limit)
