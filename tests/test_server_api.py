"""Server API e2e over ASGI (no agent): auth, SDK run lifecycle, metrics dedup,
checkpoints, events, log tail ordering — the M0/M3 acceptance surface."""

from __future__ import annotations

import json

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from gpuctl_common.models import ServerConfig, TokenEntry
from gpuctl_server.app import create_app

WRITE = {"Authorization": "Bearer t-write"}
SDK = {"Authorization": "Bearer t-sdk"}


@pytest.fixture()
def client(tmp_path):
    cfg = ServerConfig(
        data_dir=str(tmp_path),
        tokens=[
            TokenEntry(name="admin", token="t-write", scope="write"),
            TokenEntry(name="sdk", token="t-sdk", scope="sdk"),
            TokenEntry(name="reader", token="t-read", scope="read"),
        ],
    )
    app = create_app(cfg)
    with TestClient(app) as c:
        yield c


def test_health_open(client):
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    assert r.json()["version"] == "0.3.0"


def test_auth_required(client):
    assert client.get("/api/v1/jobs").status_code == 401
    assert client.get("/api/v1/jobs", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/v1/jobs", headers=WRITE).status_code == 200
    # Credentials in URLs leak via access logs/history/referrers and are rejected.
    assert client.get("/api/v1/jobs?token=t-read").status_code == 401


def test_agent_websocket_uses_authorization_header(client):
    from gpuctl_common.models import HardwareInfo

    hello = {
        "type": "hello", "node_name": "header-auth", "agent_version": "0.3.0",
        "hardware": HardwareInfo().model_dump(mode="json"), "labels": [],
    }
    with client.websocket_connect(
        "/api/v1/agent/ws", headers={"Authorization": "Bearer t-write"}
    ) as ws:
        ws.send_json(hello)
        assert ws.receive_json()["type"] == "hello_ok"

    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect("/api/v1/agent/ws?token=t-write") as ws,
    ):
        ws.send_json(hello)
        ws.receive_json()


def test_sdk_cannot_submit_job(client):
    r = client.post("/api/v1/jobs", headers=SDK, json={"name": "x", "command": ["true"]})
    assert r.status_code == 403
    r = client.post("/api/v1/jobs", headers=WRITE, json={"name": "x", "command": ["true"]})
    assert r.status_code == 200
    assert r.json()["status"] == "QUEUED"


def test_write_token_can_use_sdk_endpoints(client):
    r = client.post("/api/v1/runs", headers=WRITE, json={"name": "w", "project": "p"})
    assert r.status_code == 200


def test_sdk_run_lifecycle(client):
    r = client.post(
        "/api/v1/runs",
        headers=SDK,
        json={"name": "bare-run", "project": "demo", "experiment": "e1", "config": {"lr": 1e-3}},
    )
    assert r.status_code == 200
    run = r.json()
    assert run["source"] == "sdk"
    assert run["status"] == "RUNNING"
    rid = run["id"]

    pts = [
        {"name": "train/loss", "ts": 1000, "value": 0.5, "step": 1},
        {"name": "train/loss", "ts": 2000, "value": 0.4, "step": 2},
        {"name": "eval/acc", "ts": 2000, "value": 0.91, "step": 2},
    ]
    r = client.post(
        f"/api/v1/runs/{rid}/metrics:batch", headers=SDK, json={"run_id": rid, "seq": 1, "points": pts}
    )
    assert r.json() == {"accepted": 3, "dedup": False}

    # replay of the same batch must dedup
    r = client.post(
        f"/api/v1/runs/{rid}/metrics:batch", headers=SDK, json={"run_id": rid, "seq": 1, "points": pts}
    )
    assert r.json() == {"accepted": 0, "dedup": True}

    s = client.get(f"/api/v1/runs/{rid}/summary", headers=WRITE).json()
    assert s["latest"]["train/loss"] == 0.4
    assert s["latest"]["eval/acc"] == 0.91
    assert s["best"]["eval/acc"]["value"] == 0.91  # direction heuristic: maximize
    assert s["progress"]["step"] == 2

    m = client.get(f"/api/v1/runs/{rid}/metrics?names=train/loss", headers=WRITE).json()
    assert len(m["series"]["train/loss"]) == 2

    r = client.post(
        f"/api/v1/runs/{rid}/checkpoints",
        headers=SDK,
        json={"path": "/tmp/ckpt-2", "step": 2, "size_bytes": 123},
    )
    assert r.status_code == 200
    ck = client.get(f"/api/v1/runs/{rid}/checkpoints", headers=WRITE).json()
    assert len(ck) == 1 and ck[0]["step"] == 2

    # SDK + filesystem watcher can replay the same artifact.  The stored row
    # and its lifecycle event must both remain singular.
    replay = client.post(
        f"/api/v1/runs/{rid}/checkpoints",
        headers=SDK,
        json={"path": "/tmp/ckpt-2", "step": 2, "size_bytes": 123},
    ).json()
    assert replay["id"] == ck[0]["id"]
    ck_events = client.get(
        f"/api/v1/events?run_id={rid}&type=CHECKPOINT_CREATED", headers=WRITE
    ).json()
    assert len(ck_events) == 1

    r = client.post(f"/api/v1/runs/{rid}/events", headers=SDK, json={"message": "phase-1-done", "step": 2})
    assert r.status_code == 200
    evs = client.get(f"/api/v1/events?run_id={rid}", headers=WRITE).json()
    assert any(e["message"] == "phase-1-done" for e in evs)
    assert any(e["type"] == "RUN_STARTED" for e in evs)

    r = client.post(f"/api/v1/runs/{rid}/finish", headers=SDK, json={"status": "SUCCEEDED"})
    assert r.json()["status"] == "SUCCEEDED"
    # idempotent
    r = client.post(f"/api/v1/runs/{rid}/finish", headers=SDK, json={"status": "FAILED"})
    assert r.json()["status"] == "SUCCEEDED"
    run2 = client.get(f"/api/v1/runs/{rid}", headers=WRITE).json()
    assert run2["status"] == "SUCCEEDED"
    assert run2["finished_at"] is not None


def test_import_source_run(client):
    r = client.post("/api/v1/runs", headers=WRITE, json={"name": "old-run", "source": "import"})
    assert r.status_code == 200
    assert r.json()["source"] == "import"


def test_error_envelope(client):
    r = client.get("/api/v1/runs/run_nope", headers=WRITE)
    assert r.status_code == 404
    body = r.json()
    assert body["error"]["code"]
    assert body["error"]["message"]


def test_checkpoint_path_absolutize():
    from gpuctl_server.routes.checkpoints import absolutize

    # relative path + job working_dir -> joined (matches agent watcher's absolute path)
    assert absolutize("checkpoints/ckpt-10", "/home/u/proj") == "/home/u/proj/checkpoints/ckpt-10"
    assert absolutize("./ckpt", "/w") == "/w/ckpt"
    # absolute or no working_dir -> untouched
    assert absolutize("/abs/ckpt", "/w") == "/abs/ckpt"
    assert absolutize("rel/ckpt", None) == "rel/ckpt"
    assert absolutize("rel/ckpt", "") == "rel/ckpt"


def test_agent_registry_steal_on_reconnect():
    """A node must have exactly one live agent socket: re-hello returns the stale
    conn so the gateway can close it (zombie agents would keep the node ONLINE)."""
    from gpuctl_server.ctx import AgentConn, AgentRegistry

    reg = AgentRegistry()
    a, b = AgentConn(node_id="n1", ws=object()), AgentConn(node_id="n1", ws=object())
    assert reg.register(a) is None
    assert reg.register(b) is a  # stale conn handed back for closing
    assert reg.online_node_ids() == {"n1"}
    assert reg.get("n1") is b
    assert reg.register(b) is None  # same conn re-registered: no steal
    reg.unregister("n1", a)  # stale unregister must not evict the live conn
    assert reg.get("n1") is b
    reg.unregister("n1", b)
    assert reg.get("n1") is None


def test_nan_metric_lifecycle(client):
    """NaN loss must round-trip the ingest path (SQLite stores NaN as NULL — the
    'nan' text sentinel keeps the NOT NULL column), surface as null in series
    JSON, and fire LOSS_NAN."""
    rid = client.post("/api/v1/runs", headers=SDK, json={"name": "nan-run", "project": "p"}).json()["id"]
    pts = [
        {"name": "train/loss", "ts": 1000, "value": 0.5, "step": 1},
        {"name": "train/loss", "ts": 2000, "value": float("nan"), "step": 2},
    ]
    r = client.post(
        f"/api/v1/runs/{rid}/metrics:batch",
        content=json.dumps({"run_id": rid, "seq": 1, "points": pts}),
        headers={**SDK, "Content-Type": "application/json"},
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"accepted": 2, "dedup": False}

    m = client.get(f"/api/v1/runs/{rid}/metrics", headers=WRITE).json()
    assert [p[2] for p in m["series"]["train/loss"]] == [0.5, None]

    evs = client.get(f"/api/v1/events?run_id={rid}", headers=WRITE).json()
    assert any(e["type"] == "LOSS_NAN" and e["severity"] == "critical" for e in evs)


def test_api_validation_bounds(client):
    """Garbage inputs must 422, never 500 (SQLite int64 overflow) and never
    silently accept nonsense (negative gpu, empty name, bogus source)."""
    # priority/ts/step beyond int64 -> 422 (would otherwise be a 500 from sqlite)
    r = client.post(
        "/api/v1/jobs", headers=WRITE, json={"name": "x", "command": ["true"], "priority": 10**30}
    )
    assert r.status_code == 422, r.text
    # negative gpu / zero-or-negative attempts / empty name
    assert (
        client.post(
            "/api/v1/jobs", headers=WRITE, json={"name": "x", "command": ["true"], "resources": {"gpu": -1}}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/jobs", headers=WRITE, json={"name": "x", "command": ["true"], "max_attempts": 0}
        ).status_code
        == 422
    )
    assert (
        client.post("/api/v1/jobs", headers=WRITE, json={"name": "", "command": ["true"]}).status_code == 422
    )
    # list bounds: negative limit and absurd cursors are rejected
    assert client.get("/api/v1/jobs?limit=-1", headers=WRITE).status_code == 422
    assert client.get("/api/v1/jobs?before=10**30", headers=WRITE).status_code == 422
    assert client.get("/api/v1/events?limit=-1", headers=WRITE).status_code == 422
    assert client.get("/api/v1/runs?limit=-1", headers=WRITE).status_code == 422
    # docker runner without an image is a 422 (not a dispatch-time surprise)
    assert client.post("/api/v1/jobs", headers=WRITE,
                       json={"name": "d", "command": ["true"], "runner": "docker"}).status_code == 422
    ok = client.post("/api/v1/jobs", headers=WRITE,
                     json={"name": "d", "command": ["true"], "runner": "docker",
                           "image": "img:latest"})
    assert ok.status_code == 200 and ok.json()["image"] == "img:latest"
    # sdk-run source must be one of the known values
    assert (
        client.post(
            "/api/v1/runs", headers=SDK, json={"name": "s", "project": "p", "source": "bogus"}
        ).status_code
        == 422
    )
    # metric batch with absurd ts/seq/step -> 422, not 500
    rid = client.post("/api/v1/runs", headers=SDK, json={"name": "b", "project": "p"}).json()["id"]
    body = {
        "run_id": rid,
        "seq": 10**30,
        "points": [{"name": "m", "ts": 10**30, "value": 1.0, "step": 10**30}],
    }
    r = client.post(
        f"/api/v1/runs/{rid}/metrics:batch",
        content=json.dumps(body),
        headers={**SDK, "Content-Type": "application/json"},
    )
    assert r.status_code == 422, r.text
    # checkpoint with negative step / size
    r = client.post(
        f"/api/v1/runs/{rid}/checkpoints",
        headers=SDK,
        json={"path": "/tmp/ck.pt", "step": -5, "size_bytes": -1},
    )
    assert r.status_code == 422, r.text


def test_envelope_consistency(client):
    """Every failure mode speaks the app envelope {error:{code,message}}."""
    # malformed JSON -> 422 envelope (pydantic's raw {"detail": ...} is leaky)
    r = client.post(
        "/api/v1/jobs",
        content="{not json",
        headers={"Authorization": "Bearer t-write", "Content-Type": "application/json"},
    )
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"
    # unknown route -> 404 envelope (was FastAPI's {"detail": "Not Found"})
    r = client.get("/api/v1/nonexistent-route", headers=WRITE)
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"
    # wrong verb on a known path -> 405 envelope (was {"detail": "Method Not Allowed"})
    r = client.delete("/api/v1/jobs", headers=WRITE)
    assert r.status_code == 405
    assert r.json()["error"]["code"] == "method_not_allowed"


def test_checkpoint_replay_same_id(client):
    """Replaying the same (run_id, path) must upsert, returning the ORIGINAL id
    (a phantom id would break best.checkpoint_id links and double-register)."""
    rid = client.post("/api/v1/runs", headers=SDK, json={"name": "ck", "project": "p"}).json()["id"]
    body = {"path": "/tmp/ckpt-10", "step": 10, "size_bytes": 1234}
    first = client.post(f"/api/v1/runs/{rid}/checkpoints", headers=SDK, json=body)
    second = client.post(f"/api/v1/runs/{rid}/checkpoints", headers=SDK, json={**body, "size_bytes": 9999})
    assert first.status_code == second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["size_bytes"] == 9999  # update merged, id kept
    ckpts = client.get(f"/api/v1/runs/{rid}/checkpoints", headers=WRITE).json()
    assert len(ckpts) == 1
    assert ckpts[0]["id"] == first.json()["id"]


def test_ingest_cursor_not_burned_on_failure(tmp_path, monkeypatch):
    """A batch whose insert fails must NOT consume the ingest cursor: the SDK
    retries the same seq and the data lands (cursor-then-insert would have
    deduped the retry and silently lost the batch forever)."""
    import asyncio

    from gpuctl_common.models import MetricPoint
    from gpuctl_server import store
    from gpuctl_server.db import Database

    async def run():
        db = Database(tmp_path / "t.db")
        await db.connect()
        try:
            pts = [MetricPoint(name="m", ts=1, value=1.0)]
            original = store._insert_metrics_rows
            calls = {"n": 0}

            async def boom(conn, run_id, points):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise RuntimeError("disk full")
                await original(conn, run_id, points)

            monkeypatch.setattr(store, "_insert_metrics_rows", boom)
            with pytest.raises(RuntimeError):
                await store.insert_metrics_once(db, "run_x", 1, pts)
            # retry of the SAME seq must be accepted (not deduped as replayed)
            assert await store.insert_metrics_once(db, "run_x", 1, pts) is True
            rows = await db.fetchall("SELECT value FROM metrics_raw WHERE run_id=?", ("run_x",))
            assert [r["value"] for r in rows] == [1.0]
            # later seqs accepted, earlier deduped
            assert await store.insert_metrics_once(db, "run_x", 2, pts) is True
            assert await store.insert_metrics_once(db, "run_x", 2, pts) is False
            assert await store.insert_metrics_once(db, "run_x", 1, pts) is False
        finally:
            await db.close()

    asyncio.run(run())


def test_metrics_limit_takes_latest_and_trend_tracks_recent(client):
    """LIMIT must clip the OLDEST points (charts/trends want the recent window),
    and trend must evolve as the run progresses instead of freezing on the
    first 20 points of the run."""
    rid = client.post("/api/v1/runs", headers=SDK, json={"name": "lim", "project": "p"}).json()["id"]

    # 5 points, limit=3 -> the LATEST 3 (ascending), not the earliest
    pts = [{"name": "m", "ts": 1000 + i * 1000, "value": float(i), "step": i} for i in range(5)]
    client.post(
        f"/api/v1/runs/{rid}/metrics:batch", headers=SDK, json={"run_id": rid, "seq": 1, "points": pts}
    )
    q = client.get(f"/api/v1/runs/{rid}/metrics?names=m&limit=3", headers=WRITE).json()
    assert [p[1] for p in q["series"]["m"]] == [2, 3, 4]

    # 20 descending points -> decreasing; then a sharp rise -> trend flips
    seq = 2
    pts2 = [
        {"name": "m", "ts": 100000 + i * 1000, "value": 0.5 * (0.9**i), "step": 100 + i} for i in range(20)
    ]
    client.post(
        f"/api/v1/runs/{rid}/metrics:batch", headers=SDK, json={"run_id": rid, "seq": seq, "points": pts2}
    )
    seq += 1
    s = client.get(f"/api/v1/runs/{rid}/summary", headers=WRITE).json()
    assert s["trend"]["m"] == "decreasing"

    pts3 = [{"name": "m", "ts": 200000 + i * 1000, "value": 20.0 + i * 10, "step": 500 + i} for i in range(5)]
    client.post(
        f"/api/v1/runs/{rid}/metrics:batch", headers=SDK, json={"run_id": rid, "seq": seq, "points": pts3}
    )
    s = client.get(f"/api/v1/runs/{rid}/summary", headers=WRITE).json()
    assert s["trend"]["m"] == "increasing", s["trend"]


def test_step_filters_apply_before_limit(client):
    """step_from/step_to must clip the data BEFORE the row limit: a narrow step
    window over a long run returns exactly that window. (缺陷 15：the old
    DESC-limit-first ordering could filter everything out or leak wrong steps.)"""
    rid = client.post("/api/v1/runs", headers=SDK, json={"name": "sf", "project": "p"}).json()["id"]
    pts = [{"name": "m", "ts": 1000 + i * 1000, "value": float(i), "step": i} for i in range(5)]
    client.post(
        f"/api/v1/runs/{rid}/metrics:batch", headers=SDK, json={"run_id": rid, "seq": 1, "points": pts}
    )
    q = client.get(f"/api/v1/runs/{rid}/metrics?names=m&step_from=0&step_to=1&limit=3", headers=WRITE).json()
    assert [p[1] for p in q["series"]["m"]] == [0, 1]  # not [], not [0..4]


def test_ensure_project_concurrent_race(tmp_path):
    """Two registrations of the same project racing must both succeed with the
    same id — INSERT-ON-CONFLICT-first, not SELECT-then-INSERT (缺陷 16：the
    loser raised IntegrityError -> 500)."""
    import asyncio

    from gpuctl_server import store
    from gpuctl_server.db import Database

    async def run():
        db = Database(tmp_path / "t.db")
        await db.connect()
        try:
            a, b = await asyncio.gather(
                store.ensure_project(db, "shared"), store.ensure_project(db, "shared")
            )
            assert a == b
            rows = await db.fetchall("SELECT id FROM projects WHERE name=?", ("shared",))
            assert len(rows) == 1
            # same pattern for experiments (UNIQUE(project_id, name))
            a2, b2 = await asyncio.gather(
                store.ensure_experiment(db, a, "exp"), store.ensure_experiment(db, a, "exp")
            )
            assert a2 == b2
            rows = await db.fetchall("SELECT id FROM experiments WHERE name=?", ("exp",))
            assert len(rows) == 1
        finally:
            await db.close()

    asyncio.run(run())


def test_backup_filename_unique_per_call(client):
    """Two backups in the same second must not clobber each other (缺陷 17)."""
    from pathlib import Path

    r1 = client.post("/api/v1/admin/backup", headers=WRITE).json()
    r2 = client.post("/api/v1/admin/backup", headers=WRITE).json()
    assert r1["backup"] != r2["backup"]
    assert Path(r1["backup"]).is_file()
    assert Path(r2["backup"]).is_file()


def test_evaluation_job_and_checkpoint_recommendation(client):
    """v0.2: POST /checkpoints/{id}/evaluations queues an EVALUATE job; the reported
    result attaches to the evaluations table + checkpoint metadata; :recommend picks
    the best checkpoint by the primary metric."""
    import asyncio

    from gpuctl_common.models import ServerConfig, TokenEntry
    from gpuctl_server.ctx import AppCtx
    from gpuctl_server.gateway import _attach_eval_result
    from gpuctl_server.pubsub import PubSub

    # a run + checkpoint to evaluate
    rid = client.post("/api/v1/runs", headers=SDK,
                      json={"name": "tr", "project": "p"}).json()["id"]
    ck = client.post(f"/api/v1/runs/{rid}/checkpoints", headers=SDK,
                     json={"path": "/tmp/ck-10", "step": 10}).json()
    ck2 = client.post(f"/api/v1/runs/{rid}/checkpoints", headers=SDK,
                      json={"path": "/tmp/ck-20", "step": 20}).json()
    # primary metric for recommendation
    client.put("/api/v1/metric-definitions/acc", headers=WRITE,
               json={"name": "acc", "direction": "maximize", "is_primary": True})

    # queue two evaluations
    e1 = client.post(f"/api/v1/checkpoints/{ck['id']}/evaluations", headers=WRITE,
                     json={"command": ["python", "eval.py"], "suite": "s"}).json()
    e2 = client.post(f"/api/v1/checkpoints/{ck2['id']}/evaluations", headers=WRITE,
                     json={"command": ["python", "eval.py"], "suite": "s"}).json()
    assert e1["status"] == "QUEUED" and e1["checkpoint_id"] == ck["id"]
    assert e1["job_id"], "eval must create a job"
    job = client.get(f"/api/v1/jobs/{e1['job_id']}", headers=WRITE).json()
    assert job["type"] == "EVALUATE"
    assert job["env"]["GPUCTL_EVAL_CHECKPOINT"] == "/tmp/ck-10"
    # round-5 L2 + round-7 B1: eval job name must be run-aware (eval:<run>:step<N>)
    # AND carry an eval short-id suffix so repeat evals of the same checkpoint
    # get distinct names (the old "eval-10" collided across runs; a run-attempt-
    # only suffix still collided on repeat evals of one step).
    import re
    assert re.fullmatch(r"eval:tr:step10:[0-9A-Z]{8}", job["name"]), job["name"]

    # round-7 B1: a second eval of the SAME checkpoint must get a distinct job
    # name (the eval short-id suffix differs), so list_jobs can disambiguate.
    e3 = client.post(f"/api/v1/checkpoints/{ck['id']}/evaluations", headers=WRITE,
                     json={"command": ["python", "eval.py"], "suite": "s2"}).json()
    j3 = client.get(f"/api/v1/jobs/{e3['job_id']}", headers=WRITE).json()
    assert j3["name"] != job["name"], (j3["name"], job["name"])

    # unknown checkpoint -> 404
    assert client.post("/api/v1/checkpoints/ckpt_nope/evaluations", headers=WRITE,
                       json={"command": ["x"]}).status_code == 404

    # simulate the agent reporting results back through the gateway
    async def attach(eval_id, metrics):
        ev = client.get(f"/api/v1/evaluations/{eval_id}", headers=WRITE).json()
        ctx = AppCtx(config=ServerConfig(data_dir="/tmp", tokens=[
            TokenEntry(name="a", token="t", scope="write")]),
            db=client.app.state.ctx.db, bus=PubSub())
        await _attach_eval_result(ctx, ev["job_id"], {"metrics": metrics, "runtime_s": 1.0})

    asyncio.run(attach(e1["id"], {"acc": 0.80}))
    asyncio.run(attach(e2["id"], {"acc": 0.91}))

    # results挂回 evaluations + checkpoint metadata
    got1 = client.get(f"/api/v1/evaluations/{e1['id']}", headers=WRITE).json()
    assert got1["status"] == "SUCCEEDED" and got1["metrics"]["acc"] == 0.80
    ck_after = client.get(f"/api/v1/checkpoints/{ck2['id']}", headers=WRITE).json()
    assert ck_after["metadata"]["evaluation"]["metrics"]["acc"] == 0.91

    # recommendation prefers the higher-acc checkpoint (maximize)
    rec = client.get(f"/api/v1/checkpoints:recommend?run_id={rid}", headers=WRITE).json()
    assert rec["checkpoint_id"] == ck2["id"] and rec["value"] == 0.91
    assert rec["metric"] == "acc" and rec["direction"] == "maximize"


def test_checkpoint_ranking_refuses_incompatible_evaluation_protocols(client):
    import asyncio

    from gpuctl_server.gateway import _attach_eval_result

    rid = client.post(
        "/api/v1/runs", headers=SDK, json={"name": "protocols", "project": "p"}
    ).json()["id"]
    c1 = client.post(
        f"/api/v1/runs/{rid}/checkpoints", headers=SDK,
        json={"path": "/tmp/proto-1", "step": 1},
    ).json()
    c2 = client.post(
        f"/api/v1/runs/{rid}/checkpoints", headers=SDK,
        json={"path": "/tmp/proto-2", "step": 2},
    ).json()
    client.put(
        "/api/v1/metric-definitions/acc", headers=WRITE,
        json={"name": "acc", "direction": "maximize", "is_primary": True},
    )
    e1 = client.post(
        f"/api/v1/checkpoints/{c1['id']}/evaluations", headers=WRITE,
        json={"command": ["true"], "suite": "clean", "dataset": "test",
              "dataset_version": "v1"},
    ).json()
    e2 = client.post(
        f"/api/v1/checkpoints/{c2['id']}/evaluations", headers=WRITE,
        json={"command": ["true"], "suite": "debug", "dataset": "easy",
              "dataset_version": "v1"},
    ).json()
    ctx = client.app.state.ctx
    asyncio.run(_attach_eval_result(ctx, e1["job_id"], {"metrics": {"acc": 0.8}}))
    asyncio.run(_attach_eval_result(ctx, e2["job_id"], {"metrics": {"acc": 0.99}}))

    ambiguous = client.get(f"/api/v1/checkpoints:recommend?run_id={rid}", headers=WRITE)
    assert ambiguous.status_code == 422
    selected = client.get(
        f"/api/v1/checkpoints:recommend?run_id={rid}&suite=clean&dataset=test&dataset_version=v1",
        headers=WRITE,
    ).json()
    assert selected["checkpoint_id"] == c1["id"]
    assert selected["evaluation_protocol"] == {
        "suite": "clean", "dataset": "test", "dataset_version": "v1"
    }


def test_evaluation_rejects_checkpoint_path_shared_across_runs(client):
    """A physical path is mutable; two logical owners make evaluation unsafe."""
    r1 = client.post("/api/v1/runs", headers=SDK, json={"name": "one"}).json()
    r2 = client.post("/api/v1/runs", headers=SDK, json={"name": "two"}).json()
    shared = "/tmp/shared/checkpoint-10"
    c1 = client.post(
        f"/api/v1/runs/{r1['id']}/checkpoints",
        headers=SDK,
        json={"path": shared, "step": 10, "fingerprint": "old"},
    ).json()
    client.post(
        f"/api/v1/runs/{r2['id']}/checkpoints",
        headers=SDK,
        json={"path": shared, "step": 10, "fingerprint": "new"},
    )

    response = client.post(
        f"/api/v1/checkpoints/{c1['id']}/evaluations",
        headers=WRITE,
        json={"command": ["python", "evaluate.py"]},
    )

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "conflict"
    assert "run-scoped" in error["message"]
    assert error["details"]["path"] == shared
    assert {o["run_id"] for o in error["details"]["owners"]} == {r1["id"], r2["id"]}


def test_metric_definition_hierarchical_name(client):
    """Metrics are conventionally namespaced ("train/loss") — the PUT route
    must accept slashes ({name:path}), percent-encoded or raw."""
    r = client.put("/api/v1/metric-definitions/train%2Floss", headers=WRITE,
                   json={"name": "train/loss", "direction": "minimize", "is_primary": True})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "train/loss"
    defs = client.get("/api/v1/metric-definitions", headers=WRITE).json()
    assert any(d["name"] == "train/loss" and d["is_primary"] for d in defs)


def test_evaluation_inherits_training_job_context(client):
    """The EVALUATE job inherits the training job's working_dir/resources —
    the eval script lives next to the training script (found in live acceptance:
    eval jobs spawned with an empty working_dir and exit-2'd instantly)."""
    import asyncio

    job = client.post("/api/v1/jobs", headers=WRITE, json={
        "name": "train", "command": ["python", "train.py"],
        "working_dir": "/tmp/train-dir",
        "resources": {"gpu": 1, "cpu_only": False}}).json()
    rid = client.post("/api/v1/runs", headers=SDK, json={"name": "r"}).json()["id"]

    async def link():
        db = client.app.state.ctx.db
        await db.execute("UPDATE runs SET job_id=? WHERE id=?", (job["id"], rid))
    asyncio.run(link())

    ck = client.post(f"/api/v1/runs/{rid}/checkpoints", headers=SDK,
                     json={"path": "/tmp/ck-1", "step": 1}).json()
    ev = client.post(f"/api/v1/checkpoints/{ck['id']}/evaluations", headers=WRITE,
                     json={"command": ["python", "eval.py"]}).json()
    ejob = client.get(f"/api/v1/jobs/{ev['job_id']}", headers=WRITE).json()
    assert ejob["working_dir"] == "/tmp/train-dir"
    assert ejob["resources"]["gpu"] == 1 and not ejob["resources"]["cpu_only"]

    # explicit working_dir still wins over inheritance
    ev2 = client.post(f"/api/v1/checkpoints/{ck['id']}/evaluations", headers=WRITE,
                      json={"command": ["python", "eval.py"], "working_dir": "/elsewhere"}).json()
    ejob2 = client.get(f"/api/v1/jobs/{ev2['job_id']}", headers=WRITE).json()
    assert ejob2["working_dir"] == "/elsewhere"


def test_failed_eval_job_marks_evaluation_failed(client):
    """A FAILED EVALUATE job must not leave the evaluation QUEUED forever
    (found in live acceptance: eval stuck QUEUED after the job exit-2'd)."""
    import asyncio

    from gpuctl_server.ctx import AppCtx
    from gpuctl_server.gateway import _fail_evaluation
    from gpuctl_server.pubsub import PubSub

    rid = client.post("/api/v1/runs", headers=SDK, json={"name": "r"}).json()["id"]
    ck = client.post(f"/api/v1/runs/{rid}/checkpoints", headers=SDK,
                     json={"path": "/tmp/ck-1", "step": 1}).json()
    ev = client.post(f"/api/v1/checkpoints/{ck['id']}/evaluations", headers=WRITE,
                     json={"command": ["python", "eval.py"]}).json()
    assert ev["status"] == "QUEUED"

    async def fail():
        ctx = AppCtx(config=ServerConfig(data_dir="/tmp", tokens=[
            TokenEntry(name="a", token="t", scope="write")]),
            db=client.app.state.ctx.db, bus=PubSub())
        from gpuctl_common.enums import JobStatus
        await _fail_evaluation(ctx, ev["job_id"], JobStatus.FAILED)
    asyncio.run(fail())

    got = client.get(f"/api/v1/evaluations/{ev['id']}", headers=WRITE).json()
    assert got["status"] == "FAILED" and got["metrics"] == {}

    # a terminal evaluation is not re-marked by a late/duplicate status frame
    async def fail_again():
        ctx = AppCtx(config=ServerConfig(data_dir="/tmp", tokens=[
            TokenEntry(name="a", token="t", scope="write")]),
            db=client.app.state.ctx.db, bus=PubSub())
        from gpuctl_common.enums import JobStatus
        await _fail_evaluation(ctx, ev["job_id"], JobStatus.CANCELLED)
    asyncio.run(fail_again())
    assert client.get(f"/api/v1/evaluations/{ev['id']}", headers=WRITE).json()["status"] == "FAILED"


def test_runs_list_project_and_status_filters(client):
    """v0.2 web Runs page needs server-side project/status filtering."""
    r1 = client.post("/api/v1/runs", headers=SDK,
                     json={"name": "a", "project": "fp1"}).json()
    r2 = client.post("/api/v1/runs", headers=SDK,
                     json={"name": "b", "project": "fp2"}).json()
    client.post(f"/api/v1/runs/{r2['id']}/finish", headers=SDK, json={"status": "SUCCEEDED"})

    prjs = client.get("/api/v1/projects", headers=WRITE).json()
    pid1 = next(p["id"] for p in prjs if p["name"] == "fp1")

    by_project = client.get(f"/api/v1/runs?project_id={pid1}", headers=WRITE).json()
    assert [r["id"] for r in by_project] == [r1["id"]]

    finished = client.get("/api/v1/runs?status=SUCCEEDED", headers=WRITE).json()
    assert [r["id"] for r in finished] == [r2["id"]]

    running = client.get("/api/v1/runs?status=RUNNING", headers=WRITE).json()
    assert [r["id"] for r in running] == [r1["id"]]


def _seed_semantic_run(client, name, acc_points, *, primary="acc"):
    """Helper: create a run, register the primary metric, ingest metric points
    (which updates the run summary), and return the run id."""
    rid = client.post("/api/v1/runs", headers=SDK, json={"name": name, "project": "sp"}).json()["id"]
    client.put(f"/api/v1/metric-definitions/{primary}", headers=WRITE,
               json={"name": primary, "direction": "maximize", "is_primary": True})
    pts = [{"name": primary, "ts": 1000 + i, "value": v, "step": i} for i, v in enumerate(acc_points)]
    client.post(f"/api/v1/runs/{rid}/metrics:batch", headers=SDK,
                json={"run_id": rid, "seq": 1, "points": pts})
    return rid


def test_semantic_endpoints_diagnose_compare_best(client):
    """v0.3 semantic layer: diagnose_run / compare_runs / compare_checkpoints /
    get_best_checkpoint (via :recommend) return structured JSON + next_actions."""
    import asyncio

    from gpuctl_common.models import ServerConfig, TokenEntry
    from gpuctl_server.ctx import AppCtx
    from gpuctl_server.gateway import _attach_eval_result
    from gpuctl_server.pubsub import PubSub

    # two runs: r2 reaches a higher acc (0.91) than r1 (0.80)
    r1 = _seed_semantic_run(client, "run-a", [0.10, 0.30, 0.50, 0.80])
    r2 = _seed_semantic_run(client, "run-b", [0.20, 0.40, 0.60, 0.91])

    # checkpoints + evaluations on each (acc maximize)
    def ckpt(rid, step):
        return client.post(f"/api/v1/runs/{rid}/checkpoints", headers=SDK,
                           json={"path": f"/tmp/{rid}-{step}", "step": step}).json()
    c1 = ckpt(r1, 3)
    c2 = ckpt(r2, 3)
    e1 = client.post(f"/api/v1/checkpoints/{c1['id']}/evaluations", headers=WRITE,
                     json={"command": ["python", "eval.py"], "suite": "s"}).json()
    e2 = client.post(f"/api/v1/checkpoints/{c2['id']}/evaluations", headers=WRITE,
                     json={"command": ["python", "eval.py"], "suite": "s"}).json()

    async def attach(eval_id, metrics):
        ev = client.get(f"/api/v1/evaluations/{eval_id}", headers=WRITE).json()
        ctx = AppCtx(config=ServerConfig(data_dir="/tmp", tokens=[
            TokenEntry(name="a", token="t", scope="write")]),
            db=client.app.state.ctx.db, bus=PubSub())
        await _attach_eval_result(ctx, ev["job_id"], {"metrics": metrics, "runtime_s": 1.0})
    asyncio.run(attach(e1["id"], {"acc": 0.80}))
    asyncio.run(attach(e2["id"], {"acc": 0.91}))

    # diagnose_run: structured convergence + next_actions
    d = client.get(f"/api/v1/runs/{r2}/diagnosis", headers=WRITE).json()
    assert d["run_id"] == r2 and d["primary_metric"] == "acc"
    assert d["convergence"]["best"] == 0.91
    assert any(a["tool"] == "get_best_checkpoint" for a in d["next_actions"])

    # compare_runs: picks the higher-acc run as best
    cmp = client.get(f"/api/v1/runs/compare?ids={r1},{r2}", headers=WRITE).json()
    assert cmp["metric"] == "acc" and cmp["direction"] == "maximize"
    assert cmp["best_run_id"] == r2
    best_entry = next(e for e in cmp["runs"] if e["is_best"])
    assert best_entry["run_id"] == r2 and best_entry["best"] == 0.91

    # compare_checkpoints: picks c2 (acc 0.91 > 0.80)
    cc = client.get(f"/api/v1/checkpoints/compare?ids={c1['id']},{c2['id']}", headers=WRITE).json()
    assert cc["best_checkpoint_id"] == c2["id"]
    best_ckpt = next(e for e in cc["checkpoints"] if e["is_best"])
    assert best_ckpt["primary_value"] == 0.91

    # get_best_checkpoint via existing :recommend (refactored to shared fn) still works
    rec = client.get(f"/api/v1/checkpoints:recommend?run_id={r2}", headers=WRITE).json()
    assert rec["checkpoint_id"] == c2["id"] and rec["value"] == 0.91

    # 404 when run missing
    assert client.get("/api/v1/runs/run_nope/diagnosis", headers=WRITE).status_code == 404


def test_semantic_explain_failure(client):
    """explain_failure: an OOM event + matching log line -> structured cause."""
    import asyncio

    from gpuctl_common.enums import EventSeverity, EventType, JobStatus
    from gpuctl_common.models import Event, ServerConfig, TokenEntry
    from gpuctl_server import detector, store
    from gpuctl_server.ctx import AppCtx
    from gpuctl_server.pubsub import PubSub

    # a job that fails with an OOM log line
    job = client.post("/api/v1/jobs", headers=WRITE,
                      json={"name": "boom", "command": ["python", "train.py"],
                            "working_dir": "/tmp", "resources": {"gpu": 1}}).json()
    rid = client.post("/api/v1/runs", headers=SDK,
                      json={"name": "boom-run", "project": "fp1"}).json()["id"]

    async def seed():
        ctx = AppCtx(config=ServerConfig(data_dir="/tmp", tokens=[
            TokenEntry(name="a", token="t", scope="write")]),
            db=client.app.state.ctx.db, bus=PubSub())
        db = ctx.db
        # link the run to the job (RunCreateRequest has no job_id field — the
        # scheduler normally sets it; replicate that link for the test)
        await db.execute("UPDATE runs SET job_id=? WHERE id=?", (job["id"], rid))
        # mark the job failed with an exit code + reason
        await store.update_job_status(db, job["id"], JobStatus.FAILED,
                                      exit_code=1, failure_reason="oom",
                                      finished_at=1_000_000)
        # a log line the pattern matcher should catch
        await store.append_logs_once(db, job["id"], "stderr", 0,
                                     ["Traceback...", "RuntimeError: CUDA out of memory"])
        # the EventDetector-classified OOM event
        await detector.emit(db, ctx.bus, Event(
            type=EventType.OOM, severity=EventSeverity.CRITICAL, run_id=rid,
            job_id=job["id"], message="CUDA out of memory"))
    asyncio.run(seed())

    # mark the run failed so the retry next_action fires
    client.post(f"/api/v1/runs/{rid}/finish", headers=SDK, json={"status": "FAILED"})

    e = client.get(f"/api/v1/runs/{rid}/failure", headers=WRITE).json()
    assert "OOM" in e["likely_cause"]
    assert any("batch size" in f.lower() for f in e["suggested_fixes"])
    # Fix B: OOM must NOT suggest retry_job (it reuses the stored command and
    # re-fails identically — CLAUDE.md says fix the config first). Instead it
    # hands the agent the old command as a base for a fresh submit_job.
    assert not any(a["tool"] == "retry_job" for a in e["next_actions"]), \
        "OOM must not blind-suggest retry_job (unchanged retry re-fails)"
    submit_na = next(a for a in e["next_actions"] if a["tool"] == "submit_job")
    assert submit_na["args"]["command"] == ["python", "train.py"]
    assert submit_na["args"]["working_dir"] == "/tmp"
    assert "re-fails" in submit_na["reason"].lower() or "fix" in submit_na["reason"].lower()
    assert any("exit_code=1" in ev for ev in e["evidence"])


def test_generic_failure_does_not_blind_retry(client):
    """Unknown deterministic failures need log inspection, not unchanged retry."""
    import asyncio

    from gpuctl_common.enums import JobStatus
    from gpuctl_server import store

    job = client.post(
        "/api/v1/jobs",
        headers=WRITE,
        json={"name": "bad-command", "command": ["python", "missing.py"], "working_dir": "/tmp"},
    ).json()
    run = client.post("/api/v1/runs", headers=SDK, json={"name": "bad-run"}).json()

    async def seed():
        db = client.app.state.ctx.db
        await db.execute("UPDATE runs SET job_id=? WHERE id=?", (job["id"], run["id"]))
        await store.update_job_status(
            db,
            job["id"],
            JobStatus.FAILED,
            exit_code=2,
            failure_reason="EXIT_CODE_2",
            finished_at=1_000_000,
        )
        await store.append_logs_once(db, job["id"], "stderr", 0, ["missing.py: no such file"])

    asyncio.run(seed())
    client.post(f"/api/v1/runs/{run['id']}/finish", headers=SDK, json={"status": "FAILED"})

    explanation = client.get(f"/api/v1/runs/{run['id']}/failure", headers=WRITE).json()
    assert explanation["suggested_fixes"]
    assert not any(a["tool"] == "retry_job" for a in explanation["next_actions"])
    tail = next(a for a in explanation["next_actions"] if a["tool"] == "tail_logs")
    assert tail["args"] == {"job_id": job["id"], "stream": "stderr", "tail": 200}


def test_compare_runs_prefers_eval_over_training_best(client):
    """Regression (Fix A): compare_runs ranked runs by the training-run best,
    ignoring SUCCEEDED checkpoint evaluations — so it could crown a run that
    overfits late over one whose heldout eval is genuinely better. It must prefer
    eval results (mirroring get_best_checkpoint), falling back to training best
    only when no evaluation exists."""
    import asyncio

    from gpuctl_common.models import ServerConfig, TokenEntry
    from gpuctl_server.ctx import AppCtx
    from gpuctl_server.gateway import _attach_eval_result
    from gpuctl_server.pubsub import PubSub

    # r1: training best 0.91 (step 3) but heldout eval only 0.70 (overfits late)
    # r2: training best 0.80 (step 3) but heldout eval 0.85 (generalizes better)
    r1 = _seed_semantic_run(client, "overfit-late", [0.10, 0.30, 0.50, 0.91])
    r2 = _seed_semantic_run(client, "generalizes", [0.10, 0.30, 0.60, 0.80])

    def ckpt(rid, step):
        return client.post(f"/api/v1/runs/{rid}/checkpoints", headers=SDK,
                           json={"path": f"/tmp/{rid}-{step}", "step": step}).json()
    e1 = client.post(f"/api/v1/checkpoints/{ckpt(r1, 3)['id']}/evaluations", headers=WRITE,
                     json={"command": ["python", "eval.py"], "suite": "s"}).json()
    e2 = client.post(f"/api/v1/checkpoints/{ckpt(r2, 3)['id']}/evaluations", headers=WRITE,
                     json={"command": ["python", "eval.py"], "suite": "s"}).json()

    async def attach(eval_id, metrics):
        ev = client.get(f"/api/v1/evaluations/{eval_id}", headers=WRITE).json()
        ctx = AppCtx(config=ServerConfig(data_dir="/tmp", tokens=[
            TokenEntry(name="a", token="t", scope="write")]),
            db=client.app.state.ctx.db, bus=PubSub())
        await _attach_eval_result(ctx, ev["job_id"], {"metrics": metrics, "runtime_s": 1.0})
    asyncio.run(attach(e1["id"], {"acc": 0.70}))
    asyncio.run(attach(e2["id"], {"acc": 0.85}))

    cmp = client.get(f"/api/v1/runs/compare?ids={r1},{r2}", headers=WRITE).json()
    # eval-preference: r2 (eval 0.85) beats r1 (eval 0.70) despite r1's higher
    # training best (0.91) — the old code would have wrongly crowned r1.
    assert cmp["best_run_id"] == r2
    r2_entry = next(e for e in cmp["runs"] if e["run_id"] == r2)
    assert r2_entry["best"] == 0.85 and r2_entry["is_best"]


def test_diagnose_run_surfaces_eval_best_fields_no_auto_overfit(client):
    """Regression (Fix D, revised round 5): diagnose_run must surface the
    heldout-eval lens (eval_best/eval_best_step) alongside the training lens
    so the agent can reason about overfit / early-stop. It must NOT auto-emit
    an OVERFITTING warning from a brittle eval_best_step < best_step heuristic
    — that false-positives on healthy runs whose eval peaked early and
    false-negatives when the in-training eval stream itself degrades (a
    correct signal needs train-vs-eval trajectory comparison, deferred to the
    EventDetector). Here a healthy-ish run has training best 0.91 @ step 3 and
    heldout eval best 0.95 @ step 1: the fields are surfaced, no spurious
    overfit warning fires."""
    import asyncio

    from gpuctl_common.models import ServerConfig, TokenEntry
    from gpuctl_server.ctx import AppCtx
    from gpuctl_server.gateway import _attach_eval_result
    from gpuctl_server.pubsub import PubSub

    # training keeps improving to step 3 (best 0.91 @ step 3), heldout eval
    # peaked at step 1 (0.95) then fell to 0.70 at step 3.
    rid = _seed_semantic_run(client, "overfit", [0.10, 0.50, 0.70, 0.91])

    def ckpt(step):
        return client.post(f"/api/v1/runs/{rid}/checkpoints", headers=SDK,
                           json={"path": f"/tmp/{rid}-{step}", "step": step}).json()
    e1 = client.post(f"/api/v1/checkpoints/{ckpt(1)['id']}/evaluations", headers=WRITE,
                     json={"command": ["python", "eval.py"], "suite": "s"}).json()
    e2 = client.post(f"/api/v1/checkpoints/{ckpt(3)['id']}/evaluations", headers=WRITE,
                     json={"command": ["python", "eval.py"], "suite": "s"}).json()

    async def attach(eval_id, metrics):
        ev = client.get(f"/api/v1/evaluations/{eval_id}", headers=WRITE).json()
        ctx = AppCtx(config=ServerConfig(data_dir="/tmp", tokens=[
            TokenEntry(name="a", token="t", scope="write")]),
            db=client.app.state.ctx.db, bus=PubSub())
        await _attach_eval_result(ctx, ev["job_id"], {"metrics": metrics, "runtime_s": 1.0})
    asyncio.run(attach(e1["id"], {"acc": 0.95}))
    asyncio.run(attach(e2["id"], {"acc": 0.70}))

    d = client.get(f"/api/v1/runs/{rid}/diagnosis", headers=WRITE).json()
    conv = d["convergence"]
    # training lens unchanged
    assert conv["best"] == 0.91 and conv["best_step"] == 3
    # heldout-eval lens surfaced as DATA for the agent to reason with
    assert conv["eval_best"] == 0.95 and conv["eval_best_step"] == 1
    # NO spurious auto-overfit warning (the brittle heuristic was removed;
    # correct detection is the EventDetector's job, not a step-compare)
    assert not any(w.get("type") == "OVERFITTING"
                   or "overfit" in w.get("message", "").lower()
                   for w in d["health_warnings"]), \
        "diagnose_run must not auto-emit a brittle OVERFITTING warning"


def test_get_best_checkpoint_tie_prefers_healthy_run(client):
    """Regression (round-5 M1): under an exact primary-value tie across runs,
    get_best_checkpoint(experiment_id=) used to return whichever it hit first —
    which, in the round-5 sim, was the OVERFITTING run's checkpoint. It must
    prefer the checkpoint from a healthier run (no OVERFITTING_SUSPECTED event)
    AND surface the tie (tied_checkpoint_ids) so the agent isn't silently
    steered toward a degraded run."""
    import asyncio

    from gpuctl_common.enums import EventSeverity, EventType
    from gpuctl_common.models import Event, ServerConfig, TokenEntry
    from gpuctl_server import detector
    from gpuctl_server.ctx import AppCtx
    from gpuctl_server.gateway import _attach_eval_result
    from gpuctl_server.pubsub import PubSub

    # two runs in one experiment, each with a step-10 checkpoint evaluated to
    # the SAME acc (0.90) -> an exact tie on the primary metric.
    client.put("/api/v1/metric-definitions/acc", headers=WRITE,
               json={"name": "acc", "direction": "maximize", "is_primary": True})
    a = client.post("/api/v1/runs", headers=SDK,
                    json={"name": "tie-healthy", "project": "m1", "experiment": "tie"}).json()["id"]
    b = client.post("/api/v1/runs", headers=SDK,
                    json={"name": "tie-overfit", "project": "m1", "experiment": "tie"}).json()["id"]

    def ckpt(rid):
        return client.post(f"/api/v1/runs/{rid}/checkpoints", headers=SDK,
                           json={"path": f"/tmp/{rid}-10", "step": 10}).json()
    ca, cb = ckpt(a), ckpt(b)
    ea = client.post(f"/api/v1/checkpoints/{ca['id']}/evaluations", headers=WRITE,
                     json={"command": ["python", "eval.py"], "suite": "s"}).json()
    eb = client.post(f"/api/v1/checkpoints/{cb['id']}/evaluations", headers=WRITE,
                     json={"command": ["python", "eval.py"], "suite": "s"}).json()

    async def attach(eval_id, metrics):
        ev = client.get(f"/api/v1/evaluations/{eval_id}", headers=WRITE).json()
        ctx = AppCtx(config=ServerConfig(data_dir="/tmp", tokens=[
            TokenEntry(name="a", token="t", scope="write")]),
            db=client.app.state.ctx.db, bus=PubSub())
        await _attach_eval_result(ctx, ev["job_id"], {"metrics": metrics, "runtime_s": 1.0})
    asyncio.run(attach(ea["id"], {"acc": 0.90}))
    asyncio.run(attach(eb["id"], {"acc": 0.90}))  # identical -> tie

    # mark run b (tie-overfit) with an OVERFITTING_SUSPECTED event
    async def mark_overfit():
        ctx = AppCtx(config=ServerConfig(data_dir="/tmp", tokens=[
            TokenEntry(name="a", token="t", scope="write")]),
            db=client.app.state.ctx.db, bus=PubSub())
        await detector.emit(ctx.db, ctx.bus, Event(
            type=EventType.OVERFITTING_SUSPECTED, severity=EventSeverity.WARNING,
            run_id=b, message="train loss falling but eval/loss rose"))
    asyncio.run(mark_overfit())

    # find the experiment id (run carries experiment_id)
    ra = client.get(f"/api/v1/runs/{a}", headers=WRITE).json()
    exp_id = ra.get("experiment_id")
    assert exp_id, "run must be linked to an experiment"

    rec = client.get(f"/api/v1/checkpoints:recommend?experiment_id={exp_id}",
                     headers=WRITE).json()
    # winner is the HEALTHY run's checkpoint, NOT the overfit run's
    assert rec["checkpoint_id"] == ca["id"], rec
    assert rec["run_id"] == a
    # the tie is surfaced so an agent can see the overfit run was tied
    assert cb["id"] in rec.get("tied_checkpoint_ids", []), rec
    assert rec["source"] == "evaluation", rec  # eval path, not training fallback


def test_get_best_checkpoint_marks_training_fallback_source(client):
    """Regression (round-7 B3): when get_best_checkpoint falls back to the
    training-run best (no SUCCEEDED checkpoint eval), the result must say so
    via source='training_fallback' — otherwise a researcher could mistake an
    in-training value for a heldout one."""
    rid = _seed_semantic_run(client, "nofallback", [0.10, 0.30, 0.50, 0.91])
    # checkpoint at the best step (3) so the training-best fallback resolves
    client.post(f"/api/v1/runs/{rid}/checkpoints", headers=SDK,
                json={"path": f"/tmp/{rid}-3", "step": 3}).json()
    rec = client.get(f"/api/v1/checkpoints:recommend?run_id={rid}", headers=WRITE).json()
    assert rec["source"] == "training_fallback", rec
    assert rec["value"] == 0.91  # training-run best, not a heldout eval


def _ctx(client):
    """Build an AppCtx over the test client's live db (for direct SQL linkage)."""
    from gpuctl_common.models import ServerConfig, TokenEntry
    from gpuctl_server.ctx import AppCtx
    from gpuctl_server.pubsub import PubSub

    return AppCtx(config=ServerConfig(data_dir="/tmp",
                tokens=[TokenEntry(name="a", token="t", scope="write")]),
                db=client.app.state.ctx.db, bus=PubSub())


def _link_run_to_job(client, job_id, run_id):
    import asyncio

    async def go():
        await _ctx(client).db.execute(
            "UPDATE runs SET job_id=? WHERE id=?", (job_id, run_id))
    asyncio.run(go())


def test_diagnose_convergence_short_improving_run_not_stalled(client):
    """Regression (bugs _is_stalled/_is_improving): a short strictly-decreasing
    run (latest==best) must NOT be flagged stalled. round-7 B2/L1: the trend
    threshold was lowered 5->4, so a 4-point strictly-decreasing series now
    reports trend 'decreasing' -> improving=True (still hitting new bests),
    stalled=False. (Previously <5 pts -> 'unknown' -> improving=None.)"""
    client.put("/api/v1/metric-definitions/eval/loss", headers=WRITE,
               json={"name": "eval/loss", "direction": "minimize", "is_primary": True})
    rid = client.post("/api/v1/runs", headers=SDK, json={"name": "short", "project": "p"}).json()["id"]
    pts = [{"name": "eval/loss", "ts": 1000 + i, "value": v, "step": i}
           for i, v in enumerate([1.13, 0.56, 0.33, 0.20])]
    client.post(f"/api/v1/runs/{rid}/metrics:batch", headers=SDK,
                json={"run_id": rid, "seq": 1, "points": pts})
    conv = client.get(f"/api/v1/runs/{rid}/diagnosis", headers=WRITE).json()["convergence"]
    assert conv["best"] == 0.20 and conv["latest"] == 0.20  # latest IS the best
    assert conv["improving"] is True, "4-pt strictly-decreasing (minimize) is improving"
    assert conv["stalled"] is False, "latest==best on an improving run is NOT stalled"


def test_diagnose_3pt_series_still_unknown(client):
    """Complement to the 4-pt case: a 3-point series is still below the trend
    threshold (4) -> 'unknown' -> improving=None. Guards the lower bound of
    the round-7 B2/L1 threshold change so we don't over-judge tiny series."""
    client.put("/api/v1/metric-definitions/eval/loss", headers=WRITE,
               json={"name": "eval/loss", "direction": "minimize", "is_primary": True})
    rid = client.post("/api/v1/runs", headers=SDK, json={"name": "tiny", "project": "p"}).json()["id"]
    pts = [{"name": "eval/loss", "ts": 1000 + i, "value": v, "step": i}
           for i, v in enumerate([1.13, 0.56, 0.33])]
    client.post(f"/api/v1/runs/{rid}/metrics:batch", headers=SDK,
                json={"run_id": rid, "seq": 1, "points": pts})
    conv = client.get(f"/api/v1/runs/{rid}/diagnosis", headers=WRITE).json()["convergence"]
    assert conv["improving"] is None, "<4 pts -> trend 'unknown' -> improving=None"


def test_diagnose_stalled_only_when_flat_long_run(client):
    """Regression (_is_stalled): with >5 points a steadily improving run
    (latest==best) is NOT stalled (trend 'decreasing'); only a flat run is."""
    client.put("/api/v1/metric-definitions/eval/loss", headers=WRITE,
               json={"name": "eval/loss", "direction": "minimize", "is_primary": True})

    def seed(name, vals):
        rid = client.post("/api/v1/runs", headers=SDK, json={"name": name, "project": "p"}).json()["id"]
        pts = [{"name": "eval/loss", "ts": 1000 + i, "value": v, "step": i}
               for i, v in enumerate(vals)]
        client.post(f"/api/v1/runs/{rid}/metrics:batch", headers=SDK,
                    json={"run_id": rid, "seq": 1, "points": pts})
        return rid

    flat = seed("flat", [0.20] * 8)          # trend 'stable' -> stalled True
    dec = seed("dec", [1.0, 0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3])  # decreasing, latest==best

    cf = client.get(f"/api/v1/runs/{flat}/diagnosis", headers=WRITE).json()["convergence"]
    cd = client.get(f"/api/v1/runs/{dec}/diagnosis", headers=WRITE).json()["convergence"]
    assert cf["stalled"] is True, "flat plateau -> stalled"
    assert cd["stalled"] is False, "still decreasing (latest==best) -> NOT stalled"
    assert cd["improving"] is True


def test_list_runs_filters_by_job_id(client):
    """Regression (bug): GET /runs?job_id= was silently ignored, returning all
    runs — agents mapping job->run got the wrong run. Now it filters."""
    j1 = client.post("/api/v1/jobs", headers=WRITE, json={"name": "j1", "command": ["true"]}).json()
    j2 = client.post("/api/v1/jobs", headers=WRITE, json={"name": "j2", "command": ["true"]}).json()
    r1 = client.post("/api/v1/runs", headers=SDK, json={"name": "r1", "project": "p"}).json()["id"]
    r2 = client.post("/api/v1/runs", headers=SDK, json={"name": "r2", "project": "p"}).json()["id"]
    _link_run_to_job(client, j1["id"], r1)
    _link_run_to_job(client, j2["id"], r2)

    got = client.get(f"/api/v1/runs?job_id={j1['id']}", headers=WRITE).json()
    assert [r["id"] for r in got] == [r1], "job_id filter must return only that job's run"
    all_ids = {r["id"] for r in client.get("/api/v1/runs?limit=50", headers=WRITE).json()}
    assert {r1, r2} <= all_ids


def test_metric_def_single_primary_enforced(client):
    """Regression: setting a new is_primary=true used to leave the old one primary
    too, so _primary silently picked an arbitrary metric. Now PUT clears others."""
    client.put("/api/v1/metric-definitions/a", headers=WRITE,
               json={"name": "a", "direction": "maximize", "is_primary": True})
    client.put("/api/v1/metric-definitions/b", headers=WRITE,
               json={"name": "b", "direction": "minimize", "is_primary": True})
    defs = client.get("/api/v1/metric-definitions", headers=WRITE).json()
    primaries = [d for d in defs if d["is_primary"]]
    assert len(primaries) == 1 and primaries[0]["name"] == "b"


def test_primary_metric_scope_inheritance_and_clear(client):
    """Experiment overrides project, project overrides global; clearing restores
    inheritance without mutating global metric metadata."""
    client.put("/api/v1/metric-definitions/loss", headers=WRITE,
               json={"name": "loss", "direction": "minimize", "is_primary": True})
    client.put("/api/v1/metric-definitions/acc", headers=WRITE,
               json={"name": "acc", "direction": "maximize", "is_primary": False})
    project = client.post("/api/v1/projects", headers=WRITE, json={"name": "scope-p"}).json()
    experiment = client.post(
        "/api/v1/experiments", headers=WRITE,
        json={"project_id": project["id"], "name": "scope-e"},
    ).json()

    selected = client.put(
        "/api/v1/primary-metric", headers=WRITE,
        json={"metric": "acc", "project_id": project["id"]},
    ).json()
    assert selected == {
        "metric": "acc", "scope": "project", "scope_id": project["id"],
        "inherited": False,
    }
    defs = client.get(
        f"/api/v1/metric-definitions?experiment_id={experiment['id']}", headers=WRITE
    ).json()
    primary = next(d for d in defs if d["is_primary"])
    assert primary["name"] == "acc"
    assert primary["primary_scope"] == "project"
    assert primary["primary_scope_id"] == project["id"]
    assert primary["primary_inherited"] is True

    # Metadata edits must not accidentally promote the scoped primary globally.
    patched = client.patch(
        "/api/v1/metric-definitions/acc", headers=WRITE,
        json={"display_name": "Accuracy"},
    ).json()
    assert patched["display_name"] == "Accuracy"
    global_primary = next(
        d for d in client.get("/api/v1/metric-definitions", headers=WRITE).json()
        if d["is_primary"]
    )
    assert global_primary["name"] == "loss"

    client.put(
        "/api/v1/primary-metric", headers=WRITE,
        json={"metric": "loss", "experiment_id": experiment["id"]},
    )
    defs = client.get(
        f"/api/v1/metric-definitions?experiment_id={experiment['id']}", headers=WRITE
    ).json()
    primary = next(d for d in defs if d["is_primary"])
    assert primary["name"] == "loss" and primary["primary_scope"] == "experiment"
    assert primary["primary_inherited"] is False

    cleared = client.put(
        "/api/v1/primary-metric", headers=WRITE,
        json={"metric": None, "experiment_id": experiment["id"]},
    ).json()
    assert cleared["metric"] == "acc" and cleared["scope"] == "project"
    assert cleared["inherited"] is True

    assert client.put(
        "/api/v1/primary-metric", headers=WRITE,
        json={"metric": "unknown", "project_id": project["id"]},
    ).status_code == 404
    assert client.get(
        f"/api/v1/metric-definitions?project_id={project['id']}"
        f"&experiment_id={experiment['id']}", headers=WRITE,
    ).status_code == 422

    # Scope rows cannot outlive their owners.
    assert client.delete(
        f"/api/v1/experiments/{experiment['id']}", headers=WRITE
    ).status_code == 200
    assert client.delete(f"/api/v1/projects/{project['id']}", headers=WRITE).status_code == 200

    import asyncio

    async def assert_cascade():
        assert await _ctx(client).db.fetchone(
            "SELECT project_id FROM project_primary_metrics WHERE project_id=?",
            (project["id"],),
        ) is None

    asyncio.run(assert_cascade())


def test_semantics_use_most_specific_common_primary_scope(client):
    """One run uses experiment scope; cross-experiment uses common project;
    cross-project falls back to the globally comparable default."""
    client.put("/api/v1/metric-definitions/loss", headers=WRITE,
               json={"name": "loss", "direction": "minimize", "is_primary": True})
    client.put("/api/v1/metric-definitions/acc", headers=WRITE,
               json={"name": "acc", "direction": "maximize", "is_primary": False})

    def make_run(name, project, experiment, acc, loss):
        run = client.post(
            "/api/v1/runs", headers=SDK,
            json={"name": name, "project": project, "experiment": experiment},
        ).json()
        points = [
            {"name": "acc", "ts": 1000, "value": acc, "step": 1},
            {"name": "loss", "ts": 1001, "value": loss, "step": 1},
        ]
        client.post(
            f"/api/v1/runs/{run['id']}/metrics:batch", headers=SDK,
            json={"run_id": run["id"], "seq": 1, "points": points},
        )
        return client.get(f"/api/v1/runs/{run['id']}", headers=WRITE).json()

    a1 = make_run("a1", "scope-a", "e1", 0.70, 0.20)
    a2 = make_run("a2", "scope-a", "e2", 0.90, 0.80)
    a1b = make_run("a1b", "scope-a", "e1", 0.10, 0.10)
    b1 = make_run("b1", "scope-b", "e3", 0.99, 0.05)

    client.put("/api/v1/primary-metric", headers=WRITE,
               json={"metric": "acc", "project_id": a1["project_id"]})
    client.put("/api/v1/primary-metric", headers=WRITE,
               json={"metric": "loss", "experiment_id": a1["experiment_id"]})
    client.put("/api/v1/primary-metric", headers=WRITE,
               json={"metric": "acc", "project_id": b1["project_id"]})

    assert client.get(
        f"/api/v1/runs/{a1['id']}/diagnosis", headers=WRITE
    ).json()["primary_metric"] == "loss"
    assert client.get(
        f"/api/v1/runs/{a2['id']}/diagnosis", headers=WRITE
    ).json()["primary_metric"] == "acc"

    same_experiment = client.get(
        f"/api/v1/runs/compare?ids={a1['id']},{a1b['id']}", headers=WRITE
    ).json()
    assert same_experiment["metric"] == "loss"
    assert same_experiment["best_run_id"] == a1b["id"]
    for run in (a1, a1b):
        client.post(
            f"/api/v1/runs/{run['id']}/checkpoints", headers=SDK,
            json={"path": f"/tmp/{run['id']}-1", "step": 1},
        )
    recommendation = client.get(
        f"/api/v1/checkpoints:recommend?experiment_id={a1['experiment_id']}",
        headers=WRITE,
    ).json()
    assert recommendation["metric"] == "loss"
    assert recommendation["run_id"] == a1b["id"]

    same_project = client.get(
        f"/api/v1/runs/compare?ids={a1['id']},{a2['id']}", headers=WRITE
    ).json()
    assert same_project["metric"] == "acc"
    assert same_project["best_run_id"] == a2["id"]

    cross_project = client.get(
        f"/api/v1/runs/compare?ids={a2['id']},{b1['id']}", headers=WRITE
    ).json()
    assert cross_project["metric"] == "loss"
    assert cross_project["best_run_id"] == b1["id"]


def test_get_job_returns_run_id(client):
    """Regression: Job had no run_id, so an agent with a job id (from submit_job's
    TaskHandle) could not reach the run without a separate list. get_job now joins
    runs and returns run_id."""
    job = client.post("/api/v1/jobs", headers=WRITE, json={"name": "j", "command": ["true"]}).json()
    rid = client.post("/api/v1/runs", headers=SDK, json={"name": "r", "project": "p"}).json()["id"]
    _link_run_to_job(client, job["id"], rid)
    got = client.get(f"/api/v1/jobs/{job['id']}", headers=WRITE).json()
    assert got["run_id"] == rid
    # a job with no run -> None, not a crash
    lone = client.post("/api/v1/jobs", headers=WRITE, json={"name": "lone", "command": ["true"]}).json()
    assert client.get(f"/api/v1/jobs/{lone['id']}", headers=WRITE).json()["run_id"] is None


def test_retry_increments_attempt(client):
    """Requeue does not consume an attempt; only an actual dispatch does."""
    import asyncio

    from gpuctl_common.enums import JobStatus
    from gpuctl_server import store

    job = client.post("/api/v1/jobs", headers=WRITE, json={"name": "j", "command": ["true"]}).json()

    async def fail():
        await store.update_job_status(_ctx(client).db, job["id"], JobStatus.FAILED,
                                      exit_code=1, finished_at=1_000_000)
    asyncio.run(fail())

    r1 = client.post(f"/api/v1/jobs/{job['id']}/retry", headers=WRITE).json()
    assert r1["attempt"] == 0
    asyncio.run(fail())  # re-fail to allow a second retry
    r2 = client.post(f"/api/v1/jobs/{job['id']}/retry", headers=WRITE).json()
    assert r2["attempt"] == 0


def test_log_ingest_cursor_tracks_last_line(tmp_path):
    """Restart seeding must continue after the last stored line, not batch start."""
    import asyncio

    from gpuctl_common.models import JobSubmit
    from gpuctl_server import store
    from gpuctl_server.db import Database

    async def run():
        db = Database(tmp_path / "cursor.db")
        await db.connect()
        try:
            job = await store.create_job(db, JobSubmit(name="j", command=["true"]))
            assert await store.append_logs_once(db, job.id, "stdout", 1, ["a"] * 200)
            assert await store.append_logs_once(db, job.id, "stdout", 201, ["b"] * 200)
            row = await db.fetchone(
                "SELECT seq FROM ingest_cursors WHERE stream=?", (f"logs:{job.id}:stdout",)
            )
            assert row == {"seq": 400}
            assert await store.append_logs_once(db, job.id, "stdout", 401, ["c"] * 10)
            count = await db.fetchone(
                "SELECT COUNT(*) AS n, MAX(seq) AS max_seq FROM log_lines WHERE job_id=?",
                (job.id,),
            )
            assert count == {"n": 410, "max_seq": 410}
        finally:
            await db.close()

    asyncio.run(run())


def test_metric_primary_is_atomic_under_concurrency(tmp_path):
    import asyncio

    from gpuctl_common.enums import MetricDirection, MetricScope
    from gpuctl_common.models import MetricDefinition
    from gpuctl_server import store
    from gpuctl_server.db import Database

    async def run():
        db = Database(tmp_path / "primary.db")
        await db.connect()
        try:
            await asyncio.gather(
                store.upsert_metric_def(db, MetricDefinition(
                    name="eval/a", direction=MetricDirection.MAXIMIZE,
                    scope=MetricScope.EVAL, is_primary=True)),
                store.upsert_metric_def(db, MetricDefinition(
                    name="eval/b", direction=MetricDirection.MINIMIZE,
                    scope=MetricScope.EVAL, is_primary=True)),
            )
            defs = await store.list_metric_defs(db)
            assert len([m for m in defs if m.is_primary]) == 1
        finally:
            await db.close()

    asyncio.run(run())


def test_primary_scope_schema_migrates_without_changing_global_default(tmp_path):
    import asyncio
    import sqlite3

    from gpuctl_server import store
    from gpuctl_server.db import Database

    path = tmp_path / "v3.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE metric_definitions (name TEXT PRIMARY KEY, display_name TEXT DEFAULT '', "
        "direction TEXT, scope TEXT DEFAULT 'train', is_primary INTEGER NOT NULL DEFAULT 0, "
        "unit TEXT DEFAULT '', created_at INTEGER NOT NULL DEFAULT 0)"
    )
    conn.execute(
        "INSERT INTO metric_definitions(name,direction,scope,is_primary,created_at) "
        "VALUES ('legacy/acc','maximize','eval',1,123)"
    )
    conn.commit()
    conn.close()

    async def run():
        db = Database(path)
        await db.connect()
        try:
            selected = await store.primary_metric_selection(db)
            assert selected.metric == "legacy/acc" and selected.scope == "global"
            versions = await db.fetchall("SELECT version FROM schema_migrations ORDER BY version")
            assert [row["version"] for row in versions] == [1, 2, 3, 4]
            assert await db.fetchone(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name='project_primary_metrics'"
            ) == {"name": "project_primary_metrics"}
        finally:
            await db.close()

    asyncio.run(run())


def test_dispatch_timeout_survives_server_restart(tmp_path):
    import asyncio

    from gpuctl_common.enums import JobStatus
    from gpuctl_common.models import JobSubmit, ServerConfig
    from gpuctl_common.timeutil import now_ms
    from gpuctl_server import store
    from gpuctl_server.ctx import AppCtx
    from gpuctl_server.db import Database
    from gpuctl_server.pubsub import PubSub
    from gpuctl_server.scheduler import DISPATCH_ACK_TIMEOUT_S, Scheduler

    async def run():
        db = Database(tmp_path / "dispatch.db")
        await db.connect()
        try:
            job = await store.create_job(db, JobSubmit(name="j", command=["true"]))
            await store.update_job_status(
                db, job.id, JobStatus.DISPATCHING,
                dispatch_sent_at=now_ms() - int((DISPATCH_ACK_TIMEOUT_S + 1) * 1000),
            )
            # Fresh AppCtx models a server restart: no process-local timer exists.
            ctx = AppCtx(config=ServerConfig(data_dir=str(tmp_path)), db=db, bus=PubSub())
            await Scheduler(ctx)._check_dispatch_timeouts()
            assert (await store.get_job(db, job.id)).status == JobStatus.QUEUED
        finally:
            await db.close()

    asyncio.run(run())


def test_reconcile_adopts_dispatching_process_after_server_restart(tmp_path):
    """A process may start before its RUNNING ACK reaches the server. Reconcile
    must adopt it instead of letting the dispatch timeout launch a duplicate."""
    import asyncio

    from gpuctl_common.enums import JobStatus, RunSource, RunStatus
    from gpuctl_common.models import HardwareInfo, JobSubmit, ServerConfig
    from gpuctl_common.ws import ReconcileMsg
    from gpuctl_server import store
    from gpuctl_server.ctx import AppCtx
    from gpuctl_server.db import Database
    from gpuctl_server.gateway import _on_reconcile
    from gpuctl_server.pubsub import PubSub

    async def run():
        db = Database(tmp_path / "reconcile.db")
        await db.connect()
        try:
            node = await store.upsert_node(db, "n1", "0.1", HardwareInfo(), labels=[])
            job = await store.create_job(db, JobSubmit(name="j", command=["true"]))
            await store.update_job_status(
                db, job.id, JobStatus.DISPATCHING, node_id=node.id, attempt=1,
                dispatch_sent_at=1,
            )
            run_row = await store.create_run(
                db, job_id=job.id, attempt=1, node_id=node.id,
                source=RunSource.JOB, name="j#1",
            )
            ctx = AppCtx(config=ServerConfig(data_dir=str(tmp_path)), db=db, bus=PubSub())
            await _on_reconcile(
                ctx, node.id,
                ReconcileMsg(running=[{"job_id": job.id, "attempt": 1}], exited=[]),
            )

            adopted = await store.get_job(db, job.id)
            assert adopted.status == JobStatus.RUNNING
            persisted = await db.fetchone(
                "SELECT dispatch_sent_at FROM jobs WHERE id=?", (job.id,)
            )
            assert persisted == {"dispatch_sent_at": None}
            assert (await store.get_run(db, run_row.id)).status == RunStatus.RUNNING
        finally:
            await db.close()

    asyncio.run(run())


def test_cancel_dispatched_job_keeps_slot_until_agent_confirms(tmp_path):
    """A dispatch frame may already be in flight; cancellation must not free its GPU early."""
    import asyncio

    from gpuctl_common.enums import JobStatus
    from gpuctl_common.models import GpuInfo, HardwareInfo, JobSubmit, ServerConfig
    from gpuctl_server import store
    from gpuctl_server.ctx import AgentConn, AppCtx
    from gpuctl_server.db import Database
    from gpuctl_server.pubsub import PubSub
    from gpuctl_server.scheduler import request_cancel

    async def run():
        db = Database(tmp_path / "cancel.db")
        await db.connect()
        try:
            node = await store.upsert_node(
                db, "n1", "0.1", HardwareInfo(gpus=[GpuInfo(index=0)]), labels=[]
            )
            job = await store.create_job(db, JobSubmit(name="j", command=["true"]))
            slot = (await store.list_slots(db, node.id))[0]
            await store.update_job_status(
                db, job.id, JobStatus.DISPATCHING, node_id=node.id, attempt=1
            )
            await db.execute(
                "UPDATE gpu_slots SET owner_job_id=? WHERE id=?", (job.id, slot.id)
            )
            sent: list[str] = []

            class FakeWs:
                async def send_text(self, msg: str) -> None:
                    sent.append(msg)

            ctx = AppCtx(config=ServerConfig(data_dir=str(tmp_path)), db=db, bus=PubSub())
            ctx.agents.register(AgentConn(node_id=node.id, ws=FakeWs()))
            assert await request_cancel(ctx, job.id) == "cancel-requested"
            updated = await store.get_job(db, job.id)
            assert updated.status == JobStatus.DISPATCHING
            assert updated.cancel_requested is True
            assert (await store.list_slots(db, node.id))[0].owner_job_id == job.id
            assert sent and '"type":"cancel"' in sent[0]
        finally:
            await db.close()

    asyncio.run(run())


def test_read_token_cannot_see_job_environment_secrets(client):
    job = client.post(
        "/api/v1/jobs", headers=WRITE,
        json={"name": "secret-job", "command": ["true"],
              "env": {"HF_TOKEN": "super-secret", "MODE": "train"}},
    ).json()
    assert job["env"]["HF_TOKEN"] == "super-secret"  # admin can inspect its submission

    read_view = client.get(
        f"/api/v1/jobs/{job['id']}", headers={"Authorization": "Bearer t-read"}
    ).json()
    assert read_view["env"] == {"HF_TOKEN": "***", "MODE": "***"}


def test_agent_cannot_write_another_nodes_run(tmp_path):
    import asyncio

    from gpuctl_common.enums import RunSource
    from gpuctl_common.models import HardwareInfo, MetricBatch, MetricPoint, ServerConfig
    from gpuctl_common.ws import RunMetricsMsg
    from gpuctl_server import store
    from gpuctl_server.ctx import AppCtx
    from gpuctl_server.db import Database
    from gpuctl_server.gateway import _handle
    from gpuctl_server.pubsub import PubSub

    async def run():
        db = Database(tmp_path / "ownership.db")
        await db.connect()
        try:
            n1 = await store.upsert_node(db, "n1", "0.1", HardwareInfo(), labels=[])
            n2 = await store.upsert_node(db, "n2", "0.1", HardwareInfo(), labels=[])
            foreign = await store.create_run(
                db, job_id=None, attempt=None, node_id=n2.id,
                source=RunSource.JOB, name="foreign",
            )
            ctx = AppCtx(config=ServerConfig(data_dir=str(tmp_path)), db=db, bus=PubSub())
            msg = RunMetricsMsg(batch=MetricBatch(
                run_id=foreign.id, seq=1,
                points=[MetricPoint(name="eval/accuracy", ts=1, step=1, value=0.99)],
            ))
            await _handle(ctx, n1.id, msg)
            rows = await store.query_metrics(db, foreign.id, None, None)
            assert rows == []
        finally:
            await db.close()

    asyncio.run(run())


def test_node_metric_query_reads_rollups_after_raw_retention(tmp_path):
    import asyncio

    from gpuctl_common.models import HardwareInfo, ServerConfig
    from gpuctl_common.timeutil import now_ms
    from gpuctl_server import store
    from gpuctl_server.ctx import AppCtx
    from gpuctl_server.db import Database
    from gpuctl_server.pubsub import PubSub
    from gpuctl_server.rollup import RollupWorker

    async def run():
        db = Database(tmp_path / "rollup.db")
        await db.connect()
        try:
            node = await store.upsert_node(db, "n1", "0.1", HardwareInfo(), labels=[])
            old_ts = now_ms() - 2 * 24 * 3600 * 1000
            await db.execute(
                "INSERT INTO node_metrics_raw (node_id,ts,name,value) VALUES (?,?,?,?)",
                (node.id, old_ts, "gpu0.temperature", 55.0),
            )
            ctx = AppCtx(config=ServerConfig(data_dir=str(tmp_path)), db=db, bus=PubSub())
            await RollupWorker(ctx).tick()
            assert await db.fetchone("SELECT COUNT(*) AS n FROM node_metrics_raw") == {"n": 0}
            rows = await store.query_node_metrics(
                db, node.id, ["gpu0.temperature"], now_ms() - 3 * 24 * 3600 * 1000
            )
            assert len(rows) == 1 and rows[0]["value"] == 55.0
        finally:
            await db.close()

    asyncio.run(run())


def test_sync_slots_removes_disappeared_unowned_gpu(tmp_path):
    import asyncio

    from gpuctl_common.models import GpuInfo, HardwareInfo
    from gpuctl_server import store
    from gpuctl_server.db import Database

    async def run():
        db = Database(tmp_path / "slots.db")
        await db.connect()
        try:
            node = await store.upsert_node(
                db, "n1", "0.1",
                HardwareInfo(gpus=[GpuInfo(index=0), GpuInfo(index=1)]), labels=[],
            )
            assert [s.gpu_index for s in await store.list_slots(db, node.id)] == [0, 1]
            await store.upsert_node(
                db, "n1", "0.1", HardwareInfo(gpus=[GpuInfo(index=0)]), labels=[]
            )
            assert [s.gpu_index for s in await store.list_slots(db, node.id)] == [0]
        finally:
            await db.close()

    asyncio.run(run())


def test_finalize_job_retry_classification(tmp_path):
    import asyncio

    from gpuctl_common.enums import JobStatus, RunSource
    from gpuctl_common.models import HardwareInfo, JobSubmit, ServerConfig
    from gpuctl_server import store
    from gpuctl_server.ctx import AppCtx
    from gpuctl_server.db import Database
    from gpuctl_server.gateway import finalize_job
    from gpuctl_server.pubsub import PubSub

    async def run():
        db = Database(tmp_path / "t.db")
        await db.connect()
        try:
            node = await store.upsert_node(db, "n1", "0.1.0", HardwareInfo(), labels=[])
            ctx = AppCtx(config=ServerConfig(data_dir=str(tmp_path)), db=db, bus=PubSub())

            async def mkjob(reason_final, max_attempts=3):
                job = await store.create_job(
                    db, JobSubmit(name=f"j-{reason_final}", command=["true"],
                                  max_attempts=max_attempts))
                await store.update_job_status(db, job.id, JobStatus.RUNNING, node_id=node.id,
                                              attempt=1)
                r = await store.create_run(db, job_id=job.id, attempt=1, node_id=node.id,
                                           source=RunSource.JOB, name="x")
                return job, r.id

            # transient (SIGNAL) -> requeued
            j, rid = await mkjob("sig")
            await finalize_job(ctx, j.id, JobStatus.FAILED, exit_code=-9,
                               failure_reason="SIGNAL", run_id=rid)
            assert (await store.get_job(db, j.id)).status == JobStatus.QUEUED

            # deterministic (OOM / EXIT_CODE / DISPATCH_FAILED) -> stays FAILED
            for reason in ("OOM", "EXIT_CODE", "DISPATCH_FAILED"):
                j2, rid2 = await mkjob(reason)
                await finalize_job(ctx, j2.id, JobStatus.FAILED, exit_code=1,
                                   failure_reason=reason, run_id=rid2)
                assert (await store.get_job(db, j2.id)).status == JobStatus.FAILED, reason

            # transient but out of attempts -> FAILED
            j3, rid3 = await mkjob("sig2", max_attempts=1)
            await finalize_job(ctx, j3.id, JobStatus.FAILED, exit_code=-9,
                               failure_reason="SIGNAL", run_id=rid3)
            assert (await store.get_job(db, j3.id)).status == JobStatus.FAILED
        finally:
            await db.close()

    asyncio.run(run())


def test_project_experiment_crud_and_run_grouping(client):
    """v0.2: projects/experiments CRUD + run 归组（run_count）+ 删除保护."""
    p = client.post("/api/v1/projects", headers=WRITE,
                    json={"name": "proj-a", "description": "d"}).json()
    assert p["run_count"] == 0
    e = client.post("/api/v1/experiments", headers=WRITE,
                    json={"project_id": p["id"], "name": "exp-a"}).json()
    # experiment under unknown project 404s
    assert client.post("/api/v1/experiments", headers=WRITE,
                       json={"project_id": "prj_nope", "name": "x"}).status_code == 404
    # a run registered under proj-a/exp-a is counted on both
    run = client.post("/api/v1/runs", headers=SDK,
                      json={"name": "r", "project": "proj-a", "experiment": "exp-a"}).json()
    assert run["project_id"] == p["id"] and run["experiment_id"] == e["id"]
    assert client.get(f"/api/v1/projects/{p['id']}", headers=WRITE).json()["run_count"] == 1
    assert client.get(f"/api/v1/experiments/{e['id']}", headers=WRITE).json()["run_count"] == 1
    runs = client.get(f"/api/v1/experiments/{e['id']}/runs", headers=WRITE).json()
    assert [r["id"] for r in runs] == [run["id"]]
    # delete is refused while runs reference them (no cascade delete of history)
    assert client.delete(f"/api/v1/experiments/{e['id']}", headers=WRITE).status_code == 409
    assert client.delete(f"/api/v1/projects/{p['id']}", headers=WRITE).status_code == 409
    # patch description works, unknown id 404s
    pe = client.patch(f"/api/v1/experiments/{e['id']}", headers=WRITE,
                      json={"description": "new"}).json()
    assert pe["description"] == "new"
    assert client.patch("/api/v1/projects/prj_nope", headers=WRITE,
                        json={"name": "x"}).status_code == 404


def test_graceful_disconnect_keeps_jobs_running(tmp_path):
    """P11: a graceful ws close (agent restart) must NOT mark jobs LOST — the
    agent's spooled CANCELLED/SUCCEEDED frames are ground truth on reconnect.
    An abrupt disconnect still marks LOST immediately."""
    import asyncio

    from gpuctl_common.enums import JobStatus, RunSource, RunStatus
    from gpuctl_common.models import HardwareInfo, JobSubmit, ServerConfig
    from gpuctl_server import store
    from gpuctl_server.ctx import AppCtx
    from gpuctl_server.db import Database
    from gpuctl_server.gateway import _on_agent_disconnect
    from gpuctl_server.pubsub import PubSub

    async def run():
        db = Database(tmp_path / "t.db")
        await db.connect()
        try:
            node = await store.upsert_node(db, "n1", "0.1.0", HardwareInfo(), labels=[])
            job = await store.create_job(db, JobSubmit(name="j", command=["true"]))
            await store.update_job_status(db, job.id, JobStatus.RUNNING, node_id=node.id)
            run_row = await store.create_run(
                db, job_id=job.id, attempt=1, node_id=node.id, source=RunSource.JOB, name="j#1"
            )
            await store.update_run(db, run_row.id, status=RunStatus.RUNNING.value)
            ctx = AppCtx(config=ServerConfig(data_dir=str(tmp_path)), db=db, bus=PubSub())

            # graceful close: node offline, job stays RUNNING (spool will tell the truth)
            await _on_agent_disconnect(ctx, node.id, graceful=True)
            assert (await store.get_job(db, job.id)).status == JobStatus.RUNNING
            assert (await store.get_node(db, node.id)).status.value == "OFFLINE"

            # abrupt disconnect (crash / kill -9): job marked LOST immediately
            await _on_agent_disconnect(ctx, node.id, graceful=False)
            assert (await store.get_job(db, job.id)).status == JobStatus.LOST
        finally:
            await db.close()

    asyncio.run(run())


def test_dispatch_injects_sdk_token_only(tmp_path):
    """Every dispatched job receives a fresh credential bound to only its run."""
    import asyncio

    from gpuctl_common.models import (
        HardwareInfo,
        JobResources,
        JobSubmit,
        ServerConfig,
        TokenEntry,
    )
    from gpuctl_common.ws import DispatchMsg
    from gpuctl_server import store
    from gpuctl_server.ctx import AgentConn, AppCtx
    from gpuctl_server.db import Database
    from gpuctl_server.pubsub import PubSub
    from gpuctl_server.scheduler import Scheduler

    async def run():
        db = Database(tmp_path / "t.db")
        await db.connect()
        try:
            node = await store.upsert_node(db, "n1", "0.1.0", HardwareInfo(), labels=[])
            sent: list[str] = []

            class FakeWs:
                async def send_text(self, msg: str) -> None:
                    sent.append(msg)

            # Configured global credentials are never injected into job code.
            ctx = AppCtx(
                config=ServerConfig(
                    data_dir=str(tmp_path),
                    tokens=[
                        TokenEntry(name="admin", token="t-admin-write", scope="write"),
                        TokenEntry(name="ingest", token="t-sdk", scope="sdk"),
                    ],
                ),
                db=db,
                bus=PubSub(),
            )
            ctx.agents.register(AgentConn(node_id=node.id, ws=FakeWs()))
            await store.create_job(
                db,
                JobSubmit(name="j", command=["true"], resources=JobResources(gpu=0, cpu_only=True)),
            )
            await Scheduler(ctx)._dispatch_next()
            dispatched = DispatchMsg.model_validate_json(sent[0])
            token1 = dispatched.payload.token_sdk
            assert token1 and token1.startswith("gpr_")
            assert token1 not in {"t-sdk", "t-admin-write"}
            assert await store.validate_run_ingest_token(db, dispatched.payload.run_id, token1)

            # A second run gets a different token, even with no configured SDK token.
            sent.clear()
            ctx2 = AppCtx(
                config=ServerConfig(
                    data_dir=str(tmp_path),
                    tokens=[TokenEntry(name="admin", token="t-admin-write", scope="write")],
                ),
                db=db,
                bus=PubSub(),
            )
            ctx2.agents.register(AgentConn(node_id=node.id, ws=FakeWs()))
            job2 = await store.create_job(
                db,
                JobSubmit(name="j2", command=["true"], resources=JobResources(gpu=0, cpu_only=True)),
            )
            await Scheduler(ctx2)._dispatch_next()
            dispatched2 = DispatchMsg.model_validate_json(sent[0])
            assert dispatched2.payload.job.id == job2.id
            token2 = dispatched2.payload.token_sdk
            assert token2 and token2 != token1
            assert await store.validate_run_ingest_token(db, dispatched2.payload.run_id, token2)
            assert not await store.validate_run_ingest_token(db, dispatched2.payload.run_id, token1)
        finally:
            await db.close()

    asyncio.run(run())


def test_dispatch_skips_unschedulable_head_of_line(tmp_path):
    """HOL fix (4b): a GPU job at the head of the queue with no free slot must
    not block schedulable jobs behind it — one tick skips it and dispatches the
    cpu job, leaving the GPU job QUEUED for when a slot frees."""
    import asyncio

    from gpuctl_common.enums import JobStatus
    from gpuctl_common.models import GpuInfo, HardwareInfo, JobResources, JobSubmit, ServerConfig
    from gpuctl_common.ws import DispatchMsg
    from gpuctl_server import store
    from gpuctl_server.ctx import AgentConn, AppCtx
    from gpuctl_server.db import Database
    from gpuctl_server.pubsub import PubSub
    from gpuctl_server.scheduler import Scheduler

    async def run():
        db = Database(tmp_path / "t.db")
        await db.connect()
        try:
            node = await store.upsert_node(
                db, "n1", "0.1.0", HardwareInfo(gpus=[GpuInfo(index=0, model="RTX", vram_mb=8192)]), labels=[]
            )
            slots = await store.list_slots(db, node.id)
            assert len(slots) == 1
            await db.execute(
                "UPDATE gpu_slots SET owner_job_id=? WHERE id=?", ("job_holder", slots[0].id)
            )  # the only GPU is busy

            ctx = AppCtx(config=ServerConfig(data_dir=str(tmp_path)), db=db, bus=PubSub())
            sent: list[str] = []

            class FakeWs:
                async def send_text(self, msg: str) -> None:
                    sent.append(msg)

            ctx.agents.register(AgentConn(node_id=node.id, ws=FakeWs()))

            gpu_job = await store.create_job(db, JobSubmit(name="gpu-head", command=["true"], priority=100))
            cpu_job = await store.create_job(
                db,
                JobSubmit(
                    name="cpu-behind",
                    command=["true"],
                    priority=0,
                    resources=JobResources(gpu=0, cpu_only=True),
                ),
            )

            await Scheduler(ctx)._dispatch_next()
            assert len(sent) == 1, "exactly one dispatch per tick"
            dispatched = DispatchMsg.model_validate_json(sent[0])
            assert dispatched.payload.job.id == cpu_job.id
            assert dispatched.payload.allocated_gpu_indexes == []
            assert (await store.get_job(db, gpu_job.id)).status == JobStatus.QUEUED
            assert (await store.get_job(db, cpu_job.id)).status == JobStatus.DISPATCHING
        finally:
            await db.close()

    asyncio.run(run())


def _mk_sdk_run(client, name: str) -> str:
    r = client.post("/api/v1/runs", headers=SDK, json={"name": name, "project": "batch-q"})
    assert r.status_code == 200
    return r.json()["id"]


def test_metrics_batch_query(client):
    """POST /runs/metrics:query returns per-run series keyed by run id (overlay charts)."""
    r1, r2 = _mk_sdk_run(client, "b1"), _mk_sdk_run(client, "b2")
    client.post(
        f"/api/v1/runs/{r1}/metrics:batch", headers=SDK,
        json={"run_id": r1, "seq": 1, "points": [
            {"name": "train/loss", "ts": 1000, "value": 0.5, "step": 1},
            {"name": "train/loss", "ts": 2000, "value": 0.4, "step": 2},
            {"name": "eval/acc", "ts": 2000, "value": 0.9, "step": 2},
        ]},
    )
    client.post(
        f"/api/v1/runs/{r2}/metrics:batch", headers=SDK,
        json={"run_id": r2, "seq": 1, "points": [
            {"name": "train/loss", "ts": 1500, "value": 0.45, "step": 1},
        ]},
    )

    r = client.post("/api/v1/runs/metrics:query", headers=WRITE,
                    json={"run_ids": [r1, r2], "names": ["train/loss"]})
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {r1, r2}
    assert body[r1]["series"]["train/loss"] == [[1000, 1, 0.5], [2000, 2, 0.4]]
    assert "eval/acc" not in body[r1]["series"]  # names filter
    assert body[r2]["series"]["train/loss"] == [[1500, 1, 0.45]]

    # step_from filters incrementally (live-poll watermark)
    r = client.post("/api/v1/runs/metrics:query", headers=WRITE,
                    json={"run_ids": [r1], "names": ["train/loss"], "step_from": 2})
    assert r.json()[r1]["series"]["train/loss"] == [[2000, 2, 0.4]]


def test_metrics_batch_query_missing_run(client):
    r = _mk_sdk_run(client, "b3")
    resp = client.post("/api/v1/runs/metrics:query", headers=WRITE,
                       json={"run_ids": [r, "nope"]})
    assert resp.status_code == 404


async def test_metrics_stream_receives_points(tmp_path):
    """GET /runs/{id}/metrics/stream pushes ingested points live over SSE.

    Drives ASGI directly: httpx's ASGITransport awaits the FULL app coroutine
    before returning a response, so infinite SSE streams deadlock under it.
    """
    import asyncio

    from gpuctl_common.enums import RunSource
    from gpuctl_common.models import MetricPoint
    from gpuctl_server import store

    cfg = ServerConfig(
        data_dir=str(tmp_path),
        tokens=[
            TokenEntry(name="admin", token="t-write", scope="write"),
            TokenEntry(name="sdk", token="t-sdk", scope="sdk"),
        ],
    )
    app = create_app(cfg)
    async with app.router.lifespan_context(app):  # db.connect() lives in lifespan
        ctx = app.state.ctx
        run = await store.create_run(
            ctx.db, job_id=None, attempt=None, node_id=None,
            source=RunSource.SDK, name="live", config=None,
            project_id=None, experiment_id=None,
        )

        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": "GET", "scheme": "http", "path": f"/api/v1/runs/{run.id}/metrics/stream",
            "raw_path": b"", "query_string": b"names=train/loss", "root_path": "",
            "headers": [(b"authorization", b"Bearer t-write")], "client": ("t", 1),
            "server": ("t", 80), "app": app,
        }
        sent: list[dict] = []
        never = asyncio.Event()
        started = asyncio.Event()
        got_data = asyncio.Event()

        async def receive():
            await never.wait()  # client never sends more; disconnect via task cancel
            return {"type": "http.disconnect"}

        async def send(msg):
            sent.append(msg)
            if msg["type"] == "http.response.start":
                started.set()
            if msg["type"] == "http.response.body" and b"train/loss" in msg.get("body", b""):
                got_data.set()

        task = asyncio.create_task(app(scope, receive, send))
        try:
            async with asyncio.timeout(5):
                # wait for response start, then ingest → publish must reach the stream
                await started.wait()
                await store.insert_metrics_once(
                    ctx.db, run.id, 1,
                    [
                        MetricPoint(name="train/loss", ts=1000, step=1, value=0.5),
                        MetricPoint(name="eval/acc", ts=1000, step=1, value=0.9),
                    ],
                    bus=ctx.bus,
                )
                await got_data.wait()
                body = "".join(
                    m.get("body", b"").decode() for m in sent if m["type"] == "http.response.body"
                )
                # names= filter keeps eval/acc out of the stream
                assert "eval/acc" not in body
                payload = json.loads(
                    next(ln[5:] for ln in body.splitlines() if ln.startswith("data:"))
                )
                assert payload["name"] == "train/loss"
                assert payload["step"] == 1 and payload["value"] == 0.5
                assert payload["run_id"] == run.id
        finally:
            task.cancel()
