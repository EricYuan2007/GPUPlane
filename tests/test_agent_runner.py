"""Agent-side units: spool replay semantics, seq registry, runner e2e."""

from __future__ import annotations

import asyncio
import sys

from gpuctl_agent.runner import RunnerManager
from gpuctl_agent.seqreg import SeqRegistry
from gpuctl_agent.spool import Spool
from gpuctl_common.models import DispatchJob, Job, JobSubmit


def test_spool_append_take_roundtrip(tmp_path):
    s = Spool(tmp_path)
    s.append("logs:job_1:stdout", {"seq": 1, "lines": ["a"]})
    s.append("logs:job_1:stdout", {"seq": 2, "lines": ["b"]})
    msgs = s.take("logs:job_1:stdout")
    assert [m["seq"] for m in msgs] == [1, 2]
    # Rotation is only a prepare step. Until the caller ACKs successful
    # delivery, a crash/reconnect must see the same batch again.
    assert [m["seq"] for m in s.take("logs:job_1:stdout")] == [1, 2]
    s.ack("logs:job_1:stdout")
    assert s.take("logs:job_1:stdout") == []
    # appends after take land in a fresh file (replay-safety)
    s.append("logs:job_1:stdout", {"seq": 3, "lines": ["c"]})
    assert [m["seq"] for m in s.take("logs:job_1:stdout")] == [3]
    s.ack("logs:job_1:stdout")


def test_spool_recovers_replaying_file_after_restart(tmp_path):
    s = Spool(tmp_path)
    s.append("events", {"seq": 1})
    assert s.take("events") == [{"seq": 1}]

    # Simulate process death after rotate/read but before network delivery.
    restarted = Spool(tmp_path)
    assert restarted.pending_streams() == ["events"]
    assert restarted.take("events") == [{"seq": 1}]
    restarted.ack("events")
    assert restarted.pending_streams() == []


def test_spool_stream_names_sanitized(tmp_path):
    s = Spool(tmp_path)
    s.append("logs:job_1:stderr", {"x": 1})
    files = list(tmp_path.glob("*.jsonl"))
    assert files and ":" not in files[0].name


def test_seqreg_seed_and_add():
    r = SeqRegistry()
    r.seed({"logs:job_1:stdout": 200, "run_metrics:run_1": 50})
    # seed never moves a counter backwards
    r.seed({"logs:job_1:stdout": 100})
    assert r.add("logs:job_1:stdout", 10) == 210
    assert r.add("run_metrics:run_1", 5) == 55
    assert r.add("new-stream", 1) == 1


def _dispatch(command: list[str], tmp_path) -> DispatchJob:
    spec = JobSubmit(name="t", command=command, working_dir=str(tmp_path))
    job = Job(
        id="job_test1", name=spec.name, command=spec.command, working_dir=spec.working_dir, created_at=0
    )
    return DispatchJob(job=job, run_id="run_test1", attempt=1, allocated_gpu_indexes=[], token_sdk="")


async def test_runner_success_e2e(tmp_path):
    sent: list[dict] = []

    async def send(msg):
        sent.append(msg)

    mgr = RunnerManager(tmp_path, send, SeqRegistry())
    payload = _dispatch(
        [sys.executable, "-c", "import sys; print('hello-out'); print('hello-err', file=sys.stderr)"],
        tmp_path,
    )
    await mgr.start_job(payload, server_http="http://x", sdk_token="", cuda_version="", driver="")
    for _ in range(100):
        if "job_test1" not in mgr.running:
            break
        await asyncio.sleep(0.1)
    assert "job_test1" not in mgr.running

    statuses = [m for m in sent if m["type"] == "job_status"]
    assert statuses[0]["status"] == "RUNNING"
    assert statuses[-1]["status"] == "SUCCEEDED"
    assert statuses[-1]["exit_code"] == 0

    log_msgs = [m for m in sent if m["type"] == "log_batch"]
    stdout_lines = [ln for m in log_msgs if m["stream"] == "stdout" for ln in m["lines"]]
    stderr_lines = [ln for m in log_msgs if m["stream"] == "stderr" for ln in m["lines"]]
    assert "hello-out" in stdout_lines
    assert "hello-err" in stderr_lines
    # per-stream seqs are monotonic starting at 1
    stdout_seqs = [m["seq"] for m in log_msgs if m["stream"] == "stdout"]
    assert stdout_seqs == sorted(stdout_seqs) and stdout_seqs[0] == 1

    out_file = tmp_path / "job_test1" / "attempt-1" / "stdout.log"
    assert "hello-out" in out_file.read_text()


async def test_runner_cancel_kills_process(tmp_path):
    sent: list[dict] = []

    async def send(msg):
        sent.append(msg)

    mgr = RunnerManager(tmp_path, send, SeqRegistry())
    payload = _dispatch([sys.executable, "-c", "import time; time.sleep(60)"], tmp_path)
    await mgr.start_job(payload, server_http="http://x", sdk_token="", cuda_version="", driver="")
    await asyncio.sleep(0.3)
    await mgr.cancel("job_test1")
    for _ in range(100):
        if "job_test1" not in mgr.running:
            break
        await asyncio.sleep(0.1)
    statuses = [m for m in sent if m["type"] == "job_status"]
    assert statuses[-1]["status"] == "CANCELLED"


async def test_runner_adopts_surviving_process_after_agent_crash(tmp_path):
    """A new RunnerManager resumes logs/status from the durable wrapper metadata."""
    first_sent: list[dict] = []

    async def first_send(msg):
        first_sent.append(msg)

    first = RunnerManager(tmp_path, first_send, SeqRegistry())
    payload = _dispatch([
        sys.executable, "-c",
        "import time; print('before-crash', flush=True); time.sleep(1); "
        "print('after-crash', flush=True)",
    ], tmp_path)
    await first.start_job(
        payload, server_http="http://x", sdk_token="", cuda_version="", driver=""
    )
    await asyncio.sleep(0.25)

    # Simulate only the Agent process disappearing: stop its in-memory tasks and
    # file handles, but deliberately do not signal the wrapper process group.
    rj = first.running[payload.job.id]
    tasks = [first._exit_tasks[payload.job.id], *getattr(rj, "readers", [])]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    for f in rj.log_files.values():
        f.close()
    first.running.clear()
    first._exit_tasks.clear()

    recovered_sent: list[dict] = []

    async def recovered_send(msg):
        recovered_sent.append(msg)

    restarted = RunnerManager(tmp_path, recovered_send, SeqRegistry())
    import json

    from gpuctl_agent.runner import _lease_is_held, _pid_matches
    meta = json.loads((tmp_path / "job_test1" / "attempt-1" / "runtime.json").read_text())
    assert _pid_matches(meta["pid"], meta["process_identity"]) or _lease_is_held(
        tmp_path / "job_test1" / "attempt-1" / "process.lease"
    )
    recovered = await restarted.recover_jobs()
    assert recovered == 1, restarted.local_state()
    assert restarted.local_state()["running"][0]["job_id"] == payload.job.id
    for _ in range(50):
        if payload.job.id not in restarted.running:
            break
        await asyncio.sleep(0.1)

    statuses = [m for m in recovered_sent if m["type"] == "job_status"]
    assert statuses[-1]["status"] == "SUCCEEDED"
    lines = [line for m in recovered_sent if m["type"] == "log_batch" for line in m["lines"]]
    assert "after-crash" in lines


async def test_runner_adopts_surviving_docker_wrapper(tmp_path, monkeypatch):
    """Docker jobs use the same durable wrapper, so an Agent restart doesn't
    lose the container client's exit status or strand the server-side job."""
    sent: list[dict] = []

    async def send(msg):
        sent.append(msg)

    from gpuctl_common.enums import RunnerType

    payload = _dispatch(["unused"], tmp_path)
    payload.job.runner = RunnerType.DOCKER
    payload.job.image = "test-image"
    monkeypatch.setattr(
        RunnerManager,
        "_docker_argv",
        staticmethod(lambda *_: [
            sys.executable, "-c", "import time; time.sleep(.8); print('docker-done')"
        ]),
    )
    first = RunnerManager(tmp_path, send, SeqRegistry())
    await first.start_job(
        payload, server_http="http://x", sdk_token="", cuda_version="", driver=""
    )
    await asyncio.sleep(0.2)

    rj = first.running[payload.job.id]
    tasks = [first._exit_tasks[payload.job.id], *getattr(rj, "readers", [])]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    for f in rj.log_files.values():
        f.close()
    first.running.clear()
    first._exit_tasks.clear()

    recovered_sent: list[dict] = []

    async def recovered_send(msg):
        recovered_sent.append(msg)

    restarted = RunnerManager(tmp_path, recovered_send, SeqRegistry())
    assert await restarted.recover_jobs() == 1
    for _ in range(50):
        if payload.job.id not in restarted.running:
            break
        await asyncio.sleep(0.1)
    statuses = [m for m in recovered_sent if m["type"] == "job_status"]
    assert statuses[-1]["status"] == "SUCCEEDED"
    assert statuses[-1]["exit_code"] == 0


async def test_runner_failure_exit_code(tmp_path):
    sent: list[dict] = []

    async def send(msg):
        sent.append(msg)

    mgr = RunnerManager(tmp_path, send, SeqRegistry())
    payload = _dispatch([sys.executable, "-c", "import sys; sys.exit(3)"], tmp_path)
    await mgr.start_job(payload, server_http="http://x", sdk_token="", cuda_version="", driver="")
    for _ in range(100):
        if "job_test1" not in mgr.running:
            break
        await asyncio.sleep(0.1)
    statuses = [m for m in sent if m["type"] == "job_status"]
    assert statuses[-1]["status"] == "FAILED"
    assert statuses[-1]["exit_code"] == 3
    assert statuses[-1]["failure_reason"] == "EXIT_CODE"


async def test_runner_detects_oom_in_logs(tmp_path):
    sent: list[dict] = []

    async def send(msg):
        sent.append(msg)

    mgr = RunnerManager(tmp_path, send, SeqRegistry())
    payload = _dispatch(
        [
            sys.executable,
            "-c",
            "print('torch.cuda.OutOfMemoryError: CUDA out of memory'); import sys; sys.exit(1)",
        ],
        tmp_path,
    )
    await mgr.start_job(payload, server_http="http://x", sdk_token="", cuda_version="", driver="")
    for _ in range(100):
        if "job_test1" not in mgr.running:
            break
        await asyncio.sleep(0.1)
    statuses = [m for m in sent if m["type"] == "job_status"]
    assert statuses[-1]["failure_reason"] == "OOM"


async def test_runner_missing_working_dir_is_dispatch_failed(tmp_path):
    sent: list[dict] = []

    async def send(msg):
        sent.append(msg)

    mgr = RunnerManager(tmp_path, send, SeqRegistry())
    payload = _dispatch(["true"], tmp_path)
    payload.job.working_dir = str(tmp_path / "does-not-exist")
    await mgr.start_job(payload, server_http="http://x", sdk_token="", cuda_version="", driver="")
    statuses = [m for m in sent if m["type"] == "job_status"]
    assert statuses[-1]["status"] == "FAILED"
    assert statuses[-1]["failure_reason"] == "DISPATCH_FAILED"


async def test_evaluate_job_without_result_is_failed(tmp_path):
    """Exit code zero is not success when the evaluation output contract is absent."""
    from gpuctl_common.enums import JobType

    sent: list[dict] = []

    async def send(msg):
        sent.append(msg)

    payload = _dispatch([sys.executable, "-c", "pass"], tmp_path)
    payload.job.type = JobType.EVALUATE
    mgr = RunnerManager(tmp_path, send, SeqRegistry())
    await mgr.start_job(payload, server_http="http://x", sdk_token="", cuda_version="", driver="")
    for _ in range(100):
        if "job_test1" not in mgr.running:
            break
        await asyncio.sleep(0.1)
    statuses = [m for m in sent if m["type"] == "job_status"]
    assert statuses[-1]["status"] == "FAILED"
    assert statuses[-1]["failure_reason"] == "EVALUATION_RESULT_INVALID"


def test_ckpt_primer_skips_preexisting(tmp_path, monkeypatch):
    """Shared watch dir: checkpoints from earlier runs must not be attributed to a
    newly attached run; rewrites after attach and brand-new dirs must register."""
    import asyncio

    from gpuctl_agent import ckpt

    monkeypatch.setattr(ckpt, "STABLE_S", 0.0)
    sent: list[dict] = []

    async def send(msg):
        sent.append(msg)

    d = tmp_path / "checkpoints"
    (d / "checkpoint-100").mkdir(parents=True)
    (d / "checkpoint-100" / "model.pt").write_text("x")

    watcher = ckpt.CkptWatcher(send)
    watcher.attach("run_1", str(tmp_path), ["checkpoints"])
    w = watcher.watches["run_1"]

    asyncio.run(watcher._scan(w))
    assert sent == []  # pre-existing checkpoint-100 not reported

    (d / "checkpoint-200").mkdir()  # new checkpoint after attach
    (d / "checkpoint-200" / "model.pt").write_text("y")
    asyncio.run(watcher._scan(w))
    assert [m["step"] for m in sent] == [200]

    (d / "checkpoint-100" / "model.pt").write_text("xx")  # size change -> rewrite detected
    asyncio.run(watcher._scan(w))
    assert [m["step"] for m in sent] == [200, 100]


def test_ckpt_watcher_finds_nested_run_scoped_checkpoint(tmp_path, monkeypatch):
    """A shared watch root supports immutable per-run artifact directories."""
    import asyncio

    from gpuctl_agent import ckpt

    monkeypatch.setattr(ckpt, "STABLE_S", 0.0)
    sent: list[dict] = []

    async def send(msg):
        sent.append(msg)

    watcher = ckpt.CkptWatcher(send)
    watcher.attach("run_nested", str(tmp_path), ["checkpoints"])
    checkpoint = tmp_path / "checkpoints" / "run_nested" / "checkpoint-42"
    checkpoint.mkdir(parents=True)
    (checkpoint / "model.pt").write_text("weights")

    asyncio.run(watcher._scan(watcher.watches["run_nested"]))

    assert [(m["step"], m["path"]) for m in sent] == [(42, str(checkpoint))]


def test_ckpt_watcher_does_not_claim_sibling_run_subtree(tmp_path, monkeypatch):
    """Overlapping grace-period watchers must preserve checkpoint ownership."""
    import asyncio

    from gpuctl_agent import ckpt

    monkeypatch.setattr(ckpt, "STABLE_S", 0.0)
    sent: list[dict] = []

    async def send(msg):
        sent.append(msg)

    watcher = ckpt.CkptWatcher(send)
    watcher.attach("run_old", str(tmp_path), ["checkpoints"])
    watcher.attach("run_new", str(tmp_path), ["checkpoints"])
    checkpoint = tmp_path / "checkpoints" / "run_new" / "checkpoint-7"
    checkpoint.mkdir(parents=True)
    (checkpoint / "model.pt").write_text("new-weights")

    asyncio.run(watcher._scan(watcher.watches["run_old"]))
    asyncio.run(watcher._scan(watcher.watches["run_new"]))

    assert [(m["run_id"], m["step"]) for m in sent] == [("run_new", 7)]


async def test_runner_injects_sdk_pythonpath(tmp_path):
    """Zero-install SDK: `import gpuctl` must work inside the job even though the
    job runs a bare python (agent injects its own SDK src via PYTHONPATH), and an
    explicit job-level PYTHONPATH must win over the injection."""
    sent: list[dict] = []

    async def send(msg):
        sent.append(msg)

    async def run(payload, expected_state):
        mgr = RunnerManager(tmp_path, send, SeqRegistry())
        await mgr.start_job(payload, server_http="http://x", sdk_token="t", cuda_version="", driver="")
        for _ in range(100):
            if "job_test1" not in mgr.running:
                break
            await asyncio.sleep(0.1)
        log_msgs = [m for m in sent if m["type"] == "log_batch"]
        return "\n".join(ln for m in log_msgs for ln in m["lines"])

    # default: sdk importable, attached to the injected run id
    out = await run(
        _dispatch(
            [
                sys.executable,
                "-c",
                "import gpuctl, os; print('PP=' + os.environ.get('PYTHONPATH', '')); "
                "gpuctl.run.log({'m': 1.0}); print('STATE=' + gpuctl.run.summary()['state'])",
            ],
            tmp_path,
        ),
        None,
    )
    assert "STATE=attached" in out, out

    # explicit job PYTHONPATH is respected verbatim (no injection)
    spec = JobSubmit(
        name="t",
        command=[sys.executable, "-c", "import os; print('PP=' + os.environ.get('PYTHONPATH', ''))"],
        working_dir=str(tmp_path),
        env={"PYTHONPATH": "/custom"},
    )
    job = Job(
        id="job_test1",
        name=spec.name,
        command=spec.command,
        env=spec.env,
        working_dir=spec.working_dir,
        created_at=0,
    )
    out = await run(
        DispatchJob(job=job, run_id="run_test1", attempt=1, allocated_gpu_indexes=[], token_sdk="t"), None
    )
    assert "PP=/custom" in out, out


async def test_runner_does_not_leak_agent_env(tmp_path, monkeypatch):
    """P9: the agent's own GPUCTL_* config (GPUCTL_AGENT_CONFIG carries the
    agent's ws token) must not leak into job processes; the controlled
    GPUCTL_RUN_ID/JOB_ID vars are still injected."""
    sent: list[dict] = []

    async def send(msg):
        sent.append(msg)

    monkeypatch.setenv("GPUCTL_AGENT_CONFIG", "/secrets/agent.yaml")
    monkeypatch.setenv("GPUCTL_TOKEN", "agent-ws-secret")
    mgr = RunnerManager(tmp_path, send, SeqRegistry())
    payload = _dispatch(
        [
            sys.executable,
            "-c",
            "import os; print('AC=' + os.environ.get('GPUCTL_AGENT_CONFIG', '<none>')); "
            "print('TOK=' + os.environ.get('GPUCTL_TOKEN', '<none>')); "
            "print('RUN=' + os.environ.get('GPUCTL_RUN_ID', '<none>'))",
        ],
        tmp_path,
    )
    await mgr.start_job(payload, server_http="http://x", sdk_token="", cuda_version="", driver="")
    for _ in range(100):
        if "job_test1" not in mgr.running:
            break
        await asyncio.sleep(0.1)
    log_msgs = [m for m in sent if m["type"] == "log_batch"]
    out = "\n".join(ln for m in log_msgs for ln in m["lines"])
    assert "AC=<none>" in out, out  # agent config must not leak
    assert "TOK=<none>" in out, out  # agent ws token must not leak
    assert "RUN=run_test1" in out, out  # controlled injection still present


def test_docker_argv_mirrors_process_semantics(tmp_path):
    """v0.2: DockerRunner builds `docker run` argv with env/GPU/workdir/job-dir
    mount matching the process runner — without spawning a container."""
    from gpuctl_common.models import JobResources

    spec = JobSubmit(name="t", command=["python", "train.py"],
                     working_dir=str(tmp_path), env={"MYVAR": "x"},
                     resources=JobResources(gpu=1))
    spec.runner = "docker"
    spec.image = "pytorch:2.5-cuda"
    job = Job(id="job_d1", name=spec.name, command=spec.command, env=spec.env,
              working_dir=spec.working_dir, runner="docker", image=spec.image, created_at=0)
    payload = DispatchJob(job=job, run_id="run_d1", attempt=2,
                          allocated_gpu_indexes=[1], token_sdk="")
    env = {"GPUCTL_RUN_ID": "run_d1", "GPUCTL_JOB_ID": "job_d1"}
    argv = RunnerManager._docker_argv(job, env, payload, tmp_path / "jd")
    s = " ".join(argv)
    assert argv[0:2] == ["docker", "run"]
    assert "--name gpuctl-job_d1-a2" in s
    assert "--gpus" in argv and "device=1" in s
    assert '"device=1"' not in argv
    assert "-e GPUCTL_RUN_ID=run_d1" in s
    assert f"-v {tmp_path}:{tmp_path}" in s
    assert f"-w {tmp_path}" in s
    assert "pytorch:2.5-cuda" in argv
    assert argv[-2:] == ["python", "train.py"]
