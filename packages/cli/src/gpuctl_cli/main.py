"""gpuctl CLI (design §14; roadmap M0/M2/M5).

Commands mirror the REST surface one-to-one; `gpuctl server` / `gpuctl agent`
launch the daemons on this host.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import subprocess
import tarfile
import time
from collections.abc import Iterable
from pathlib import Path

import typer
import yaml
from rich.console import Console
from rich.table import Table

from gpuctl_cli.client import Client, resolve

app = typer.Typer(no_args_is_help=True, help="GPUPlane control CLI")
node_app = typer.Typer(no_args_is_help=True, help="Node operations")
job_app = typer.Typer(no_args_is_help=True, help="Job operations")
run_app = typer.Typer(no_args_is_help=True, help="Run operations")
app.add_typer(node_app, name="node")
app.add_typer(job_app, name="job")
app.add_typer(run_app, name="run")
console = Console()
err = Console(stderr=True)

_server: str | None = None
_token: str | None = None


@app.callback()
def _global(server: str | None = typer.Option(None, "--server", envvar="GPUCTL_SERVER"),
            token: str | None = typer.Option(None, "--token", envvar="GPUCTL_TOKEN")):
    global _server, _token
    _server, _token = server, token


def client() -> Client:
    srv, tok = resolve(_server, _token)
    return Client(srv, tok)


def _fmt_ts(ms: int | None) -> str:
    if not ms:
        return "-"
    return time.strftime("%m-%d %H:%M:%S", time.localtime(ms / 1000))


def _fmt_mb(mb: float | None) -> str:
    if mb is None:
        return "-"
    return f"{mb / 1024:.1f}G" if mb >= 1024 else f"{mb:.0f}M"


# ---------------------------------------------------------------- daemons


@app.command()
def server():
    """Run the GPUPlane server on this host (foreground)."""
    from gpuctl_server.main import main as server_main
    server_main()


@app.command()
def agent():
    """Run the GPUPlane agent on this host (foreground)."""
    from gpuctl_agent.main import main as agent_main
    agent_main()


@app.command()
def backup():
    """Trigger an online SQLite backup on the server (<data_dir>/backups/)."""
    r = client().post("/admin/backup")
    console.print(f"[green]backup[/] {r['backup']}  ({r['size_bytes'] / 1024:.0f} KiB)")


def _create_agent_backup(data_dir: Path, jobs_dir: Path, destination: Path) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    manifest = json.dumps({
        "created_at": int(time.time() * 1000),
        "jobs_dir": str(jobs_dir), "agent_data_dir": str(data_dir),
        "contains": ["jobs", "spool"],
    }, indent=2).encode()
    with tarfile.open(destination, "w:gz") as archive:
        info = tarfile.TarInfo("manifest.json")
        info.size = len(manifest)
        info.mode = 0o600
        archive.addfile(info, io.BytesIO(manifest))
        if jobs_dir.exists():
            archive.add(jobs_dir, arcname="jobs", recursive=True)
        spool = data_dir / "spool"
        if spool.exists():
            archive.add(spool, arcname="spool", recursive=True)
    with contextlib.suppress(OSError):
        destination.chmod(0o600)
    return destination


@app.command("backup-agent")
def backup_agent(config: str = typer.Option("", "--config"),
                 output: Path | None = typer.Option(None, "--output")):
    """Archive full Agent job logs/runtime metadata and the offline spool locally."""
    from datetime import datetime

    from gpuctl_agent.config import load_config

    cfg = load_config(config or None)
    dest = output or (
        Path(cfg.data_dir) / "backups"
        / f"gpuctl-agent-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.tar.gz"
    )
    archive = _create_agent_backup(Path(cfg.data_dir), Path(cfg.jobs_dir), dest.expanduser())
    console.print(f"[green]agent backup[/] {archive}  ({archive.stat().st_size / 1024:.0f} KiB)")


# ---------------------------------------------------------------- status / nodes


@app.command()
def status():
    """Server health + node overview."""
    c = client()
    st = c.get("/status")
    nodes = st.get("nodes", {})
    jobs = st.get("jobs", {})
    console.print(f"[bold]server[/] ok  agents_connected={st.get('agents_connected', 0)}  "
                  f"nodes={nodes.get('online', 0)}/{nodes.get('total', 0)} online  "
                  f"jobs: " + " ".join(f"{k}={v}" for k, v in sorted(jobs.items()) if v))
    for n in c.get("/nodes"):
        hw = n.get("hardware", {})
        gpus = ", ".join(f"{g['index']}:{g['model']}" for g in hw.get("gpus", [])) or "no GPU"
        color = "green" if n["status"] == "ONLINE" else "red"
        console.print(f"  [{color}]{n['status']:8}[/] "
                      f"{n['name']} ({n['id']})  {gpus}  last_hb={_fmt_ts(n.get('last_heartbeat_at'))}")


@node_app.command("list")
def node_list():
    c = client()
    t = Table("id", "name", "status", "gpus", "cpu", "mem", "last_heartbeat")
    for n in c.get("/nodes"):
        hw = n.get("hardware", {})
        t.add_row(n["id"], n["name"], n["status"], str(len(hw.get("gpus", []))),
                  f"{hw.get('cpu_cores', '?')}c", _fmt_mb(hw.get("mem_mb")),
                  _fmt_ts(n.get("last_heartbeat_at")))
    console.print(t)


@node_app.command("show")
def node_show(node_id: str):
    c = client()
    n = c.get(f"/nodes/{node_id}")
    console.print_json(json.dumps(n, ensure_ascii=False))


# ---------------------------------------------------------------- jobs


@job_app.command("submit")
def job_submit(command: list[str] = typer.Argument(None, help="Command after --"),
               name: str = typer.Option("", "--name", "-n"),
               dir_: str = typer.Option(".", "--dir", "-d", help="working directory"),
               gpu: int = typer.Option(1, "--gpu", "-g", help="GPU count"),
               cpu_only: bool = typer.Option(False, "--cpu-only"),
               priority: int = typer.Option(100, "--priority", "-p"),
               env: list[str] = typer.Option(None, "--env", "-e", help="KEY=VAL"),
               project: str = typer.Option("default", "--project"),
               experiment: str = typer.Option("", "--experiment"),
               node: str = typer.Option("", "--node", help="pin to node name"),
               max_attempts: int = typer.Option(1, "--max-attempts"),
               watch: list[str] = typer.Option(None, "--watch", help="checkpoint watch dirs"),
               tb_dir: str = typer.Option("", "--tb-dir"),
               script: Path | None = typer.Option(None, "--script", "-s",
                                                     help="python script shorthand")):
    """Submit a training job. Example: gpuctl job submit -n mnist -- python train.py --epochs 5"""
    cmd = list(command or [])
    if script is not None:
        cmd = ["python", str(script), *cmd]
    if not cmd:
        err.print("no command given (use -- <cmd> or --script)")
        raise typer.Exit(2)
    env_map = {}
    for kv in env or []:
        if "=" not in kv:
            err.print(f"bad --env {kv!r}, want KEY=VAL")
            raise typer.Exit(2)
        k, v = kv.split("=", 1)
        env_map[k] = v
    body = {
        "name": name or Path(cmd[-1] if cmd[0] == "python" else cmd[0]).stem,
        "command": cmd,
        # working_dir is interpreted on the AGENT machine — pass verbatim
        # (client-side resolve() would rewrite remote paths through local firmlinks)
        "working_dir": dir_,
        "env": env_map,
        "type": "TRAIN",
        "runner": "process",
        "resources": {"gpu": 0 if cpu_only else gpu, "cpu_only": cpu_only},
        "priority": priority,
        "max_attempts": max_attempts,
        "project": project,
        "experiment": experiment,
        "node_selector": {"node": node} if node else None,
        "watch_dirs": watch or [],
        "tb_dir": tb_dir,
        "tags": {},
    }
    job = client().post("/jobs", json=body)
    console.print(f"[green]queued[/] {job['id']}  name={job['name']}  status={job['status']}")


@job_app.command("list")
def job_list(status: str = typer.Option("", "--status", "-s"),
             limit: int = typer.Option(50, "--limit")):
    c = client()
    q = f"/jobs?limit={limit}" + (f"&status={status}" if status else "")
    t = Table("id", "name", "status", "attempt", "node", "created", "finished")
    for j in c.get(q):
        t.add_row(j["id"], j["name"], j["status"], str(j.get("attempt", 0)),
                  (j.get("node_id") or "-")[:12], _fmt_ts(j.get("created_at")),
                  _fmt_ts(j.get("finished_at")))
    console.print(t)


@job_app.command("show")
def job_show(job_id: str):
    console.print_json(json.dumps(client().get(f"/jobs/{job_id}"), ensure_ascii=False))


@job_app.command("cancel")
def job_cancel(job_id: str):
    r = client().post(f"/jobs/{job_id}/cancel")
    console.print(f"[yellow]cancel[/] {job_id}: {r}")


@job_app.command("retry")
def job_retry(job_id: str):
    r = client().post(f"/jobs/{job_id}/retry")
    console.print(f"[green]retry[/] {job_id}: {r}")


# ---------------------------------------------------------------- logs


@app.command()
def logs(job_id: str,
         stream: str = typer.Option("combined", "--stream"),
         tail: int = typer.Option(200, "--tail", "-n"),
         follow: bool = typer.Option(False, "--follow", "-f")):
    """Tail job logs; -f follows live via SSE."""
    c = client()
    data = c.get(f"/jobs/{job_id}/logs", params={"stream": stream, "tail": tail})
    for line in data.get("lines", []):
        prefix = "[stderr] " if line.get("stream") == "stderr" else ""
        console.print(prefix + line.get("line", ""), highlight=False)
    if follow:
        try:
            for item in c.stream_sse(f"/jobs/{job_id}/logs/stream"):
                if isinstance(item, str):           # SSE payload is raw log text
                    console.print(item, highlight=False)
                    continue
                for line in item.get("lines", []):
                    prefix = "[stderr] " if item.get("stream") == "stderr" else ""
                    console.print(prefix + str(line), highlight=False)
        except KeyboardInterrupt:
            pass


# ---------------------------------------------------------------- runs


@app.command("event-hook")
def event_hook(cmd: list[str] = typer.Argument(..., help="Hook command run once per event"),
               severity: str = typer.Option("", "--severity", "-s",
                                            help="Only forward events of this severity")):
    """Run a local command for every server event (roadmap §2 event-hook).

    Each event is passed to the hook as JSON on stdin and via GPUCTL_EVENT_*
    env vars (TYPE / SEVERITY / MESSAGE / RUN_ID / JOB_ID / NODE_ID / JSON).
    Hooks are spawned fire-and-forget so a slow hook never stalls the stream.
    Example: gpuctl event-hook -- /usr/local/bin/wake-agent.sh
    """
    c = client()
    path = "/events/stream" + (f"?severity={severity}" if severity else "")
    run_event_hook(c.stream_sse(path), cmd)


def run_event_hook(events: Iterable[object], cmd: list[str]) -> int:
    """Spawn `cmd` per event dict. Returns the number of events forwarded."""
    procs: list[subprocess.Popen[bytes]] = []
    count = 0
    try:
        for ev in events:
            if not isinstance(ev, dict):
                continue
            count += 1
            procs = [p for p in procs if p.poll() is None]  # reap finished hooks
            env = os.environ.copy()
            env.update({
                "GPUCTL_EVENT_TYPE": str(ev.get("type", "")),
                "GPUCTL_EVENT_SEVERITY": str(ev.get("severity", "")),
                "GPUCTL_EVENT_MESSAGE": str(ev.get("message", "")),
                "GPUCTL_EVENT_RUN_ID": str(ev.get("run_id") or ""),
                "GPUCTL_EVENT_JOB_ID": str(ev.get("job_id") or ""),
                "GPUCTL_EVENT_NODE_ID": str(ev.get("node_id") or ""),
                "GPUCTL_EVENT_JSON": json.dumps(ev, ensure_ascii=False),
            })
            try:
                p = subprocess.Popen(cmd, stdin=subprocess.PIPE, env=env)  # noqa: S603
                if p.stdin is not None:
                    try:
                        p.stdin.write(env["GPUCTL_EVENT_JSON"].encode())
                        p.stdin.close()
                    except OSError:
                        pass
                procs.append(p)
            except OSError as e:
                err.print(f"hook spawn failed: {e}")
            console.print(f"[{ev.get('severity')}] {ev.get('type')}: {ev.get('message')}",
                          highlight=False, markup=False)
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:  # let in-flight hooks finish (briefly), then kill
            if p.poll() is None:
                try:
                    p.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    p.terminate()
    return count


@run_app.command("list")
def run_list(experiment_id: str = typer.Option("", "--experiment"),
             limit: int = typer.Option(50, "--limit")):
    c = client()
    q = f"/runs?limit={limit}" + (f"&experiment_id={experiment_id}" if experiment_id else "")
    t = Table("id", "name", "status", "source", "job", "created")
    for r in c.get(q):
        t.add_row(r["id"], r.get("name") or "-", r["status"], r["source"],
                  (r.get("job_id") or "-")[:12], _fmt_ts(r.get("created_at")))
    console.print(t)


@run_app.command("show")
def run_show(run_id: str):
    c = client()
    r = c.get(f"/runs/{run_id}")
    console.print_json(json.dumps(r, ensure_ascii=False))
    s = c.get(f"/runs/{run_id}/summary")
    console.print("[bold]summary[/]")
    console.print_json(json.dumps(s, ensure_ascii=False))


@app.command()
def metrics(run_id: str, names: str = typer.Option("", "--names"),
            window_s: int = typer.Option(0, "--window-s"),
            tail: int = typer.Option(5, "--tail", "-n")):
    """Show the last N points of each metric series."""
    c = client()
    params: dict = {}
    if names:
        params["names"] = names
    if window_s:
        params["window_s"] = window_s
    data = c.get(f"/runs/{run_id}/metrics", params=params)
    t = Table("metric", "points", "last(step)", "last(value)")
    for name, series in sorted(data.get("series", {}).items()):
        last = series[-1] if series else [None, None, None]
        t.add_row(name, str(len(series)), str(last[1]), f"{last[2]:.6g}" if last[2] is not None else "-")
        for _ts, step, value in series[-tail:]:
            t.add_row("", "", str(step), f"{value:.6g}")
    console.print(t)


@app.command()
def checkpoints(run_id: str):
    c = client()
    t = Table("id", "step", "epoch", "size", "path", "created")
    for k in c.get(f"/runs/{run_id}/checkpoints"):
        t.add_row(k["id"], str(k.get("step")), str(k.get("epoch")),
                  _fmt_mb((k.get("size_bytes") or 0) / 1024**2), k["path"], _fmt_ts(k.get("created_at")))
    console.print(t)


# ---------------------------------------------------------------- import-run (M5)


def _discover_import_metadata(root: Path) -> dict:
    metadata: dict = {"imported_from": str(root)}
    for name in (
        "config.yaml", "config.yml", "config.json", "training_args.json",
        "args.json", "hparams.yaml", "hparams.yml",
    ):
        path = root / name
        if not path.is_file():
            continue
        try:
            parsed = yaml.safe_load(path.read_text())
        except (OSError, ValueError, yaml.YAMLError):
            continue
        if isinstance(parsed, dict):
            metadata["source_config"] = parsed
            metadata["source_config_file"] = name
            break
    for name in ("command.txt", "args.txt", "argv.txt"):
        path = root / name
        if path.is_file():
            with contextlib.suppress(OSError, ValueError):
                metadata["argv"] = shlex.split(path.read_text())
                metadata["argv_file"] = name
            break
    logs: list[dict] = []
    for name in ("stdout.log", "stderr.log", "train.log", "output.log"):
        path = root / name
        if not path.is_file():
            continue
        with contextlib.suppress(OSError):
            raw = path.read_bytes()
            logs.append({
                "path": str(path), "size_bytes": len(raw),
                "line_count": raw.count(b"\n"),
                "tail": raw[-4096:].decode(errors="replace"),
            })
    if logs:
        metadata["imported_logs"] = logs
    return metadata


@app.command("import-run")
def import_run(path: Path = typer.Argument(..., help="existing training output dir"),
               name: str = typer.Option("", "--name", "-n"),
               project: str = typer.Option("default", "--project"),
               experiment: str = typer.Option("", "--experiment"),
               tb_dir: str = typer.Option("", "--tb-dir", help="override TB event dir"),
               force_new: bool = typer.Option(False, "--force-new")):
    """Import TB, config/argv, checkpoint, and log metadata as an IMPORTED run."""
    from gpuctl_tbreader import TbDirTailer, find_event_dirs

    root = path.expanduser().resolve()
    if not root.is_dir():
        err.print(f"not a directory: {root}")
        raise typer.Exit(2)
    roots = [Path(tb_dir).expanduser().resolve()] if tb_dir else [root]
    event_dirs: list[Path] = []
    for r in roots:
        event_dirs.extend(find_event_dirs(r))
    c = client()
    import_config = _discover_import_metadata(root)
    run = None
    if not force_new:
        for candidate in c.get("/runs?limit=500"):
            if (candidate.get("source") == "import"
                    and candidate.get("config", {}).get("imported_from") == str(root)):
                if candidate.get("status") == "IMPORTED":
                    console.print(f"[green]already imported[/] run={candidate['id']} from {root}")
                    return
                if candidate.get("status") == "RUNNING":
                    run = candidate
                    console.print(f"resuming partial import into run {candidate['id']}")
                    break
    if run is None:
        run = c.post("/runs", json={"name": name or root.name, "project": project,
                                    "experiment": experiment, "config": import_config,
                                    "source": "import"})
    run_id = run["id"]
    console.print(f"importing into run {run_id} from {root}")

    points: list[dict] = []
    for d in event_dirs:
        tailer = TbDirTailer(d)
        while True:
            batch = tailer.poll()
            if not batch:
                break
            points.extend(p.model_dump() for p in batch)
    console.print(f"  {len(event_dirs)} TB dir(s), {len(points)} metric point(s)")
    for seq, i in enumerate(range(0, len(points), 500), start=1):
        chunk = points[i:i + 500]
        c.post(f"/runs/{run_id}/metrics:batch",
               json={"run_id": run_id, "seq": seq, "points": chunk})

    n_ckpt = 0
    import re
    file_exts = {".pt", ".pth", ".safetensors", ".ckpt", ".bin"}
    skip_suffixes = (".tmp", ".partial", ".swp")
    step_dir_re = re.compile(r"(?:checkpoint|ckpt|global_step)[-_](\d+)", re.IGNORECASE)
    # scan root plus the conventional output subdirs (checkpoints/outputs/ckpts)
    scan_dirs = [root] + [root / sub for sub in ("checkpoints", "outputs", "ckpts", "models")]
    seen_paths: set[str] = set()
    for scan in scan_dirs:
        if not scan.is_dir():
            continue
        for p in sorted(scan.iterdir()):
            if str(p) in seen_paths or p.name.endswith(skip_suffixes):
                continue
            is_ckpt_dir = p.is_dir() and step_dir_re.search(p.name)
            is_ckpt_file = p.is_file() and p.suffix.lower() in file_exts
            if not (is_ckpt_dir or is_ckpt_file):
                continue
            seen_paths.add(str(p))
            step = None
            m = step_dir_re.search(p.name)
            if m:
                step = int(m.group(1))
            size = (p.stat().st_size if p.is_file()
                    else sum(f.stat().st_size for f in p.rglob("*") if f.is_file()))
            c.post(f"/runs/{run_id}/checkpoints",
                   json={"path": str(p), "step": step, "size_bytes": size,
                         "metadata": {"imported": True}})
            n_ckpt += 1
    c.post(f"/runs/{run_id}/finish", json={"status": "IMPORTED"})
    console.print(f"[green]imported[/] run={run_id}  metrics={len(points)}  checkpoints={n_ckpt}")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
