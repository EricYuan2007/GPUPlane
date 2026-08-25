"""Repository layer: the single access point to SQLite. Routes/services call only these."""

from __future__ import annotations

import hashlib
import math
import secrets
from typing import Any

from gpuctl_common.enums import (
    EventSeverity,
    EventType,
    JobStatus,
    MetricScope,
    NodeStatus,
    RunSource,
    RunStatus,
    guess_metric_direction,
)
from gpuctl_common.ids import new_id
from gpuctl_common.models import (
    Checkpoint,
    EnvSnapshot,
    Evaluation,
    Event,
    Experiment,
    GpuInfo,
    GpuSlot,
    HardwareInfo,
    Job,
    JobResources,
    JobSubmit,
    MetricDefinition,
    MetricDefinitionUpdate,
    MetricPoint,
    Node,
    NodeSelector,
    PrimaryMetricSelection,
    Project,
    Run,
    RunSummary,
)
from gpuctl_common.timeutil import now_ms
from gpuctl_server.db import Database, dumps, loads
from gpuctl_server.pubsub import PubSub

# ------------------------------------------------------------------ nodes


async def upsert_node(
    db: Database, name: str, agent_version: str, hardware: HardwareInfo, labels: list[str]
) -> Node:
    row = await db.fetchone("SELECT * FROM nodes WHERE name=?", (name,))
    now = now_ms()
    if row is None:
        node_id = new_id("nd")
        await db.execute(
            "INSERT INTO nodes (id,name,status,agent_version,labels,hardware,last_heartbeat_at,created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (
                node_id,
                name,
                NodeStatus.ONLINE.value,
                agent_version,
                dumps(labels),
                hardware.model_dump_json(),
                now,
                now,
            ),
        )
    else:
        node_id = row["id"]
        await db.execute(
            "UPDATE nodes SET status=?, agent_version=?, labels=?, hardware=?, last_heartbeat_at=? WHERE id=?",
            (NodeStatus.ONLINE.value, agent_version, dumps(labels), hardware.model_dump_json(), now, node_id),
        )
    await sync_slots(db, node_id, hardware.gpus)
    node = await get_node(db, node_id)
    assert node is not None
    return node


async def sync_slots(db: Database, node_id: str, gpus: list[GpuInfo]) -> None:
    for g in gpus:
        await db.execute(
            "INSERT INTO gpu_slots (id,node_id,gpu_index,model,vram_mb) VALUES (?,?,?,?,?)"
            " ON CONFLICT(node_id,gpu_index) DO UPDATE SET model=excluded.model, vram_mb=excluded.vram_mb",
            (new_id("slot"), node_id, g.index, g.model, g.vram_mb),
        )
    valid = [g.index for g in gpus]
    if valid:
        marks = ",".join("?" * len(valid))
        await db.execute(
            f"DELETE FROM gpu_slots WHERE node_id=? AND gpu_index NOT IN ({marks}) "
            "AND owner_job_id IS NULL",
            (node_id, *valid),
        )
    else:
        await db.execute(
            "DELETE FROM gpu_slots WHERE node_id=? AND owner_job_id IS NULL", (node_id,)
        )


def _node_from_row(row: dict[str, Any]) -> Node:
    return Node(
        id=row["id"],
        name=row["name"],
        status=NodeStatus(row["status"]),
        agent_version=row["agent_version"],
        labels=loads(row["labels"], []),
        hardware=HardwareInfo.model_validate(loads(row["hardware"], {})),
        last_heartbeat_at=row["last_heartbeat_at"],
        created_at=row["created_at"],
    )


async def get_node(db: Database, node_id: str) -> Node | None:
    row = await db.fetchone("SELECT * FROM nodes WHERE id=? OR name=?", (node_id, node_id))
    return _node_from_row(row) if row else None


async def list_nodes(db: Database) -> list[Node]:
    rows = await db.fetchall("SELECT * FROM nodes ORDER BY created_at")
    return [_node_from_row(r) for r in rows]


async def list_slots(db: Database, node_id: str | None = None) -> list[GpuSlot]:
    if node_id:
        rows = await db.fetchall("SELECT * FROM gpu_slots WHERE node_id=? ORDER BY gpu_index", (node_id,))
    else:
        rows = await db.fetchall("SELECT * FROM gpu_slots ORDER BY node_id, gpu_index")
    return [
        GpuSlot(
            id=r["id"],
            node_id=r["node_id"],
            gpu_index=r["gpu_index"],
            model=r["model"],
            vram_mb=r["vram_mb"],
            owner_job_id=r["owner_job_id"],
        )
        for r in rows
    ]


async def touch_heartbeat(db: Database, node_id: str) -> None:
    await db.execute(
        "UPDATE nodes SET last_heartbeat_at=?, status=? WHERE id=?",
        (now_ms(), NodeStatus.ONLINE.value, node_id),
    )


async def mark_node_offline(db: Database, node_id: str) -> None:
    await db.execute("UPDATE nodes SET status=? WHERE id=?", (NodeStatus.OFFLINE.value, node_id))


# ------------------------------------------------------------------ jobs


def _job_from_row(row: dict[str, Any]) -> Job:
    return Job(
        id=row["id"],
        name=row["name"],
        type=row["type"],
        status=JobStatus(row["status"]),
        priority=row["priority"],
        runner=row["runner"],
        working_dir=row["working_dir"],
        command=loads(row["command"], []),
        env=loads(row["env"], {}),
        resources=JobResources.model_validate(loads(row["resources"], {"gpu": 1})),
        node_selector=(
            NodeSelector.model_validate(loads(row["node_selector"], {})) if row["node_selector"] else None
        ),
        watch_dirs=loads(row["watch_dirs"], []),
        tb_dir=row["tb_dir"],
        tags=loads(row["tags"], {}),
        attempt=row["attempt"],
        max_attempts=row["max_attempts"],
        image=row["image"] or "",
        project_id=row["project_id"],
        experiment_id=row["experiment_id"],
        node_id=row["node_id"],
        run_id=row.get("run_id"),  # absent unless the SELECT joins runs (None = unresolved)
        created_at=row["created_at"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        exit_code=row["exit_code"],
        failure_reason=row["failure_reason"] or "",
        cancel_requested=bool(row["cancel_requested"]),
    )


async def create_job(db: Database, spec: JobSubmit) -> Job:
    job_id = new_id("job")
    project_id = experiment_id = None
    if spec.project:
        project_id = await ensure_project(db, spec.project)
        if spec.experiment:
            experiment_id = await ensure_experiment(db, project_id, spec.experiment)
    await db.execute(
        "INSERT INTO jobs (id,name,type,status,priority,runner,working_dir,command,env,resources,"
        "node_selector,watch_dirs,tb_dir,tags,attempt,max_attempts,image,project_id,experiment_id,created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?,?,?)",
        (
            job_id,
            spec.name,
            spec.type.value,
            JobStatus.QUEUED.value,
            spec.priority,
            spec.runner.value,
            spec.working_dir,
            dumps(spec.command),
            dumps(spec.env),
            spec.resources.model_dump_json(),
            spec.node_selector.model_dump_json() if spec.node_selector else None,
            dumps(spec.watch_dirs),
            spec.tb_dir,
            dumps(spec.tags),
            spec.max_attempts,
            spec.image,
            project_id,
            experiment_id,
            now_ms(),
        ),
    )
    job = await get_job(db, job_id)
    assert job is not None
    return job


async def get_job(db: Database, job_id: str) -> Job | None:
    row = await db.fetchone(
        "SELECT *, (SELECT r.id FROM runs r WHERE r.job_id=jobs.id "
        "ORDER BY r.created_at DESC LIMIT 1) AS run_id FROM jobs WHERE id=?",
        (job_id,))
    return _job_from_row(row) if row else None


async def list_jobs(
    db: Database, status: str | None = None, limit: int = 100, before: int | None = None
) -> list[Job]:
    sql = ("SELECT *, (SELECT r.id FROM runs r WHERE r.job_id=jobs.id "
           "ORDER BY r.created_at DESC LIMIT 1) AS run_id FROM jobs")
    conds: list[str] = []
    params: list[Any] = []
    if status:
        conds.append("status=?")
        params.append(status)
    if before:
        conds.append("created_at<?")
        params.append(before)
    if conds:
        sql += " WHERE " + " AND ".join(conds)
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)
    rows = await db.fetchall(sql, tuple(params))
    return [_job_from_row(r) for r in rows]


async def queued_jobs(db: Database) -> list[Job]:
    rows = await db.fetchall(
        "SELECT * FROM jobs WHERE status=? ORDER BY priority DESC, created_at ASC", (JobStatus.QUEUED.value,)
    )
    return [_job_from_row(r) for r in rows]


async def update_job_status(db: Database, job_id: str, status: JobStatus, **fields: Any) -> None:
    sets = ["status=?"]
    params: list[Any] = [status.value]
    for k, v in fields.items():
        sets.append(f"{k}=?")
        params.append(v)
    params.append(job_id)
    await db.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id=?", tuple(params))


async def free_slots_for_job(db: Database, job_id: str) -> None:
    await db.execute("UPDATE gpu_slots SET owner_job_id=NULL WHERE owner_job_id=?", (job_id,))


async def running_jobs_on_node(db: Database, node_id: str) -> list[Job]:
    rows = await db.fetchall(
        "SELECT * FROM jobs WHERE node_id=? AND status IN (?,?)",
        (node_id, JobStatus.RUNNING.value, JobStatus.DISPATCHING.value),
    )
    return [_job_from_row(r) for r in rows]


# ------------------------------------------------------------------ runs


def _run_from_row(row: dict[str, Any]) -> Run:
    return Run(
        id=row["id"],
        job_id=row["job_id"],
        attempt=row["attempt"],
        node_id=row["node_id"],
        project_id=row["project_id"],
        experiment_id=row["experiment_id"],
        name=row["name"] or "",
        source=RunSource(row["source"]),
        status=RunStatus(row["status"]),
        config=loads(row["config"], {}),
        env_snapshot=(
            EnvSnapshot.model_validate(loads(row["env_snapshot"], {})) if row["env_snapshot"] else None
        ),
        created_at=row["created_at"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        summary=RunSummary.model_validate(loads(row["summary"], {})) if row["summary"] else None,
    )


async def create_run(
    db: Database,
    *,
    job_id: str | None,
    attempt: int | None,
    node_id: str | None,
    source: RunSource,
    name: str = "",
    config: dict | None = None,
    project_id: str | None = None,
    experiment_id: str | None = None,
    status: RunStatus = RunStatus.RUNNING,
) -> Run:
    run_id = new_id("run")
    await db.execute(
        "INSERT INTO runs (id,job_id,attempt,node_id,project_id,experiment_id,name,source,status,config,created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            run_id,
            job_id,
            attempt,
            node_id,
            project_id,
            experiment_id,
            name,
            source.value,
            status.value,
            dumps(config or {}),
            now_ms(),
        ),
    )
    run = await get_run(db, run_id)
    assert run is not None
    return run


def _ingest_token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def grant_run_ingest_token(db: Database, run_id: str, token: str) -> None:
    """Bind an existing credential to one run without storing the secret."""
    await db.execute(
        "INSERT OR IGNORE INTO run_ingest_tokens (token_hash,run_id,created_at) VALUES (?,?,?)",
        (_ingest_token_hash(token), run_id, now_ms()),
    )


async def issue_run_ingest_token(db: Database, run_id: str) -> str:
    """Create an opaque credential whose authority is exactly one run."""
    token = "gpr_" + secrets.token_urlsafe(32)
    await grant_run_ingest_token(db, run_id, token)
    return token


async def validate_run_ingest_token(db: Database, run_id: str, token: str) -> bool:
    row = await db.fetchone(
        "SELECT 1 AS ok FROM run_ingest_tokens WHERE token_hash=? AND run_id=?",
        (_ingest_token_hash(token), run_id),
    )
    return row is not None


async def revoke_run_ingest_tokens(db: Database, run_id: str) -> None:
    await db.execute("DELETE FROM run_ingest_tokens WHERE run_id=?", (run_id,))


async def get_run(db: Database, run_id: str) -> Run | None:
    row = await db.fetchone("SELECT * FROM runs WHERE id=?", (run_id,))
    return _run_from_row(row) if row else None


async def get_run_by_job(db: Database, job_id: str) -> Run | None:
    """The run produced by a training job (if any). One job -> at most one run."""
    row = await db.fetchone("SELECT * FROM runs WHERE job_id=? ORDER BY created_at DESC LIMIT 1",
                            (job_id,))
    return _run_from_row(row) if row else None


async def list_runs(db: Database, experiment_id: str | None = None,
                    project_id: str | None = None, job_id: str | None = None,
                    status: str | None = None, limit: int = 100) -> list[Run]:
    where: list[str] = []
    params: list[Any] = []
    if experiment_id:
        where.append("experiment_id=?")
        params.append(experiment_id)
    if project_id:
        where.append("project_id=?")
        params.append(project_id)
    if job_id:
        where.append("job_id=?")
        params.append(job_id)
    if status:
        where.append("status=?")
        params.append(status)
    sql = "SELECT * FROM runs"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)
    rows = await db.fetchall(sql, tuple(params))
    return [_run_from_row(r) for r in rows]


async def update_run(db: Database, run_id: str, **fields: Any) -> None:
    if not fields:
        return
    sets, params = [], []
    for k, v in fields.items():
        sets.append(f"{k}=?")
        params.append(v if not isinstance(v, (dict, list)) else dumps(v))
    params.append(run_id)
    await db.execute(f"UPDATE runs SET {', '.join(sets)} WHERE id=?", tuple(params))


async def save_summary(db: Database, run_id: str, summary: RunSummary) -> None:
    await db.execute("UPDATE runs SET summary=? WHERE id=?", (summary.model_dump_json(), run_id))


# ------------------------------------------------------------------ metrics


def _store_value(v: float) -> float | str:
    """SQLite stores NaN as NULL (which violates NOT NULL); keep it as a text
    sentinel instead. ±Inf round-trips natively as REAL."""
    return "nan" if math.isnan(v) else v


def _load_value(v: Any) -> float:
    return math.nan if v == "nan" else float(v)


async def _insert_metrics_rows(conn: Any, run_id: str, points: list[MetricPoint]) -> None:
    await conn.executemany(
        "INSERT INTO metrics_raw (run_id,ts,step,name,value) VALUES (?,?,?,?,?)",
        [(run_id, p.ts, p.step, p.name, _store_value(p.value)) for p in points],
    )


async def _ensure_metric_defs(db: Database, points: list[MetricPoint]) -> None:
    for name in {p.name for p in points}:
        await db.execute(
            "INSERT INTO metric_definitions (name,direction,scope,created_at) VALUES (?,?,?,?)"
            " ON CONFLICT(name) DO NOTHING",
            (
                name,
                guess_metric_direction(name).value,
                MetricScope.SYSTEM.value
                if name.startswith(("gpu", "cpu", "mem", "disk"))
                else MetricScope.EVAL.value
                if name.startswith("eval")
                else MetricScope.TRAIN.value,
                now_ms(),
            ),
        )


async def query_metrics(
    db: Database,
    run_id: str,
    names: list[str] | None = None,
    since_ms: int | None = None,
    until_ms: int | None = None,
    step_from: int | None = None,
    step_to: int | None = None,
    limit: int = 50000,
) -> list[dict[str, Any]]:
    conds: list[str] = ["run_id=?"]
    params: list[Any] = [run_id]
    if names:
        conds.append("name IN ({})".format(",".join("?" * len(names))))
        params.extend(names)
    if since_ms:
        conds.append("ts>=?")
        params.append(since_ms)
    if until_ms:
        conds.append("ts<=?")
        params.append(until_ms)
    # step filters must apply in SQL BEFORE the LIMIT — filtering after the
    # limit silently drops matching points once a run exceeds `limit` points
    if step_from is not None:
        conds.append("step>=?")
        params.append(step_from)
    if step_to is not None:
        conds.append("step<=?")
        params.append(step_to)
    params.append(limit)
    rows = await db.fetchall(
        f"SELECT run_id,ts,step,name,value FROM metrics_raw WHERE {' AND '.join(conds)}"
        " ORDER BY ts DESC LIMIT ?",
        tuple(params),
    )
    rows.reverse()  # LIMIT must clip the OLDEST points; callers get newest in ascending order
    return [{**dict(r), "value": _load_value(r["value"])} for r in rows]


async def metric_bounds(db: Database, run_id: str, name: str) -> dict[str, Any] | None:
    return await db.fetchone(
        "SELECT MIN(ts) AS min_ts, MAX(ts) AS max_ts, COUNT(*) AS cnt FROM metrics_raw"
        " WHERE run_id=? AND name=?",
        (run_id, name),
    )


def _metric_def_from_row(
    row: Any,
    *,
    primary_name: str | None = None,
    primary_scope: str | None = None,
    primary_scope_id: str | None = None,
    primary_inherited: bool = False,
) -> MetricDefinition:
    is_primary = row["name"] == primary_name if primary_name is not None else bool(row["is_primary"])
    return MetricDefinition(
        name=row["name"],
        display_name=row["display_name"],
        direction=row["direction"],
        scope=row["scope"],
        is_primary=is_primary,
        unit=row["unit"],
        created_at=row["created_at"],
        primary_scope=primary_scope if is_primary else None,
        primary_scope_id=primary_scope_id if is_primary else None,
        primary_inherited=primary_inherited if is_primary else False,
    )


async def primary_metric_selection(
    db: Database,
    *,
    project_id: str | None = None,
    experiment_id: str | None = None,
) -> PrimaryMetricSelection:
    """Resolve experiment -> project -> global, preserving provenance."""
    requested_scope = "experiment" if experiment_id else "project" if project_id else "global"
    if experiment_id:
        row = await db.fetchone(
            "SELECT e.project_id, ep.metric_name FROM experiments e "
            "LEFT JOIN experiment_primary_metrics ep ON ep.experiment_id=e.id WHERE e.id=?",
            (experiment_id,),
        )
        if row:
            project_id = row["project_id"]
            if row["metric_name"]:
                return PrimaryMetricSelection(
                    metric=row["metric_name"], scope="experiment", scope_id=experiment_id
                )
    if project_id:
        row = await db.fetchone(
            "SELECT metric_name FROM project_primary_metrics WHERE project_id=?", (project_id,)
        )
        if row:
            return PrimaryMetricSelection(
                metric=row["metric_name"], scope="project", scope_id=project_id,
                inherited=requested_scope == "experiment",
            )
    row = await db.fetchone(
        "SELECT name FROM metric_definitions WHERE is_primary=1 ORDER BY name LIMIT 1"
    )
    return PrimaryMetricSelection(
        metric=row["name"] if row else None,
        scope="global" if row else None,
        inherited=bool(row) and requested_scope != "global",
    )


async def list_metric_defs(
    db: Database,
    *,
    project_id: str | None = None,
    experiment_id: str | None = None,
) -> list[MetricDefinition]:
    selected = await primary_metric_selection(
        db, project_id=project_id, experiment_id=experiment_id
    )
    rows = await db.fetchall("SELECT * FROM metric_definitions ORDER BY name")
    return [
        _metric_def_from_row(
            r,
            primary_name=selected.metric,
            primary_scope=selected.scope,
            primary_scope_id=selected.scope_id,
            primary_inherited=selected.inherited,
        )
        for r in rows
    ]


async def upsert_metric_def(db: Database, m: MetricDefinition) -> None:
    # Enforce a single primary: setting is_primary=true clears any other primary,
    # so the semantic layer's _primary() can't silently rank by a stale metric.
    async with db.tx() as conn:
        if m.is_primary:
            await conn.execute(
                "UPDATE metric_definitions SET is_primary=0 "
                "WHERE is_primary=1 AND name<>?",
                (m.name,),
            )
        await conn.execute(
            "INSERT INTO metric_definitions (name,display_name,direction,scope,is_primary,unit,created_at)"
            " VALUES (?,?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET display_name=excluded.display_name,"
            " direction=excluded.direction, scope=excluded.scope, is_primary=excluded.is_primary,"
            " unit=excluded.unit",
            (
                m.name,
                m.display_name,
                m.direction.value,
                m.scope.value,
                int(m.is_primary),
                m.unit,
                m.created_at or now_ms(),
            ),
        )


async def get_metric_def(db: Database, name: str) -> MetricDefinition | None:
    row = await db.fetchone("SELECT * FROM metric_definitions WHERE name=?", (name,))
    return _metric_def_from_row(row) if row else None


async def update_metric_def_metadata(
    db: Database, name: str, patch: MetricDefinitionUpdate
) -> MetricDefinition | None:
    values = patch.model_dump(exclude_unset=True, exclude_none=True, mode="json")
    if values:
        columns = ", ".join(f"{column}=?" for column in values)
        await db.execute(
            f"UPDATE metric_definitions SET {columns} WHERE name=?",
            (*values.values(), name),
        )
    return await get_metric_def(db, name)


async def set_primary_metric(
    db: Database,
    metric: str | None,
    *,
    project_id: str | None = None,
    experiment_id: str | None = None,
) -> PrimaryMetricSelection:
    """Atomically set or clear one scope's primary selection."""
    async with db.tx() as conn:
        if experiment_id:
            if metric is None:
                await conn.execute(
                    "DELETE FROM experiment_primary_metrics WHERE experiment_id=?",
                    (experiment_id,),
                )
            else:
                await conn.execute(
                    "INSERT INTO experiment_primary_metrics(experiment_id,metric_name,created_at) "
                    "VALUES (?,?,?) ON CONFLICT(experiment_id) DO UPDATE SET "
                    "metric_name=excluded.metric_name, created_at=excluded.created_at",
                    (experiment_id, metric, now_ms()),
                )
        elif project_id:
            if metric is None:
                await conn.execute(
                    "DELETE FROM project_primary_metrics WHERE project_id=?", (project_id,)
                )
            else:
                await conn.execute(
                    "INSERT INTO project_primary_metrics(project_id,metric_name,created_at) "
                    "VALUES (?,?,?) ON CONFLICT(project_id) DO UPDATE SET "
                    "metric_name=excluded.metric_name, created_at=excluded.created_at",
                    (project_id, metric, now_ms()),
                )
        else:
            await conn.execute("UPDATE metric_definitions SET is_primary=0 WHERE is_primary=1")
            if metric is not None:
                await conn.execute(
                    "UPDATE metric_definitions SET is_primary=1 WHERE name=?", (metric,)
                )
    return await primary_metric_selection(
        db, project_id=project_id, experiment_id=experiment_id
    )


async def query_node_metrics(
    db: Database, node_id: str, names: list[str] | None, since_ms: int | None, limit: int = 50000
) -> list[dict[str, Any]]:
    now = now_ms()
    since = since_ms if since_ms is not None else now - 30 * 24 * 3600 * 1000
    raw_start = max(since, now - 24 * 3600 * 1000)
    one_min_start = max(since, now - 7 * 24 * 3600 * 1000)
    five_min_start = max(since, now - 30 * 24 * 3600 * 1000)

    async def fetch(table: str, ts_col: str, value_col: str, start: int,
                    end: int | None, granularity: str | None = None) -> list[dict[str, Any]]:
        conds = ["node_id=?", f"{ts_col}>=?"]
        params: list[Any] = [node_id, start]
        if end is not None:
            conds.append(f"{ts_col}<?")
            params.append(end)
        if granularity:
            conds.append("granularity=?")
            params.append(granularity)
        if names:
            conds.append("name IN ({})".format(",".join("?" * len(names))))
            params.extend(names)
        return await db.fetchall(
            f"SELECT node_id,{ts_col} AS ts,name,{value_col} AS value FROM {table} "
            f"WHERE {' AND '.join(conds)}",
            tuple(params),
        )

    rows: list[dict[str, Any]] = []
    if since < now - 7 * 24 * 3600 * 1000:
        rows.extend(await fetch(
            "node_metrics_rollup", "bucket_ts", "last", five_min_start,
            now - 7 * 24 * 3600 * 1000, "5m",
        ))
    if since < now - 24 * 3600 * 1000:
        rows.extend(await fetch(
            "node_metrics_rollup", "bucket_ts", "last", one_min_start,
            now - 24 * 3600 * 1000, "1m",
        ))
    rows.extend(await fetch("node_metrics_raw", "ts", "value", raw_start, None))
    rows.sort(key=lambda row: row["ts"])
    return rows[-limit:]


# ------------------------------------------------------------------ events


async def insert_event(db: Database, event: Event) -> Event:
    if not event.id:
        event.id = new_id("ev")
    if not event.ts:
        event.ts = now_ms()
    await db.execute(
        "INSERT INTO events (id,ts,type,severity,run_id,job_id,node_id,step,message,context)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            event.id,
            event.ts,
            event.type.value,
            event.severity.value,
            event.run_id,
            event.job_id,
            event.node_id,
            event.step,
            event.message,
            dumps(event.context),
        ),
    )
    return event


async def list_events(
    db: Database,
    run_id: str | None = None,
    job_id: str | None = None,
    node_id: str | None = None,
    type_: str | None = None,
    severity: str | None = None,
    limit: int = 200,
) -> list[Event]:
    conds: list[str] = []
    params: list[Any] = []
    if run_id:
        conds.append("run_id=?")
        params.append(run_id)
    if job_id:
        conds.append("job_id=?")
        params.append(job_id)
    if node_id:
        conds.append("node_id=?")
        params.append(node_id)
    if type_:
        conds.append("type=?")
        params.append(type_)
    if severity:
        conds.append("severity=?")
        params.append(severity)
    sql = "SELECT * FROM events"
    if conds:
        sql += " WHERE " + " AND ".join(conds)
    sql += " ORDER BY ts DESC LIMIT ?"
    params.append(limit)
    rows = await db.fetchall(sql, tuple(params))
    return [
        Event(
            id=r["id"],
            ts=r["ts"],
            type=EventType(r["type"]),
            severity=EventSeverity(r["severity"]),
            run_id=r["run_id"],
            job_id=r["job_id"],
            node_id=r["node_id"],
            step=r["step"],
            message=r["message"],
            context=loads(r["context"], {}),
        )
        for r in rows
    ]


# ------------------------------------------------------------------ checkpoints / evaluations


async def upsert_checkpoint(db: Database, ckpt: Checkpoint) -> tuple[Checkpoint, bool]:
    """Store a checkpoint and report whether this is its first registration.

    Both the SDK and filesystem watcher may see the same artifact.  Keeping the
    created decision in one serialized transaction prevents those independent
    sources from emitting duplicate CHECKPOINT_CREATED lifecycle events.
    """
    async with db.tx() as conn:
        cur = await conn.execute(
            "SELECT id FROM checkpoints WHERE run_id=? AND path=?",
            (ckpt.run_id, ckpt.path),
        )
        created = await cur.fetchone() is None
        await conn.execute(
            "INSERT INTO checkpoints (id,run_id,step,epoch,path,size_bytes,fingerprint,parent_id,metadata,created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(run_id,path) DO UPDATE SET step=excluded.step,"
            " epoch=excluded.epoch, size_bytes=excluded.size_bytes, fingerprint=excluded.fingerprint,"
            " metadata=excluded.metadata",
            (
                ckpt.id,
                ckpt.run_id,
                ckpt.step,
                ckpt.epoch,
                ckpt.path,
                ckpt.size_bytes,
                ckpt.fingerprint,
                ckpt.parent_id,
                dumps(ckpt.metadata),
                ckpt.created_at or now_ms(),
            ),
        )
        cur = await conn.execute(
            "SELECT * FROM checkpoints WHERE run_id=? AND path=?",
            (ckpt.run_id, ckpt.path),
        )
        stored = await cur.fetchone()
        row = dict(stored) if stored is not None else None
    # Return the STORED row: on replay the row keeps its original id (DO UPDATE
    # never touches id), so the response must not advertise a phantom id.
    assert row is not None
    return Checkpoint(
        id=row["id"],
        run_id=row["run_id"],
        step=row["step"],
        epoch=row["epoch"],
        path=row["path"],
        size_bytes=row["size_bytes"],
        fingerprint=row["fingerprint"],
        parent_id=row["parent_id"],
        metadata=loads(row["metadata"], {}),
        created_at=row["created_at"],
    ), created


async def checkpoint_path_owners(db: Database, path: str) -> list[dict[str, str]]:
    """Return logical checkpoint owners of one physical artifact path."""
    rows = await db.fetchall(
        "SELECT id,run_id FROM checkpoints WHERE path=? ORDER BY created_at",
        (path,),
    )
    return [{"checkpoint_id": r["id"], "run_id": r["run_id"]} for r in rows]


async def list_checkpoints(db: Database, run_id: str) -> list[Checkpoint]:
    rows = await db.fetchall(
        "SELECT * FROM checkpoints WHERE run_id=? ORDER BY step ASC NULLS LAST", (run_id,)
    )
    return [
        Checkpoint(
            id=r["id"],
            run_id=r["run_id"],
            step=r["step"],
            epoch=r["epoch"],
            path=r["path"],
            size_bytes=r["size_bytes"],
            fingerprint=r["fingerprint"],
            parent_id=r["parent_id"],
            metadata=loads(r["metadata"], {}),
            created_at=r["created_at"],
        )
        for r in rows
    ]


async def get_checkpoint(db: Database, ckpt_id: str) -> Checkpoint | None:
    row = await db.fetchone("SELECT * FROM checkpoints WHERE id=?", (ckpt_id,))
    if not row:
        return None
    return Checkpoint(
        id=row["id"],
        run_id=row["run_id"],
        step=row["step"],
        epoch=row["epoch"],
        path=row["path"],
        size_bytes=row["size_bytes"],
        fingerprint=row["fingerprint"],
        parent_id=row["parent_id"],
        metadata=loads(row["metadata"], {}),
        created_at=row["created_at"],
    )


async def list_checkpoints_many(db: Database, run_ids: list[str]) -> list[Checkpoint]:
    if not run_ids:
        return []
    marks = ",".join("?" * len(run_ids))
    rows = await db.fetchall(
        f"SELECT * FROM checkpoints WHERE run_id IN ({marks}) ORDER BY created_at",
        tuple(run_ids))
    return [Checkpoint(
        id=r["id"], run_id=r["run_id"], step=r["step"], epoch=r["epoch"], path=r["path"],
        size_bytes=r["size_bytes"], fingerprint=r["fingerprint"], parent_id=r["parent_id"],
        metadata=loads(r["metadata"], {}), created_at=r["created_at"]) for r in rows]


async def attach_checkpoint_metadata(db: Database, ckpt_id: str, patch: dict[str, Any]) -> None:
    """Merge keys into a checkpoint's metadata JSON (evaluation result挂回等)."""
    row = await db.fetchone("SELECT metadata FROM checkpoints WHERE id=?", (ckpt_id,))
    if not row:
        return
    meta = loads(row["metadata"], {})
    meta.update(patch)
    await db.execute("UPDATE checkpoints SET metadata=? WHERE id=?", (dumps(meta), ckpt_id))


# ------------------------------------------------------------------ evaluations


async def insert_evaluation(db: Database, ev: Evaluation) -> Evaluation:
    await db.execute(
        "INSERT INTO evaluations (id,checkpoint_id,job_id,run_id,suite,dataset,dataset_version,"
        " metrics,status,runtime_s,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (ev.id, ev.checkpoint_id, ev.job_id, ev.run_id, ev.suite, ev.dataset,
         ev.dataset_version, dumps(ev.metrics), ev.status, ev.runtime_s, ev.created_at or now_ms()))
    return ev


async def update_evaluation_result(db: Database, eval_id: str, *, status: str,
                                   metrics: dict[str, float], runtime_s: float | None) -> None:
    await db.execute(
        "UPDATE evaluations SET status=?, metrics=?, runtime_s=? WHERE id=?",
        (status, dumps(metrics), runtime_s, eval_id))


async def get_evaluation(db: Database, eval_id: str) -> Evaluation | None:
    row = await db.fetchone("SELECT * FROM evaluations WHERE id=?", (eval_id,))
    return _eval_from_row(row) if row else None


async def get_evaluation_by_job(db: Database, job_id: str) -> Evaluation | None:
    row = await db.fetchone("SELECT * FROM evaluations WHERE job_id=? ORDER BY created_at DESC",
                            (job_id,))
    return _eval_from_row(row) if row else None


async def list_evaluations(db: Database, checkpoint_id: str | None = None,
                           run_id: str | None = None) -> list[Evaluation]:
    conds: list[str] = []
    params: list[Any] = []
    if checkpoint_id:
        conds.append("checkpoint_id=?")
        params.append(checkpoint_id)
    if run_id:
        conds.append("run_id=?")
        params.append(run_id)
    sql = "SELECT * FROM evaluations"
    if conds:
        sql += " WHERE " + " AND ".join(conds)
    sql += " ORDER BY created_at DESC"
    rows = await db.fetchall(sql, tuple(params))
    return [_eval_from_row(r) for r in rows]


def _eval_from_row(row: Any) -> Evaluation:
    return Evaluation(
        id=row["id"], checkpoint_id=row["checkpoint_id"], job_id=row["job_id"],
        run_id=row["run_id"], suite=row["suite"] or "", dataset=row["dataset"] or "",
        dataset_version=row["dataset_version"] or "", metrics=loads(row["metrics"], {}),
        status=row["status"], runtime_s=row["runtime_s"], created_at=row["created_at"])


async def primary_metric_def(
    db: Database,
    *,
    project_id: str | None = None,
    experiment_id: str | None = None,
) -> MetricDefinition | None:
    selected = await primary_metric_selection(
        db, project_id=project_id, experiment_id=experiment_id
    )
    if not selected.metric:
        return None
    row = await db.fetchone("SELECT * FROM metric_definitions WHERE name=?", (selected.metric,))
    return _metric_def_from_row(
        row,
        primary_name=selected.metric,
        primary_scope=selected.scope,
        primary_scope_id=selected.scope_id,
        primary_inherited=selected.inherited,
    ) if row else None


# ------------------------------------------------------------------ logs


async def tail_logs(
    db: Database, job_id: str, stream: str = "combined", tail: int = 200
) -> list[dict[str, Any]]:
    """Newest-first rows; `combined` interleaves stdout+stderr by arrival time."""
    if stream == "combined":
        return await db.fetchall(
            "SELECT stream,seq,ts,line FROM log_lines WHERE job_id=?"
            " ORDER BY ts DESC, stream, seq DESC LIMIT ?",
            (job_id, tail),
        )
    return await db.fetchall(
        "SELECT stream,seq,ts,line FROM log_lines WHERE job_id=? AND stream=? ORDER BY seq DESC LIMIT ?",
        (job_id, stream, tail),
    )


# ------------------------------------------------------------------ ingest cursors (idempotent replay)

_INGEST_SQL = (
    "INSERT INTO ingest_cursors (stream,seq) VALUES (?,?) ON CONFLICT(stream) DO UPDATE SET seq=excluded.seq"
)


async def _consume_cursor_once(conn: Any, stream: str, seq: int) -> bool:
    """Cursor check inside the caller's transaction: True if `seq` is newer
    (the caller must then store the payload and update the cursor itself)."""
    cur = await conn.execute("SELECT seq FROM ingest_cursors WHERE stream=?", (stream,))
    row = await cur.fetchone()
    return seq > (int(row[0]) if row else -1)


async def insert_metrics_once(
    db: Database, run_id: str, seq: int, points: list[MetricPoint], bus: PubSub | None = None
) -> bool:
    """Insert + consume the cursor in ONE transaction: a failed insert never
    burns the seq, so an SDK retry replays the same seq instead of silently
    losing the batch (cursor-then-insert would drop failed batches forever).

    When `bus` is given, every accepted point is published to the
    `metrics:{run_id}` topic AFTER commit, so the live metrics SSE stream
    (and any future subscriber) sees exactly what was durably stored."""
    async with db.tx() as conn:
        if not await _consume_cursor_once(conn, f"sdk_metrics:{run_id}", seq):
            return False
        await _insert_metrics_rows(conn, run_id, points)
        await conn.execute(_INGEST_SQL, (f"sdk_metrics:{run_id}", seq))
    await _ensure_metric_defs(db, points)
    if bus is not None:
        topic = f"metrics:{run_id}"
        for p in points:
            bus.publish(
                topic,
                {
                    "run_id": run_id,
                    "name": p.name,
                    "ts": p.ts,
                    "step": p.step,
                    # JSON has no NaN/Inf literal; null keeps the stream parseable (chart gap)
                    "value": p.value if math.isfinite(p.value) else None,
                },
            )
    return True


async def insert_node_metrics_once(
    db: Database, stream: str, seq: int, points: list[tuple[int, str, float]]
) -> bool:
    async with db.tx() as conn:
        if not await _consume_cursor_once(conn, stream, seq):
            return False
        await conn.executemany(
            "INSERT INTO node_metrics_raw (node_id,ts,name,value) VALUES (?,?,?,?)",
            [(stream.removeprefix("sys_metrics:"), ts, name, value) for ts, name, value in points],
        )
        await conn.execute(_INGEST_SQL, (stream, seq))
        return True


async def append_logs_once(
    db: Database, job_id: str, stream: str, seq: int, lines: list[str], tail_keep: int = 2000
) -> bool:
    async with db.tx() as conn:
        if not await _consume_cursor_once(conn, f"logs:{job_id}:{stream}", seq):
            return False
        ts = now_ms()
        await conn.executemany(
            "INSERT INTO log_lines (job_id,stream,seq,ts,line) VALUES (?,?,?,?,?)"
            " ON CONFLICT(job_id,stream,seq) DO NOTHING",
            [(job_id, stream, seq + i, ts, line) for i, line in enumerate(lines)],
        )
        await conn.execute(
            "DELETE FROM log_lines WHERE job_id=? AND stream=? AND seq <"
            " (SELECT MAX(seq) FROM log_lines WHERE job_id=? AND stream=?) - ?",
            (job_id, stream, job_id, stream, tail_keep),
        )
        # The restart seed is the last durably stored line, not the batch start.
        # Otherwise a restarted agent reuses old sequence numbers and new log
        # lines are silently discarded by the primary key conflict.
        end_seq = seq + max(len(lines) - 1, 0)
        await conn.execute(_INGEST_SQL, (f"logs:{job_id}:{stream}", end_seq))
        return True


async def cursors_for_node(db: Database, node_id: str) -> dict[str, int]:
    """All ingest cursors relevant to a node (for agent seq seeding on reconnect)."""
    out: dict[str, int] = {}
    row = await db.fetchone("SELECT seq FROM ingest_cursors WHERE stream=?", (f"sys_metrics:{node_id}",))
    if row:
        out[f"sys_metrics:{node_id}"] = row["seq"]
    rows = await db.fetchall(
        "SELECT stream, seq FROM ingest_cursors WHERE stream LIKE 'logs:%' OR stream LIKE 'run_metrics:%'"
    )
    job_rows = await db.fetchall("SELECT id FROM jobs WHERE node_id=?", (node_id,))
    job_ids = {r["id"] for r in job_rows}
    run_rows = await db.fetchall("SELECT id FROM runs WHERE node_id=?", (node_id,))
    run_ids = {r["id"] for r in run_rows}
    for r in rows:
        parts = r["stream"].split(":")
        if parts[0] == "logs" and parts[1] in job_ids or parts[0] == "run_metrics" and parts[1] in run_ids:
            out[r["stream"]] = r["seq"]
    return out


# ------------------------------------------------------------------ projects


async def ensure_project(db: Database, name: str) -> str:
    pid = new_id("prj")
    # INSERT-first with ON CONFLICT: a SELECT-then-INSERT race lets concurrent
    # registrations of the same new project die with IntegrityError -> 500
    await db.execute(
        "INSERT INTO projects (id,name,created_at) VALUES (?,?,?) ON CONFLICT(name) DO NOTHING",
        (pid, name, now_ms()),
    )
    row = await db.fetchone("SELECT id FROM projects WHERE name=?", (name,))
    assert row is not None
    return row["id"]


async def ensure_experiment(db: Database, project_id: str, name: str) -> str:
    eid = new_id("exp")
    await db.execute(
        "INSERT INTO experiments (id,project_id,name,created_at) VALUES (?,?,?,?)"
        " ON CONFLICT(project_id,name) DO NOTHING",
        (eid, project_id, name, now_ms()),
    )
    row = await db.fetchone("SELECT id FROM experiments WHERE project_id=? AND name=?", (project_id, name))
    assert row is not None
    return row["id"]


def _project_from_row(r: Any, run_count: int = 0) -> Project:
    return Project(id=r["id"], name=r["name"], description=r["description"] or "",
                   created_at=r["created_at"], run_count=run_count)


def _experiment_from_row(r: Any, run_count: int = 0) -> Experiment:
    return Experiment(id=r["id"], project_id=r["project_id"], name=r["name"],
                      description=r["description"] or "", created_at=r["created_at"],
                      run_count=run_count)


async def create_project(db: Database, name: str, description: str = "") -> Project:
    pid = new_id("prj")
    await db.execute(
        "INSERT INTO projects (id,name,description,created_at) VALUES (?,?,?,?)"
        " ON CONFLICT(name) DO NOTHING",
        (pid, name, description, now_ms()),
    )
    row = await db.fetchone("SELECT * FROM projects WHERE name=?", (name,))
    assert row is not None
    return _project_from_row(row)


async def get_project(db: Database, project_id: str) -> Project | None:
    row = await db.fetchone("SELECT * FROM projects WHERE id=?", (project_id,))
    if not row:
        return None
    rc = await db.fetchone("SELECT COUNT(*) AS n FROM runs WHERE project_id=?", (project_id,))
    return _project_from_row(row, rc["n"] if rc else 0)


async def list_projects(db: Database) -> list[Project]:
    rows = await db.fetchall(
        "SELECT p.*, (SELECT COUNT(*) FROM runs r WHERE r.project_id=p.id) AS rc"
        " FROM projects p ORDER BY p.created_at DESC")
    return [_project_from_row(r, r["rc"]) for r in rows]


async def update_project(db: Database, project_id: str, *, name: str | None = None,
                         description: str | None = None) -> Project | None:
    if name is None and description is None:
        return await get_project(db, project_id)
    sets: list[str] = []
    params: list[Any] = []
    if name is not None:
        sets.append("name=?")
        params.append(name)
    if description is not None:
        sets.append("description=?")
        params.append(description)
    params.append(project_id)
    await db.execute(f"UPDATE projects SET {', '.join(sets)} WHERE id=?", tuple(params))
    return await get_project(db, project_id)


async def delete_project(db: Database, project_id: str) -> str:
    """Delete only when empty of runs and experiments. Returns 'deleted' | the
    blocking reason ('has-runs' | 'has-experiments' | 'not-found')."""
    if await get_project(db, project_id) is None:
        return "not-found"
    rc = await db.fetchone("SELECT COUNT(*) AS n FROM runs WHERE project_id=?", (project_id,))
    if rc and rc["n"]:
        return "has-runs"
    ec = await db.fetchone("SELECT COUNT(*) AS n FROM experiments WHERE project_id=?", (project_id,))
    if ec and ec["n"]:
        return "has-experiments"
    await db.execute("DELETE FROM projects WHERE id=?", (project_id,))
    return "deleted"


async def create_experiment(db: Database, project_id: str, name: str,
                            description: str = "") -> Experiment:
    eid = new_id("exp")
    await db.execute(
        "INSERT INTO experiments (id,project_id,name,description,created_at) VALUES (?,?,?,?,?)"
        " ON CONFLICT(project_id,name) DO NOTHING",
        (eid, project_id, name, description, now_ms()),
    )
    row = await db.fetchone("SELECT * FROM experiments WHERE project_id=? AND name=?",
                            (project_id, name))
    assert row is not None
    return _experiment_from_row(row)


async def get_experiment(db: Database, experiment_id: str) -> Experiment | None:
    row = await db.fetchone("SELECT * FROM experiments WHERE id=?", (experiment_id,))
    if not row:
        return None
    rc = await db.fetchone("SELECT COUNT(*) AS n FROM runs WHERE experiment_id=?", (experiment_id,))
    return _experiment_from_row(row, rc["n"] if rc else 0)


async def list_experiments(db: Database, project_id: str | None = None) -> list[Experiment]:
    sql = ("SELECT e.*, (SELECT COUNT(*) FROM runs r WHERE r.experiment_id=e.id) AS rc"
           " FROM experiments e")
    params: list[Any] = []
    if project_id:
        sql += " WHERE e.project_id=?"
        params.append(project_id)
    sql += " ORDER BY e.created_at DESC"
    rows = await db.fetchall(sql, tuple(params))
    return [_experiment_from_row(r, r["rc"]) for r in rows]


async def update_experiment(db: Database, experiment_id: str, *, name: str | None = None,
                            description: str | None = None) -> Experiment | None:
    if name is None and description is None:
        return await get_experiment(db, experiment_id)
    sets: list[str] = []
    params: list[Any] = []
    if name is not None:
        sets.append("name=?")
        params.append(name)
    if description is not None:
        sets.append("description=?")
        params.append(description)
    params.append(experiment_id)
    await db.execute(f"UPDATE experiments SET {', '.join(sets)} WHERE id=?", tuple(params))
    return await get_experiment(db, experiment_id)


async def delete_experiment(db: Database, experiment_id: str) -> str:
    if await get_experiment(db, experiment_id) is None:
        return "not-found"
    rc = await db.fetchone("SELECT COUNT(*) AS n FROM runs WHERE experiment_id=?", (experiment_id,))
    if rc and rc["n"]:
        return "has-runs"
    await db.execute("DELETE FROM experiments WHERE id=?", (experiment_id,))
    return "deleted"
